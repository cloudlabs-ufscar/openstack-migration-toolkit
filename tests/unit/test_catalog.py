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

from openstack import connection as os_connection

from migration_toolkit import catalog


class CatalogTest(unittest.TestCase):

    def _proxy_class(self, service):
        description = getattr(os_connection.Connection, service)
        version = max(description.supported_versions)
        return description.supported_versions[version]

    def test_every_spec_method_exists_on_its_sdk_proxy(self):
        for spec in catalog.RESOURCE_CATALOG:
            proxy_cls = self._proxy_class(spec.service)
            self.assertTrue(
                hasattr(proxy_cls, spec.method),
                '%s.%s missing on %s' % (
                    spec.service, spec.method, proxy_cls.__name__))

    def test_all_projects_is_not_passed_to_neutron_or_octavia(self):
        for spec in catalog.RESOURCE_CATALOG:
            if spec.service in ('network', 'load_balancer'):
                self.assertNotIn('all_projects', spec.kwargs())


if __name__ == '__main__':
    unittest.main()
