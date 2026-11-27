# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

"""Resumable migration state machine and JSON checkpoint persistence."""

from __future__ import annotations

import dataclasses
import json
import os
import time
from typing import Any


class Phase:
    """Ordered states of a cross-cluster migration execution."""

    INIT = 'INIT'
    CONNECTING = 'CONNECTING'
    PREFLIGHT = 'PREFLIGHT'
    TRANSLATING_METADATA = 'TRANSLATING_METADATA'
    PROVISIONING_NETWORK = 'PROVISIONING_NETWORK'
    PRE_STAGING_STORAGE = 'PRE_STAGING_STORAGE'
    STOPPING_SOURCE = 'STOPPING_SOURCE'
    SNAPSHOTTING = 'SNAPSHOTTING'
    TRANSFERRING_BLOCKS = 'TRANSFERRING_BLOCKS'
    PROVISIONING_TARGET = 'PROVISIONING_TARGET'
    VERIFYING = 'VERIFYING'
    COMPLETED = 'COMPLETED'
    FAILED = 'FAILED'


RESOURCE_BUCKETS = (
    'project',
    'flavor',
    'keypair',
    'security_group',
    'network',
    'subnet',
    'router',
    'port',
    'image',
    'volume',
    'server_group',
    'server',
    'floating_ip',
)


@dataclasses.dataclass
class PhaseRecord:
    """Timing and outcome of one state transition."""

    phase: str
    started_at: float
    ended_at: float | None = None
    detail: str = ''

    @property
    def duration_seconds(self) -> float:
        end = self.ended_at if self.ended_at is not None else time.time()
        return max(0.0, round(end - self.started_at, 3))


@dataclasses.dataclass
class TransferArtifact:
    """Checksum and size audit trail for a transferred disk or volume."""

    kind: str
    source_id: str
    target_image_id: str
    bytes_transferred: int
    md5: str
    sha256: str
    duration_seconds: float


class MigrationStateMachine:
    """Tracks phase transitions, ID mappings, treatments, and downtime."""

    def __init__(
        self,
        unit_name: str,
        source_cloud: str,
        target_cloud: str,
        mode: str = 'warm',
        state_file: str | None = None,
    ):
        self.unit_name = unit_name
        self.source_cloud = source_cloud
        self.target_cloud = target_cloud
        self.mode = mode
        self.state_file = state_file
        self.phase = Phase.INIT
        self.started_at = time.time()
        self.completed_at: float | None = None
        self.cutover_started_at: float | None = None
        self.cutover_completed_at: float | None = None
        self.id_map: dict[str, dict[str, str]] = {
            bucket: {} for bucket in RESOURCE_BUCKETS
        }
        self.history: list[PhaseRecord] = []
        self.applied_treatments: list[str] = []
        self.transfers: list[TransferArtifact] = []
        self.floating_ips: dict[str, str] = {}
        self.error: str | None = None

    def transition(self, new_phase: str, detail: str = '') -> None:
        now = time.time()
        if self.history and self.history[-1].ended_at is None:
            self.history[-1].ended_at = now
        self.phase = new_phase
        if new_phase not in (Phase.COMPLETED, Phase.FAILED):
            self.history.append(
                PhaseRecord(phase=new_phase, started_at=now, detail=detail))
        else:
            self.completed_at = now
        self.save()

    def mark_cutover_start(self) -> None:
        if self.cutover_started_at is None:
            self.cutover_started_at = time.time()
            self.save()

    def mark_cutover_end(self) -> None:
        if self.cutover_started_at is not None:
            self.cutover_completed_at = time.time()
            self.save()

    def record_id(self, bucket: str, src_id: str, dst_id: str) -> None:
        self.id_map.setdefault(bucket, {})[str(src_id)] = str(dst_id)
        self.save()

    def mapped_id(self, bucket: str, src_id: str | None) -> str | None:
        if not src_id:
            return None
        return self.id_map.get(bucket, {}).get(str(src_id))

    def record_treatment(self, message: str) -> None:
        if message not in self.applied_treatments:
            self.applied_treatments.append(message)
            self.save()

    def fail(self, message: str) -> None:
        self.error = message
        self.transition(Phase.FAILED, detail=message)

    @property
    def total_seconds(self) -> float:
        end = self.completed_at if self.completed_at else time.time()
        return max(0.0, round(end - self.started_at, 3))

    @property
    def downtime_seconds(self) -> float:
        if self.cutover_started_at is None:
            return 0.0
        end = (self.cutover_completed_at
               if self.cutover_completed_at is not None else time.time())
        return max(0.0, round(end - self.cutover_started_at, 3))

    def to_dict(self) -> dict[str, Any]:
        return {
            'unit_name': self.unit_name,
            'source_cloud': self.source_cloud,
            'target_cloud': self.target_cloud,
            'mode': self.mode,
            'phase': self.phase,
            'total_seconds': self.total_seconds,
            'downtime_seconds': self.downtime_seconds,
            'error': self.error,
            'id_map': self.id_map,
            'floating_ips': self.floating_ips,
            'applied_treatments': list(self.applied_treatments),
            'transfers': [dataclasses.asdict(t) for t in self.transfers],
            'history': [
                {
                    'phase': h.phase,
                    'duration_seconds': h.duration_seconds,
                    'detail': h.detail,
                }
                for h in self.history
            ],
        }

    def save(self) -> None:
        if not self.state_file:
            return
        parent = os.path.dirname(os.path.abspath(self.state_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = '%s.tmp' % self.state_file
        with open(tmp_path, 'w', encoding='utf-8') as fh:
            json.dump(self.to_dict(), fh, indent=2, sort_keys=True)
        os.replace(tmp_path, self.state_file)

    @classmethod
    def load_or_create(
        cls,
        unit_name: str,
        source_cloud: str,
        target_cloud: str,
        mode: str = 'warm',
        state_file: str | None = None,
    ) -> MigrationStateMachine:
        sm = cls(unit_name, source_cloud, target_cloud, mode=mode,
                 state_file=state_file)
        if state_file and os.path.exists(state_file):
            with open(state_file, 'r', encoding='utf-8') as fh:
                raw = json.load(fh)
            if raw.get('unit_name') == unit_name:
                for bucket, mapping in (raw.get('id_map') or {}).items():
                    sm.id_map.setdefault(bucket, {}).update(mapping)
                sm.applied_treatments = list(
                    raw.get('applied_treatments') or [])
                sm.floating_ips = dict(raw.get('floating_ips') or {})
        return sm
