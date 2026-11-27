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

"""Catalog of allocated OpenStack resource types enumerated during recon.

Each entry specifies the openstacksdk service proxy (``conn.<service>``), the
listing method on that proxy, and any cross-tenant query arguments:

* Nova and Cinder accept ``all_projects=True`` to list across tenants.
* Neutron and Octavia return all tenants under admin scope without a keyword.
* Heat uses ``global_tenant=True`` for cross-tenant admin listings.
* Glance carries the owning project on ``owner`` rather than ``project_id``.
"""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class ResourceSpec:
    """How to list one kind of resource and locate its owning project."""

    service: str
    kind: str
    method: str
    list_kwargs: tuple[tuple[str, Any], ...] = ()
    project_fields: tuple[str, ...] = (
        'project_id', 'tenant_id', 'owner', 'project')
    name_field: str = 'name'
    status_field: str = 'status'

    def kwargs(self) -> dict[str, Any]:
        return dict(self.list_kwargs)


RESOURCE_CATALOG: tuple[ResourceSpec, ...] = (
    # Nova
    ResourceSpec('compute', 'server', 'servers',
                 (('details', True), ('all_projects', True))),
    ResourceSpec('compute', 'server_group', 'server_groups',
                 (('all_projects', True),)),
    # Neutron -- admin listings already span all projects.
    ResourceSpec('network', 'network', 'networks'),
    ResourceSpec('network', 'subnet', 'subnets'),
    ResourceSpec('network', 'port', 'ports'),
    ResourceSpec('network', 'router', 'routers'),
    ResourceSpec('network', 'security_group', 'security_groups'),
    ResourceSpec('network', 'floating_ip', 'ips'),
    # Cinder
    ResourceSpec('block_storage', 'volume', 'volumes',
                 (('all_projects', True),)),
    ResourceSpec('block_storage', 'snapshot', 'snapshots',
                 (('all_projects', True),)),
    ResourceSpec('block_storage', 'backup', 'backups',
                 (('all_projects', True),)),
    # Glance
    ResourceSpec('image', 'image', 'images', project_fields=('owner',)),
    # Octavia
    ResourceSpec('load_balancer', 'load_balancer', 'load_balancers'),
    # Heat
    ResourceSpec('orchestration', 'stack', 'stacks',
                 (('global_tenant', True),),
                 project_fields=('project_id', 'tenant_id', 'owner_id',
                                 'project')),
)

CATALOG_SERVICES: tuple[str, ...] = tuple(
    dict.fromkeys(spec.service for spec in RESOURCE_CATALOG))
