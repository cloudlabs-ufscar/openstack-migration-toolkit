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

from migration_toolkit import console
from migration_toolkit import graph
from migration_toolkit import recon
from tests import fixtures


class ConsoleTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.inventory = recon.Reconciler(fixtures.sample_connection()).run(
            system_projects=('admin', 'service'))

    def test_summary_and_unit_list_and_detail_rendering(self):
        summary = console.render_summary(self.inventory)
        self.assertIn(
            '3 migration unit(s) across 3 project(s);', summary)
        self.assertIn('1 project(s) hold no tracked resources', summary)
        self.assertIn('1 resource(s) connect to nothing', summary)

        unit_list = console.render_unit_list(self.inventory.units)
        self.assertIn('1) finance - alice -', unit_list)
        self.assertIn('2) studio - bob, carol -', unit_list)
        self.assertIn('3) studio #2 - bob, carol -', unit_list)

        detail = console.render_unit_detail(self.inventory.units[0])
        self.assertIn('STATUS', detail)
        self.assertIn('web-01', detail)
        self.assertIn('ACTIVE', detail)

    def test_graph_tree_dot_and_mermaid_formats(self):
        unit = self.inventory.units[0]
        built = graph.build_graph(unit)
        tree_out = console.render_graph(built, unit.name, fmt='tree')
        self.assertIn('Graph \u2014 finance', tree_out)
        self.assertIn('External references', tree_out)

        dot_out = console.render_graph(built, unit.name, fmt='dot')
        self.assertIn('digraph "finance"', dot_out)

        mermaid_out = console.render_graph(built, unit.name, fmt='mermaid')
        self.assertIn('graph LR', mermaid_out)
        self.assertIn('%% finance', mermaid_out)

    def test_inventory_to_dict_serializable(self):
        payload = console.inventory_to_dict(self.inventory)
        self.assertEqual(payload['unit_count'], 3)
        self.assertEqual(len(payload['waves']), 1)


if __name__ == '__main__':
    unittest.main()
