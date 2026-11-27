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

"""Post-migration correctness oracle comparing source unit and target cloud."""

from __future__ import annotations

import dataclasses
from typing import Any

from migration_toolkit import models
from migration_toolkit import relations


@dataclasses.dataclass(frozen=True)
class VerificationCheck:
    """Result of one post-migration assertion."""

    category: str
    resource_name: str
    passed: bool
    expected: str
    actual: str


@dataclasses.dataclass(frozen=True)
class VerificationReport:
    """Aggregate verification outcome for one migrated unit."""

    unit_name: str
    target_project: str
    checks: tuple[VerificationCheck, ...]
    floating_ips: dict[str, str] = dataclasses.field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            'unit_name': self.unit_name,
            'target_project': self.target_project,
            'passed': self.passed,
            'floating_ips': dict(self.floating_ips),
            'checks': [dataclasses.asdict(c) for c in self.checks],
        }


def verify_unit_migration(
    source_unit: models.MigrationUnit,
    target_admin_conn: Any,
    target_project_name: str,
) -> VerificationReport:
    """Verify topology, fixed IPs, MACs, volumes, and ACTIVE server states."""
    checks: list[VerificationCheck] = []
    fip_map: dict[str, str] = {}

    proj = target_admin_conn.identity.find_project(target_project_name)
    if proj is None:
        checks.append(VerificationCheck(
            'project', target_project_name, False,
            'present', 'missing'))
        return VerificationReport(
            source_unit.name, target_project_name, tuple(checks))

    dst_pid = str(relations.attr(proj, 'id'))
    checks.append(VerificationCheck(
        'project', target_project_name, True, 'present', dst_pid))

    dst_nets = {
        relations.attr(n, 'name'): n
        for n in target_admin_conn.network.networks()
        if str(relations.attr(n, 'project_id') or '') == dst_pid
    }
    for net in source_unit.by_kind('network'):
        found = dst_nets.get(net.name)
        checks.append(VerificationCheck(
            'network', net.label, found is not None,
            'present', 'present' if found is not None else 'missing'))

    dst_subs = {
        relations.attr(s, 'name'): s
        for s in target_admin_conn.network.subnets()
        if str(relations.attr(s, 'project_id') or '') == dst_pid
    }
    for sub in source_unit.by_kind('subnet'):
        found = dst_subs.get(sub.name)
        src_cidr = str(sub.details.get('cidr') or '')
        dst_cidr = str(relations.attr(found, 'cidr') or '') if found else ''
        checks.append(VerificationCheck(
            'subnet', sub.label, bool(found and src_cidr == dst_cidr),
            src_cidr, dst_cidr or 'missing'))

    dst_routers = {
        relations.attr(r, 'name'): r
        for r in target_admin_conn.network.routers()
        if str(relations.attr(r, 'project_id') or '') == dst_pid
    }
    for rtr in source_unit.by_kind('router'):
        found = dst_routers.get(rtr.name)
        checks.append(VerificationCheck(
            'router', rtr.label, found is not None,
            'present', 'present' if found is not None else 'missing'))

    dst_sgs = {
        relations.attr(g, 'name'): g
        for g in target_admin_conn.network.security_groups()
        if str(relations.attr(g, 'project_id') or '') == dst_pid
    }
    for sg in source_unit.by_kind('security_group'):
        if sg.name == 'default':
            continue
        found = dst_sgs.get(sg.name)
        src_rules = len(sg.details.get('security_group_rules') or ())
        dst_rules = len(
            relations.attr(found, 'security_group_rules') or ()
        ) if found else -1
        checks.append(VerificationCheck(
            'security_group', sg.label,
            bool(found and src_rules == dst_rules),
            '%d rules' % src_rules,
            '%d rules' % dst_rules if found else 'missing'))

    dst_ports_by_mac = {
        str(relations.attr(p, 'mac_address') or '').lower(): p
        for p in target_admin_conn.network.ports()
        if str(relations.attr(p, 'project_id') or '') == dst_pid
    }
    dst_fips_by_port = {
        str(relations.attr(f, 'port_id') or ''): str(
            relations.attr(f, 'floating_ip_address') or '')
        for f in target_admin_conn.network.ips()
        if str(relations.attr(f, 'project_id') or '') == dst_pid
    }

    for pt in source_unit.by_kind('port'):
        owner = str(pt.details.get('device_owner') or '')
        if not owner.startswith('compute'):
            continue
        src_mac = str(pt.details.get('mac_address') or '').lower()
        src_ips = sorted(
            str(x.get('ip_address'))
            for x in (pt.details.get('fixed_ips') or ())
            if x.get('ip_address')
        )
        found = dst_ports_by_mac.get(src_mac)
        dst_ips = sorted(
            str(relations.attr(x, 'ip_address'))
            for x in (relations.attr(found, 'fixed_ips') or ())
            if relations.attr(x, 'ip_address')
        ) if found else []
        expected_str = '%s / %s' % (src_mac, ','.join(src_ips))
        actual_str = (
            '%s / %s' % (src_mac, ','.join(dst_ips))
            if found else 'missing'
        )
        checks.append(VerificationCheck(
            'port_ip_mac', pt.label,
            bool(found and src_ips == dst_ips),
            expected_str, actual_str))

    dst_servers = {
        relations.attr(s, 'name'): s
        for s in target_admin_conn.compute.servers(
            details=True, all_projects=True)
        if str(relations.attr(s, 'project_id') or '') == dst_pid
    }
    for srv in source_unit.by_kind('server'):
        found = dst_servers.get(srv.name)
        status = str(relations.attr(found, 'status') or 'missing')
        checks.append(VerificationCheck(
            'server_status', srv.label,
            status.upper() == 'ACTIVE',
            'ACTIVE', status))
        if found:
            srv_id = str(relations.attr(found, 'id'))
            for mac, p_obj in dst_ports_by_mac.items():
                if str(relations.attr(p_obj, 'device_id') or '') == srv_id:
                    pid = str(relations.attr(p_obj, 'id'))
                    if pid in dst_fips_by_port:
                        fip_map[srv.label] = dst_fips_by_port[pid]

    dst_volumes = {
        relations.attr(v, 'name'): v
        for v in target_admin_conn.block_storage.volumes(all_projects=True)
        if str(relations.attr(v, 'project_id') or '') == dst_pid
    }
    for vol in source_unit.by_kind('volume'):
        found = dst_volumes.get(vol.name)
        src_size = vol.details.get('size')
        dst_size = relations.attr(found, 'size') if found else None
        dst_st = str(relations.attr(found, 'status') or 'missing').lower()
        was_attached = (
            (vol.status or '').lower() == 'in-use'
            or bool(vol.details.get('attachments'))
        )
        wanted_st = 'in-use' if was_attached else 'available'
        # Boot-from-volume root volumes created as "<vm>-root" if unnamed on
        # source: also match by attached server if vol had no name!
        if found is None and not vol.name:
            for cand in dst_volumes.values():
                if relations.attr(cand, 'size') == src_size:
                    found = cand
                    dst_size = relations.attr(cand, 'size')
                    dst_st = str(relations.attr(cand, 'status') or '').lower()
                    break
        ok = bool(found and dst_size == src_size and dst_st == wanted_st)
        checks.append(VerificationCheck(
            'volume', vol.label, ok,
            '%sGB %s' % (src_size, wanted_st),
            '%sGB %s' % (dst_size, dst_st) if found else 'missing'))

    return VerificationReport(
        unit_name=source_unit.name,
        target_project=target_project_name,
        checks=tuple(checks),
        floating_ips=fip_map,
    )
