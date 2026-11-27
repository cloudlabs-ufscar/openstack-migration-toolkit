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

"""Terminal rendering for recon inventories, graphs, plans, and reports."""

from __future__ import annotations

from typing import Any
from typing import Iterable

from migration_toolkit import graph as graph_mod
from migration_toolkit import models

_BRANCH = '\u251c\u2500'
_LAST = '\u2514\u2500'
_PIPE = '\u2502'
_DASH = '\u2500'


def render_table(headers: Iterable[str], rows: Iterable[Iterable[Any]]) -> str:
    """Format aligned plain-text columns without external table deps."""
    hdrs = list(headers)
    str_rows = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in hdrs]
    for row in str_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    template = '  '.join('{:<%d}' % width for width in widths)
    lines = [template.format(*hdrs)]
    lines.extend(template.format(*row) for row in str_rows)
    return '\n'.join(line.rstrip() for line in lines)


def render_summary(inventory: models.Inventory) -> str:
    project_ids = {
        pid for unit in inventory.units for pid in unit.project_ids
    }
    lines = [
        '%d migration unit(s) across %d project(s); %d resource(s).' % (
            len(inventory.units),
            len(project_ids) + inventory.empty_projects,
            inventory.resource_count,
        ),
    ]
    if inventory.services:
        lines.append('Services reachable: %s' % ', '.join(inventory.services))
    if inventory.empty_projects:
        lines.append(
            '%d project(s) hold no tracked resources (not listed).'
            % inventory.empty_projects)
    if inventory.isolated_resources:
        lines.append(
            '%d resource(s) connect to nothing (not listed as units).'
            % inventory.isolated_resources)
    if inventory.errors:
        lines.append(
            '%d catalog entries could not be read:' % len(inventory.errors))
        for error in inventory.errors:
            lines.append('  - %s/%s: %s'
                         % (error.service, error.kind, error.message))
    return '\n'.join(lines)


def _resources_word(count: int) -> str:
    return 'resource' if count == 1 else 'resources'


def render_unit_list(units: Iterable[models.MigrationUnit]) -> str:
    unit_list = list(units)
    lines = ['Migration Units (%d)' % len(unit_list), '']
    for unit in unit_list:
        lines.append('  %d) %s - %s - %d %s' % (
            unit.index, unit.name, unit.owner_label, len(unit),
            _resources_word(len(unit))))
    return '\n'.join(lines)


def render_unit_detail(unit: models.MigrationUnit) -> str:
    lines = [
        'Unit %d - %s - %s - %d %s' % (
            unit.index, unit.name, unit.owner_label, len(unit),
            _resources_word(len(unit))),
        '',
    ]
    rows = [
        (resource.service, resource.kind, resource.status or '-',
         resource.label, resource.id)
        for resource in unit.resources
    ]
    lines.append(
        render_table(('SERVICE', 'TYPE', 'STATUS', 'NAME', 'ID'), rows))
    return '\n'.join(lines)


def _short(value: str, width: int = 8) -> str:
    return value if len(value) <= width + 4 else value[:width] + '\u2026'


def _name_text(resource: models.Resource) -> str:
    return resource.name or _short(resource.id)


def _node_text(resource: models.Resource) -> str:
    return '%s [%s]' % (_name_text(resource), resource.kind)


def _walk(
    node_id: str,
    prefix: str,
    adjacency: dict[str, list[tuple[str, str]]],
    by_id: dict[str, models.Resource],
    visited: set[str],
    used: set[tuple[str, str, str]],
    lines: list[str],
) -> None:
    children = [entry for entry in adjacency[node_id]
                if entry[0] not in visited]
    for index, (neighbour, relation) in enumerate(children):
        if neighbour in visited:
            continue
        last = index == len(children) - 1
        lines.append('%s%s %s: %s' % (
            prefix, _LAST if last else _BRANCH, relation,
            _node_text(by_id[neighbour])))
        used.add((min(node_id, neighbour), max(node_id, neighbour), relation))
        visited.add(neighbour)
        _walk(neighbour, prefix + ('   ' if last else _PIPE + '  '),
              adjacency, by_id, visited, used, lines)


def render_graph(
    graph: graph_mod.Graph,
    title: str,
    fmt: str = 'tree',
) -> str:
    """Render ``graph`` as a terminal tree, Graphviz DOT, or Mermaid source."""
    if fmt == 'dot':
        return graph_to_dot(graph, title)
    if fmt == 'mermaid':
        return graph_to_mermaid(graph, title)
    return render_graph_tree(graph, title)


