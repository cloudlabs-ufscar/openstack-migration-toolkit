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

"""In-memory OpenStack connection fakes and sample multi-tenant estates."""

from __future__ import annotations

import types

from openstack import exceptions as sdk_exc


def record(**attrs):
    """Stand-in for an openstacksdk resource object."""
    return types.SimpleNamespace(**attrs)


class FakeResponse:
    """Minimal HTTP response shim for proxy ``.get()/.post()/.put()``."""

    def __init__(self, status_code=200, payload=None, text=''):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


class FakeProxy:
    """Stand-in for an openstacksdk service proxy."""

    def __init__(self, listings=None, get_routes=None):
        self._listings = dict(listings or {})
        self._get_routes = dict(get_routes or {})

    def get(self, url, **_kwargs):
        if url in self._get_routes:
            return FakeResponse(200, self._get_routes[url])
        return FakeResponse(404, {'error': 'not found'})

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)

        def _list(**_kwargs):
            return iter(self._listings.get(name, ()))

        return _list


class BrokenProxy:
    """A proxy whose listings raise an error to exercise resilience."""

    def __init__(self, error):
        self._error = error

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)

        def _list(**_kwargs):
            raise self._error

        return _list


class DisabledProxy:
    """Mimics the SDK shim used when a service is absent from the catalog."""

    def __init__(self, service_type):
        self._service_type = service_type

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        raise sdk_exc.ServiceDisabledException(
            'Service %r is disabled' % self._service_type)


class FakeConnection:
    """Exposes service proxies by attribute like ``openstack.connect()``."""

    def __init__(self, proxies, current_project_id='p-admin'):
        self._proxies = dict(proxies)
        self.current_project_id = current_project_id

    def connect_as_project(self, project):
        pid = project if isinstance(project, str) else getattr(
            project, 'id', str(project))
        return FakeConnection(self._proxies, current_project_id=pid)

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        try:
            return self._proxies[name]
        except KeyError:
            raise AttributeError(name)


