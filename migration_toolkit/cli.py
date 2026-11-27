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

"""Command line interface and interactive drill-down shell."""

from __future__ import annotations

import json
import os
import sys
from typing import Any
from typing import Callable

import openstack
from oslo_log import log as logging

from migration_toolkit import compatibility
from migration_toolkit import config
from migration_toolkit import connection
from migration_toolkit import console
from migration_toolkit import graph
from migration_toolkit import migrator
from migration_toolkit import models
from migration_toolkit import planner
from migration_toolkit import recon
from migration_toolkit import verifier

LOG = logging.getLogger(__name__)

PROMPT = (
    "Select unit #, 'g' graph, 'c' check, 'p' plan, 'm' migrate, "
    "'v' verify, 'b' list, 'q' quit: "
)
_QUIT = {'q', 'quit', 'exit'}
_BACK = {'', 'b', 'back', 'list'}
_GRAPH = {'g', 'graph'}
_CHECK = {'c', 'check'}
_PLAN = {'p', 'plan'}
_MIGRATE = {'m', 'migrate'}
_VERIFY = {'v', 'verify'}


def _write_output(
    conf: Any,
    payload: str,
    output: Callable[[str], None],
) -> None:
    output(payload)
    if conf.output_file:
        parent = os.path.dirname(os.path.abspath(conf.output_file))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(conf.output_file, 'w', encoding='utf-8') as fh:
            fh.write(payload + '\n')


def _emit_json(
    conf: Any,
    data: Any,
    output: Callable[[str], None],
) -> None:
    rendered = json.dumps(data, indent=2, sort_keys=True)
    _write_output(conf, rendered, output)


def _select_units(
    inventory: models.Inventory,
    conf: Any,
) -> tuple[models.MigrationUnit, ...]:
    if conf.all_units:
        waves = graph.unit_dependency_waves(inventory.units)
        return tuple(u for wave in waves for u in wave)
    if conf.unit:
        found = inventory.find_unit(conf.unit)
        if found is None:
            raise ValueError('Unknown migration unit: %r' % conf.unit)
        return (found,)
    raise ValueError('Specify --unit <index|name> or --all-units.')


def _build_unit_plan(
    unit: models.MigrationUnit,
    inventory: models.Inventory,
    src_conn: Any,
    src_profile: compatibility.CloudProfile,
    dst_profile: compatibility.CloudProfile,
    conf: Any,
) -> planner.MigrationPlan:
    common_mv = compatibility.negotiate_microversion(
        src_profile.compute_max_mv, dst_profile.compute_max_mv)
    flavors_map = migrator.fetch_source_flavors(src_conn, common_mv)
    ext_map = planner.parse_kv_map(conf.external_network_map)
    pinned_map = planner.parse_kv_map(conf.source_hypervisor_machine_types)
    return planner.build_plan(
        unit=unit,
        source_profile=src_profile,
        target_profile=dst_profile,
        shared_resources=inventory.shared_resources,
        flavors_by_id=flavors_map,
        mode=conf.mode,
        target_project=conf.target_project,
        target_project_prefix=conf.target_project_prefix,
        external_network_map=ext_map,
        machine_type_policy=conf.machine_type_policy,
        pinned_machine_types=pinned_map,
        uefi_2604_policy=conf.uefi_2604_policy,
    )


def run_recon(
    conf: Any,
    src_conn: Any,
    output: Callable[[str], None] = print,
) -> int:
    inventory = recon.Reconciler(src_conn).run(
        system_projects=conf.system_projects)
    if conf.json:
        if conf.unit:
            unit = inventory.find_unit(conf.unit)
            if unit is None:
                sys.stderr.write('Unknown migration unit: %r\n' % conf.unit)
                return 1
            full = console.inventory_to_dict(inventory)
            matched = [
                u for u in full['units'] if u['index'] == unit.index
            ][0]
            _emit_json(conf, matched, output)
            return 0
        _emit_json(conf, console.inventory_to_dict(inventory), output)
        return 0

    if conf.unit:
        unit = inventory.find_unit(conf.unit)
        if unit is None:
            sys.stderr.write('Unknown migration unit: %r\n' % conf.unit)
            return 1
        if conf.show_graph and conf.graph_format in ('dot', 'mermaid'):
            built = graph.build_graph(unit)
            title = 'Unit %d - %s - %s' % (
                unit.index, unit.name, unit.owner_label)
            _write_output(
                conf,
                console.render_graph(built, title, fmt=conf.graph_format),
                output)
            return 0
        sections = [console.render_unit_detail(unit)]
        if conf.show_graph:
            built = graph.build_graph(unit)
            title = 'Unit %d - %s - %s' % (
                unit.index, unit.name, unit.owner_label)
            sections.append('')
            sections.append(
                console.render_graph(built, title, fmt=conf.graph_format))
        _write_output(conf, '\n'.join(sections), output)
        return 0

    text = '%s\n\n%s' % (
        console.render_summary(inventory),
        console.render_unit_list(inventory.units))
    _write_output(conf, text, output)
    return 0


