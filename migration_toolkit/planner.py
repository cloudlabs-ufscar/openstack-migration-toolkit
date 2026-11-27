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

"""Ordered migration plan construction with compatibility treatments."""

from __future__ import annotations

import dataclasses
from typing import Any
from typing import Iterable

from migration_toolkit import compatibility
from migration_toolkit import models
from migration_toolkit import relations
from migration_toolkit import state


@dataclasses.dataclass(frozen=True)
class MigrationStep:
    """One atomic action in a :class:`MigrationPlan`."""

    order: int
    phase: str
    action: str
    resource_kind: str
    source_id: str | None
    name: str
    params: dict[str, Any] = dataclasses.field(default_factory=dict)
    notes: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class MigrationPlan:
    """Complete execution plan for migrating one :class:`MigrationUnit`."""

    unit: models.MigrationUnit
    mode: str
    target_project_name: str
    compatibility: compatibility.CompatibilityReport
    steps: tuple[MigrationStep, ...]
    external_network_map: dict[str, str] = dataclasses.field(
        default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            'unit_name': self.unit.name,
            'unit_index': self.unit.index,
            'owners': list(self.unit.owners),
            'mode': self.mode,
            'target_project_name': self.target_project_name,
            'is_migratable': self.compatibility.is_migratable,
            'compatibility': compatibility.report_to_dict(self.compatibility),
            'steps': [
                {
                    'order': s.order,
                    'phase': s.phase,
                    'action': s.action,
                    'resource_kind': s.resource_kind,
                    'source_id': s.source_id,
                    'name': s.name,
                    'params': s.params,
                    'notes': list(s.notes),
                }
                for s in self.steps
            ],
        }


def parse_kv_map(raw: str | None) -> dict[str, str]:
    """Parse ``'a:b,c:d'`` CLI mapping strings into a dict."""
    if not raw:
        return {}
    mapping: dict[str, str] = {}
    for entry in raw.split(','):
        entry = entry.strip()
        if not entry or ':' not in entry:
            continue
        left, right = entry.split(':', 1)
        mapping[left.strip()] = right.strip()
    return mapping


def resolve_target_project_name(
    unit: models.MigrationUnit,
    override: str | None = None,
    prefix: str = '',
) -> str:
    if override:
        return override
    base = unit.project_names[0] if unit.project_names else unit.name
    return '%s%s' % (prefix, base)


def resolve_external_network(
    src_ext_net_id: str | None,
    shared_resources: Iterable[models.Resource],
    target_profile: compatibility.CloudProfile,
    explicit_map: dict[str, str] | None = None,
) -> tuple[str | None, str | None]:
    """Resolve ``(dst_ext_net_id, dst_ext_net_name)`` for a router/FIP."""
    if not target_profile.external_networks:
        return (None, None)
    shared_by_id = {r.id: r for r in shared_resources}
    src_res = shared_by_id.get(src_ext_net_id or '')
    src_name = src_res.name if src_res else None
    mapping = explicit_map or {}

    dst_by_name = {n: nid for nid, n in target_profile.external_networks}
    dst_by_id = {nid: n for nid, n in target_profile.external_networks}

    for candidate_key in (src_ext_net_id, src_name):
        if candidate_key and candidate_key in mapping:
            wanted = mapping[candidate_key]
            if wanted in dst_by_name:
                return (dst_by_name[wanted], wanted)
            if wanted in dst_by_id:
                return (wanted, dst_by_id[wanted])

    if src_name and src_name in dst_by_name:
        return (dst_by_name[src_name], src_name)

    first_id, first_name = target_profile.external_networks[0]
    return (first_id, first_name)