def render_graph_tree(graph: graph_mod.Graph, title: str) -> str:
    adjacency = graph.adjacency()
    by_id = graph.by_id
    lines = [
        'Graph \u2014 %s' % title,
        '%d node(s), %d edge(s), %d external reference(s)'
        % (len(graph.nodes), len(graph.edges), len(graph.external)),
        '',
    ]

    connected = [resource for resource in graph.nodes
                 if adjacency[resource.id]]
    roots = sorted(connected, key=lambda r: (
        -len(adjacency[r.id]), r.kind, r.label, r.id))
    visited: set[str] = set()
    used: set[tuple[str, str, str]] = set()
    for root in roots:
        if root.id in visited:
            continue
        visited.add(root.id)
        lines.append(_node_text(root))
        _walk(root.id, '', adjacency, by_id, visited, used, lines)
        lines.append('')
    if not connected:
        lines.extend(['(no connections between resources)', ''])

    cross = [edge for edge in graph.edges if edge.key not in used]
    if cross:
        lines.append('Cross-links (connections beyond the tree above):')
        for edge in cross:
            lines.append('  %s %s%s%s %s' % (
                _node_text(by_id[edge.source]), _DASH * 2, edge.relation,
                _DASH * 2, _node_text(by_id[edge.target])))
        lines.append('')

    if graph.external:
        lines.append('External references (outside this unit):')
        for reference in graph.external:
            sources = ', '.join(
                _name_text(by_id[source]) for source in reference.sources
                if source in by_id)
            lines.append('  %s %s> %s: %s' % (
                reference.relation, _DASH, _short(reference.target_id),
                sources))
        lines.append('')

    loose = [resource for resource in graph.nodes
             if not adjacency[resource.id]]
    if loose:
        lines.append('Unconnected:')
        for resource in loose:
            lines.append('  %s' % _node_text(resource))
        lines.append('')

    while lines and not lines[-1]:
        lines.pop()
    return '\n'.join(lines)


def _quote(text: str) -> str:
    return text.replace('"', "'")


def graph_to_dot(graph: graph_mod.Graph, title: str) -> str:
    lines = [
        'digraph "%s" {' % _quote(title),
        '  rankdir=LR;',
        '  node [shape=box];',
    ]
    for resource in graph.nodes:
        lines.append('  "%s" [label="%s\\n[%s]"];' % (
            resource.id, _quote(resource.label), resource.kind))
    for edge in graph.edges:
        lines.append('  "%s" -> "%s" [label="%s"];' % (
            edge.source, edge.target, edge.relation))
    for reference in graph.external:
        node = '%s:%s' % (reference.relation, reference.target_id)
        lines.append('  "%s" [label="%s\\n%s", style=dashed];' % (
            node, reference.relation, reference.target_id))
        for source in reference.sources:
            lines.append('  "%s" -> "%s" [style=dashed];' % (source, node))
    lines.append('}')
    return '\n'.join(lines)


def graph_to_mermaid(graph: graph_mod.Graph, title: str) -> str:
    ids = {
        resource.id: 'n%d' % index
        for index, resource in enumerate(graph.nodes)
    }
    lines = ['graph LR', '  %%%% %s' % title]
    for resource in graph.nodes:
        lines.append('  %s["%s<br/>[%s]"]' % (
            ids[resource.id], _quote(resource.label), resource.kind))
    for edge in graph.edges:
        lines.append('  %s -->|%s| %s' % (
            ids[edge.source], edge.relation, ids[edge.target]))
    for index, reference in enumerate(graph.external):
        node = 'x%d' % index
        lines.append('  %s{{"%s<br/>%s"}}' % (
            node, reference.relation, reference.target_id))
        for source in reference.sources:
            lines.append('  %s -.-> %s' % (ids[source], node))
    return '\n'.join(lines)


def inventory_to_dict(inventory: models.Inventory) -> dict[str, Any]:
    """Serialize an :class:`models.Inventory` to a JSON-friendly dict."""
    waves = graph_mod.unit_dependency_waves(inventory.units)
    return {
        'unit_count': len(inventory.units),
        'resource_count': inventory.resource_count,
        'empty_projects': inventory.empty_projects,
        'isolated_resources': inventory.isolated_resources,
        'services': list(inventory.services),
        'errors': [
            {'service': e.service, 'kind': e.kind, 'message': e.message}
            for e in inventory.errors
        ],
        'waves': [[u.name for u in wave] for wave in waves],
        'units': [
            {
                'index': u.index,
                'name': u.name,
                'project_ids': list(u.project_ids),
                'project_names': list(u.project_names),
                'owners': list(u.owners),
                'resources': [
                    {
                        'service': r.service,
                        'kind': r.kind,
                        'id': r.id,
                        'name': r.name,
                        'project_id': r.project_id,
                        'status': r.status,
                        'links': [list(link) for link in r.links],
                    }
                    for r in u.resources
                ],
            }
            for u in inventory.units
        ],
    }


