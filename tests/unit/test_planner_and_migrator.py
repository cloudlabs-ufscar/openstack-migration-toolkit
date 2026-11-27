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

import os
import tempfile
import unittest

from migration_toolkit import compatibility
from migration_toolkit import console
from migration_toolkit import migrator
from migration_toolkit import planner
from migration_toolkit import recon
from migration_toolkit import state
from tests import fixtures


class StatefulTargetCloud:
    """In-memory OpenStack target cloud recording REST/SDK mutations."""

    def __init__(self):
        self.projects = {}
        self.users = {'admin': fixtures.record(id='u-admin', name='admin')}
        self.roles = {
            'admin': fixtures.record(id='r-admin', name='admin'),
            'member': fixtures.record(id='r-member', name='member'),
        }
        self.flavors = []
        self.keypairs = []
        self.sgs = [
            {'id': 'dst-sg-default', 'name': 'default', 'project_id': 'dst-p1',
             'security_group_rules': []},
        ]
        self.networks = [
            {'id': 'dst-ext', 'name': 'external', 'project_id': 'p-admin',
             'router:external': True, 'is_router_external': True},
        ]
        self.subnets = []
        self.routers = []
        self.ports = []
        self.fips = []
        self.images = {}
        self.volumes = {}
        self.server_groups = []
        self.servers = {}
        self._seq = 0
        self.current_user_id = 'u-admin'
        self.current_project_id = 'p-admin'
        self._build_proxies()

    def _next_id(self, prefix):
        self._seq += 1
        return '%s-%d' % (prefix, self._seq)

    def connect_as_project(self, project_name):
        return self

    def _build_proxies(self):
        cloud = self

        class Identity:
            def find_project(self, name_or_id):
                for p in cloud.projects.values():
                    if p.id == name_or_id or p.name == name_or_id:
                        return p
                return None

            def create_project(self, name, description=''):
                p = fixtures.record(
                    id='dst-p1', name=name, description=description)
                cloud.projects[p.id] = p
                return p

            def find_role(self, name):
                return cloud.roles.get(name)

            def get_user(self, uid):
                for u in cloud.users.values():
                    if u.id == uid:
                        return u
                return None

            def find_user(self, name):
                return cloud.users.get(name)

            def create_user(self, name, password=''):
                u = fixtures.record(id=cloud._next_id('u'), name=name)
                cloud.users[name] = u
                return u

            def assign_project_role_to_user(self, proj, user, role):
                return None

        class Network:
            def networks(self):
                return [fixtures.record(**n) for n in cloud.networks]

            def subnets(self):
                return [fixtures.record(**s) for s in cloud.subnets]

            def routers(self):
                return [fixtures.record(**r) for r in cloud.routers]

            def security_groups(self):
                return [fixtures.record(**g) for g in cloud.sgs]

            def ports(self):
                return [fixtures.record(**p) for p in cloud.ports]

            def ips(self):
                return [fixtures.record(**f) for f in cloud.fips]

            def get(self, url, params=None):
                pid = (params or {}).get('project_id')
                if url == '/security-groups':
                    items = [g for g in cloud.sgs
                             if not pid or g.get('project_id') == pid]
                    return fixtures.FakeResponse(200, {
                        'security_groups': items})
                if url == '/networks':
                    items = [n for n in cloud.networks
                             if not pid or n.get('project_id') == pid]
                    return fixtures.FakeResponse(200, {'networks': items})
                if url == '/subnets':
                    items = [s for s in cloud.subnets
                             if not pid or s.get('project_id') == pid]
                    return fixtures.FakeResponse(200, {'subnets': items})
                if url == '/routers':
                    items = [r for r in cloud.routers
                             if not pid or r.get('project_id') == pid]
                    return fixtures.FakeResponse(200, {'routers': items})
                if url == '/ports':
                    items = [p for p in cloud.ports
                             if not pid or p.get('project_id') == pid]
                    return fixtures.FakeResponse(200, {'ports': items})
                if url == '/floatingips':
                    items = [f for f in cloud.fips
                             if not pid or f.get('project_id') == pid]
                    return fixtures.FakeResponse(200, {'floatingips': items})
                return fixtures.FakeResponse(404, {})

            def post(self, url, json=None, **_kw):
                if url == '/security-groups':
                    body = dict(json['security_group'])
                    body['id'] = cloud._next_id('dst-sg')
                    body['project_id'] = 'dst-p1'
                    body['security_group_rules'] = [
                        {'id': 'auto-egress-1'},
                    ]
                    cloud.sgs.append(body)
                    return fixtures.FakeResponse(201, {'security_group': body})
                if url == '/security-group-rules':
                    rule = dict(json['security_group_rule'])
                    rule['id'] = cloud._next_id('dst-sgr')
                    for g in cloud.sgs:
                        if g['id'] == rule['security_group_id']:
                            g['security_group_rules'].append(rule)
                    return fixtures.FakeResponse(
                        201, {'security_group_rule': rule})
                if url == '/networks':
                    net = dict(json['network'])
                    if net.get('mtu', 0) > 1442:
                        return fixtures.FakeResponse(
                            400,
                            {'NeutronError': 'Requested MTU is too big, '
                                             'maximum is 1442.'})
                    net['id'] = cloud._next_id('dst-net')
                    net['project_id'] = 'dst-p1'
                    cloud.networks.append(net)
                    return fixtures.FakeResponse(201, {'network': net})
                if url == '/subnets':
                    sub = dict(json['subnet'])
                    sub['id'] = cloud._next_id('dst-sub')
                    sub['project_id'] = 'dst-p1'
                    cloud.subnets.append(sub)
                    return fixtures.FakeResponse(201, {'subnet': sub})
                if url == '/routers':
                    rtr = dict(json['router'])
                    rtr['id'] = cloud._next_id('dst-rtr')
                    rtr['project_id'] = 'dst-p1'
                    cloud.routers.append(rtr)
                    return fixtures.FakeResponse(201, {'router': rtr})
                if url == '/ports':
                    pt = dict(json['port'])
                    pt['id'] = cloud._next_id('dst-pt')
                    pt['project_id'] = 'dst-p1'
                    pt['device_id'] = ''
                    cloud.ports.append(pt)
                    return fixtures.FakeResponse(201, {'port': pt})
                if url == '/floatingips':
                    fip = dict(json['floatingip'])
                    fip['id'] = cloud._next_id('dst-fip')
                    fip['project_id'] = 'dst-p1'
                    fip['floating_ip_address'] = '10.20.24.105'
                    cloud.fips.append(fip)
                    return fixtures.FakeResponse(201, {'floatingip': fip})
                return fixtures.FakeResponse(404, {})

            def put(self, url, json=None):
                return fixtures.FakeResponse(200, {'subnet_id': json})

            def delete(self, url):
                if url.startswith('/security-group-rules/'):
                    rid = url.rsplit('/', 1)[-1]
                    for g in cloud.sgs:
                        g['security_group_rules'] = [
                            r for r in g['security_group_rules']
                            if r['id'] != rid
                        ]
                return fixtures.FakeResponse(204, {})

        class Compute:
            def server_groups(self):
                return [fixtures.record(**g) for g in cloud.server_groups]

            def servers(self, details=True, all_projects=True):
                return [fixtures.record(**s) for s in cloud.servers.values()]

            def get(self, url, **_kw):
                if url == '/flavors/detail':
                    return fixtures.FakeResponse(
                        200, {'flavors': cloud.flavors})
                if url == '/os-keypairs':
                    return fixtures.FakeResponse(
                        200, {'keypairs': [{'keypair': k}
                                           for k in cloud.keypairs]})
                if url == '/servers/detail':
                    return fixtures.FakeResponse(
                        200, {'servers': list(cloud.servers.values())})
                if url.startswith('/servers/'):
                    sid = url.rsplit('/', 1)[-1]
                    if sid not in cloud.servers:
                        return fixtures.FakeResponse(404, {})
                    return fixtures.FakeResponse(
                        200, {'server': cloud.servers[sid]})
                return fixtures.FakeResponse(404, {})

            def post(self, url, json=None, **_kw):
                if url == '/flavors':
                    flv = dict(json['flavor'])
                    if 'rxtx_factor' in flv:
                        return fixtures.FakeResponse(
                            400,
                            {'badRequest': "('rxtx_factor' was unexpected)"})
                    flv['id'] = cloud._next_id('dst-flv')
                    cloud.flavors.append(flv)
                    return fixtures.FakeResponse(201, {'flavor': flv})
                if url.endswith('/os-extra_specs'):
                    return fixtures.FakeResponse(200, json)
                if url == '/os-keypairs':
                    kp = dict(json['keypair'])
                    cloud.keypairs.append(kp)
                    return fixtures.FakeResponse(201, {'keypair': kp})
                if url == '/os-server-groups':
                    grp = dict(json['server_group'])
                    grp['id'] = cloud._next_id('dst-sgp')
                    cloud.server_groups.append(grp)
                    return fixtures.FakeResponse(201, {'server_group': grp})
                if url == '/servers':
                    srv = dict(json['server'])
                    sid = cloud._next_id('dst-srv')
                    srv['id'] = sid
                    srv['status'] = 'ACTIVE'
                    srv['project_id'] = 'dst-p1'
                    for net_entry in srv.get('networks') or ():
                        for p in cloud.ports:
                            if p['id'] == net_entry.get('port'):
                                p['device_id'] = sid
                    cloud.servers[sid] = srv
                    return fixtures.FakeResponse(202, {'server': srv})
                if url.endswith('/os-volume_attachments'):
                    vid = json['volumeAttachment']['volumeId']
                    cloud.volumes[vid]['status'] = 'in-use'
                    return fixtures.FakeResponse(200, json)
                return fixtures.FakeResponse(404, {})

            def delete(self, url):
                if url.startswith('/servers/'):
                    sid = url.rsplit('/', 1)[-1]
                    cloud.servers.pop(sid, None)
                return fixtures.FakeResponse(204, {})

        class BlockStorage:
            def volumes(self, all_projects=True):
                return [fixtures.record(**v) for v in cloud.volumes.values()]

            def get(self, url):
                if url == '/volumes/detail':
                    return fixtures.FakeResponse(
                        200, {'volumes': list(cloud.volumes.values())})
                if url.startswith('/volumes/'):
                    vid = url.rsplit('/', 1)[-1]
                    return fixtures.FakeResponse(
                        200, {'volume': cloud.volumes[vid]})
                return fixtures.FakeResponse(404, {})

            def post(self, url, json=None, **_kw):
                if url == '/volumes':
                    vol = dict(json['volume'])
                    vid = cloud._next_id('dst-vol')
                    vol['id'] = vid
                    vol['status'] = 'available'
                    vol['project_id'] = 'dst-p1'
                    cloud.volumes[vid] = vol
                    return fixtures.FakeResponse(202, {'volume': vol})
                return fixtures.FakeResponse(404, {})

        class Image:
            def images(self, name=None):
                return [
                    fixtures.record(**img) for img in cloud.images.values()
                    if not name or img['name'] == name
                ]

            def create_image(self, name, filename=None, disk_format='qcow2',
                             meta=None, **_kw):
                iid = cloud._next_id('dst-img')
                size = os.path.getsize(filename) if filename else 0
                img = {
                    'id': iid, 'name': name, 'status': 'active',
                    'disk_format': disk_format, 'size': size,
                    'properties': dict(meta or {}),
                }
                cloud.images[iid] = img
                return fixtures.record(**img)

            def get_image(self, image_id):
                return fixtures.record(**cloud.images[image_id])

            def delete_image(self, image_id, ignore_missing=True):
                cloud.images.pop(image_id, None)

        self.identity = Identity()
        self.network = Network()
        self.compute = Compute()
        self.block_storage = BlockStorage()
        self.image = Image()


