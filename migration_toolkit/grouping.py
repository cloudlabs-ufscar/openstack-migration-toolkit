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

"""Group discovered resources into connectivity-based migration units."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from typing import Iterable

from migration_toolkit import graph as graph_mod
from migration_toolkit import models


def _resource_sort_key(
    resource: models.Resource,
) -> tuple[str, str, str, str]:
    return (resource.service, resource.kind, resource.label, resource.id)


def _empty_project_count(
    projects: Iterable[Any],
    resources: Iterable[models.Resource],
    system_ids: set[str],
) -> int:
    have = {resource.project_id for resource in resources}
    empty = 0
    for project in projects:
        project_id = str(project.id)
        if project_id in system_ids:
            continue
        if project_id not in have:
            empty += 1
    return empty


def build_units(
    projects: Iterable[Any],
    resources: Iterable[models.Resource],
    owners: dict[str, set[str]],
    system_projects: Iterable[str] = (),
) -> tuple[tuple[models.MigrationUnit, ...], int, int,
           tuple[models.Resource, ...]]:
    """Group resources into migration units by graph connectivity.

    Returns ``(units, empty_project_count, isolated_count, shared_resources)``.
    System-project resources are excluded from units so shared infrastructure
    (public images, external networks) never welds independent tenant
    applications together, but are returned in ``shared_resources`` so the
    planner can resolve outward references.
    """
    project_list = list(projects)
    resource_list = list(resources)
    names: dict[str, str] = {}
    system_ids: set[str] = set()
    lowered_sys = {system.lower() for system in system_projects}

    for project in project_list:
        project_id = str(project.id)
        name = getattr(project, 'name', None) or project_id
        names[project_id] = name
        if name.lower() in lowered_sys:
            system_ids.add(project_id)

    shared = tuple(sorted(
        (r for r in resource_list
         if not r.project_id or r.project_id in system_ids),
        key=_resource_sort_key,
    ))
    eligible = [
        resource for resource in resource_list
        if resource.project_id and resource.project_id not in system_ids
    ]
    empty = _empty_project_count(project_list, eligible, system_ids)

    components = graph_mod.connected_components(eligible)
    isolated = sum(1 for component in components if len(component) == 1)

    by_project_set: dict[tuple[str, ...],
                         list[tuple[models.Resource, ...]]] = defaultdict(list)
    for component in components:
        if len(component) < 2:
            continue
        project_names = tuple(sorted({
            names.get(resource.project_id or '', resource.project_id or '')
            for resource in component
        }))
        by_project_set[project_names].append(component)

    candidates = []
    for project_names, group in by_project_set.items():
        group.sort(key=lambda component: (
            -len(component), _resource_sort_key(component[0])))
        base = '+'.join(project_names)
        for position, component in enumerate(group):
            label = base if position == 0 else '%s #%d' % (base, position + 1)
            unit_owners = sorted({
                owner
                for resource in component
                for owner in owners.get(resource.project_id or '', ())
            })
            project_ids = tuple(sorted({
                resource.project_id for resource in component
                if resource.project_id
            }))
            candidates.append((
                label,
                project_ids,
                project_names,
                tuple(unit_owners),
                tuple(sorted(component, key=_resource_sort_key)),
            ))

    candidates.sort(key=lambda item: (item[0], _resource_sort_key(item[4][0])))
    units = tuple(
        models.MigrationUnit(
            index=index,
            name=label,
            project_ids=project_ids,
            project_names=project_names,
            owners=owner_names,
            resources=unit_resources,
        )
        for index, (label, project_ids, project_names, owner_names,
                    unit_resources) in enumerate(candidates, start=1)
    )
    return units, empty, isolated, shared
