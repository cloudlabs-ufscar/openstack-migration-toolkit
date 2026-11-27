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

from migration_toolkit import graph
from migration_toolkit import models


class GraphTest(unittest.TestCase):

    def test_edges_and_external_refs_separated(self):
        net = models.Resource('network', 'network', 'n1', 'net', 'p1')
        srv = models.Resource(
            'compute', 'server', 's1', 'vm', 'p1',
            links=(('image', 'public-img'),))
        port = models.Resource(
            'network', 'port', 'pt1', 'port', 'p1',
            links=(('network', 'n1'), ('server', 's1')))
        unit = models.MigrationUnit(
            1, 'app', ('p1',), ('app',), ('alice',), (net, srv, port))
        built = graph.build_graph(unit)
        self.assertEqual(len(built.edges), 2)
        self.assertEqual(len(built.external), 1)
        self.assertEqual(built.external[0].target_id, 'public-img')

    def test_provisioning_order_creates_network_before_server(self):
        srv = models.Resource('compute', 'server', 's1', 'vm', 'p1')
        fip = models.Resource('network', 'floating_ip', 'f1', None, 'p1')
        net = models.Resource('network', 'network', 'n1', 'net', 'p1')
        sub = models.Resource('network', 'subnet', 'sn1', 'sub', 'p1')
        sg = models.Resource('network', 'security_group', 'g1', 'sg', 'p1')
        pt = models.Resource('network', 'port', 'pt1', 'pt', 'p1')
        vol = models.Resource('block_storage', 'volume', 'v1', 'vol', 'p1')
        unit = models.MigrationUnit(
            1, 'app', ('p1',), ('app',), ('alice',),
            (fip, srv, vol, pt, sub, net, sg))
        ordered = [r.kind for r in graph.provisioning_order(unit)]
        self.assertEqual(
            ordered,
            ['security_group', 'network', 'subnet', 'port', 'volume',
             'server', 'floating_ip'],
        )

    def test_unit_dependency_waves_orders_provider_first(self):
        img = models.Resource('image', 'image', 'img-shared', 'custom', 'p1')
        net1 = models.Resource('network', 'network', 'n1', 'net1', 'p1')
        u1 = models.MigrationUnit(
            1, 'provider', ('p1',), ('p1',), ('alice',), (img, net1))

        srv2 = models.Resource(
            'compute', 'server', 's2', 'consumer-vm', 'p2',
            links=(('image', 'img-shared'),))
        net2 = models.Resource('network', 'network', 'n2', 'net2', 'p2')
        u2 = models.MigrationUnit(
            2, 'consumer', ('p2',), ('p2',), ('bob',), (srv2, net2))

        u3 = models.MigrationUnit(
            3, 'independent', ('p3',), ('p3',), ('carol',),
            (models.Resource('network', 'network', 'n3', 'net3', 'p3'),))

        waves = graph.unit_dependency_waves((u2, u1, u3))
        self.assertEqual(
            [[u.name for u in wave] for wave in waves],
            [['provider', 'independent'], ['consumer']],
        )


if __name__ == '__main__':
    unittest.main()