def _augment_source_for_migration(conn):
    """Attach REST endpoints needed by UnitMigrator onto sample_connection."""
    srv_status = {'s1': 'ACTIVE'}
    snaps = {}
    tmp_vols = {}

    def compute_get(url, **_kw):
        if url == '/flavors/detail':
            return fixtures.FakeResponse(200, {'flavors': [{
                'id': 'flv1', 'name': 'm1.small', 'ram': 1024, 'vcpus': 1,
                'disk': 5, 'rxtx_factor': 1.0,
                'extra_specs': {'hw:cpu_sockets': '1',
                                'hw:sound_model': 'ich6'},
            }]})
        if url.startswith('/servers/'):
            sid = url.rsplit('/', 1)[-1]
            return fixtures.FakeResponse(200, {'server': {
                'id': sid, 'status': srv_status.get(sid, 'ACTIVE'),
                'user_id': 'u1',
            }})
        if url.startswith('/os-keypairs/'):
            return fixtures.FakeResponse(200, {'keypair': {
                'name': 'fin-key', 'public_key': 'ssh-ed25519 AAAAC3Nza test',
            }})
        return fixtures.FakeResponse(404, {})

    def compute_post(url, json=None, **_kw):
        if url == '/servers/s1/action':
            if 'os-stop' in json:
                srv_status['s1'] = 'SHUTOFF'
                return fixtures.FakeResponse(202, {})
            if 'os-start' in json:
                srv_status['s1'] = 'ACTIVE'
                return fixtures.FakeResponse(202, {})
            if 'createImage' in json:
                resp = fixtures.FakeResponse(202, {})
                resp.headers = {'Location': 'http://glance/v2/images/snap-s1'}
                return resp
        return fixtures.FakeResponse(404, {})

    conn.compute.get = compute_get
    conn.compute.post = compute_post

    conn.identity.find_project = lambda pid: fixtures.record(
        id='p1', name='finance')

    def bs_get(url):
        if url == '/volumes/v1':
            return fixtures.FakeResponse(200, {'volume': {
                'id': 'v1', 'name': 'web-01-data', 'size': 5,
                'status': 'in-use',
            }})
        if url.startswith('/snapshots/'):
            sid = url.rsplit('/', 1)[-1]
            return fixtures.FakeResponse(200, {'snapshot': snaps[sid]})
        if url.startswith('/volumes/tv-'):
            vid = url.rsplit('/', 1)[-1]
            return fixtures.FakeResponse(200, {'volume': tmp_vols[vid]})
        return fixtures.FakeResponse(404, {})

    def bs_post(url, json=None, **_kw):
        if url == '/snapshots':
            snaps['snap-v1'] = {'id': 'snap-v1', 'status': 'available'}
            return fixtures.FakeResponse(202, {'snapshot': snaps['snap-v1']})
        if url == '/volumes':
            tmp_vols['tv-1'] = {'id': 'tv-1', 'status': 'available'}
            return fixtures.FakeResponse(202, {'volume': tmp_vols['tv-1']})
        if url.endswith('/action') and 'os-volume_upload_image' in json:
            return fixtures.FakeResponse(202, {'os-volume_upload_image': {
                'image_id': 'vol-img-v1',
            }})
        return fixtures.FakeResponse(404, {})

    conn.block_storage.get = bs_get
    conn.block_storage.post = bs_post
    conn.block_storage.delete = lambda _url: fixtures.FakeResponse(204, {})

    conn.image.get_image = lambda iid: fixtures.record(
        id=iid, status='active', disk_format='qcow2',
        properties={'hw_machine_type': 'pc-i440fx-noble',
                    'hw_disk_bus': 'virtio'})
    conn.image.download_image = lambda _iid, stream=True: b'fake-qcow2-blocks'
    conn.image.delete_image = lambda _iid, ignore_missing=True: None
    return srv_status


class PlannerAndMigratorTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.src_conn = fixtures.sample_connection()
        self.srv_status = _augment_source_for_migration(self.src_conn)
        self.inventory = recon.Reconciler(self.src_conn).run(
            system_projects=('admin', 'service'))
        self.unit = self.inventory.find_unit('finance')

        self.src_profile = compatibility.CloudProfile(
            name='n-gazpacho', openstack_release='2026.1',
            ubuntu_release='24.04', compute_max_mv='2.103',
            volume_max_mv='3.71', qemu_version=(8, 2, 2),
            network_backend='ovs', encapsulation='vxlan',
            max_tenant_mtu=1450,
            external_networks=(('n-ext', 'external'),),
        )
        self.dst_profile = compatibility.CloudProfile(
            name='j-yoga-ovn', openstack_release='yoga',
            ubuntu_release='22.04', compute_max_mv='2.90',
            volume_max_mv='3.68', qemu_version=(6, 2, 0),
            network_backend='ovn', encapsulation='geneve',
            max_tenant_mtu=1442,
            external_networks=(('dst-ext', 'external'),),
        )

    def test_warm_plan_orders_network_and_ports_before_server_stop(self):
        plan = planner.build_plan(
            self.unit, self.src_profile, self.dst_profile,
            shared_resources=self.inventory.shared_resources,
            mode='warm')
        actions = [s.action for s in plan.steps]
        self.assertLess(
            actions.index('ensure_compute_port'),
            actions.index('stop_server'))
        rendered = console.render_plan(plan)
        self.assertIn('Migration Plan', rendered)

    def test_cold_plan_stops_server_upfront(self):
        plan = planner.build_plan(
            self.unit, self.src_profile, self.dst_profile,
            shared_resources=self.inventory.shared_resources,
            mode='cold')
        self.assertEqual(plan.steps[0].action, 'stop_server')

    def test_end_to_end_warm_migration_and_verification_with_state_file(self):
        dst_cloud = StatefulTargetCloud()
        plan = planner.build_plan(
            self.unit, self.src_profile, self.dst_profile,
            shared_resources=self.inventory.shared_resources,
            mode='warm')

        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, 'finance.state.json')
            mig = migrator.UnitMigrator(
                self.src_conn, dst_cloud, plan,
                keep_source_running=True,
                state_file=state_path,
                poll_interval=0.01)
            sm, v_rep = mig.execute()

            self.assertEqual(sm.phase, state.Phase.COMPLETED)
            self.assertIsNotNone(v_rep)
            self.assertTrue(v_rep.passed)
            self.assertTrue(os.path.exists(state_path))
            # Source VM was restarted because keep_source_running=True!
            self.assertEqual(self.srv_status['s1'], 'ACTIVE')
            # Machine type pc-i440fx-noble normalized to 'pc' for QEMU 6.2!
            snap_imgs = [
                img for img in dst_cloud.images.values()
                if img['name'].startswith('omt-n-gazpacho-web-01')
            ]
            self.assertEqual(
                snap_imgs[0]['properties']['hw_machine_type'], 'pc')
            # Network MTU 1450 dropped so OVN target accepted it!
            created_nets = [
                n for n in dst_cloud.networks if n['name'] == 'fin-net'
            ]
            self.assertNotIn('mtu', created_nets[0])
            # Port fixed IP & MAC preserved identically!
            self.assertEqual(
                dst_cloud.ports[0]['mac_address'], 'fa:16:3e:00:00:01')
            self.assertEqual(
                dst_cloud.ports[0]['fixed_ips'][0]['ip_address'],
                '10.10.1.10')

            summary_txt = console.render_migration_result(sm, v_rep)
            self.assertIn('PASSED', summary_txt)
            self.assertIn('10.20.24.105', summary_txt)

    def test_resume_replaces_prior_error_server_cleanly(self):
        dst_cloud = StatefulTargetCloud()
        dst_cloud.servers['err-1'] = {
            'id': 'err-1', 'name': 'web-01', 'status': 'ERROR',
            'project_id': 'dst-p1',
        }
        plan = planner.build_plan(
            self.unit, self.src_profile, self.dst_profile,
            shared_resources=self.inventory.shared_resources,
            mode='warm')
        mig = migrator.UnitMigrator(
            self.src_conn, dst_cloud, plan, poll_interval=0.01)
        sm, v_rep = mig.execute()
        self.assertEqual(sm.phase, state.Phase.COMPLETED)
        self.assertNotIn('err-1', dst_cloud.servers)
        self.assertTrue(v_rep.passed)


if __name__ == '__main__':
    unittest.main()
