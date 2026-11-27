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

"""Command line entry point for openstack-migration-toolkit."""

from __future__ import annotations

import sys

from migration_toolkit import config


def main(argv: list[str] | None = None) -> int:
    conf = config.parse_args(argv)
    sys.stderr.write(
        'Action %r initialized (scaffold milestone).\n' % conf.action)
    return 0


if __name__ == '__main__':
    sys.exit(main())
