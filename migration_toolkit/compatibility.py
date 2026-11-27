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

"""Cross-version Ubuntu and OpenStack compatibility knowledge and treatments.

Encodes the empirical portability matrix from ``openstack-versions-
compatibility`` (Ubuntu 22.04 Jammy / 24.04 Noble / 26.04 LTS across OpenStack
Yoga through 2026.2) so the toolkit can fingerprint source and target clusters,
surface blockers and silent guest changes, and apply automated API/ABI
treatments during planning and execution.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any
from typing import Iterable

from oslo_log import log as logging

from migration_toolkit import models
from migration_toolkit import relations

LOG = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class ReleaseConstraint:
    """Per-release Nova/OpenStack version constraints."""

    name: str
    rank: int
    slurp: bool
    compute_max_mv: str
    service_version: int
    oldest_compute: str
    libvirt_min: tuple[int, int, int]
    qemu_min: tuple[int, int, int]


RELEASE_CONSTRAINTS: tuple[ReleaseConstraint, ...] = (
    ReleaseConstraint('ussuri', 10, False, '2.87', 52, 'train',
                      (5, 0, 0), (4, 0, 0)),
    ReleaseConstraint('victoria', 15, False, '2.87', 53, 'ussuri',
                      (5, 0, 0), (4, 0, 0)),
    ReleaseConstraint('wallaby', 20, False, '2.88', 55, 'victoria',
                      (6, 0, 0), (4, 2, 0)),
    ReleaseConstraint('xena', 25, False, '2.90', 59, 'wallaby',
                      (6, 0, 0), (4, 2, 0)),
    ReleaseConstraint('yoga', 30, False, '2.90', 61, 'xena',
                      (6, 0, 0), (4, 2, 0)),
    ReleaseConstraint('zed', 40, False, '2.93', 64, 'yoga',
                      (6, 0, 0), (4, 2, 0)),
    ReleaseConstraint('2023.1', 50, True, '2.95', 66, 'yoga',
                      (6, 0, 0), (4, 2, 0)),
    ReleaseConstraint('2023.2', 60, False, '2.95', 66, '2023.1',
                      (7, 0, 0), (5, 2, 0)),
    ReleaseConstraint('2024.1', 70, True, '2.96', 67, '2023.1',
                      (7, 0, 0), (5, 2, 0)),
    ReleaseConstraint('2024.2', 80, False, '2.96', 67, '2024.1',
                      (7, 0, 0), (5, 2, 0)),
    ReleaseConstraint('2025.1', 90, True, '2.100', 68, '2024.1',
                      (8, 0, 0), (6, 2, 0)),
    ReleaseConstraint('2025.2', 100, False, '2.100', 70, '2025.1',
                      (8, 0, 0), (6, 2, 0)),
    ReleaseConstraint('2026.1', 110, True, '2.103', 72, '2025.1',
                      (8, 0, 0), (6, 2, 0)),
    ReleaseConstraint('2026.2', 120, False, '2.104', 74, '2026.1',
                      (8, 0, 0), (6, 2, 0)),
)

RELEASE_BY_NAME: dict[str, ReleaseConstraint] = {
    rc.name: rc for rc in RELEASE_CONSTRAINTS
}

#: Minimum release rank required for Nova-validated ``hw:*`` flavor specs.
EXTRA_SPEC_MIN_RANK: dict[str, int] = {
    'hw:viommu_model': 70,           # 2024.1+
    'hw:locked_memory': 70,          # 2024.1+
    'hw:ephemeral_encryption': 70,   # 2024.1+
    'hw:virtio_packed_ring': 70,     # 2024.1+
    'hw:sound_model': 110,           # 2026.1+
    'hw:usb_model': 110,             # 2026.1+
}

#: Portable image properties carried across snapshots and BFV volumes.
PORTABLE_IMAGE_PROP_PREFIXES = (
    'hw_', 'os_', 'img_', 'hypervisor_type', 'architecture',
)
SKIPPED_IMAGE_PROP_PREFIXES = (
    'os_hash_', 'os_hidden', 'os_glance',
)


def parse_version_tuple(version: str | None) -> tuple[int, ...]:
    """Parse a dotted microversion string like ``'2.103'`` into ints."""
    if not version:
        return (0, 0)
    parts = re.findall(r'\d+', str(version))
    return tuple(int(p) for p in parts[:3]) if parts else (0, 0)


def decode_hypervisor_version(raw: int | str | None) -> tuple[int, int, int]:
    """Decode Nova's integer hypervisor_version (e.g. ``8002002`` -> 8.2.2)."""
    if raw is None:
        return (0, 0, 0)
    if isinstance(raw, str) and '.' in raw:
        parsed = parse_version_tuple(raw)
        padded = list(parsed) + [0, 0, 0]
        return (padded[0], padded[1], padded[2])
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return (0, 0, 0)
    if val <= 0:
        return (0, 0, 0)
    return (val // 1_000_000, (val // 1_000) % 1_000, val % 1_000)


def infer_ubuntu_from_qemu(qemu: tuple[int, int, int]) -> str | None:
    """Infer Ubuntu LTS generation from QEMU major.minor hypervisor version."""
    if qemu == (0, 0, 0):
        return None
    major, minor, _patch = qemu
    if (major, minor) <= (6, 2):
        return '22.04'
    if (major, minor) <= (8, 2):
        return '24.04'
    return '26.04'


def infer_release_from_compute_mv(max_mv: str | None) -> str:
    """Infer the OpenStack release series from compute max microversion."""
    mv = parse_version_tuple(max_mv)
    if mv == (0, 0):
        return 'unknown'
    if mv <= (2, 87):
        return 'ussuri'
    if mv == (2, 88):
        return 'wallaby'
    if mv <= (2, 90):
        return 'yoga'
    if mv <= (2, 93):
        return 'zed'
    if mv <= (2, 95):
        return '2023.1'
    if mv <= (2, 96):
        return '2024.1'
    if mv <= (2, 100):
        return '2025.1'
    if mv <= (2, 103):
        return '2026.1'
    return '2026.2'


def default_machine_alias_resolution(
    ubuntu_release: str | None,
    alias: str = 'pc',
) -> str:
    """Return what QEMU resolves ``pc`` or ``q35`` to on an Ubuntu release."""
    is_q35 = 'q35' in alias.lower()
    if ubuntu_release == '22.04':
        return 'pc-q35-6.2' if is_q35 else 'pc-i440fx-6.2'
    if ubuntu_release == '24.04':
        return 'pc-q35-noble' if is_q35 else 'pc-i440fx-noble'
    if ubuntu_release == '26.04':
        return 'pc-q35-10.2' if is_q35 else 'pc-i440fx-10.2'
    return 'q35' if is_q35 else 'pc'


def normalize_machine_alias(machine_type: str) -> str:
    """Collapse any versioned i440fx/q35 machine type to ``pc`` or ``q35``."""
    lower = machine_type.strip().lower()
    if 'q35' in lower:
        return 'q35'
    return 'pc'


def is_machine_type_supported(
    machine_type: str | None,
    target_qemu: tuple[int, int, int],
    target_ubuntu: str | None = None,
) -> bool:
    """Check whether ``machine_type`` boots on the target hypervisor."""
    if not machine_type:
        return True
    mt = machine_type.strip().lower()
    if mt in ('pc', 'q35', 'ubuntu'):
        return True

    ubuntu = target_ubuntu or infer_ubuntu_from_qemu(target_qemu)

    # Ubuntu distro-specific machine types (e.g. pc-i440fx-noble, -resolute).
    distro_order = {'focal': 1, 'jammy': 2, 'noble': 3, 'resolute': 4}
    ubuntu_rank = {'22.04': 2, '24.04': 3, '26.04': 4}.get(ubuntu or '', 0)
    for tag, tag_rank in distro_order.items():
        if tag in mt:
            if ubuntu_rank and tag_rank > ubuntu_rank:
                return False
            return True

    # Upstream versioned machine types (e.g. pc-i440fx-6.2, pc-q35-10.2).
    match = re.search(r'(?:i440fx|q35)-(\d+)\.(\d+)', mt)
    if match and target_qemu != (0, 0, 0):
        req = (int(match.group(1)), int(match.group(2)))
        tgt = (target_qemu[0], target_qemu[1])
        if req > tgt:
            return False
        # QEMU 8.2 (24.04) dropped < 2.0; QEMU 10.2 (26.04) dropped < 5.0.
        if tgt >= (10, 2) and req < (5, 0):
            return False
        if tgt >= (8, 2) and req < (2, 0):
            return False
    return True


@dataclasses.dataclass(frozen=True)
class CloudProfile:
    """Capabilities and version fingerprint of one OpenStack cluster."""

    name: str
    openstack_release: str = 'unknown'
    ubuntu_release: str | None = None
    compute_min_mv: str = '2.1'
    compute_max_mv: str = '2.90'
    volume_min_mv: str = '3.0'
    volume_max_mv: str = '3.68'
    image_version: str = '2.15'
    qemu_version: tuple[int, int, int] = (0, 0, 0)
    network_backend: str = 'ovs'
    encapsulation: str = 'vxlan'
    max_tenant_mtu: int = 1450
    external_networks: tuple[tuple[str, str], ...] = ()
    image_import_methods: tuple[str, ...] = ()

    @property
    def release_rank(self) -> int:
        rc = RELEASE_BY_NAME.get(self.openstack_release)
        return rc.rank if rc else 70

    @property
    def qemu_label(self) -> str:
        if self.qemu_version == (0, 0, 0):
            return 'unknown'
        return '%d.%d.%d' % self.qemu_version

    @property
    def supports_online_volume_snapshot(self) -> bool:
        return parse_version_tuple(self.volume_max_mv) >= (3, 66)


@dataclasses.dataclass(frozen=True)
class CompatibilityIssue:
    """A single compatibility rule evaluation result."""

    code: str
    severity: str
    category: str
    summary: str
    treatment: str
    resource_id: str | None = None


@dataclasses.dataclass(frozen=True)
class CompatibilityReport:
    """Full cross-cluster compatibility report for a cloud pair / unit."""

    source: CloudProfile
    target: CloudProfile
    common_compute_mv: str
    issues: tuple[CompatibilityIssue, ...]
    unit_name: str | None = None

    @property
    def blockers(self) -> tuple[CompatibilityIssue, ...]:
        return tuple(i for i in self.issues if i.severity == 'BLOCKER')

    @property
    def treatments(self) -> tuple[CompatibilityIssue, ...]:
        return tuple(i for i in self.issues if i.severity == 'TREATMENT')

    @property
    def is_migratable(self) -> bool:
        return len(self.blockers) == 0


def negotiate_microversion(src_max: str, dst_max: str) -> str:
    """Return the highest microversion mutually supported by both clouds."""
    s_tuple = parse_version_tuple(src_max)
    d_tuple = parse_version_tuple(dst_max)
    if s_tuple == (0, 0):
        return dst_max
    if d_tuple == (0, 0):
        return src_max
    return src_max if s_tuple <= d_tuple else dst_max


def _read_service_versions(proxy: Any) -> tuple[str, str]:
    """Read ``(min_version, max_version)`` from a service root ``GET /``."""
    try:
        resp = proxy.get('/')
        data = resp.json() if hasattr(resp, 'json') else {}
    except Exception:
        return ('', '')

    candidates = []
    if isinstance(data, dict):
        if isinstance(data.get('version'), dict):
            candidates.append(data['version'])
        if isinstance(data.get('versions'), list):
            candidates.extend(
                v for v in data['versions'] if isinstance(v, dict))
        elif isinstance(data.get('versions'), dict):
            vals = data['versions'].get('values', [])
            candidates.extend(v for v in vals if isinstance(v, dict))

    best_max = ''
    best_min = ''
    for entry in candidates:
        ver = str(entry.get('version') or entry.get('max_version') or '')
        min_v = str(entry.get('min_version') or entry.get('id') or '')
        if parse_version_tuple(ver) > parse_version_tuple(best_max):
            best_max = ver
            best_min = min_v.lstrip('v')
        elif not best_max and min_v:
            best_min = min_v.lstrip('v')
    return (best_min, best_max)


def inspect_cloud(conn: Any, name: str = 'cloud') -> CloudProfile:
    """Probe an OpenStack connection to build its :class:`CloudProfile`."""
    c_min, c_max = _read_service_versions(getattr(conn, 'compute', None))
    c_min = c_min or '2.1'
    c_max = c_max or '2.90'
    release = infer_release_from_compute_mv(c_max)

    v_min, v_max = _read_service_versions(getattr(conn, 'block_storage', None))
    v_min = v_min or '3.0'
    v_max = v_max or '3.68'

    _, img_ver = _read_service_versions(getattr(conn, 'image', None))
    img_ver = img_ver or '2.15'

    import_methods: list[str] = []
    try:
        imp_resp = conn.image.get('/v2/info/import')
        if getattr(imp_resp, 'status_code', 500) < 300:
            imp_json = imp_resp.json()
            import_methods = list(
                imp_json.get('import-methods', {}).get('value', []))
    except Exception:
        pass

    qemu_ver = (0, 0, 0)
    try:
        if hasattr(conn, 'compute'):
            resp = conn.compute.get('/os-hypervisors/detail')
            if getattr(resp, 'status_code', 500) < 300:
                hyps = resp.json().get('hypervisors', [])
                versions = [
                    decode_hypervisor_version(h.get('hypervisor_version'))
                    for h in hyps if h.get('hypervisor_version')
                ]
                if versions:
                    qemu_ver = min(versions)
            if qemu_ver == (0, 0, 0):
                for hyp in conn.compute.hypervisors(details=True):
                    hv = relations.attr(hyp, 'hypervisor_version')
                    decoded = decode_hypervisor_version(hv)
                    if decoded != (0, 0, 0):
                        qemu_ver = decoded
                        break
    except Exception as exc:
        LOG.debug('Could not read hypervisor version on %s: %s', name, exc)

    ubuntu_rel = infer_ubuntu_from_qemu(qemu_ver)

    backend = 'ovs'
    encap = 'vxlan'
    max_mtu = 1450
    ext_nets: list[tuple[str, str]] = []

    try:
        if hasattr(conn, 'network'):
            agents_resp = conn.network.get('/v2.0/agents')
            if getattr(agents_resp, 'status_code', 500) >= 300:
                agents_resp = conn.network.get('/agents')
            if getattr(agents_resp, 'status_code', 500) < 300:
                agents = agents_resp.json().get('agents', [])
                agent_types = ' '.join(
                    str(a.get('agent_type', '')).lower()
                    + ' ' + str(a.get('binary', '')).lower()
                    for a in agents
                )
                if 'ovn' in agent_types:
                    backend = 'ovn'
                    encap = 'geneve'
                    max_mtu = 1442
                elif 'linux bridge' in agent_types or 'linuxbridge' in (
                    agent_types
                ):
                    backend = 'linuxbridge'

            observed_tenant_mtus: list[int] = []
            for net in conn.network.networks():
                is_ext = bool(
                    relations.attr(net, 'is_router_external')
                    or relations.attr(net, 'router:external'))
                nid = str(relations.attr(net, 'id') or '')
                nname = str(relations.attr(net, 'name') or nid)
                if is_ext:
                    ext_nets.append((nid, nname))
                    continue
                net_type = str(
                    relations.attr(net, 'provider_network_type')
                    or relations.attr(net, 'provider:network_type') or '')
                if net_type == 'geneve':
                    backend = 'ovn'
                    encap = 'geneve'
                    max_mtu = 1442
                mtu = relations.attr(net, 'mtu')
                if isinstance(mtu, int) and mtu > 0:
                    observed_tenant_mtus.append(mtu)
            if observed_tenant_mtus and backend != 'ovn':
                max_mtu = min(observed_tenant_mtus)
            elif observed_tenant_mtus and backend == 'ovn':
                max_mtu = min([1442] + observed_tenant_mtus)
    except Exception as exc:
        LOG.debug('Could not inspect network details on %s: %s', name, exc)

    return CloudProfile(
        name=name,
        openstack_release=release,
        ubuntu_release=ubuntu_rel,
        compute_min_mv=c_min,
        compute_max_mv=c_max,
        volume_min_mv=v_min,
        volume_max_mv=v_max,
        image_version=img_ver,
        qemu_version=qemu_ver,
        network_backend=backend,
        encapsulation=encap,
        max_tenant_mtu=max_mtu,
        external_networks=tuple(sorted(ext_nets, key=lambda x: x[1])),
        image_import_methods=tuple(import_methods),
    )


def sanitize_flavor_spec(
    flavor: dict[str, Any],
    extra_specs: dict[str, str],
    target: CloudProfile,
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Produce a destination-safe flavor creation payload and extra specs."""
    dropped: list[str] = []
    body: dict[str, Any] = {
        'name': flavor['name'],
        'ram': int(flavor['ram']),
        'vcpus': int(flavor['vcpus']),
        'disk': int(flavor['disk']),
        'swap': int(flavor.get('swap') or 0),
        'OS-FLV-EXT-DATA:ephemeral': int(
            flavor.get('OS-FLV-EXT-DATA:ephemeral',
                       flavor.get('ephemeral', 0)) or 0),
        'os-flavor-access:is_public': bool(
            flavor.get('os-flavor-access:is_public',
                       flavor.get('is_public', True))),
    }
    if flavor.get('description'):
        body['description'] = flavor['description']

    # Compute microversion >= 2.102 (2026.1+) rejects rxtx_factor in schema.
    if parse_version_tuple(target.compute_max_mv) < (2, 102):
        if flavor.get('rxtx_factor') is not None:
            body['rxtx_factor'] = flavor['rxtx_factor']
    elif 'rxtx_factor' in flavor and flavor.get('rxtx_factor') is not None:
        dropped.append('rxtx_factor')

    clean_specs: dict[str, str] = {}
    for key, val in sorted((extra_specs or {}).items()):
        min_rank = EXTRA_SPEC_MIN_RANK.get(key)
        if min_rank is not None and target.release_rank < min_rank:
            dropped.append('extra_spec:%s' % key)
            continue
        clean_specs[key] = str(val)
    return body, clean_specs, dropped


def sanitize_network_spec(
    net_details: dict[str, Any],
    name: str,
    source: CloudProfile,
    target: CloudProfile,
) -> tuple[dict[str, Any], list[str]]:
    """Build a portable Neutron network creation body with MTU adaptation."""
    dropped: list[str] = []
    body: dict[str, Any] = {'name': name}
    admin_up = net_details.get(
        'admin_state_up', net_details.get('is_admin_state_up', True))
    body['admin_state_up'] = bool(admin_up)
    if net_details.get('description'):
        body['description'] = net_details['description']
    port_sec = net_details.get(
        'port_security_enabled',
        net_details.get('is_port_security_enabled'))
    if port_sec is not None:
        body['port_security_enabled'] = bool(port_sec)
    if net_details.get('dns_domain'):
        body['dns_domain'] = net_details['dns_domain']

    # Strip provider fields: segmentation IDs and VXLAN/Geneve/LinuxBridge
    # types belong to each deployment's ML2 driver.
    for pfield in ('provider:network_type', 'provider_network_type',
                   'provider:segmentation_id', 'provider_segmentation_id'):
        if net_details.get(pfield) is not None:
            dropped.append(pfield)

    mtu = net_details.get('mtu')
    if isinstance(mtu, int) and mtu > 0:
        if (mtu > target.max_tenant_mtu
                or source.encapsulation != target.encapsulation):
            dropped.append('mtu(%d->%d)' % (mtu, target.max_tenant_mtu))
        else:
            body['mtu'] = mtu
    return body, dropped


def extract_portable_image_props(raw_props: dict[str, Any] | None) -> dict[
    str, str
]:
    """Filter Glance image metadata down to portable virtual hardware keys."""
    if not raw_props:
        return {}
    clean: dict[str, str] = {}
    for key, val in raw_props.items():
        if val is None or val == '':
            continue
        if any(key.startswith(skip) for skip in SKIPPED_IMAGE_PROP_PREFIXES):
            continue
        if any(key.startswith(pref) or key == pref
               for pref in PORTABLE_IMAGE_PROP_PREFIXES):
            clean[str(key)] = str(val)
    return clean


def transform_image_properties(
    raw_props: dict[str, Any] | None,
    source: CloudProfile,
    target: CloudProfile,
    machine_type_policy: str = 'auto',
    pinned_machine_type: str | None = None,
    uefi_2604_policy: str = 'require-secure-boot',
) -> tuple[dict[str, str], list[str]]:
    """Apply cross-version machine-type and UEFI treatments to image props."""
    props = extract_portable_image_props(raw_props)
    notes: list[str] = []

    current_mt = props.get('hw_machine_type')
    if machine_type_policy == 'default':
        if 'hw_machine_type' in props:
            removed = props.pop('hw_machine_type')
            notes.append('dropped hw_machine_type=%s (policy=default)'
                         % removed)
    elif machine_type_policy == 'alias':
        if current_mt and current_mt not in ('pc', 'q35'):
            alias = normalize_machine_alias(current_mt)
            props['hw_machine_type'] = alias
            notes.append('normalized hw_machine_type %s -> %s'
                         % (current_mt, alias))
    elif machine_type_policy == 'pin':
        desired = pinned_machine_type or current_mt
        if not desired and source.ubuntu_release:
            desired = default_machine_alias_resolution(
                source.ubuntu_release, current_mt or 'pc')
        if desired:
            props['hw_machine_type'] = desired
            notes.append('pinned hw_machine_type=%s' % desired)
    else:  # auto
        if current_mt and not is_machine_type_supported(
                current_mt, target.qemu_version, target.ubuntu_release):
            alias = normalize_machine_alias(current_mt)
            props['hw_machine_type'] = alias
            notes.append(
                'normalized unsupported %s -> %s for target QEMU %s'
                % (current_mt, alias, target.qemu_label))

    is_uefi = props.get('hw_firmware_type', '').lower() == 'uefi'
    is_target_2604 = (
        target.ubuntu_release == '26.04'
        or target.qemu_version >= (10, 2, 0))
    if is_uefi and is_target_2604:
        if props.get('os_secure_boot') != 'required':
            if uefi_2604_policy == 'require-secure-boot':
                props['os_secure_boot'] = 'required'
                props.setdefault('hw_machine_type', 'q35')
                notes.append(
                    'set os_secure_boot=required on UEFI image for Ubuntu '
                    '26.04 AppArmor OVMF workaround')

    return props, notes


def evaluate_compatibility(
    source: CloudProfile,
    target: CloudProfile,
    unit: models.MigrationUnit | None = None,
    shared_resources: Iterable[models.Resource] = (),
    flavors_by_id: dict[str, dict[str, Any]] | None = None,
    mode: str = 'warm',
    machine_type_policy: str = 'auto',
    pinned_machine_types: dict[str, str] | None = None,
    uefi_2604_policy: str = 'require-secure-boot',
) -> CompatibilityReport:
    """Evaluate cross-version compatibility rules for ``source->target``."""
    issues: list[CompatibilityIssue] = []
    common_mv = negotiate_microversion(
        source.compute_max_mv, target.compute_max_mv)
    pinned_map = pinned_machine_types or {}
    flavors_map = flavors_by_id or {}
    shared_by_id = {r.id: r for r in shared_resources}

    # 1. API microversion negotiation & 2026.1 rxtx_factor removal.
    if source.compute_max_mv != target.compute_max_mv or (
        parse_version_tuple(target.compute_max_mv) >= (2, 102)
    ):
        issues.append(CompatibilityIssue(
            code='API_MICROVERSION_NEGOTIATION',
            severity='TREATMENT',
            category='api',
            summary=(
                'Compute API microversion differs or target >= 2.102 '
                '(source max %s, target max %s).'
                % (source.compute_max_mv, target.compute_max_mv)
            ),
            treatment=(
                'Negotiate common microversion %s and strip deprecated '
                'rxtx_factor / OS-FLV-DISABLED fields on target >= 2.102.'
                % common_mv
            ),
        ))

    # 2. Network encapsulation / OVS -> OVN MTU adaptation / LinuxBridge.
    if source.network_backend == 'linuxbridge' and target.release_rank >= 90:
        issues.append(CompatibilityIssue(
            code='LINUXBRIDGE_REMOVED_TRANSLATE',
            severity='TREATMENT',
            category='network',
            summary=(
                'Source uses ML2/LinuxBridge, which was removed in OpenStack '
                '2025.1 (target is %s/%s).'
                % (target.openstack_release, target.network_backend)
            ),
            treatment=(
                'Strip provider network type and translate tenant networks '
                'to target %s (%s).'
                % (target.network_backend, target.encapsulation)
            ),
        ))

    if (source.encapsulation != target.encapsulation
            or target.max_tenant_mtu < source.max_tenant_mtu):
        issues.append(CompatibilityIssue(
            code='NETWORK_MTU_ENCAPSULATION',
            severity='TREATMENT',
            category='network',
            summary=(
                'Network encapsulation changes %s (MTU %d) -> %s (max MTU %d).'
                % (source.encapsulation, source.max_tenant_mtu,
                   target.encapsulation, target.max_tenant_mtu)
            ),
            treatment=(
                'Omit/cap exported network MTU so target assigns %d; warn '
                'if any guest hard-codes MTU %d without DHCP/cloud-init.'
                % (target.max_tenant_mtu, source.max_tenant_mtu)
            ),
        ))

    # 3. Ubuntu 26.04 target operational warning (Keystone DB leak).
    if target.ubuntu_release == '26.04' or target.qemu_version >= (10, 2, 0):
        issues.append(CompatibilityIssue(
            code='UBUNTU_2604_KEYSTONE_POOL_LEAK',
            severity='WARNING',
            category='environment',
            summary=(
                'Target runs Ubuntu 26.04 hypervisor stack (QEMU %s), where '
                'Keystone on Python 3.14 leaks SQLAlchemy pool connections.'
                % target.qemu_label
            ),
            treatment=(
                'Ensure target Apache WSGI sets maximum-requests recycling '
                '(e.g. maximum-requests=30) before large batch migrations.'
            ),
        ))

    # 4. Live migration mode feasibility checks.
    if mode == 'live':
        if (source.qemu_version != (0, 0, 0)
                and target.qemu_version != (0, 0, 0)
                and source.qemu_version > target.qemu_version):
            issues.append(CompatibilityIssue(
                code='LIVE_MIGRATION_OLDER_HYPERVISOR',
                severity='BLOCKER',
                category='compute',
                summary=(
                    'Live migration to an older hypervisor (QEMU %s -> %s) '
                    'is refused by Nova (DestinationHypervisorTooOld) and '
                    'fails on libvirt CPU features (e.g. gds-no).'
                    % (source.qemu_label, target.qemu_label)
                ),
                treatment=(
                    'Use --mode warm or --mode cold with machine-type alias '
                    'normalization for cross-version rollbacks.'
                ),
            ))
        elif source.name != target.name:
            issues.append(CompatibilityIssue(
                code='LIVE_MIGRATION_INDEPENDENT_CLUSTERS',
                severity='WARNING',
                category='compute',
                summary=(
                    'Independent OpenStack control planes do not share Nova '
                    'DB, Ceph RBD pool, or stretched L2 segment by default.'
                ),
                treatment=(
                    'Use --mode warm for minimal-downtime pre-staged cross-'
                    'cluster cutover unless shared RBD + L2 stretch exist.'
                ),
            ))

    # 5. Always-present silent guest-side changes on cross-cloud migration.
    if mode in ('cold', 'warm'):
        issues.append(CompatibilityIssue(
            code='GUEST_SILENT_INSTANCE_ID_SSH_KEYS',
            severity='SILENT_CHANGE',
            category='guest',
            summary=(
                'Recreating a server on another cluster assigns a new Nova '
                'UUID; cloud-init re-runs per-instance modules and '
                'regenerates SSH host keys.'
            ),
            treatment=(
                'Expect updated SSH host keys on first connect; MAC and '
                'fixed IP are preserved automatically via port-first boot.'
            ),
        ))
        if (source.ubuntu_release and target.ubuntu_release
                and source.ubuntu_release != target.ubuntu_release):
            src_mt = default_machine_alias_resolution(source.ubuntu_release)
            dst_mt = default_machine_alias_resolution(target.ubuntu_release)
            issues.append(CompatibilityIssue(
                code='GUEST_SILENT_CHIPSET_REVISION',
                severity='SILENT_CHANGE',
                category='guest',
                summary=(
                    'Default virtual chipset alias resolves differently '
                    'across Ubuntu releases (%s -> %s).'
                    % (src_mt, dst_mt)
                ),
                treatment=(
                    'Carried as portable alias by default (preserving future '
                    'rollback); pass --machine-type-policy=pin to lock ABI.'
                ),
            ))

    if unit is None:
        return CompatibilityReport(
            source=source,
            target=target,
            common_compute_mv=common_mv,
            issues=tuple(issues),
        )

    unit_by_id = {r.id: r for r in unit.resources}

    # 6. Per-unit resource checks (ports, volumes, flavors, servers/images).
    compute_ports = [
        r for r in unit.by_kind('port')
        if str(r.details.get('device_owner') or '').startswith('compute')
    ]
    if compute_ports:
        issues.append(CompatibilityIssue(
            code='PORT_FIXED_IP_MAC_PRESERVATION',
            severity='TREATMENT',
            category='network',
            summary=(
                '%d server port(s) require fixed-IP and MAC preservation so '
                'guest netplan MAC-matched interfaces stay online.'
                % len(compute_ports)
            ),
            treatment=(
                'Pre-create target Neutron ports with identical fixed_ips, '
                'mac_address, and mapped security groups before server boot.'
            ),
        ))

    attached_vols = [
        v for v in unit.by_kind('volume')
        if (v.status or '').lower() == 'in-use'
        or v.details.get('attachments')
    ]
    if attached_vols:
        if source.supports_online_volume_snapshot:
            issues.append(CompatibilityIssue(
                code='ATTACHED_VOLUME_SNAPSHOT_366',
                severity='TREATMENT',
                category='storage',
                summary=(
                    '%d attached (in-use) Cinder volume(s) cannot be '
                    'uploaded directly to Glance.'
                    % len(attached_vols)
                ),
                treatment=(
                    'Snapshot in-use volume with Block Storage microversion '
                    '>= 3.66, materialize temporary volume, upload to '
                    'Glance, transfer, and clean up temporary artifacts.'
                ),
            ))
        else:
            issues.append(CompatibilityIssue(
                code='ATTACHED_VOLUME_OLD_CINDER_API',
                severity='WARNING',
                category='storage',
                summary=(
                    'Source Block Storage max microversion (%s) < 3.66; '
                    'online volume snapshots require force=True or detach.'
                    % source.volume_max_mv
                ),
                treatment='Fallback to force=True snapshot during cutover.',
            ))

    for srv in unit.by_kind('server'):
        flv_ref = srv.details.get('flavor') or {}
        flv_id = flv_ref.get('id') if isinstance(flv_ref, dict) else None
        flv_data = flavors_map.get(str(flv_id or ''), {})
        extra_specs = flv_data.get('extra_specs', {})
        bad_specs = [
            k for k in extra_specs
            if EXTRA_SPEC_MIN_RANK.get(k, 0) > target.release_rank
        ]
        if bad_specs:
            issues.append(CompatibilityIssue(
                code='FLAVOR_UNSUPPORTED_EXTRA_SPECS',
                severity='TREATMENT',
                category='compute',
                summary=(
                    'Server %r uses flavor extra specs unsupported on %s: %s.'
                    % (srv.label, target.openstack_release,
                       ', '.join(sorted(bad_specs)))
                ),
                treatment=(
                    'Drop unsupported newer hw:* extra specs when creating '
                    'the flavor on the target cluster.'
                ),
                resource_id=srv.id,
            ))

        img_ref = srv.details.get('image')
        img_id = relations.id_of(img_ref)
        props: dict[str, Any] = {}
        is_bfv = not img_id
        if img_id:
            img_res = unit_by_id.get(img_id) or shared_by_id.get(img_id)
            if img_res:
                props.update(img_res.details.get('properties') or {})
                for k in ('hw_machine_type', 'hw_firmware_type',
                          'os_secure_boot'):
                    if img_res.details.get(k) and k not in props:
                        props[k] = img_res.details[k]
        else:
            # Boot-from-volume server: inspect root volume image metadata.
            for vol_link_kind, vol_id in srv.links:
                if vol_link_kind != 'volume':
                    continue
                vol_res = unit_by_id.get(vol_id)
                if vol_res and vol_res.details.get('volume_image_metadata'):
                    props.update(vol_res.details['volume_image_metadata'])
                    break
            if props:
                issues.append(CompatibilityIssue(
                    code='BFV_METADATA_CARRYOVER',
                    severity='TREATMENT',
                    category='storage',
                    summary=(
                        'Boot-from-volume server %r stores guest hardware '
                        'properties in Cinder volume_image_metadata.'
                        % srv.label
                    ),
                    treatment=(
                        'Carry hw_*/os_* metadata onto intermediate Glance '
                        'image so target root volume retains guest ABI.'
                    ),
                    resource_id=srv.id,
                ))

        pinned = (
            pinned_map.get(srv.id)
            or pinned_map.get(srv.name or '')
            or props.get('hw_machine_type')
        )
        if machine_type_policy == 'pin':
            effective_mt = pinned or (
                default_machine_alias_resolution(source.ubuntu_release)
                if source.ubuntu_release else None
            )
            if effective_mt and not is_machine_type_supported(
                    effective_mt, target.qemu_version, target.ubuntu_release):
                issues.append(CompatibilityIssue(
                    code='PINNED_MACHINE_TYPE_UNSUPPORTED',
                    severity='BLOCKER',
                    category='compute',
                    summary=(
                        'Server %r pinned machine type %r is not supported '
                        'by target hypervisor (QEMU %s).'
                        % (srv.label, effective_mt, target.qemu_label)
                    ),
                    treatment=(
                        'Switch to --machine-type-policy=auto or alias so '
                        'the machine type normalizes to pc/q35.'
                    ),
                    resource_id=srv.id,
                ))
            elif (effective_mt and '6.2' in effective_mt
                  and target.qemu_version >= (10, 2, 0)):
                issues.append(CompatibilityIssue(
                    code='MACHINE_TYPE_DEPRECATED_ON_2604',
                    severity='WARNING',
                    category='compute',
                    summary=(
                        'Pinned machine type %r on server %r is deprecated '
                        'in QEMU %s (Ubuntu 26.04).'
                        % (effective_mt, srv.label, target.qemu_label)
                    ),
                    treatment='Plan eventual unpinning to alias pc/q35.',
                    resource_id=srv.id,
                ))
        elif pinned and not is_machine_type_supported(
                pinned, target.qemu_version, target.ubuntu_release):
            issues.append(CompatibilityIssue(
                code='MACHINE_TYPE_ROLLBACK_NORMALIZE',
                severity='TREATMENT',
                category='compute',
                summary=(
                    'Server %r carries versioned machine type %r unknown to '
                    'target QEMU %s.'
                    % (srv.label, pinned, target.qemu_label)
                ),
                treatment=(
                    'Normalize hw_machine_type %r -> %r on uploaded target '
                    'image so Nova compute does not fail with '
                    'InvalidMachineType.'
                    % (pinned, normalize_machine_alias(str(pinned)))
                ),
                resource_id=srv.id,
            ))

        is_uefi = str(props.get('hw_firmware_type', '')).lower() == 'uefi'
        is_tgt_2604 = (
            target.ubuntu_release == '26.04'
            or target.qemu_version >= (10, 2, 0))
        if is_uefi and is_tgt_2604 and (
            props.get('os_secure_boot') != 'required'
        ):
            if uefi_2604_policy == 'block':
                issues.append(CompatibilityIssue(
                    code='UEFI_ON_UBUNTU_2604_BLOCKED',
                    severity='BLOCKER',
                    category='compute',
                    summary=(
                        'Plain UEFI server %r fails on Ubuntu 26.04 '
                        '(AppArmor rejects OVMF.amdsev.fd).'
                        % srv.label
                    ),
                    treatment=(
                        'Re-run with --uefi-2604-policy='
                        'require-secure-boot or migrate to an Ubuntu '
                        '24.04 target.'
                    ),
                    resource_id=srv.id,
                ))
            elif uefi_2604_policy == 'require-secure-boot':
                issues.append(CompatibilityIssue(
                    code='UEFI_ON_UBUNTU_2604_SECURE_BOOT',
                    severity='TREATMENT',
                    category='compute',
                    summary=(
                        'Plain UEFI server %r moving to Ubuntu 26.04 '
                        '(AppArmor rejects OVMF.amdsev.fd).'
                        % srv.label
                    ),
                    treatment=(
                        'Set os_secure_boot=required (selecting '
                        'OVMF_CODE_4M.ms.fd) on destination Glance image.'
                    ),
                    resource_id=srv.id,
                ))
            else:
                issues.append(CompatibilityIssue(
                    code='UEFI_ON_UBUNTU_2604_WARN',
                    severity='WARNING',
                    category='compute',
                    summary=(
                        'Plain UEFI server %r may fail to boot on Ubuntu '
                        '26.04 without Secure Boot or host AppArmor fix.'
                        % srv.label
                    ),
                    treatment='Fix OVMF firmware order on host or enable SB.',
                    resource_id=srv.id,
                ))
        _ = is_bfv

    return CompatibilityReport(
        source=source,
        target=target,
        common_compute_mv=common_mv,
        issues=tuple(issues),
        unit_name=unit.name,
    )


def report_to_dict(report: CompatibilityReport) -> dict[str, Any]:
    """Serialize a :class:`CompatibilityReport` to a plain dictionary."""
    return {
        'unit_name': report.unit_name,
        'is_migratable': report.is_migratable,
        'common_compute_mv': report.common_compute_mv,
        'source': dataclasses.asdict(report.source),
        'target': dataclasses.asdict(report.target),
        'issues': [dataclasses.asdict(issue) for issue in report.issues],
    }