def sample_connection():
    """Representative cloud with two projects (one holding two apps)."""
    identity = FakeProxy({
        'projects': [
            record(id='p1', name='finance'),
            record(id='p2', name='studio'),
            record(id='p-admin', name='admin'),
            record(id='p-empty', name='sandbox'),
        ],
        'role_assignments': [
            record(scope={'project': {'id': 'p1'}},
                   user={'id': 'u1', 'name': 'alice'}),
            record(scope={'project': {'id': 'p2'}},
                   user={'id': 'u2', 'name': 'bob'}),
            record(scope={'project': {'id': 'p2'}},
                   user={'id': 'u3', 'name': 'carol'}),
        ],
    })
    compute = FakeProxy({
        'servers': [
            record(id='s1', name='web-01', project_id='p1',
                   status='ACTIVE', image={'id': 'i1'},
                   flavor={'id': 'flv1', 'original_name': 'm1.small'},
                   key_name='fin-key',
                   attached_volumes=[{'id': 'v1'}]),
            record(id='s2', name='studio-app1', project_id='p2',
                   status='ACTIVE', image={'id': 'i-base'}),
            record(id='s3', name='studio-app2', project_id='p2',
                   status='SHUTOFF', image={'id': 'i-base'}),
            record(id='s-admin', name='infra', project_id='p-admin',
                   status='ACTIVE'),
        ],
        'server_groups': [
            record(id='sgp1', name='web-ha', project_id='p1',
                   policies=['anti-affinity'], member_ids=['s1']),
        ],
    })
    network = FakeProxy({
        'networks': [
            record(id='n1', name='fin-net', project_id='p1', mtu=1450,
                   status='ACTIVE'),
            record(id='n2a', name='studio-net-a', project_id='p2', mtu=1450,
                   status='ACTIVE'),
            record(id='n2b', name='studio-net-b', project_id='p2', mtu=1450,
                   status='ACTIVE'),
            record(id='n-ext', name='external', project_id='p-admin',
                   is_router_external=True, status='ACTIVE'),
        ],
        'subnets': [
            record(id='sn1', name='fin-sub', project_id='p1',
                   network_id='n1', cidr='10.10.1.0/24', ip_version=4,
                   gateway_ip='10.10.1.1', is_dhcp_enabled=True),
            record(id='sn2a', name='studio-sub-a', project_id='p2',
                   network_id='n2a', cidr='10.20.1.0/24', ip_version=4),
            record(id='sn2b', name='studio-sub-b', project_id='p2',
                   network_id='n2b', cidr='10.20.2.0/24', ip_version=4),
        ],
        'routers': [
            record(id='r1', name='fin-router', project_id='p1',
                   status='ACTIVE',
                   external_gateway_info={'network_id': 'n-ext'}),
        ],
        'security_groups': [
            record(id='sg1', name='fin-sg', project_id='p1',
                   security_group_rules=[
                       {'id': 'r-ssh', 'direction': 'ingress',
                        'ethertype': 'IPv4', 'protocol': 'tcp',
                        'port_range_min': 22, 'port_range_max': 22,
                        'remote_ip_prefix': '0.0.0.0/0',
                        'remote_group_id': None},
                   ]),
            record(id='sg-unused', name='default', project_id='p1',
                   security_group_rules=[]),
        ],
        'ports': [
            record(id='port1', name='web-01-port', project_id='p1',
                   network_id='n1', mac_address='fa:16:3e:00:00:01',
                   fixed_ips=[{'subnet_id': 'sn1',
                               'ip_address': '10.10.1.10'}],
                   security_group_ids=['sg1'],
                   device_id='s1', device_owner='compute:nova',
                   status='ACTIVE'),
            record(id='port-r1', name='', project_id='p1',
                   network_id='n1', mac_address='fa:16:3e:00:00:fe',
                   fixed_ips=[{'subnet_id': 'sn1',
                               'ip_address': '10.10.1.1'}],
                   security_group_ids=[],
                   device_id='r1', device_owner='network:router_interface',
                   status='ACTIVE'),
            record(id='port2a', name='app1-port', project_id='p2',
                   network_id='n2a', mac_address='fa:16:3e:00:02:01',
                   fixed_ips=[{'subnet_id': 'sn2a',
                               'ip_address': '10.20.1.10'}],
                   security_group_ids=[],
                   device_id='s2', device_owner='compute:nova',
                   status='ACTIVE'),
            record(id='port2b', name='app2-port', project_id='p2',
                   network_id='n2b', mac_address='fa:16:3e:00:02:02',
                   fixed_ips=[{'subnet_id': 'sn2b',
                               'ip_address': '10.20.2.10'}],
                   security_group_ids=[],
                   device_id='s3', device_owner='compute:nova',
                   status='DOWN'),
        ],
        'ips': [
            record(id='fip1', floating_ip_address='203.0.113.5',
                   floating_network_id='n-ext',
                   project_id='p1', port_id='port1', status='ACTIVE'),
        ],
    })
    block_storage = FakeProxy({
        'volumes': [
            record(id='v1', name='web-01-data', project_id='p1',
                   size=5, status='in-use', is_bootable=False,
                   attachments=[{'server_id': 's1'}]),
        ],
    })
    image = FakeProxy({
        'images': [
            record(id='i1', name='fin-app-image', owner='p1',
                   status='active', disk_format='qcow2',
                   container_format='bare',
                   properties={'hw_machine_type': 'pc'}),
            record(id='i-base', name='ubuntu-jammy', owner='p-admin',
                   status='active', disk_format='qcow2',
                   container_format='bare', visibility='public'),
        ],
    })
    return FakeConnection({
        'identity': identity,
        'compute': compute,
        'network': network,
        'block_storage': block_storage,
        'image': image,
        'load_balancer': DisabledProxy('load-balancer'),
        'orchestration': DisabledProxy('orchestration'),
    })
