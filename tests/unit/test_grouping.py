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

from migration_toolkit import grouping
from migration_toolkit import models
from tests import fixtures


class GroupingTest(unittest.TestCase):

    def test_two_disconnected_apps_in_one_project_split_into_two_units(self):
        projects = [
            fixtures.record(id='p1', name='studio'),
            fixtures.record(id='p-sys', name='admin'),
        ]
        resources = [
            models.Resource('network', 'network', 'n1', 'app1-net', 'p1'),
            models.Resource(
                'network', 'subnet', 'sn1', 'app1-sub', 'p1',
                links=(('network', 'n1'),)),
            models.Resource('network', 'network', 'n2', 'app2-net', 'p1'),
            models.Resource(
                'network', 'subnet', 'sn2', 'app2-sub', 'p1',
                links=(('network', 'n2'),)),
            # Shared external network in admin project must NOT bridge them!
            models.Resource('network', 'network', 'ext', 'external', 'p-sys'),
            models.Resource(
                'network', 'router', 'r1', 'r1', 'p1',
                links=(('network', 'ext'), ('network', 'n1'))),
            models.Resource(
                'network', 'router', 'r2', 'r2', 'p1',
                links=(('network', 'ext'), ('network', 'n2'))),
            # Unused default security group is isolated -> counted, not listed.
            models.Resource(
                'network', 'security_group', 'sg-def', 'default', 'p1'),
        ]
        units, empty, isolated, shared = grouping.build_units(
            projects, resources, {'p1': {'dave'}}, system_projects=('admin',))

        self.assertEqual([u.name for u in units], ['studio', 'studio #2'])
        self.assertEqual(empty, 0)
        self.assertEqual(isolated, 1)
        self.assertEqual([r.id for r in shared], ['ext'])


if __name__ == '__main__':
    unittest.main()