def render_compatibility_report(report: Any) -> str:
    """Render a CompatibilityReport as human-readable terminal sections."""
    src = report.source
    dst = report.target
    title = (
        'Compatibility Check \u2014 Unit %s (%s -> %s)'
        % (report.unit_name, src.name, dst.name)
        if report.unit_name
        else 'Compatibility Check \u2014 %s -> %s' % (src.name, dst.name)
    )
    lines = [
        title,
        '',
        render_table(
            ('SIDE', 'CLOUD', 'OPENSTACK', 'UBUNTU', 'QEMU', 'COMPUTE_MV',
             'NETWORK', 'MAX_MTU'),
            [
                ('source', src.name, src.openstack_release,
                 src.ubuntu_release or '?', src.qemu_label,
                 src.compute_max_mv,
                 '%s/%s' % (src.network_backend, src.encapsulation),
                 src.max_tenant_mtu),
                ('target', dst.name, dst.openstack_release,
                 dst.ubuntu_release or '?', dst.qemu_label,
                 dst.compute_max_mv,
                 '%s/%s' % (dst.network_backend, dst.encapsulation),
                 dst.max_tenant_mtu),
            ],
        ),
        '',
        'Negotiated common compute microversion: %s'
        % report.common_compute_mv,
        'Status: %s (%d blocker(s), %d automated treatment(s), '
        '%d total finding(s))' % (
            'MIGRATABLE' if report.is_migratable else 'BLOCKED',
            len(report.blockers),
            len(report.treatments),
            len(report.issues),
        ),
    ]
    if report.issues:
        lines.append('')
        for issue in report.issues:
            lines.append('[%s] %s (%s)' % (
                issue.severity, issue.code, issue.category))
            lines.append('  Summary:   %s' % issue.summary)
            lines.append('  Treatment: %s' % issue.treatment)
    return '\n'.join(lines)


def render_plan(plan: Any) -> str:
    """Render a MigrationPlan table with ordered steps and treatments."""
    lines = [
        'Migration Plan \u2014 Unit %d (%s) -> project %r [mode=%s]' % (
            plan.unit.index, plan.unit.name, plan.target_project_name,
            plan.mode),
        'Migratable: %s | Steps: %d | Automated treatments: %d' % (
            'yes' if plan.compatibility.is_migratable else 'NO',
            len(plan.steps),
            len(plan.compatibility.treatments),
        ),
        '',
    ]
    rows = [
        (s.order, s.phase, s.action, s.resource_kind, s.name,
         '; '.join(s.notes) or '-')
        for s in plan.steps
    ]
    if rows:
        lines.append(render_table(
            ('#', 'PHASE', 'ACTION', 'KIND', 'NAME', 'NOTES'), rows))
    return '\n'.join(lines)


def render_migration_result(sm: Any, v_report: Any | None = None) -> str:
    """Render state machine timings, downtime, checksums, and verification."""
    lines = [
        'Migration Execution \u2014 Unit %s (%s -> %s) [mode=%s]' % (
            sm.unit_name, sm.source_cloud, sm.target_cloud, sm.mode),
        'Final phase: %s | Total time: %.2fs | Workload downtime: %.2fs' % (
            sm.phase, sm.total_seconds, sm.downtime_seconds),
    ]
    if sm.transfers:
        lines.append('')
        t_rows = [
            (t.kind, t.source_id[:12], t.bytes_transferred,
             t.md5[:12], '%.2fs' % t.duration_seconds)
            for t in sm.transfers
        ]
        lines.append(render_table(
            ('ARTIFACT', 'SOURCE_ID', 'BYTES', 'MD5_PREFIX', 'DURATION'),
            t_rows))
    if sm.applied_treatments:
        lines.append('')
        lines.append('Applied treatments:')
        for item in sm.applied_treatments:
            lines.append('  - %s' % item)
    if v_report is not None:
        lines.append('')
        lines.append(render_verification_report(v_report))
    return '\n'.join(lines)


def render_verification_report(v_report: Any) -> str:
    """Render post-migration verification checks."""
    lines = [
        'Verification \u2014 Unit %s in target project %r: %s' % (
            v_report.unit_name, v_report.target_project,
            'PASSED' if v_report.passed else 'FAILED'),
        '',
    ]
    rows = [
        ('PASS' if c.passed else 'FAIL', c.category, c.resource_name,
         c.expected, c.actual)
        for c in v_report.checks
    ]
    if rows:
        lines.append(render_table(
            ('RESULT', 'CHECK', 'RESOURCE', 'EXPECTED', 'ACTUAL'), rows))
    if v_report.floating_ips:
        lines.append('')
        lines.append('Target Floating IPs:')
        for name, ip in sorted(v_report.floating_ips.items()):
            lines.append('  - %s: %s' % (name, ip))
    return '\n'.join(lines)