def run_check(
    conf: Any,
    src_conn: Any,
    dst_conn: Any,
    output: Callable[[str], None] = print,
) -> int:
    src_name = conf.source_cloud or conf.os_cloud or 'source'
    dst_name = conf.target_cloud or 'target'
    src_profile = compatibility.inspect_cloud(src_conn, name=src_name)
    dst_profile = compatibility.inspect_cloud(dst_conn, name=dst_name)
    pinned_map = planner.parse_kv_map(conf.source_hypervisor_machine_types)

    if not conf.unit and not conf.all_units:
        report = compatibility.evaluate_compatibility(
            src_profile, dst_profile, mode=conf.mode,
            machine_type_policy=conf.machine_type_policy,
            pinned_machine_types=pinned_map,
            uefi_2604_policy=conf.uefi_2604_policy)
        if conf.json:
            _emit_json(conf, compatibility.report_to_dict(report), output)
        else:
            _write_output(
                conf, console.render_compatibility_report(report), output)
        return 0 if report.is_migratable else 2

    inventory = recon.Reconciler(src_conn).run(
        system_projects=conf.system_projects)
    try:
        units = _select_units(inventory, conf)
    except ValueError as exc:
        sys.stderr.write('%s\n' % exc)
        return 1

    common_mv = compatibility.negotiate_microversion(
        src_profile.compute_max_mv, dst_profile.compute_max_mv)
    flavors_map = migrator.fetch_source_flavors(src_conn, common_mv)

    reports = [
        compatibility.evaluate_compatibility(
            src_profile, dst_profile, unit=u,
            shared_resources=inventory.shared_resources,
            flavors_by_id=flavors_map,
            mode=conf.mode,
            machine_type_policy=conf.machine_type_policy,
            pinned_machine_types=pinned_map,
            uefi_2604_policy=conf.uefi_2604_policy)
        for u in units
    ]
    all_ok = all(r.is_migratable for r in reports)
    if conf.json:
        payload = (
            compatibility.report_to_dict(reports[0])
            if len(reports) == 1
            else [compatibility.report_to_dict(r) for r in reports]
        )
        _emit_json(conf, payload, output)
    else:
        _write_output(
            conf,
            '\n\n'.join(
                console.render_compatibility_report(r) for r in reports),
            output)
    return 0 if all_ok else 2


def run_plan(
    conf: Any,
    src_conn: Any,
    dst_conn: Any,
    output: Callable[[str], None] = print,
) -> int:
    src_name = conf.source_cloud or conf.os_cloud or 'source'
    dst_name = conf.target_cloud or 'target'
    src_profile = compatibility.inspect_cloud(src_conn, name=src_name)
    dst_profile = compatibility.inspect_cloud(dst_conn, name=dst_name)
    inventory = recon.Reconciler(src_conn).run(
        system_projects=conf.system_projects)
    try:
        units = _select_units(inventory, conf)
    except ValueError as exc:
        sys.stderr.write('%s\n' % exc)
        return 1

    plans = [
        _build_unit_plan(
            u, inventory, src_conn, src_profile, dst_profile, conf)
        for u in units
    ]
    all_ok = all(p.compatibility.is_migratable for p in plans)
    if conf.json:
        payload = (
            plans[0].to_dict() if len(plans) == 1
            else [p.to_dict() for p in plans]
        )
        _emit_json(conf, payload, output)
    else:
        _write_output(
            conf,
            '\n\n'.join(console.render_plan(p) for p in plans),
            output)
    return 0 if all_ok else 2


