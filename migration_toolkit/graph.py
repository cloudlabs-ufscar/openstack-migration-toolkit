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

"""Resource-relationship graph, provisioning tiers, and wave DAG."""

from __future__ import annotations

import dataclasses
from typing import Iterable

from migration_toolkit import models


@dataclasses.dataclass(frozen=True)
class Edge:
    """A reference from ``source`` to ``target`` of kind ``relation``."""

    source: str
    target: str
    relation: str

    @property
    def key(self) -> tuple[str, str, str]:
        """Orientation-independent identity for deduplication."""
        first, second = sorted((self.source, self.target))
        return (first, second, self.relation)


@dataclasses.dataclass(frozen=True)
class ExternalRef:
    """A reference pointing outside the resource set under consideration."""

    relation: str
    target_id: str
    sources: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Graph:
    """Typed relationship graph for a migration unit."""

    nodes: tuple[models.Resource, ...]
    edges: tuple[Edge, ...]
    external: tuple[ExternalRef, ...]

    @property
    def by_id(self) -> dict[str, models.Resource]:
        return {resource.id: resource for resource in self.nodes}

    def adjacency(self) -> dict[str, list[tuple[str, str]]]:
        """Map node id -> sorted list of ``(neighbour_id, relation)``."""
        neighbours: dict[str, list[tuple[str, str]]] = {
            resource.id: [] for resource in self.nodes
        }
        for edge in self.edges:
            neighbours[edge.source].append((edge.target, edge.relation))
            neighbours[edge.target].append((edge.source, edge.relation))
        for entries in neighbours.values():
            entries.sort()
        return neighbours


#: Creation order of resource kinds so dependencies exist before dependents.
PROVISIONING_TIER_ORDER: dict[str, int] = {
    'security_group': 10,
    'network': 20,
    'subnet': 30,
    'router': 40,
    'port': 50,
    'image': 60,
    'volume': 70,
    'snapshot': 75,
    'backup': 76,
    'server_group': 80,
    'server': 90,
    'floating_ip': 100,
    'load_balancer': 110,
    'stack': 120,
}


def _node_key(resource: models.Resource) -> tuple[str, str, str, str]:
    return (resource.service, resource.kind, resource.label, resource.id)


def build_edges(
    resources: Iterable[models.Resource],
) -> tuple[tuple[Edge, ...], tuple[ExternalRef, ...]]:
    """Return ``(edges, external_refs)`` for ``resources``."""
    items = tuple(resources)
    index = {resource.id: resource for resource in items}
    edges = set()
    external: dict[tuple[str, str], set[str]] = {}
    for resource in items:
        for relation, target in resource.links:
            if not target or target == resource.id:
                continue
            if target in index:
                edges.add((resource.id, target, relation))
            else:
                external.setdefault((relation, target), set()).add(resource.id)

    return (
        tuple(Edge(source=source, target=target, relation=relation)
              for source, target, relation in sorted(edges)),
        tuple(
            ExternalRef(relation=relation, target_id=target,
                        sources=tuple(sorted(sources)))
            for (relation, target), sources in sorted(external.items())),
    )


def build_graph(unit: models.MigrationUnit) -> Graph:
    """Build the relationship graph for a single :class:`MigrationUnit`."""
    edges, external = build_edges(unit.resources)
    return Graph(nodes=unit.resources, edges=edges, external=external)


def connected_components(
    resources: Iterable[models.Resource],
) -> tuple[tuple[models.Resource, ...], ...]:
    """Split ``resources`` into deterministic connected components."""
    items = tuple(resources)
    by_id = {resource.id: resource for resource in items}
    edges, _external = build_edges(items)
    neighbours: dict[str, set[str]] = {node_id: set() for node_id in by_id}
    for edge in edges:
        neighbours[edge.source].add(edge.target)
        neighbours[edge.target].add(edge.source)

    unseen = set(by_id)
    components = []
    for start in sorted(by_id):
        if start not in unseen:
            continue
        unseen.discard(start)
        members = []
        stack = [start]
        while stack:
            node_id = stack.pop()
            members.append(by_id[node_id])
            for neighbour in sorted(neighbours[node_id]):
                if neighbour in unseen:
                    unseen.discard(neighbour)
                    stack.append(neighbour)
        components.append(tuple(sorted(members, key=_node_key)))
    return tuple(components)


def provisioning_order(
    unit: models.MigrationUnit,
) -> tuple[models.Resource, ...]:
    """Return ``unit.resources`` sorted in safe creation order."""
    return tuple(sorted(
        unit.resources,
        key=lambda r: (
            PROVISIONING_TIER_ORDER.get(r.kind, 999),
            r.label,
            r.id,
        ),
    ))


def unit_dependency_waves(
    units: Iterable[models.MigrationUnit],
) -> tuple[tuple[models.MigrationUnit, ...], ...]:
    """Group units into ordered migration waves based on cross-unit refs.

    If Unit B holds an external reference whose ``target_id`` belongs to a
    resource inside Unit A, then Unit A is scheduled in an earlier wave than
    Unit B. Independent units share the same wave and can migrate in parallel.
    """
    unit_list = sorted(units, key=lambda u: u.index)
    if not unit_list:
        return ()

    owner_of_resource: dict[str, int] = {}
    for unit in unit_list:
        for res in unit.resources:
            owner_of_resource[res.id] = unit.index

    deps: dict[int, set[int]] = {unit.index: set() for unit in unit_list}
    for unit in unit_list:
        unit_graph = build_graph(unit)
        for ext in unit_graph.external:
            provider = owner_of_resource.get(ext.target_id)
            if provider is not None and provider != unit.index:
                deps[unit.index].add(provider)

    by_index = {unit.index: unit for unit in unit_list}
    remaining = set(by_index)
    waves: list[tuple[models.MigrationUnit, ...]] = []
    while remaining:
        ready = sorted(
            idx for idx in remaining if not (deps[idx] & remaining))
        if not ready:
            # Break cycles deterministically by lowest unit index.
            ready = [min(remaining)]
        waves.append(tuple(by_index[idx] for idx in ready))
        remaining.difference_update(ready)
    return tuple(waves)
