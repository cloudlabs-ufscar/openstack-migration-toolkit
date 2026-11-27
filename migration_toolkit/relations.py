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

"""Extract inter-resource references and portable metadata snapshots."""

from __future__ import annotations

from typing import Any
from typing import Callable


def attr(obj: Any, name: str) -> Any:
    """Read an attribute from an SDK resource, munch object, or dict."""
    value = getattr(obj, name, None)
    if value is None and hasattr(obj, 'get'):
        value = obj.get(name)
    return value


def id_of(value: Any) -> str | None:
    """Resolve an ID from a string, an SDK object, or a mapping."""
    if not value:
        return None
    if isinstance(value, str):
        return value
    inner = attr(value, 'id')
    return str(inner) if inner else None


def _one(relation: str, value: Any) -> tuple[tuple[str, str], ...]:
    target = id_of(value)
    return ((relation, target),) if target else ()


def _many(relation: str, values: Any) -> tuple[tuple[str, str], ...]:
    links = []
    for value in values or ():
        target = id_of(value)
        if target:
            links.append((relation, target))
    return tuple(links)


def _port(obj: Any) -> tuple[tuple[str, str], ...]:
    links = list(_one('network', attr(obj, 'network_id')))
    for fixed in attr(obj, 'fixed_ips') or ():
        links.extend(_one('subnet', attr(fixed, 'subnet_id')))
    groups = (attr(obj, 'security_group_ids')
              or attr(obj, 'security_groups') or ())
    links.extend(_many('security_group', groups))
    device = attr(obj, 'device_id')
    owner = attr(obj, 'device_owner') or ''
    if device and owner.startswith('compute'):
        links.extend(_one('server', device))
    elif device and owner.startswith('network:router'):
        links.extend(_one('router', device))
    elif device and owner.startswith('network:dhcp'):
        links.append(('dhcp', str(device)))
    return tuple(links)


def _subnet(obj: Any) -> tuple[tuple[str, str], ...]:
    return _one('network', attr(obj, 'network_id'))


def _router(obj: Any) -> tuple[tuple[str, str], ...]:
    return _one('network', attr(attr(obj, 'external_gateway_info'),
                                'network_id'))


def _floating_ip(obj: Any) -> tuple[tuple[str, str], ...]:
    links = list(_one('port', attr(obj, 'port_id')))
    links.extend(_one('network', attr(obj, 'floating_network_id')))
    return tuple(links)


def _attached_server(obj: Any) -> tuple[tuple[str, str], ...]:
    return _many('server', [
        attr(attachment, 'server_id')
        for attachment in attr(obj, 'attachments') or ()
    ])


def _volume_child(obj: Any) -> tuple[tuple[str, str], ...]:
    return _one('volume', attr(obj, 'volume_id'))


def _server(obj: Any) -> tuple[tuple[str, str], ...]:
    links = list(_one('image', attr(obj, 'image')))
    vols = (attr(obj, 'attached_volumes')
            or attr(obj, 'volumes_attached') or ())
    links.extend(_many('volume', vols))
    return tuple(links)


def _server_group(obj: Any) -> tuple[tuple[str, str], ...]:
    members = attr(obj, 'member_ids') or attr(obj, 'members') or ()
    return _many('server', members)


_EXTRACTORS: dict[str, Callable[[Any], tuple[tuple[str, str], ...]]] = {
    'port': _port,
    'subnet': _subnet,
    'router': _router,
    'floating_ip': _floating_ip,
    'volume': _attached_server,
    'snapshot': _volume_child,
    'backup': _volume_child,
    'server': _server,
    'server_group': _server_group,
}


def extract_links(kind: str, obj: Any) -> tuple[tuple[str, str], ...]:
    """Return ``((relation, target_id), ...)`` for one SDK resource object."""
    extractor = _EXTRACTORS.get(kind)
    if extractor is None:
        return ()
    return extractor(obj)


def _plain(value: Any) -> Any:
    """Convert nested SDK/munch values into plain JSON-safe structures."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(item) for item in value]
    if hasattr(value, 'to_dict'):
        try:
            return _plain(value.to_dict())
        except Exception:
            pass
    if hasattr(value, '__dict__'):
        return {
            str(k): _plain(v)
            for k, v in vars(value).items()
            if not str(k).startswith('_')
        }
    return str(value)


_DETAIL_FIELDS: dict[str, tuple[str, ...]] = {
    'server': (
        'flavor', 'image', 'key_name', 'user_data', 'availability_zone',
        'attached_volumes', 'volumes_attached', 'security_groups',
        'metadata', 'hypervisor_hostname', 'instance_name',
    ),
    'server_group': ('policies', 'policy', 'member_ids', 'members'),
    'network': (
        'mtu', 'is_admin_state_up', 'admin_state_up', 'description',
        'is_port_security_enabled', 'port_security_enabled', 'dns_domain',
        'is_shared', 'shared', 'is_router_external', 'router:external',
        'provider_network_type', 'provider:network_type',
        'provider_segmentation_id', 'provider:segmentation_id',
        'provider_physical_network', 'provider:physical_network',
    ),
    'subnet': (
        'network_id', 'cidr', 'ip_version', 'gateway_ip', 'is_dhcp_enabled',
        'enable_dhcp', 'allocation_pools', 'dns_nameservers', 'host_routes',
        'description', 'ipv6_address_mode', 'ipv6_ra_mode',
    ),
    'port': (
        'network_id', 'mac_address', 'fixed_ips', 'security_group_ids',
        'security_groups', 'device_id', 'device_owner', 'description',
        'is_admin_state_up', 'admin_state_up', 'is_port_security_enabled',
        'port_security_enabled', 'allowed_address_pairs', 'binding_vnic_type',
        'extra_dhcp_opts', 'dns_name',
    ),
    'router': (
        'is_admin_state_up', 'admin_state_up', 'description',
        'external_gateway_info', 'routes',
    ),
    'security_group': (
        'description', 'stateful', 'security_group_rules',
    ),
    'floating_ip': (
        'floating_ip_address', 'fixed_ip_address', 'floating_network_id',
        'port_id', 'router_id', 'description',
    ),
    'volume': (
        'size', 'volume_type', 'is_bootable', 'bootable', 'attachments',
        'volume_image_metadata', 'description', 'availability_zone',
        'is_encrypted', 'encrypted',
    ),
    'snapshot': ('volume_id', 'size', 'description'),
    'backup': ('volume_id', 'size', 'description'),
    'image': (
        'disk_format', 'container_format', 'visibility', 'size', 'checksum',
        'properties', 'hw_machine_type', 'hw_firmware_type', 'hw_disk_bus',
        'hw_vif_model', 'hw_scsi_model', 'hw_video_model', 'hw_cdrom_bus',
        'os_distro', 'os_version', 'os_secure_boot',
    ),
}


def extract_details(kind: str, obj: Any) -> dict[str, Any]:
    """Capture a plain-dict snapshot of relevant fields on ``obj``."""
    fields = _DETAIL_FIELDS.get(kind, ())
    captured: dict[str, Any] = {}
    for field in fields:
        val = attr(obj, field)
        if val is not None:
            captured[field] = _plain(val)
    return captured
