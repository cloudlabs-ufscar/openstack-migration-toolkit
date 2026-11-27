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

"""Immutable data model shared across recon, planning and migration.

Recon reads an OpenStack cloud and produces plain frozen dataclasses so that
grouping, graph rendering, compatibility analysis, and migration planning can
operate deterministically without touching the SDK.
"""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class Resource:
    """A single allocated OpenStack object."""

    service: str
    kind: str
    id: str
    name: str | None
    project_id: str | None
    status: str | None = None
    #: ``(relation, target_id)`` pairs describing what this resource points at.
    links: tuple[tuple[str, str], ...] = ()
    #: Snapshot of raw SDK attributes for offline compatibility/planning.
    details: dict[str, Any] = dataclasses.field(
        default_factory=dict, compare=False, hash=False, repr=False)

    @property
    def label(self) -> str:
        return self.name or self.id


@dataclasses.dataclass(frozen=True)
class MigrationUnit:
    """A set of connected resources that must move together.

    A unit is a connected component of the resource graph rather than a
    Keystone project: one project may hold several independent applications
    and each becomes its own unit. A component may span projects when
    resources are linked across them.
    """

    index: int
    name: str
    project_ids: tuple[str, ...]
    project_names: tuple[str, ...]
    owners: tuple[str, ...]
    resources: tuple[Resource, ...]

    @property
    def owner_label(self) -> str:
        return ', '.join(self.owners) if self.owners else '-'

    @property
    def project_label(self) -> str:
        return '+'.join(self.project_names) if self.project_names else '-'

    def by_kind(self, kind: str) -> tuple[Resource, ...]:
        return tuple(r for r in self.resources if r.kind == kind)

    def __len__(self) -> int:
        return len(self.resources)


@dataclasses.dataclass(frozen=True)
class ScanError:
    """A single catalog entry that could not be read."""

    service: str
    kind: str
    message: str


@dataclasses.dataclass(frozen=True)
class Inventory:
    """The full result of one recon pass."""

    units: tuple[MigrationUnit, ...]
    empty_projects: int
    services: tuple[str, ...]
    errors: tuple[ScanError, ...]
    isolated_resources: int = 0
    shared_resources: tuple[Resource, ...] = ()

    @property
    def resource_count(self) -> int:
        return sum(len(unit) for unit in self.units)

    def find_unit(self, selector: str | int) -> MigrationUnit | None:
        """Look up a unit by 1-based index or exact/case-insensitive name."""
        if isinstance(selector, int):
            for unit in self.units:
                if unit.index == selector:
                    return unit
            return None
        text = str(selector).strip()
        try:
            idx = int(text)
        except ValueError:
            idx = None
        if idx is not None:
            for unit in self.units:
                if unit.index == idx:
                    return unit
        lowered = text.lower()
        for unit in self.units:
            if unit.name == text or unit.name.lower() == lowered:
                return unit
        return None