def run_migrate(
    conf: Any,
    src_conn: Any,
    dst_conn: Any,
    output: Callable[[str], None] = print,
) -> int:
    src_name = conf.source_cloud or conf.os_cloud or 'source'
    dst_name = conf.target_cloud or 'target'
    src_profile = compatibility.inspect_cloud(src_conn, name=src_name)
    dst_profile = compatibility.inspect_cloud(dst_conn, name=dst_name)
    inventory = recon.Reconciler(src_conn).run(
        system_projects=conf.system_projects)
    try:
        units = _select_units(inventory, conf)
    except ValueError as exc:
        sys.stderr.write('%s\n' % exc)
        return 1

    json_results = []
    text_results = []
    for unit in units:
        plan = _build_unit_plan(
            unit, inventory, src_conn, src_profile, dst_profile, conf)
        state_path = conf.state_file
        if state_path and len(units) > 1:
            base, ext = os.path.splitext(state_path)
            safe_name = unit.name.replace(' ', '_').replace('#', '')
            state_path = '%s-%s%s' % (base, safe_name, ext or '.json')

        runner = migrator.UnitMigrator(
            src_admin=src_conn,
            dst_admin=dst_conn,
            plan=plan,
            dry_run=conf.dry_run,
            keep_source_running=conf.keep_source_running,
            state_file=state_path,
            work_dir=conf.work_dir,
        )
        try:
            sm, v_report = runner.execute()
        except migrator.MigrationError as exc:
            sys.stderr.write('Migration failed for %s: %s\n'
                             % (unit.name, exc))
            return 1

        entry = sm.to_dict()
        entry['verification'] = v_report.to_dict() if v_report else None
        json_results.append(entry)
        text_results.append(console.render_migration_result(sm, v_report))

    if conf.json:
        payload = (
            json_results[0] if len(json_results) == 1 else json_results
        )
        _emit_json(conf, payload, output)
    else:
        _write_output(conf, '\n\n'.join(text_results), output)
    return 0


def run_verify(
    conf: Any,
    src_conn: Any,
    dst_conn: Any,
    output: Callable[[str], None] = print,
) -> int:
    inventory = recon.Reconciler(src_conn).run(
        system_projects=conf.system_projects)
    try:
        units = _select_units(inventory, conf)
    except ValueError as exc:
        sys.stderr.write('%s\n' % exc)
        return 1

    reports = []
    for unit in units:
        dst_proj = planner.resolve_target_project_name(
            unit, override=conf.target_project,
            prefix=conf.target_project_prefix)
        reports.append(
            verifier.verify_unit_migration(unit, dst_conn, dst_proj))

    all_passed = all(r.passed for r in reports)
    if conf.json:
        payload = (
            reports[0].to_dict() if len(reports) == 1
            else [r.to_dict() for r in reports]
        )
        _emit_json(conf, payload, output)
    else:
        _write_output(
            conf,
            '\n\n'.join(console.render_verification_report(r)
                        for r in reports),
            output)
    return 0 if all_passed else 1


