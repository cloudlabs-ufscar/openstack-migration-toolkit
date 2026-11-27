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

"""oslo.config plumbing for openstack-migration-toolkit."""

from __future__ import annotations

import sys

from oslo_config import cfg
from oslo_log import log as logging

from migration_toolkit import __version__

PROJECT_NAME = 'migration-toolkit'

SUBCOMMANDS = ('interactive', 'recon', 'check', 'plan', 'migrate', 'verify')

_CLI_OPTS = [
    cfg.StrOpt(
        'action',
        positional=True,
        default='interactive',
        choices=SUBCOMMANDS,
        help='Action to execute: interactive (default drill-down shell), '
             'recon, check, plan, migrate, or verify.'),
    cfg.StrOpt(
        'os-cloud',
        default=None,
        help='Named cloud from clouds.yaml (alias for --source-cloud in '
             'single-cloud operations). Defaults to OS_* env variables.'),
    cfg.StrOpt(
        'source-cloud',
        default=None,
        help='Source OpenStack cloud name from clouds.yaml, or falls back '
             'to --os-cloud / SOURCE_OS_* / OS_* environment variables.'),
    cfg.StrOpt(
        'target-cloud',
        default=None,
        help='Target OpenStack cloud name from clouds.yaml, or falls back '
             'to TARGET_OS_* environment variables.'),
    cfg.StrOpt(
        'target-project',
        default=None,
        help='Destination project name override. Defaults to preserving the '
             'source project name (or "--target-project-prefix" + name).'),
    cfg.StrOpt(
        'target-project-prefix',
        default='',
        help='Optional prefix prepended to created destination project names '
             '(for example "migrated-").'),
    cfg.StrOpt(
        'external-network-map',
        default=None,
        help='Comma-separated src_ext_net:dst_ext_net mappings. When omitted, '
             'routers match external networks by name or single available '
             'external network on the target.'),
    cfg.ListOpt(
        'system-projects',
        default=['admin', 'service'],
        help='Project names treated as deployment infrastructure and '
             'excluded from the migration-unit list.'),
    cfg.StrOpt(
        'unit',
        default=None,
        help='Migration unit index (1-based) or unit name to inspect, plan, '
             'migrate, or verify.'),
    cfg.BoolOpt(
        'all-units',
        default=False,
        help='Operate on every discovered migration unit in dependency wave '
             'order.'),
    cfg.StrOpt(
        'graph-format',
        default='tree',
        choices=['tree', 'dot', 'mermaid'],
        help='How unit graphs are rendered: "tree" (terminal), "dot" '
             '(Graphviz), or "mermaid".'),
    cfg.BoolOpt(
        'show-graph',
        default=False,
        help='Render the relationship graph when running "recon" on a unit.'),
    cfg.BoolOpt(
        'json',
        default=False,
        help='Emit machine-readable JSON on stdout instead of tables.'),
    cfg.StrOpt(
        'mode',
        default='warm',
        choices=['cold', 'warm', 'live'],
        help='Migration execution strategy: "warm" pre-stages target '
             'topology, ports, security groups and base artifacts while '
             'source VMs stay online before final cutover; "cold" stops '
             'source VMs upfront; "live" attempts Nova live migration when '
             'clusters share control-plane/hypervisor reachability.'),
    cfg.StrOpt(
        'machine-type-policy',
        default='auto',
        choices=['auto', 'alias', 'pin', 'default'],
        help='How virtual chipset machine types are handled across Ubuntu '
             'hypervisor versions: "auto" keeps portable aliases and '
             'normalizes newer Ubuntu-specific types on rollback; "alias" '
             'always maps to pc/q35; "pin" preserves exact versioned types '
             '(blocking incompatible rollbacks); "default" drops '
             'hw_machine_type.'),
    cfg.StrOpt(
        'source-hypervisor-machine-types',
        default=None,
        help='Optional comma-separated server_name_or_id:machine_type '
             'mappings read from source libvirt XML when "--machine-type-'
             'policy=pin" is used.'),
    cfg.StrOpt(
        'uefi-2604-policy',
        default='require-secure-boot',
        choices=['require-secure-boot', 'warn', 'block'],
        help='Treatment for plain UEFI guests moving to Ubuntu 26.04 '
             '(QEMU >= 10.2), where OVMF.amdsev.fd is rejected by AppArmor.'),
    cfg.BoolOpt(
        'dry-run',
        default=False,
        help='Validate compatibility and walk the migration state machine '
             'without mutating either cloud.'),
    cfg.BoolOpt(
        'keep-source-running',
        default=False,
        help='Restart source VMs after migration completes (useful for '
             'non-destructive validation runs).'),
    cfg.StrOpt(
        'state-file',
        default=None,
        help='Optional path to persist and resume migration state machine '
             'checkpoints as JSON.'),
    cfg.StrOpt(
        'work-dir',
        default=None,
        help='Temporary directory used while streaming disk/volume images '
             'between Glance services.'),
    cfg.StrOpt(
        'output-file',
        default=None,
        help='Optional file path to write JSON plan or migration report to.'),
]


def create_conf() -> cfg.ConfigOpts:
    """Create a fresh ConfigOpts instance (isolated for unit tests)."""
    conf = cfg.ConfigOpts()
    logging.register_options(conf)
    conf.set_default('use_stderr', True)
    conf.register_cli_opts(_CLI_OPTS)
    return conf


def _normalize_argv(argv: list[str] | None) -> list[str]:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return ['interactive']
    first_positional = None
    skip_next = False
    boolean_flags = {
        '--all-units', '--noall-units',
        '--show-graph', '--noshow-graph',
        '--json', '--nojson',
        '--dry-run', '--nodry-run',
        '--keep-source-running', '--nokeep-source-running',
        '--debug', '--nodebug',
        '--verbose', '--noverbose',
        '-d', '-v', '-h', '--help', '--version',
    }
    for token in args:
        if skip_next:
            skip_next = False
            continue
        if token in ('-h', '--help', '--version'):
            return args
        if token.startswith('-'):
            if '=' not in token and token not in boolean_flags:
                skip_next = True
            continue
        first_positional = token
        break
    if first_positional is None:
        return ['interactive'] + args
    return args


def parse_args(
    argv: list[str] | None = None,
    conf: cfg.ConfigOpts | None = None,
) -> cfg.ConfigOpts:
    """Parse CLI arguments, configure oslo.log, and return ConfigOpts."""
    if conf is None:
        conf = create_conf()
    normalized = _normalize_argv(argv)
    conf(normalized, project=PROJECT_NAME, version=__version__)
    logging.setup(conf, PROJECT_NAME)
    return conf
