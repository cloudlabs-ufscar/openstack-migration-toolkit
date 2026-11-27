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

"""Read-only discovery of projects, owners, and allocated resources."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from typing import Iterable

from openstack import exceptions as sdk_exc
from oslo_log import log as logging

from migration_toolkit import catalog
from migration_toolkit import grouping
from migration_toolkit import models
from migration_toolkit import relations

LOG = logging.getLogger(__name__)


class Reconciler:
    """Enumerates an OpenStack cloud into an :class:`models.Inventory`."""

    def __init__(self, conn: Any, resource_catalog=catalog.RESOURCE_CATALOG):
        self.conn = conn
        self.resource_catalog = resource_catalog

    def run(
        self,
        system_projects: Iterable[str] = (),
    ) -> models.Inventory:
        projects = self._list_projects()
        owners = self._owners_by_project()
        resources, errors, services = self._scan()
        units, empty, isolated, shared = grouping.build_units(
            projects, resources, owners, system_projects)
        LOG.info(
            'Recon complete: %d unit(s) from %d scanned resource(s), '
            '%d isolated, %d error(s)',
            len(units), len(resources), isolated, len(errors))
        return models.Inventory(
            units=units,
            empty_projects=empty,
            services=services,
            errors=tuple(errors),
            isolated_resources=isolated,
            shared_resources=shared,
        )

    def _list_projects(self) -> list[Any]:
        return list(self.conn.identity.projects())

    def _owners_by_project(self) -> dict[str, set[str]]:
        owners: dict[str, set[str]] = defaultdict(set)
        try:
            assignments = list(self.conn.identity.role_assignments(
                include_names=True))
        except sdk_exc.SDKException as exc:
            LOG.warning('Could not read role assignments: %s', exc)
            return owners
        for assignment in assignments:
            project_id = _dig(assignment, 'scope', 'project', 'id')
            user = relations.attr(assignment, 'user')
            if not project_id or not user:
                continue
            name = relations.attr(user, 'name') or relations.attr(user, 'id')
            if name:
                owners[str(project_id)].add(str(name))
        return owners

    def _scan(
        self,
    ) -> tuple[list[models.Resource], list[models.ScanError], tuple[str, ...]]:
        resources: list[models.Resource] = []
        errors: list[models.ScanError] = []
        present: list[str] = []
        disabled: set[str] = set()
        for spec in self.resource_catalog:
            if spec.service in disabled:
                continue
            try:
                method = getattr(
                    getattr(self.conn, spec.service), spec.method)
            except sdk_exc.ServiceDisabledException:
                LOG.info('Service %r is not in the catalog; skipping',
                         spec.service)
                disabled.add(spec.service)
                continue
            except AttributeError as exc:
                errors.append(
                    models.ScanError(spec.service, spec.kind, str(exc)))
                continue
            if spec.service not in present:
                present.append(spec.service)
            try:
                for obj in method(**spec.kwargs()):
                    resources.append(self._to_resource(spec, obj))
            except Exception as exc:
                LOG.warning('Failed to list %s/%s: %s',
                            spec.service, spec.kind, exc)
                errors.append(
                    models.ScanError(spec.service, spec.kind, str(exc)))
        return resources, errors, tuple(present)

    def _to_resource(
        self,
        spec: catalog.ResourceSpec,
        obj: Any,
    ) -> models.Resource:
        return models.Resource(
            service=spec.service,
            kind=spec.kind,
            id=str(relations.attr(obj, 'id') or ''),
            name=relations.attr(obj, spec.name_field),
            project_id=self._project_of(spec, obj),
            status=relations.attr(obj, spec.status_field),
            links=relations.extract_links(spec.kind, obj),
            details=relations.extract_details(spec.kind, obj),
        )

    @staticmethod
    def _project_of(spec: catalog.ResourceSpec, obj: Any) -> str | None:
        for field in spec.project_fields:
            value = relations.attr(obj, field)
            if not value:
                continue
            if isinstance(value, str):
                return value
            nested = getattr(value, 'id', None)
            if nested:
                return str(nested)
        return None


def _dig(obj: Any, *path: str) -> Any:
    value = obj
    for key in path:
        if value is None:
            return None
        if hasattr(value, 'get'):
            value = value.get(key)
        else:
            value = getattr(value, key, None)
    return value
