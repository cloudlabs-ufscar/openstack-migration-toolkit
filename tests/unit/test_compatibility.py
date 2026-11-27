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

import unittest

from migration_toolkit import compatibility
from migration_toolkit import models
from tests import fixtures


class CompatibilityTest(unittest.TestCase):

    def _yoga_ovs(self):
        return compatibility.CloudProfile(
            name='j-yoga',
            openstack_release='yoga',
            ubuntu_release='22.04',
            compute_max_mv='2.90',
            volume_max_mv='3.68',
            qemu_version=(6, 2, 0),
            network_backend='ovs',
            encapsulation='vxlan',
            max_tenant_mtu=1450,
            external_networks=(('ext-src', 'external'),),
        )

    def _gazpacho_ovn(self):
        return compatibility.CloudProfile(
            name='n-gazpacho-ovn',
            openstack_release='2026.1',
            ubuntu_release='24.04',
            compute_max_mv='2.103',
            volume_max_mv='3.71',
            qemu_version=(8, 2, 2),
            network_backend='ovn',
            encapsulation='geneve',
            max_tenant_mtu=1442,
            external_networks=(('ext-dst', 'external'),),
        )

    def _resolute_2604(self):
        return compatibility.CloudProfile(
            name='r-gazpacho',
            openstack_release='2026.1',
            ubuntu_release='26.04',
            compute_max_mv='2.103',
            volume_max_mv='3.71',
            qemu_version=(10, 2, 1),
            network_backend='ovs',
            encapsulation='vxlan',
            max_tenant_mtu=1450,
            external_networks=(('ext-2604', 'external'),),
        )

    def test_hypervisor_and_release_inference(self):
        self.assertEqual(
            compatibility.decode_hypervisor_version(6002000), (6, 2, 0))
        self.assertEqual(
            compatibility.decode_hypervisor_version(8002002), (8, 2, 2))
        self.assertEqual(
            compatibility.decode_hypervisor_version(10002001), (10, 2, 1))
        self.assertEqual(
            compatibility.infer_ubuntu_from_qemu((6, 2, 0)), '22.04')
        self.assertEqual(
            compatibility.infer_ubuntu_from_qemu((8, 2, 2)), '24.04')
        self.assertEqual(
            compatibility.infer_ubuntu_from_qemu((10, 2, 1)), '26.04')
        self.assertEqual(
            compatibility.infer_release_from_compute_mv('2.90'), 'yoga')
        self.assertEqual(
            compatibility.infer_release_from_compute_mv('2.96'), '2024.1')
        self.assertEqual(
            compatibility.infer_release_from_compute_mv('2.103'), '2026.1')

    def test_yoga_ovs_to_gazpacho_ovn_treatments(self):
        src = self._yoga_ovs()
        dst = self._gazpacho_ovn()
        net = models.Resource(
            'network', 'network', 'n1', 'app-net', 'p1',
            details={'mtu': 1450, 'provider:network_type': 'vxlan',
                     'provider:segmentation_id': 501})
        port = models.Resource(
            'network', 'port', 'pt1', 'vm-port', 'p1',
            details={'device_owner': 'compute:nova',
                     'mac_address': 'fa:16:3e:11:22:33'})
        vol = models.Resource(
            'block_storage', 'volume', 'v1', 'data', 'p1', status='in-use',
            details={'attachments': [{'server_id': 's1'}]})
        srv = models.Resource(
            'compute', 'server', 's1', 'vm-bios', 'p1',
            links=(('volume', 'v1'),),
            details={'flavor': {'id': 'f1'}, 'image': {'id': 'img1'}})
        unit = models.MigrationUnit(
            1, 'acme', ('p1',), ('acme',), ('alice',), (net, port, vol, srv))

        report = compatibility.evaluate_compatibility(src, dst, unit=unit)
        self.assertTrue(report.is_migratable)
        self.assertEqual(report.common_compute_mv, '2.90')
        codes = {i.code for i in report.issues}
        self.assertIn('API_MICROVERSION_NEGOTIATION', codes)
        self.assertIn('NETWORK_MTU_ENCAPSULATION', codes)
        self.assertIn('PORT_FIXED_IP_MAC_PRESERVATION', codes)
        self.assertIn('ATTACHED_VOLUME_SNAPSHOT_366', codes)

        net_body, dropped = compatibility.sanitize_network_spec(
            net.details, 'app-net', src, dst)
        self.assertNotIn('mtu', net_body)
        self.assertTrue(any('mtu' in d for d in dropped))

    def test_rollback_gazpacho_to_yoga_normalizes_machine_and_extra_specs(
        self,
    ):
        src = self._gazpacho_ovn()
        dst = self._yoga_ovs()

        flv_body, specs, dropped = compatibility.sanitize_flavor_spec(
            {'name': 'p.extras', 'ram': 1024, 'vcpus': 2, 'disk': 5,
             'rxtx_factor': 1.0},
            {'hw:cpu_sockets': '1', 'hw:sound_model': 'ich6',
             'hw:viommu_model': 'virtio', 'quota:disk_total_iops_sec': '2000'},
            dst,
        )
        self.assertIn('rxtx_factor', flv_body)
        self.assertEqual(
            specs,
            {'hw:cpu_sockets': '1', 'quota:disk_total_iops_sec': '2000'})
        self.assertIn('extra_spec:hw:sound_model', dropped)
        self.assertIn('extra_spec:hw:viommu_model', dropped)

        # Forward to 2026.1 drops rxtx_factor instead.
        flv_2026, _, dropped_2026 = compatibility.sanitize_flavor_spec(
            {'name': 'p.plain', 'ram': 512, 'vcpus': 1, 'disk': 1,
             'rxtx_factor': 1.0},
            {},
            src,
        )
        self.assertNotIn('rxtx_factor', flv_2026)
        self.assertIn('rxtx_factor', dropped_2026)

        # Noble machine type normalizes under auto, blocks under pin!
        props_auto, notes_auto = compatibility.transform_image_properties(
            {'hw_machine_type': 'pc-i440fx-noble', 'hw_disk_bus': 'virtio'},
            src, dst, machine_type_policy='auto')
        self.assertEqual(props_auto['hw_machine_type'], 'pc')
        self.assertTrue(notes_auto)

        img = models.Resource(
            'image', 'image', 'i1', 'noble-snap', 'p1',
            details={'properties': {'hw_machine_type': 'pc-i440fx-noble'}})
        srv = models.Resource(
            'compute', 'server', 's1', 'vm1', 'p1',
            links=(('image', 'i1'),),
            details={'image': {'id': 'i1'}, 'flavor': {'id': 'f1'}})
        unit = models.MigrationUnit(
            1, 'app', ('p1',), ('app',), ('bob',), (img, srv))

        rep_pin = compatibility.evaluate_compatibility(
            src, dst, unit=unit, machine_type_policy='pin')
        self.assertFalse(rep_pin.is_migratable)
        self.assertEqual(
            rep_pin.blockers[0].code, 'PINNED_MACHINE_TYPE_UNSUPPORTED')

        rep_auto = compatibility.evaluate_compatibility(
            src, dst, unit=unit, machine_type_policy='auto')
        self.assertTrue(rep_auto.is_migratable)

    def test_ubuntu_2604_uefi_secure_boot_treatment_and_blocker(self):
        src = self._yoga_ovs()
        dst = self._resolute_2604()
        img = models.Resource(
            'image', 'image', 'i-uefi', 'jammy-uefi', 'p1',
            details={'properties': {'hw_machine_type': 'q35',
                                    'hw_firmware_type': 'uefi'}})
        srv = models.Resource(
            'compute', 'server', 's-uefi', 'vm-uefi', 'p1',
            links=(('image', 'i-uefi'),),
            details={'image': {'id': 'i-uefi'}})
        unit = models.MigrationUnit(
            1, 'uefi-app', ('p1',), ('p1',), ('alice',), (img, srv))

        rep_treat = compatibility.evaluate_compatibility(
            src, dst, unit=unit, uefi_2604_policy='require-secure-boot')
        self.assertTrue(rep_treat.is_migratable)
        codes = {i.code for i in rep_treat.issues}
        self.assertIn('UEFI_ON_UBUNTU_2604_SECURE_BOOT', codes)
        self.assertIn('UBUNTU_2604_KEYSTONE_POOL_LEAK', codes)

        props, _ = compatibility.transform_image_properties(
            {'hw_machine_type': 'q35', 'hw_firmware_type': 'uefi'},
            src, dst, uefi_2604_policy='require-secure-boot')
        self.assertEqual(props['os_secure_boot'], 'required')

        rep_block = compatibility.evaluate_compatibility(
            src, dst, unit=unit, uefi_2604_policy='block')
        self.assertFalse(rep_block.is_migratable)

    def test_inspect_cloud_reads_versions_hypervisors_and_ovn_agents(self):
        compute = fixtures.FakeProxy(
            get_routes={
                '/': {'version': {'min_version': '2.1', 'version': '2.103'}},
                '/os-hypervisors/detail': {
                    'hypervisors': [{'hypervisor_version': 8002002}],
                },
            })
        block_storage = fixtures.FakeProxy(
            get_routes={
                '/': {'versions': [
                    {'min_version': '3.0', 'version': '3.71'},
                ]},
            })
        network = fixtures.FakeProxy(
            listings={
                'networks': [
                    fixtures.record(
                        id='ext1', name='external', is_router_external=True),
                ],
            },
            get_routes={
                '/v2.0/agents': {
                    'agents': [
                        {'agent_type': 'OVN Controller Gateway agent',
                         'binary': 'ovn-controller'},
                    ],
                },
            })
        image = fixtures.FakeProxy(
            get_routes={
                '/': {'versions': [{'id': 'v2.17'}]},
                '/v2/info/import': {
                    'import-methods': {'value': ['glance-direct']},
                },
            })
        conn = fixtures.FakeConnection({
            'compute': compute,
            'block_storage': block_storage,
            'network': network,
            'image': image,
        })
        prof = compatibility.inspect_cloud(conn, name='ovn-cloud')
        self.assertEqual(prof.openstack_release, '2026.1')
        self.assertEqual(prof.ubuntu_release, '24.04')
        self.assertEqual(prof.network_backend, 'ovn')
        self.assertEqual(prof.encapsulation, 'geneve')
        self.assertEqual(prof.max_tenant_mtu, 1442)
        self.assertEqual(prof.external_networks, (('ext1', 'external'),))


if __name__ == '__main__':
    unittest.main()
