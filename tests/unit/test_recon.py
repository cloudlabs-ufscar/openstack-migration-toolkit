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

from migration_toolkit import recon
from tests import fixtures


class ReconTest(unittest.TestCase):

    def test_sample_cloud_yields_three_units_and_counts_isolated_and_empty(
        self,
    ):
        conn = fixtures.sample_connection()
        inventory = recon.Reconciler(conn).run(
            system_projects=('admin', 'service'))

        self.assertEqual(
            [u.name for u in inventory.units],
            ['finance', 'studio', 'studio #2'])
        self.assertEqual(inventory.empty_projects, 1)
        self.assertEqual(inventory.isolated_resources, 1)
        self.assertEqual(inventory.errors, ())
        self.assertEqual(inventory.units[0].owner_label, 'alice')
        self.assertEqual(inventory.units[1].owner_label, 'bob, carol')
        # Shared system resources (admin image + external network) preserved.
        shared_ids = {r.id for r in inventory.shared_resources}
        self.assertIn('i-base', shared_ids)
        self.assertIn('n-ext', shared_ids)

    def test_broken_service_records_scan_error_without_aborting(self):
        conn = fixtures.sample_connection()
        conn._proxies['compute'] = fixtures.BrokenProxy(RuntimeError('boom'))
        inventory = recon.Reconciler(conn).run(system_projects=('admin',))
        self.assertEqual(len(inventory.errors), 2)
        self.assertTrue(len(inventory.units) >= 1)


if __name__ == '__main__':
    unittest.main()
