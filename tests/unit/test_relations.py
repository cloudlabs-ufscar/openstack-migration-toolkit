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

from migration_toolkit import relations
from tests import fixtures


class RelationsTest(unittest.TestCase):

    def test_port_extracts_network_subnet_sg_and_compute_owner(self):
        port = fixtures.record(
            network_id='n1',
            fixed_ips=[{'subnet_id': 'sn1', 'ip_address': '10.0.0.5'}],
            security_group_ids=['sg1', 'sg2'],
            device_id='srv1',
            device_owner='compute:nova',
        )
        links = relations.extract_links('port', port)
        self.assertEqual(
            links,
            (
                ('network', 'n1'),
                ('subnet', 'sn1'),
                ('security_group', 'sg1'),
                ('security_group', 'sg2'),
                ('server', 'srv1'),
            ),
        )

    def test_port_router_and_dhcp_device_owners(self):
        rtr_port = fixtures.record(
            network_id='n1', device_id='r1',
            device_owner='network:router_interface')
        self.assertIn(
            ('router', 'r1'), relations.extract_links('port', rtr_port))

        dhcp_port = fixtures.record(
            network_id='n1', device_id='ovnmeta-1',
            device_owner='network:dhcp')
        self.assertIn(
            ('dhcp', 'ovnmeta-1'), relations.extract_links('port', dhcp_port))

    def test_server_extracts_image_and_attached_volumes(self):
        srv = fixtures.record(
            image={'id': 'img1'},
            attached_volumes=[{'id': 'vol1'}, {'id': 'vol2'}],
        )
        self.assertEqual(
            relations.extract_links('server', srv),
            (('image', 'img1'), ('volume', 'vol1'), ('volume', 'vol2')),
        )

    def test_server_group_extracts_members(self):
        grp = fixtures.record(member_ids=['s1', 's2'])
        self.assertEqual(
            relations.extract_links('server_group', grp),
            (('server', 's1'), ('server', 's2')),
        )

    def test_extract_details_captures_plain_dicts(self):
        net = fixtures.record(id='n1', name='app-net', mtu=1450)
        details = relations.extract_details('network', net)
        self.assertEqual(details['mtu'], 1450)


if __name__ == '__main__':
    unittest.main()