def run_interactive(
    conf: Any,
    src_conn: Any,
    dst_conn: Any | None = None,
    input_func: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
    target_connector: Callable[[str], Any] | None = None,
) -> int:
    """Interactive operator shell supporting recon, graph, check, and move."""
    inventory = recon.Reconciler(src_conn).run(
        system_projects=conf.system_projects)
    output(console.render_summary(inventory))
    output('')
    output(console.render_unit_list(inventory.units))
    output('')

    by_index = {unit.index: unit for unit in inventory.units}
    current: models.MigrationUnit | None = None
    cached_dst = dst_conn
    cached_dst_name = conf.target_cloud or 'target'

    def ensure_target() -> tuple[Any | None, str]:
        nonlocal cached_dst, cached_dst_name
        if cached_dst is not None:
            return cached_dst, cached_dst_name
        if conf.target_cloud:
            cached_dst = connection.create_target_connection(conf)
            cached_dst_name = conf.target_cloud
            return cached_dst, cached_dst_name
        try:
            cloud_in = input_func(
                'Enter target cloud name from clouds.yaml: ').strip()
        except (EOFError, KeyboardInterrupt):
            return None, ''
        if not cloud_in:
            output('Target cloud is required for this command.')
            return None, ''
        connector = target_connector or (
            lambda cname: openstack.connect(cloud=cname)
        )
        cached_dst = connector(cloud_in)
        cached_dst_name = cloud_in
        return cached_dst, cached_dst_name

    while True:
        try:
            raw = input_func(PROMPT).strip()
        except (EOFError, KeyboardInterrupt):
            output('')
            return 0
        cmd = raw.lower()
        if cmd in _QUIT:
            return 0
        if cmd in _BACK:
            output(console.render_unit_list(inventory.units))
            output('')
            continue
        if cmd in _GRAPH:
            if current is None:
                output('Select a unit first by entering its number.')
                continue
            output('')
            output(console.render_graph(
                graph.build_graph(current),
                'Unit %d - %s - %s' % (
                    current.index, current.name, current.owner_label),
                fmt=conf.graph_format))
            output('')
            continue
        if cmd in (_CHECK | _PLAN | _MIGRATE | _VERIFY):
            if current is None:
                output('Select a unit first by entering its number.')
                continue
            target_c, dst_label = ensure_target()
            if target_c is None:
                continue
            src_label = conf.source_cloud or conf.os_cloud or 'source'
            if cmd in _VERIFY:
                dst_proj = planner.resolve_target_project_name(
                    current, override=conf.target_project,
                    prefix=conf.target_project_prefix)
                v_rep = verifier.verify_unit_migration(
                    current, target_c, dst_proj)
                output('')
                output(console.render_verification_report(v_rep))
                output('')
                continue

            src_prof = compatibility.inspect_cloud(src_conn, name=src_label)
            dst_prof = compatibility.inspect_cloud(target_c, name=dst_label)
            plan = _build_unit_plan(
                current, inventory, src_conn, src_prof, dst_prof, conf)
            if cmd in _CHECK:
                output('')
                output(console.render_compatibility_report(plan.compatibility))
                output('')
                continue
            if cmd in _PLAN:
                output('')
                output(console.render_plan(plan))
                output('')
                continue
            if cmd in _MIGRATE:
                if not conf.dry_run:
                    ans = input_func(
                        "Confirm migration of '%s' -> '%s' [y/N]: "
                        % (current.name, dst_label)).strip().lower()
                    if ans not in ('y', 'yes'):
                        output('Migration cancelled.')
                        continue
                runner = migrator.UnitMigrator(
                    src_admin=src_conn,
                    dst_admin=target_c,
                    plan=plan,
                    dry_run=conf.dry_run,
                    keep_source_running=conf.keep_source_running,
                    state_file=conf.state_file,
                    work_dir=conf.work_dir,
                )
                try:
                    sm, v_rep = runner.execute()
                    output('')
                    output(console.render_migration_result(sm, v_rep))
                    output('')
                except migrator.MigrationError as exc:
                    output('Migration error: %s' % exc)
                continue

        try:
            unit = by_index.get(int(raw))
        except (TypeError, ValueError):
            unit = inventory.find_unit(raw)
        if unit is None:
            output('Invalid selection: %r' % raw)
            continue
        current = unit
        output('')
        output(console.render_unit_detail(unit))
        output('')


def main(argv: list[str] | None = None) -> int:
    conf = config.parse_args(argv)
    try:
        src_conn = connection.create_source_connection(conf)
    except Exception as exc:
        sys.stderr.write(
            'Failed to initialize source OpenStack connection: %s\n' % exc)
        return 2
    if conf.action == 'recon':
        return run_recon(conf, src_conn)
    if conf.action == 'interactive':
        dst_conn = None
        if conf.target_cloud:
            try:
                dst_conn = connection.create_target_connection(conf)
            except Exception as exc:
                sys.stderr.write(
                    'Failed to initialize target connection: %s\n' % exc)
                return 2
        return run_interactive(conf, src_conn, dst_conn=dst_conn)

    try:
        dst_conn = connection.create_target_connection(conf)
    except Exception as exc:
        sys.stderr.write('%s\n' % exc)
        return 2

    if conf.action == 'check':
        return run_check(conf, src_conn, dst_conn)
    if conf.action == 'plan':
        return run_plan(conf, src_conn, dst_conn)
    if conf.action == 'migrate':
        return run_migrate(conf, src_conn, dst_conn)
    if conf.action == 'verify':
        return run_verify(conf, src_conn, dst_conn)
    return 1


if __name__ == '__main__':
    sys.exit(main())
