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

import json
import unittest

from migration_toolkit import cli
from migration_toolkit import config
from tests import fixtures
from tests.unit import test_planner_and_migrator as tpm


class CliTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.src_conn = fixtures.sample_connection()
        tpm._augment_source_for_migration(self.src_conn)
        self.dst_conn = tpm.StatefulTargetCloud()

    def test_recon_subcommand_text_and_json_and_graph(self):
        lines = []
        conf = config.parse_args(['recon'])
        rc = cli.run_recon(conf, self.src_conn, output=lines.append)
        self.assertEqual(rc, 0)
        self.assertIn('Migration Units (3)', '\n'.join(lines))

        json_lines = []
        conf_json = config.parse_args(['recon', '--json'])
        self.assertEqual(
            cli.run_recon(conf_json, self.src_conn, output=json_lines.append),
            0)
        parsed = json.loads('\n'.join(json_lines))
        self.assertEqual(parsed['unit_count'], 3)

        dot_lines = []
        conf_dot = config.parse_args([
            'recon', '--unit', '1', '--show-graph', '--graph-format', 'dot',
        ])
        self.assertEqual(
            cli.run_recon(conf_dot, self.src_conn, output=dot_lines.append), 0)
        self.assertIn('digraph', '\n'.join(dot_lines))

    def test_check_plan_migrate_and_verify_subcommands(self):
        out_check = []
        conf_check = config.parse_args([
            'check', '--source-cloud', 'src', '--target-cloud', 'dst',
            '--unit', 'finance',
        ])
        self.assertEqual(
            cli.run_check(
                conf_check, self.src_conn, self.dst_conn,
                output=out_check.append),
            0)
        self.assertIn('MIGRATABLE', '\n'.join(out_check))

        out_plan = []
        conf_plan = config.parse_args([
            'plan', '--source-cloud', 'src', '--target-cloud', 'dst',
            '--unit', 'finance', '--mode', 'warm',
        ])
        self.assertEqual(
            cli.run_plan(
                conf_plan, self.src_conn, self.dst_conn,
                output=out_plan.append),
            0)
        self.assertIn('Migration Plan', '\n'.join(out_plan))

        out_mig = []
        conf_mig = config.parse_args([
            'migrate', '--source-cloud', 'src', '--target-cloud', 'dst',
            '--unit', 'finance', '--mode', 'warm',
        ])
        self.assertEqual(
            cli.run_migrate(
                conf_mig, self.src_conn, self.dst_conn,
                output=out_mig.append),
            0)
        self.assertIn('Final phase: COMPLETED', '\n'.join(out_mig))

        out_ver = []
        conf_ver = config.parse_args([
            'verify', '--source-cloud', 'src', '--target-cloud', 'dst',
            '--unit', 'finance',
        ])
        self.assertEqual(
            cli.run_verify(
                conf_ver, self.src_conn, self.dst_conn,
                output=out_ver.append),
            0)
        self.assertIn('PASSED', '\n'.join(out_ver))

    def test_interactive_loop_supports_drilldown_graph_check_and_migrate(self):
        answers = iter(['1', 'g', 'c', 'p', 'm', 'y', 'v', 'b', 'q'])
        lines = []
        conf = config.parse_args([
            '--source-cloud', 'src', '--target-cloud', 'dst',
        ])
        rc = cli.run_interactive(
            conf, self.src_conn, dst_conn=self.dst_conn,
            input_func=lambda _prompt: next(answers),
            output=lines.append)
        self.assertEqual(rc, 0)
        joined = '\n'.join(lines)
        self.assertIn('Unit 1 - finance', joined)
        self.assertIn('Graph \u2014 Unit 1', joined)
        self.assertIn('Compatibility Check', joined)
        self.assertIn('Migration Plan', joined)
        self.assertIn('Final phase: COMPLETED', joined)


if __name__ == '__main__':
    unittest.main()