def build_plan(
    unit: models.MigrationUnit,
    source_profile: compatibility.CloudProfile,
    target_profile: compatibility.CloudProfile,
    shared_resources: Iterable[models.Resource] = (),
    flavors_by_id: dict[str, dict[str, Any]] | None = None,
    mode: str = 'warm',
    target_project: str | None = None,
    target_project_prefix: str = '',
    external_network_map: dict[str, str] | None = None,
    machine_type_policy: str = 'auto',
    pinned_machine_types: dict[str, str] | None = None,
    uefi_2604_policy: str = 'require-secure-boot',
) -> MigrationPlan:
    """Create a deterministic, compatibility-aware :class:`MigrationPlan`."""
    shared_tuple = tuple(shared_resources)
    flavors_map = flavors_by_id or {}
    pinned_map = pinned_machine_types or {}
    ext_map = external_network_map or {}
    dst_proj_name = resolve_target_project_name(
        unit, override=target_project, prefix=target_project_prefix)

    compat_report = compatibility.evaluate_compatibility(
        source=source_profile,
        target=target_profile,
        unit=unit,
        shared_resources=shared_tuple,
        flavors_by_id=flavors_map,
        mode=mode,
        machine_type_policy=machine_type_policy,
        pinned_machine_types=pinned_map,
        uefi_2604_policy=uefi_2604_policy,
    )

    raw_steps: list[tuple[str, str, str, str | None, str, dict[str, Any],
                          tuple[str, ...]]] = []

    def add(
        phase: str,
        action: str,
        kind: str,
        src_id: str | None,
        name: str,
        params: dict[str, Any] | None = None,
        notes: Iterable[str] = (),
    ) -> None:
        raw_steps.append((
            phase, action, kind, src_id, name,
            dict(params or {}), tuple(notes),
        ))

    if mode == 'live':
        for srv in unit.by_kind('server'):
            add(
                state.Phase.PROVISIONING_TARGET,
                'live_migrate_server',
                'server',
                srv.id,
                srv.label,
                {'mode': 'live'},
                ('Nova live migration (requires shared cluster/L2/storage)',),
            )
    else:
        servers = unit.by_kind('server')

        # In cold mode, stop source servers upfront before topology creation.
        if mode == 'cold':
            for srv in servers:
                add(
                    state.Phase.STOPPING_SOURCE,
                    'stop_server',
                    'server',
                    srv.id,
                    srv.label,
                    {},
                    ('Cold mode: stop source instance upfront',),
                )

        # Target project + owners.
        add(
            state.Phase.PROVISIONING_NETWORK,
            'ensure_project',
            'project',
            unit.project_ids[0] if unit.project_ids else None,
            dst_proj_name,
            {'owners': list(unit.owners)},
            ('Ensure destination Keystone project and member roles',),
        )

        # Flavors & Keypairs referenced by servers in this unit.
        seen_flavors: set[str] = set()
        seen_keys: set[str] = set()
        for srv in servers:
            flv_ref = srv.details.get('flavor') or {}
            flv_id = str(
                flv_ref.get('id') or flv_ref.get('original_name') or ''
            ) if isinstance(flv_ref, dict) else ''
            flv_name = str(
                flv_ref.get('original_name') or flv_ref.get('name') or flv_id
            ) if isinstance(flv_ref, dict) else ''
            if flv_id and flv_id not in seen_flavors:
                seen_flavors.add(flv_id)
                notes = []
                flv_info = flavors_map.get(flv_id)
                if flv_info:
                    _, _, dropped = compatibility.sanitize_flavor_spec(
                        flv_info, flv_info.get('extra_specs') or {},
                        target_profile)
                    if dropped:
                        notes.append('drops incompatible fields: %s'
                                     % ', '.join(dropped))
                add(
                    state.Phase.TRANSLATING_METADATA,
                    'ensure_flavor',
                    'flavor',
                    flv_id,
                    flv_name or flv_id,
                    {},
                    notes,
                )

            key_name = srv.details.get('key_name')
            if key_name and key_name not in seen_keys:
                seen_keys.add(str(key_name))
                add(
                    state.Phase.TRANSLATING_METADATA,
                    'ensure_keypair',
                    'keypair',
                    str(key_name),
                    str(key_name),
                    {'server_id': srv.id},
                    ('Replicate SSH public key to destination',),
                )

        # Security groups (two-pass: groups first, then remapped rules).
        sgs = unit.by_kind('security_group')
        for sg in sgs:
            add(
                state.Phase.PROVISIONING_NETWORK,
                'ensure_security_group',
                'security_group',
                sg.id,
                sg.label,
                {'is_default': sg.name == 'default'},
            )
        for sg in sgs:
            if sg.name == 'default':
                continue
            rule_count = len(sg.details.get('security_group_rules') or ())
            add(
                state.Phase.PROVISIONING_NETWORK,
                'sync_security_group_rules',
                'security_group',
                sg.id,
                sg.label,
                {'rule_count': rule_count},
                ('Remap remote_group_id references across clusters',),
            )

        # Networks & Subnets.
        for net in unit.by_kind('network'):
            net_body, dropped = compatibility.sanitize_network_spec(
                net.details, net.label, source_profile, target_profile)
            notes = [
                'dropped %s' % ', '.join(dropped)
            ] if dropped else []
            add(
                state.Phase.PROVISIONING_NETWORK,
                'ensure_network',
                'network',
                net.id,
                net.label,
                {'body': net_body},
                notes,
            )

        for sub in unit.by_kind('subnet'):
            add(
                state.Phase.PROVISIONING_NETWORK,
                'ensure_subnet',
                'subnet',
                sub.id,
                sub.label,
                {'cidr': sub.details.get('cidr'),
                 'network_id': sub.details.get('network_id')},
            )

        # Routers + router subnet interfaces.
        all_ports = unit.by_kind('port')
        for rtr in unit.by_kind('router'):
            gw = rtr.details.get('external_gateway_info') or {}
            src_ext = gw.get('network_id') if isinstance(gw, dict) else None
            dst_ext_id, dst_ext_name = resolve_external_network(
                src_ext, shared_tuple, target_profile, ext_map)
            rtr_subs = []
            for pt in all_ports:
                if (pt.details.get('device_id') == rtr.id
                        and str(pt.details.get('device_owner') or '')
                        .startswith('network:router_interface')):
                    for fip in pt.details.get('fixed_ips') or ():
                        if fip.get('subnet_id'):
                            rtr_subs.append(fip['subnet_id'])
            notes = []
            if dst_ext_name:
                notes.append('external gateway -> %s' % dst_ext_name)
            add(
                state.Phase.PROVISIONING_NETWORK,
                'ensure_router',
                'router',
                rtr.id,
                rtr.label,
                {'dst_external_network_id': dst_ext_id,
                 'subnet_ids': rtr_subs},
                notes,
            )

        # Pre-create compute ports preserving fixed IPs and MAC addresses!
        for pt in all_ports:
            owner = str(pt.details.get('device_owner') or '')
            if not owner.startswith('compute'):
                continue
            ips = [
                f.get('ip_address')
                for f in (pt.details.get('fixed_ips') or ())
                if f.get('ip_address')
            ]
            mac = pt.details.get('mac_address')
            add(
                state.Phase.PROVISIONING_NETWORK,
                'ensure_compute_port',
                'port',
                pt.id,
                pt.label,
                {'mac_address': mac, 'fixed_ips': ips,
                 'server_id': pt.details.get('device_id')},
                ('Preserve IP (%s) and MAC (%s)' % (', '.join(ips), mac),),
            )

        # Server groups (affinity / anti-affinity).
        for sgp in unit.by_kind('server_group'):
            add(
                state.Phase.PROVISIONING_NETWORK,
                'ensure_server_group',
                'server_group',
                sgp.id,
                sgp.label,
                {'policies': sgp.details.get('policies') or []},
            )

        # Standalone unattached volumes can pre-transfer before cutover in warm
        # mode!
        volumes_by_id = {v.id: v for v in unit.by_kind('volume')}
        server_attached_vol_ids: set[str] = set()
        for srv in servers:
            for rel_kind, target_id in srv.links:
                if rel_kind == 'volume':
                    server_attached_vol_ids.add(target_id)
        for vol in unit.by_kind('volume'):
            for rel_kind, target_id in vol.links:
                if rel_kind == 'server':
                    server_attached_vol_ids.add(vol.id)

        for vol in unit.by_kind('volume'):
            if vol.id not in server_attached_vol_ids:
                add(
                    state.Phase.PRE_STAGING_STORAGE,
                    'transfer_volume',
                    'volume',
                    vol.id,
                    vol.label,
                    {'size': vol.details.get('size'), 'is_root': False},
                    ('Unattached volume transferred before VM cutover',),
                )

        # In warm mode, source VMs stay online until ALL topology, ports, SGs,
        # routers, flavors, keypairs, and standalone volumes are ready!
        if mode == 'warm':
            for srv in servers:
                add(
                    state.Phase.STOPPING_SOURCE,
                    'stop_server',
                    'server',
                    srv.id,
                    srv.label,
                    {},
                    ('Warm cutover: stop source only after target topology '
                     'and ports are pre-staged',),
                )

        # Snapshot + block transfer + boot + data volume attach per server.
        for srv in servers:
            img_id = relations.id_of(srv.details.get('image'))
            is_bfv = not img_id
            srv_vol_ids = [
                tid for rkind, tid in srv.links
                if rkind == 'volume' and tid in volumes_by_id
            ]
            for vol in unit.by_kind('volume'):
                if any(rk == 'server' and tid == srv.id
                       for rk, tid in vol.links):
                    if vol.id not in srv_vol_ids:
                        srv_vol_ids.append(vol.id)

            root_vol_id = None
            data_vol_ids = list(srv_vol_ids)
            if is_bfv and srv_vol_ids:
                for vid in srv_vol_ids:
                    v_res = volumes_by_id[vid]
                    atts = v_res.details.get('attachments') or []
                    is_vda = any(
                        str(a.get('device') or '').endswith(('vda', 'sda'))
                        for a in atts if isinstance(a, dict)
                    )
                    if is_vda or str(
                        v_res.details.get('is_bootable',
                                          v_res.details.get('bootable', ''))
                    ).lower() == 'true':
                        root_vol_id = vid
                        break
                if root_vol_id is None:
                    root_vol_id = srv_vol_ids[0]
                data_vol_ids = [v for v in srv_vol_ids if v != root_vol_id]

            pinned = (
                pinned_map.get(srv.id) or pinned_map.get(srv.name or ''))
            if is_bfv and root_vol_id:
                rvol = volumes_by_id[root_vol_id]
                _, prop_notes = compatibility.transform_image_properties(
                    rvol.details.get('volume_image_metadata'),
                    source_profile, target_profile,
                    machine_type_policy=machine_type_policy,
                    pinned_machine_type=pinned,
                    uefi_2604_policy=uefi_2604_policy,
                )
                add(
                    state.Phase.TRANSFERRING_BLOCKS,
                    'transfer_volume',
                    'volume',
                    rvol.id,
                    rvol.label,
                    {'size': rvol.details.get('size'), 'is_root': True,
                     'server_id': srv.id},
                    ('Boot-from-volume root disk via Cinder >= 3.66 snapshot',
                     *prop_notes),
                )
            else:
                add(
                    state.Phase.SNAPSHOTTING,
                    'snapshot_and_transfer_server_image',
                    'server',
                    srv.id,
                    srv.label,
                    {'machine_type_policy': machine_type_policy,
                     'pinned_machine_type': pinned,
                     'uefi_2604_policy': uefi_2604_policy},
                    ('Snapshot stopped instance and stream to target Glance',),
                )

            for dvid in data_vol_ids:
                dvol = volumes_by_id[dvid]
                add(
                    state.Phase.TRANSFERRING_BLOCKS,
                    'transfer_volume',
                    'volume',
                    dvol.id,
                    dvol.label,
                    {'size': dvol.details.get('size'), 'is_root': False,
                     'server_id': srv.id},
                )

            add(
                state.Phase.PROVISIONING_TARGET,
                'boot_server',
                'server',
                srv.id,
                srv.label,
                {'boot_from_volume': is_bfv, 'root_volume_id': root_vol_id,
                 'data_volume_ids': data_vol_ids},
                ('Boot onto pre-created fixed-IP/MAC port',),
            )

        # Floating IPs associated with ports in the unit.
        for fip in unit.by_kind('floating_ip'):
            dst_ext_id, dst_ext_name = resolve_external_network(
                fip.details.get('floating_network_id'),
                shared_tuple, target_profile, ext_map)
            add(
                state.Phase.PROVISIONING_TARGET,
                'ensure_floating_ip',
                'floating_ip',
                fip.id,
                fip.details.get('floating_ip_address') or fip.id,
                {'port_id': fip.details.get('port_id'),
                 'dst_external_network_id': dst_ext_id,
                 'dst_external_network_name': dst_ext_name},
                ('Allocate and associate Floating IP on target external net',),
            )

    steps = tuple(
        MigrationStep(
            order=idx,
            phase=phase,
            action=action,
            resource_kind=kind,
            source_id=src_id,
            name=name,
            params=params,
            notes=notes,
        )
        for idx, (phase, action, kind, src_id, name, params, notes)
        in enumerate(raw_steps, start=1)
    )
    return MigrationPlan(
        unit=unit,
        mode=mode,
        target_project_name=dst_proj_name,
        compatibility=compat_report,
        steps=steps,
        external_network_map=dict(ext_map),
    )
