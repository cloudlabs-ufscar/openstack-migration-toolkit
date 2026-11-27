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

import sys
import unittest
from unittest import mock

from migration_toolkit import config
from migration_toolkit import connection
from migration_toolkit import models


class ModelsAndConfigTest(unittest.TestCase):

    def test_resource_details_excluded_from_equality_and_hash(self):
        r1 = models.Resource(
            service='compute', kind='server', id='s1', name='web',
            project_id='p1', details={'mtu': 1450})
        r2 = models.Resource(
            service='compute', kind='server', id='s1', name='web',
            project_id='p1', details={'mtu': 1442})
        self.assertEqual(r1, r2)
        self.assertEqual(hash(r1), hash(r2))
        self.assertEqual(r1.label, 'web')

    def test_inventory_find_unit_by_index_and_name(self):
        r1 = models.Resource('compute', 'server', 's1', 'vm1', 'p1')
        u1 = models.MigrationUnit(
            index=1, name='shop', project_ids=('p1',),
            project_names=('shop',), owners=('alice',), resources=(r1,))
        u2 = models.MigrationUnit(
            index=2, name='shop #2', project_ids=('p1',),
            project_names=('shop',), owners=('alice',), resources=(r1,))
        inv = models.Inventory(
            units=(u1, u2), empty_projects=0, services=('compute',),
            errors=())
        self.assertEqual(inv.find_unit(1), u1)
        self.assertEqual(inv.find_unit('2'), u2)
        self.assertEqual(inv.find_unit('SHOP #2'), u2)
        self.assertIsNone(inv.find_unit('missing'))

    def test_default_action_is_interactive_when_omitted(self):
        conf = config.parse_args(['--os-cloud', 'src-cloud'])
        self.assertEqual(conf.action, 'interactive')
        self.assertEqual(conf.os_cloud, 'src-cloud')

        with mock.patch.object(
            sys, 'argv', ['migration-toolkit', 'recon', '--os-cloud', 'c1']
        ):
            conf_sys = config.parse_args()
            self.assertEqual(conf_sys.action, 'recon')
            self.assertEqual(conf_sys.os_cloud, 'c1')

    def test_explicit_subcommand_parsed(self):
        conf = config.parse_args([
            'migrate', '--source-cloud', 'c1', '--target-cloud', 'c2',
            '--unit', 'shop', '--mode', 'warm', '--dry-run',
        ])
        self.assertEqual(conf.action, 'migrate')
        self.assertEqual(conf.source_cloud, 'c1')
        self.assertEqual(conf.target_cloud, 'c2')
        self.assertEqual(conf.unit, 'shop')
        self.assertEqual(conf.mode, 'warm')
        self.assertTrue(conf.dry_run)

    @mock.patch('openstack.connect')
    def test_connection_factories_support_clouds_and_prefixed_env(
        self, mock_connect
    ):
        conf = config.parse_args([
            'check', '--source-cloud', 'yoga', '--target-cloud', 'gazpacho',
        ])
        connection.create_source_connection(conf)
        connection.create_target_connection(conf)
        self.assertEqual(
            mock_connect.call_args_list,
            [mock.call(cloud='yoga'), mock.call(cloud='gazpacho')],
        )

        mock_connect.reset_mock()
        conf_env = config.parse_args(['check'])
        env = {
            'SOURCE_OS_AUTH_URL': 'http://10.0.0.1:5000/v3',
            'SOURCE_OS_USERNAME': 'admin',
            'SOURCE_OS_PASSWORD': 'secret',
            'SOURCE_OS_PROJECT_NAME': 'admin',
            'TARGET_OS_AUTH_URL': 'http://10.0.0.2:5000/v3',
            'TARGET_OS_USERNAME': 'admin',
            'TARGET_OS_PASSWORD': 'secret',
            'TARGET_OS_PROJECT_NAME': 'admin',
            'TARGET_OS_INSECURE': 'true',
        }
        connection.create_source_connection(conf_env, environ=env)
        connection.create_target_connection(conf_env, environ=env)
        self.assertEqual(mock_connect.call_count, 2)
        target_kwargs = mock_connect.call_args_list[1].kwargs
        self.assertEqual(
            target_kwargs['auth']['auth_url'], 'http://10.0.0.2:5000/v3')
        self.assertIs(target_kwargs['verify'], False)

    def test_missing_target_cloud_raises_clear_error(self):
        conf = config.parse_args(['check', '--source-cloud', 'yoga'])
        with self.assertRaises(ValueError):
            connection.create_target_connection(conf, environ={})


if __name__ == '__main__':
    sys.exit(unittest.main())
