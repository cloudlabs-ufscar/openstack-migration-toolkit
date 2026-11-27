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

"""Cross-cluster migration executor driven by a MigrationPlan and StateMachine.

Supports:
* ``warm`` mode: pre-stages target project, flavors, keypairs, security groups,
  networks, subnets, routers, and fixed-IP/MAC ports while source VMs keep
  serving traffic, stopping source VMs only for the final snapshot/cutover.
* ``cold`` mode: stops source VMs upfront before transferring and recreating.
* ``live`` mode: invokes Nova live migration when source and target share a
  control plane / reachable hypervisor pool.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from typing import Any

from oslo_log import log as logging

from migration_toolkit import compatibility
from migration_toolkit import connection
from migration_toolkit import models
from migration_toolkit import planner
from migration_toolkit import relations
from migration_toolkit import state
from migration_toolkit import verifier

LOG = logging.getLogger(__name__)


class MigrationError(RuntimeError):
    """Raised when an unrecoverable error aborts a migration step."""


def _json_of(resp: Any) -> dict[str, Any]:
    try:
        return resp.json()
    except Exception:
        text = getattr(resp, 'text', '')
        return {'raw': str(text)[:500]}


def post_with_field_fallback(
    adapter: Any,
    url: str,
    wrapper: str | None,
    body: dict[str, Any],
    kind: str,
    name: str,
    sm: state.MigrationStateMachine,
    **kwargs: Any,
) -> dict[str, Any]:
    """POST ``body``; drop rejected schema fields and retry on 400/403."""
    payload = dict(body)
    for _ in range(12):
        req_json = {wrapper: payload} if wrapper else payload
        resp = adapter.post(url, json=req_json, **kwargs)
        if resp.status_code < 300:
            return _json_of(resp)

        msg = json.dumps(_json_of(resp))
        named = re.findall(r"\('([^)]*)' (?:was|were) unexpected\)", msg)
        named += re.findall(r"Unrecognized attribute\(s\) '([^']*)'", msg)
        named += re.findall(r"Attribute '([^']*)' not allowed", msg)
        bad_set = {
            x.strip(" '") for chunk in named for x in chunk.split(',')
        }
        bad = [k for k in payload if k in bad_set]
        if not bad and 'MTU is too big' in msg and 'mtu' in payload:
            bad = ['mtu']
        if not bad and 'Value:' not in msg:
            bad = [
                k for k in payload
                if re.search(r'[^a-z_:.-]%s[^a-z_:.-]' % re.escape(k), msg)
            ]
        if resp.status_code in (400, 403) and bad:
            for key in bad:
                dropped_val = payload.pop(key)
                sm.record_treatment(
                    'Dropped rejected %s.%s=%r on %s (HTTP %d)'
                    % (kind, key, dropped_val, name, resp.status_code))
            continue
        raise MigrationError(
            'Failed to create %s %r (HTTP %d): %s'
            % (kind, name, resp.status_code, msg[:400]))

    raise MigrationError(
        'Exhausted field-fallback retries creating %s %r' % (kind, name))


def fetch_source_flavors(
    src_admin: Any,
    microversion: str = '2.1',
) -> dict[str, dict[str, Any]]:
    """Return source flavors indexed by both flavor ID and flavor name."""
    result: dict[str, dict[str, Any]] = {}
    try:
        resp = src_admin.compute.get(
            '/flavors/detail', microversion=microversion)
        if resp.status_code >= 300:
            resp = src_admin.compute.get('/flavors/detail')
        flavors = _json_of(resp).get('flavors', [])
    except Exception as exc:
        LOG.debug('Could not read source /flavors/detail: %s', exc)
        return result

    for flv in flavors:
        fid = str(flv.get('id') or '')
        fname = str(flv.get('name') or '')
        specs = dict(flv.get('extra_specs') or {})
        if not specs and fid:
            try:
                sr = src_admin.compute.get(
                    '/flavors/%s/os-extra_specs' % fid)
                if sr.status_code < 300:
                    specs = dict(_json_of(sr).get('extra_specs') or {})
            except Exception:
                pass
        enriched = dict(flv)
        enriched['extra_specs'] = specs
        if fid:
            result[fid] = enriched
        if fname:
            result[fname] = enriched
    return result


class UnitMigrator:
    """Executes a :class:`planner.MigrationPlan` between two connections."""

    def __init__(
        self,
        src_admin: Any,
        dst_admin: Any,
        plan: planner.MigrationPlan,
        dry_run: bool = False,
        keep_source_running: bool = False,
        state_file: str | None = None,
        work_dir: str | None = None,
        poll_interval: float = 2.0,
        timeout_seconds: float = 600.0,
    ):
        self.src_admin = src_admin
        self.dst_admin = dst_admin
        self.plan = plan
        self.dry_run = dry_run
        self.keep_source_running = keep_source_running
        self.poll_interval = poll_interval
        self.timeout_seconds = timeout_seconds
        self._own_work_dir = work_dir is None
        self.work_dir = work_dir or tempfile.mkdtemp(prefix='omt-work-')
        self.state = state.MigrationStateMachine.load_or_create(
            unit_name=plan.unit.name,
            source_cloud=plan.compatibility.source.name,
            target_cloud=plan.compatibility.target.name,
            mode=plan.mode,
            state_file=state_file,
        )
        self._unit_by_id: dict[str, models.Resource] = {
            r.id: r for r in plan.unit.resources
        }
        self._dst_conn: Any = dst_admin
        self._src_conn: Any = src_admin
        self._dst_project_id: str = ''
        self._src_project_id: str = (
            plan.unit.project_ids[0] if plan.unit.project_ids else ''
        )
        self._stopped_servers: list[str] = []
        self._flavors_cache: dict[str, dict[str, Any]] = {}
        self._temp_src_role_granted = False

    def execute(self) -> tuple[state.MigrationStateMachine,
                               verifier.VerificationReport | None]:
        """Walk the migration state machine and verify the migrated unit."""
        os.makedirs(self.work_dir, exist_ok=True)
        try:
            self.state.transition(
                state.Phase.PREFLIGHT,
                detail='Evaluating cross-version compatibility')
            if not self.plan.compatibility.is_migratable:
                reasons = '; '.join(
                    b.summary for b in self.plan.compatibility.blockers)
                raise MigrationError(
                    'Compatibility blockers prevent migration: %s' % reasons)

            for issue in self.plan.compatibility.treatments:
                self.state.record_treatment(
                    '[%s] %s' % (issue.code, issue.treatment))

            if self.dry_run:
                for step in self.plan.steps:
                    if self.state.phase != step.phase:
                        self.state.transition(
                            step.phase, detail='dry-run %s' % step.action)
                self.state.transition(
                    state.Phase.COMPLETED, detail='Dry-run completed')
                return self.state, None

            self._flavors_cache = fetch_source_flavors(
                self.src_admin,
                self.plan.compatibility.common_compute_mv)
            self._prepare_source_scope()

            for step in self.plan.steps:
                if self.state.phase != step.phase:
                    self.state.transition(
                        step.phase,
                        detail='%s %s' % (step.action, step.name))
                self._run_step(step)

            self.state.transition(
                state.Phase.VERIFYING,
                detail='Running post-migration topology and state checks')
            v_report = verifier.verify_unit_migration(
                self.plan.unit, self.dst_admin, self.plan.target_project_name)
            self.state.floating_ips.update(v_report.floating_ips)
            if not v_report.passed:
                failed = [
                    '%s:%s (expected %s, got %s)'
                    % (c.category, c.resource_name, c.expected, c.actual)
                    for c in v_report.checks if not c.passed
                ]
                raise MigrationError(
                    'Post-migration verification failed: %s'
                    % '; '.join(failed))

            self.state.transition(
                state.Phase.COMPLETED,
                detail='Unit %s migrated and verified' % self.plan.unit.name)
            return self.state, v_report
        except Exception as exc:
            LOG.error('Migration of unit %s failed: %s',
                      self.plan.unit.name, exc)
            self.state.fail(str(exc))
            raise
        finally:
            if self.keep_source_running and self._stopped_servers:
                for sid in self._stopped_servers:
                    self._start_source_server_best_effort(sid)
            self._cleanup_source_scope()
            if self._own_work_dir and os.path.isdir(self.work_dir):
                shutil.rmtree(self.work_dir, ignore_errors=True)

    # -- scoping helpers ---------------------------------------------------

    def _prepare_source_scope(self) -> None:
        if not self._src_project_id:
            return
        src_proj = self.src_admin.identity.find_project(self._src_project_id)
        if not src_proj:
            return
        proj_name = relations.attr(src_proj, 'name') or self._src_project_id
        try:
            candidate = connection.connect_as_project(
                self.src_admin, proj_name)
            if hasattr(candidate, 'authorize'):
                candidate.authorize()
            self._src_conn = candidate
        except Exception:
            try:
                admin_role = self.src_admin.identity.find_role('admin')
                uid = getattr(self.src_admin, 'current_user_id', None)
                user = (self.src_admin.identity.get_user(uid) if uid
                        else self.src_admin.identity.find_user('admin'))
                if admin_role and user:
                    self.src_admin.identity.assign_project_role_to_user(
                        src_proj, user, admin_role)
                    self._temp_src_role_granted = True
                    self._src_conn = connection.connect_as_project(
                        self.src_admin, proj_name)
            except Exception as exc:
                LOG.debug('Using admin scope on source: %s', exc)
                self._src_conn = self.src_admin

    def _cleanup_source_scope(self) -> None:
        if not self._temp_src_role_granted or not self._src_project_id:
            return
        try:
            src_proj = self.src_admin.identity.find_project(
                self._src_project_id)
            admin_role = self.src_admin.identity.find_role('admin')
            uid = getattr(self.src_admin, 'current_user_id', None)
            user = (self.src_admin.identity.get_user(uid) if uid
                    else self.src_admin.identity.find_user('admin'))
            if src_proj and admin_role and user:
                self.src_admin.identity.unassign_project_role_from_user(
                    src_proj, user, admin_role)
        except Exception:
            pass

    # -- step dispatch -----------------------------------------------------

    def _run_step(self, step: planner.MigrationStep) -> None:
        handler = getattr(self, '_step_%s' % step.action, None)
        if handler is None:
            raise MigrationError('Unknown plan action: %s' % step.action)
        LOG.info('[%d/%d] %s: %s (%s)',
                 step.order, len(self.plan.steps),
                 step.phase, step.action, step.name)
        handler(step)

    def _step_ensure_project(self, step: planner.MigrationStep) -> None:
        pname = step.name
        proj = self.dst_admin.identity.find_project(pname)
        if proj is None:
            proj = self.dst_admin.identity.create_project(
                name=pname,
                description='Migrated unit %s from %s' % (
                    self.plan.unit.name,
                    self.plan.compatibility.source.name),
            )
        dst_pid = str(relations.attr(proj, 'id'))
        self._dst_project_id = dst_pid
        if step.source_id:
            self.state.record_id('project', step.source_id, dst_pid)

        admin_role = self.dst_admin.identity.find_role('admin')
        uid = getattr(self.dst_admin, 'current_user_id', None)
        admin_user = (self.dst_admin.identity.get_user(uid) if uid
                      else self.dst_admin.identity.find_user('admin'))
        if admin_role and admin_user:
            self.dst_admin.identity.assign_project_role_to_user(
                proj, admin_user, admin_role)

        member_role = (self.dst_admin.identity.find_role('member')
                       or self.dst_admin.identity.find_role('_member_'))
        for owner_name in step.params.get('owners') or ():
            if owner_name.lower() in ('admin', 'service'):
                continue
            try:
                user = self.dst_admin.identity.find_user(owner_name)
                if user is None:
                    user = self.dst_admin.identity.create_user(
                        name=owner_name,
                        password=secrets.token_urlsafe(18),
                    )
                if member_role and user:
                    self.dst_admin.identity.assign_project_role_to_user(
                        proj, user, member_role)
            except Exception as exc:
                LOG.debug('Could not replicate owner %s: %s', owner_name, exc)

        self._dst_conn = connection.connect_as_project(self.dst_admin, pname)

    def _step_ensure_flavor(self, step: planner.MigrationStep) -> None:
        src_key = str(step.source_id or step.name)
        src_flv = dict(self._flavors_cache.get(src_key)
                       or self._flavors_cache.get(step.name) or {})
        if not src_flv:
            # Fall back to embedded server flavor details (>= 2.47).
            for srv in self.plan.unit.by_kind('server'):
                f_emb = srv.details.get('flavor') or {}
                if isinstance(f_emb, dict) and (
                    f_emb.get('id') == src_key
                    or f_emb.get('original_name') == step.name
                ):
                    src_flv = {
                        'name': f_emb.get('original_name') or step.name,
                        'ram': f_emb.get('ram', 1024),
                        'vcpus': f_emb.get('vcpus', 1),
                        'disk': f_emb.get('disk', 5),
                        'swap': f_emb.get('swap', 0),
                        'ephemeral': f_emb.get('ephemeral', 0),
                        'extra_specs': f_emb.get('extra_specs') or {},
                    }
                    break
        if not src_flv:
            raise MigrationError('Cannot resolve source flavor %r' % step.name)

        fname = str(src_flv.get('name') or step.name)
        dst_mv = self.plan.compatibility.target.compute_max_mv
        flv_mv = compatibility.negotiate_microversion(dst_mv, '2.101')

        dst_resp = self.dst_admin.compute.get(
            '/flavors/detail', microversion=flv_mv)
        dst_flavors = {
            f['name']: f for f in _json_of(dst_resp).get('flavors', [])
        }
        if fname not in dst_flavors:
            body, clean_specs, dropped = compatibility.sanitize_flavor_spec(
                src_flv, src_flv.get('extra_specs') or {},
                self.plan.compatibility.target)
            for item in dropped:
                self.state.record_treatment(
                    'Sanitized flavor %s: dropped %s' % (fname, item))
            created = post_with_field_fallback(
                self.dst_admin.compute, '/flavors', 'flavor', body,
                'flavor', fname, self.state, microversion=flv_mv)
            new_flv = created['flavor']
            for key, val in clean_specs.items():
                spec_resp = self.dst_admin.compute.post(
                    '/flavors/%s/os-extra_specs' % new_flv['id'],
                    json={'extra_specs': {key: val}},
                    microversion=dst_mv,
                )
                if spec_resp.status_code >= 300:
                    self.state.record_treatment(
                        'Target rejected flavor %s extra_spec %s=%s'
                        % (fname, key, val))
            dst_id = str(new_flv['id'])
        else:
            dst_id = str(dst_flavors[fname]['id'])

        self.state.record_id('flavor', src_key, dst_id)
        self.state.record_id('flavor', fname, dst_id)

    def _step_ensure_keypair(self, step: planner.MigrationStep) -> None:
        kname = step.name
        dst_kps = _json_of(self._dst_conn.compute.get('/os-keypairs')).get(
            'keypairs', [])
        if any(k.get('keypair', {}).get('name') == kname for k in dst_kps):
            self.state.record_id('keypair', kname, kname)
            return

        pub_key = None
        kp_type = None
        srv_id = step.params.get('server_id')
        srv_uid = None
        if srv_id:
            try:
                sresp = self.src_admin.compute.get('/servers/%s' % srv_id)
                if sresp.status_code < 300:
                    srv_uid = _json_of(sresp).get('server', {}).get('user_id')
            except Exception:
                pass

        # Try server owner user_id first via microversion 2.10+, then current.
        candidates = []
        if srv_uid:
            candidates.append(
                ('/os-keypairs/%s?user_id=%s' % (kname, srv_uid), '2.10'))
        candidates.append(('/os-keypairs/%s' % kname, None))

        for path, mv in candidates:
            try:
                kw = {'microversion': mv} if mv else {}
                r = self._src_conn.compute.get(path, **kw)
                if r.status_code >= 300:
                    r = self.src_admin.compute.get(path, **kw)
                if r.status_code < 300:
                    kp = _json_of(r).get('keypair', {})
                    pub_key = kp.get('public_key')
                    kp_type = kp.get('type')
                    if pub_key:
                        break
            except Exception:
                continue

        if not pub_key:
            LOG.warning('Could not read public key for keypair %r; skipping',
                        kname)
            return

        body: dict[str, Any] = {'name': kname, 'public_key': pub_key}
        kp_kwargs: dict[str, Any] = {}
        if kp_type and kp_type != 'ssh':
            body['type'] = kp_type
            kp_kwargs['microversion'] = '2.2'
        post_with_field_fallback(
            self._dst_conn.compute, '/os-keypairs', 'keypair', body,
            'keypair', kname, self.state, **kp_kwargs)
        self.state.record_id('keypair', kname, kname)

    def _step_ensure_security_group(
        self, step: planner.MigrationStep,
    ) -> None:
        src_id = str(step.source_id)
        sg_res = self._unit_by_id[src_id]
        existing = {
            g['name']: g for g in _json_of(
                self._dst_conn.network.get(
                    '/security-groups',
                    params={'project_id': self._dst_project_id}),
            ).get('security_groups', [])
        }
        if sg_res.name == 'default':
            if 'default' in existing:
                self.state.record_id(
                    'security_group', src_id, existing['default']['id'])
            return

        if sg_res.label in existing:
            self.state.record_id(
                'security_group', src_id, existing[sg_res.label]['id'])
            return

        body: dict[str, Any] = {'name': sg_res.label}
        if sg_res.details.get('description') is not None:
            body['description'] = sg_res.details['description']
        if sg_res.details.get('stateful') is not None:
            body['stateful'] = sg_res.details['stateful']
        created = post_with_field_fallback(
            self._dst_conn.network, '/security-groups', 'security_group',
            body, 'security_group', sg_res.label, self.state)
        dst_sg = created['security_group']
        # Remove auto-generated default egress rules so synced rules match 1:1.
        for rule in dst_sg.get('security_group_rules') or ():
            self._dst_conn.network.delete(
                '/security-group-rules/%s' % rule['id'])
        self.state.record_id('security_group', src_id, dst_sg['id'])

    def _step_sync_security_group_rules(
        self, step: planner.MigrationStep,
    ) -> None:
        src_id = str(step.source_id)
        dst_sg_id = self.state.mapped_id('security_group', src_id)
        if not dst_sg_id:
            return
        sg_res = self._unit_by_id[src_id]
        for rule in sg_res.details.get('security_group_rules') or ():
            body: dict[str, Any] = {'security_group_id': dst_sg_id}
            for k in ('direction', 'ethertype', 'protocol', 'port_range_min',
                      'port_range_max', 'remote_ip_prefix', 'description'):
                if rule.get(k) is not None:
                    body[k] = rule[k]
            if rule.get('remote_group_id'):
                mapped_rg = self.state.mapped_id(
                    'security_group', rule['remote_group_id'])
                if mapped_rg:
                    body['remote_group_id'] = mapped_rg
            resp = self._dst_conn.network.post(
                '/security-group-rules',
                json={'security_group_rule': body})
            if resp.status_code == 409:
                continue
            if resp.status_code >= 300:
                post_with_field_fallback(
                    self._dst_conn.network, '/security-group-rules',
                    'security_group_rule', body, 'security_group_rule',
                    sg_res.label, self.state)

    def _step_ensure_network(self, step: planner.MigrationStep) -> None:
        src_id = str(step.source_id)
        existing = {
            n['name']: n for n in _json_of(
                self._dst_conn.network.get(
                    '/networks', params={'project_id': self._dst_project_id}),
            ).get('networks', [])
        }
        if step.name in existing:
            self.state.record_id('network', src_id, existing[step.name]['id'])
            return
        body = dict(step.params.get('body') or {'name': step.name})
        created = post_with_field_fallback(
            self._dst_conn.network, '/networks', 'network', body,
            'network', step.name, self.state)
        self.state.record_id('network', src_id, created['network']['id'])

    def _step_ensure_subnet(self, step: planner.MigrationStep) -> None:
        src_id = str(step.source_id)
        sub_res = self._unit_by_id[src_id]
        dst_net_id = self.state.mapped_id(
            'network', sub_res.details.get('network_id'))
        if not dst_net_id:
            raise MigrationError(
                'Missing mapped network for subnet %r' % step.name)

        existing = {
            s['name']: s for s in _json_of(
                self._dst_conn.network.get(
                    '/subnets', params={'project_id': self._dst_project_id}),
            ).get('subnets', [])
        }
        if step.name in existing:
            self.state.record_id('subnet', src_id, existing[step.name]['id'])
            return

        d = sub_res.details
        body: dict[str, Any] = {
            'name': step.name,
            'network_id': dst_net_id,
            'cidr': d.get('cidr'),
            'ip_version': d.get('ip_version', 4),
        }
        dhcp = d.get('enable_dhcp', d.get('is_dhcp_enabled'))
        if dhcp is not None:
            body['enable_dhcp'] = bool(dhcp)
        for field in ('gateway_ip', 'allocation_pools', 'dns_nameservers',
                      'host_routes', 'description', 'ipv6_address_mode',
                      'ipv6_ra_mode'):
            if d.get(field) is not None:
                body[field] = d[field]
        created = post_with_field_fallback(
            self._dst_conn.network, '/subnets', 'subnet', body,
            'subnet', step.name, self.state)
        self.state.record_id('subnet', src_id, created['subnet']['id'])

    def _step_ensure_router(self, step: planner.MigrationStep) -> None:
        src_id = str(step.source_id)
        rtr_res = self._unit_by_id[src_id]
        existing = {
            r['name']: r for r in _json_of(
                self._dst_conn.network.get(
                    '/routers', params={'project_id': self._dst_project_id}),
            ).get('routers', [])
        }
        if step.name in existing:
            dst_rtr_id = str(existing[step.name]['id'])
        else:
            body: dict[str, Any] = {
                'name': step.name,
                'admin_state_up': bool(
                    rtr_res.details.get(
                        'admin_state_up',
                        rtr_res.details.get('is_admin_state_up', True))),
            }
            if rtr_res.details.get('description'):
                body['description'] = rtr_res.details['description']
            dst_ext_id = step.params.get('dst_external_network_id')
            if dst_ext_id:
                body['external_gateway_info'] = {'network_id': dst_ext_id}
            created = post_with_field_fallback(
                self._dst_conn.network, '/routers', 'router', body,
                'router', step.name, self.state)
            dst_rtr_id = str(created['router']['id'])

        self.state.record_id('router', src_id, dst_rtr_id)
        for src_sub_id in step.params.get('subnet_ids') or ():
            dst_sub_id = self.state.mapped_id('subnet', src_sub_id)
            if not dst_sub_id:
                continue
            resp = self._dst_conn.network.put(
                '/routers/%s/add_router_interface' % dst_rtr_id,
                json={'subnet_id': dst_sub_id})
            # Ignore HTTP 400 when interface is already attached on re-runs.
            err_lower = resp.text.lower()
            if (resp.status_code >= 300
                    and 'already' not in err_lower
                    and 'overlaps' not in err_lower):
                LOG.warning('Router interface attach returned HTTP %d: %s',
                            resp.status_code, resp.text[:200])

    def _step_ensure_compute_port(self, step: planner.MigrationStep) -> None:
        src_id = str(step.source_id)
        pt_res = self._unit_by_id[src_id]
        d = pt_res.details
        mac = str(d.get('mac_address') or '')
        existing_by_mac = {
            str(p.get('mac_address') or '').lower(): p
            for p in _json_of(
                self._dst_conn.network.get(
                    '/ports', params={'project_id': self._dst_project_id}),
            ).get('ports', [])
        }
        if mac.lower() in existing_by_mac:
            self.state.record_id(
                'port', src_id, existing_by_mac[mac.lower()]['id'])
            return

        dst_net_id = self.state.mapped_id('network', d.get('network_id'))
        if not dst_net_id:
            raise MigrationError('Missing mapped network for port %s' % src_id)

        fixed_ips = []
        for fip in d.get('fixed_ips') or ():
            dst_sub = self.state.mapped_id('subnet', fip.get('subnet_id'))
            entry: dict[str, Any] = {'ip_address': fip['ip_address']}
            if dst_sub:
                entry['subnet_id'] = dst_sub
            fixed_ips.append(entry)

        sg_ids_raw = (
            d.get('security_group_ids') or d.get('security_groups') or [])
        mapped_sgs = [
            self.state.mapped_id('security_group', sg_id)
            for sg_id in sg_ids_raw
        ]
        clean_sgs = [sg for sg in mapped_sgs if sg]

        body: dict[str, Any] = {
            'network_id': dst_net_id,
            'mac_address': mac,
            'fixed_ips': fixed_ips,
            'admin_state_up': bool(
                d.get('admin_state_up', d.get('is_admin_state_up', True))),
        }
        if pt_res.name:
            body['name'] = pt_res.name
        if clean_sgs:
            body['security_groups'] = clean_sgs
        port_sec = d.get(
            'port_security_enabled', d.get('is_port_security_enabled'))
        if port_sec is not None:
            body['port_security_enabled'] = bool(port_sec)
        if d.get('allowed_address_pairs'):
            body['allowed_address_pairs'] = d['allowed_address_pairs']

        created = post_with_field_fallback(
            self._dst_conn.network, '/ports', 'port', body,
            'port', pt_res.label, self.state)
        self.state.record_id('port', src_id, created['port']['id'])

    def _step_ensure_server_group(self, step: planner.MigrationStep) -> None:
        src_id = str(step.source_id)
        existing = {
            relations.attr(g, 'name'): g
            for g in self._dst_conn.compute.server_groups()
        }
        if step.name in existing:
            self.state.record_id(
                'server_group', src_id,
                str(relations.attr(existing[step.name], 'id')))
            return
        policies = list(step.params.get('policies') or ['anti-affinity'])
        common_mv = self.plan.compatibility.common_compute_mv
        if compatibility.parse_version_tuple(common_mv) >= (2, 64):
            body: dict[str, Any] = {'name': step.name, 'policy': policies[0]}
            created = post_with_field_fallback(
                self._dst_conn.compute, '/os-server-groups', 'server_group',
                body, 'server_group', step.name, self.state,
                microversion='2.64')
        else:
            body = {'name': step.name, 'policies': policies}
            created = post_with_field_fallback(
                self._dst_conn.compute, '/os-server-groups', 'server_group',
                body, 'server_group', step.name, self.state)
        self.state.record_id(
            'server_group', src_id, created['server_group']['id'])

    def _step_stop_server(self, step: planner.MigrationStep) -> None:
        src_id = str(step.source_id)
        self.state.mark_cutover_start()
        resp = self.src_admin.compute.get('/servers/%s' % src_id)
        if resp.status_code >= 300:
            raise MigrationError('Cannot inspect source server %s' % src_id)
        status = str(_json_of(resp).get('server', {}).get('status') or '')
        if status.upper() != 'SHUTOFF':
            self.src_admin.compute.post(
                '/servers/%s/action' % src_id, json={'os-stop': None})
            self._stopped_servers.append(src_id)
            self._wait_compute_server(self.src_admin, src_id, 'SHUTOFF')

    def _step_snapshot_and_transfer_server_image(
        self, step: planner.MigrationStep,
    ) -> None:
        src_srv_id = str(step.source_id)
        already = self.state.mapped_id('image', 'srv-snap:%s' % src_srv_id)
        if already:
            return

        snap_name = 'omt-snap-%s-%s' % (step.name, src_srv_id[:8])
        snap_img_id = self._find_image_id_by_name(self._src_conn, snap_name)
        created_temp_snap = False
        if not snap_img_id:
            act_resp = self._src_conn.compute.post(
                '/servers/%s/action' % src_srv_id,
                json={'createImage': {'name': snap_name}})
            if act_resp.status_code >= 300:
                act_resp = self.src_admin.compute.post(
                    '/servers/%s/action' % src_srv_id,
                    json={'createImage': {'name': snap_name}})
            if act_resp.status_code >= 300:
                raise MigrationError(
                    'Snapshot failed for server %r: HTTP %d %s'
                    % (step.name, act_resp.status_code, act_resp.text[:200]))
            created_temp_snap = True
            loc = (getattr(act_resp, 'headers', {}) or {}).get('Location', '')
            if '/images/' in loc:
                snap_img_id = loc.rsplit('/images/', 1)[-1].strip('/')
            else:
                snap_img_id = self._find_image_id_by_name(
                    self.src_admin, snap_name)

        if not snap_img_id:
            raise MigrationError(
                'Could not locate Glance snapshot image for %r' % step.name)

        try:
            src_img = self._wait_glance_image(self.src_admin, snap_img_id)
            raw_props = dict(relations.attr(src_img, 'properties') or {})
            for key in ('hw_machine_type', 'hw_firmware_type', 'hw_disk_bus',
                        'hw_vif_model', 'hw_scsi_model', 'hw_video_model',
                        'hw_cdrom_bus', 'os_distro', 'os_version',
                        'os_secure_boot'):
                val = relations.attr(src_img, key)
                if val is not None and key not in raw_props:
                    raw_props[key] = val

            clean_props, notes = compatibility.transform_image_properties(
                raw_props,
                self.plan.compatibility.source,
                self.plan.compatibility.target,
                machine_type_policy=step.params.get(
                    'machine_type_policy', 'auto'),
                pinned_machine_type=step.params.get('pinned_machine_type'),
                uefi_2604_policy=step.params.get(
                    'uefi_2604_policy', 'require-secure-boot'),
            )
            for note in notes:
                self.state.record_treatment(
                    'Image for %s: %s' % (step.name, note))

            disk_fmt = str(relations.attr(src_img, 'disk_format') or 'qcow2')
            dst_img_name = 'omt-%s-%s-%s' % (
                self.plan.compatibility.source.name, step.name, src_srv_id[:8])
            dst_img_id = self._stream_transfer_image(
                kind='server_snapshot',
                source_ref_id=src_srv_id,
                src_img_id=snap_img_id,
                dst_img_name=dst_img_name,
                disk_format=disk_fmt,
                properties=clean_props,
            )
            self.state.record_id(
                'image', 'srv-snap:%s' % src_srv_id, dst_img_id)
        finally:
            if created_temp_snap:
                try:
                    self.src_admin.image.delete_image(
                        snap_img_id, ignore_missing=True)
                except Exception:
                    pass

    def _step_transfer_volume(self, step: planner.MigrationStep) -> None:
        src_vol_id = str(step.source_id)
        if self.state.mapped_id('volume', src_vol_id):
            return

        vol_res = self._unit_by_id[src_vol_id]
        vol_size = int(vol_res.details.get('size') or 1)
        is_root = bool(step.params.get('is_root'))

        vresp = self._src_conn.block_storage.get('/volumes/%s' % src_vol_id)
        if vresp.status_code >= 300:
            vresp = self.src_admin.block_storage.get(
                '/volumes/%s' % src_vol_id)
        vjson = _json_of(vresp).get('volume', {})
        vol_status = str(vjson.get('status') or vol_res.status or '')
        vol_size = int(vjson.get('size') or vol_size)

        stage_img_name = 'omt-volstage-%s' % src_vol_id[:12]
        snap_id = None
        tmp_vol_id = None
        stage_img_id = None

        try:
            if vol_status.lower() == 'available':
                upload_vol_id = src_vol_id
            else:
                # Attached volume: Cinder >= 3.66 snapshot -> temp vol -> img.
                snap_name = 'omt-snap-%s' % src_vol_id[:12]
                s_kw = {}
                if self.plan.compatibility.source.\
                        supports_online_volume_snapshot:
                    s_kw['microversion'] = '3.66'
                s_resp = self._src_conn.block_storage.post(
                    '/snapshots',
                    json={'snapshot': {'volume_id': src_vol_id,
                                       'name': snap_name,
                                       'force': True}},
                    **s_kw,
                )
                if s_resp.status_code >= 300:
                    raise MigrationError(
                        'Failed to snapshot attached volume %s: %s'
                        % (src_vol_id, s_resp.text[:250]))
                snap_id = str(_json_of(s_resp)['snapshot']['id'])
                self._wait_cinder_status(
                    self._src_conn, '/snapshots/%s' % snap_id, 'snapshot',
                    'available')

                tv_resp = self._src_conn.block_storage.post(
                    '/volumes',
                    json={'volume': {'snapshot_id': snap_id,
                                     'name': 'omt-tmp-%s' % src_vol_id[:12],
                                     'size': vol_size}},
                )
                if tv_resp.status_code >= 300:
                    raise MigrationError(
                        'Failed to create temp volume from snapshot %s: %s'
                        % (snap_id, tv_resp.text[:250]))
                tmp_vol_id = str(_json_of(tv_resp)['volume']['id'])
                self._wait_cinder_status(
                    self._src_conn, '/volumes/%s' % tmp_vol_id, 'volume',
                    'available')
                upload_vol_id = tmp_vol_id

            up_resp = self._src_conn.block_storage.post(
                '/volumes/%s/action' % upload_vol_id,
                json={'os-volume_upload_image': {
                    'image_name': stage_img_name,
                    'disk_format': 'qcow2',
                    'container_format': 'bare',
                    'force': False,
                }},
            )
            if up_resp.status_code >= 300:
                raise MigrationError(
                    'Failed uploading volume %s to Glance: %s'
                    % (upload_vol_id, up_resp.text[:250]))
            up_body = _json_of(up_resp)
            stage_img_id = str(
                (up_body.get('os-volume_upload_image') or up_body)
                .get('image_id') or '')
            if not stage_img_id:
                stage_img_id = self._find_image_id_by_name(
                    self.src_admin, stage_img_name)
            if not stage_img_id:
                raise MigrationError(
                    'Missing Glance staging image ID for volume %s'
                    % src_vol_id)

            self._wait_glance_image(self.src_admin, stage_img_id)

            raw_meta = (vjson.get('volume_image_metadata')
                        or vol_res.details.get('volume_image_metadata') or {})
            props: dict[str, str] = {}
            if is_root and raw_meta:
                props, notes = compatibility.transform_image_properties(
                    raw_meta,
                    self.plan.compatibility.source,
                    self.plan.compatibility.target,
                )
                for note in notes:
                    self.state.record_treatment(
                        'Root volume %s: %s' % (step.name, note))

            dst_stage_name = 'omt-dst-vol-%s-%s' % (
                self.plan.compatibility.source.name, src_vol_id[:8])
            dst_img_id = self._stream_transfer_image(
                kind='volume',
                source_ref_id=src_vol_id,
                src_img_id=stage_img_id,
                dst_img_name=dst_stage_name,
                disk_format='qcow2',
                properties=props,
            )

            vol_name = vol_res.name or (
                '%s-root' % step.name if is_root else 'vol-%s' % src_vol_id[:8]
            )
            existing_vols = {
                v['name']: v for v in _json_of(
                    self._dst_conn.block_storage.get('/volumes/detail'),
                ).get('volumes', []) if v.get('name')
            }
            if vol_name in existing_vols:
                dst_vol_id = str(existing_vols[vol_name]['id'])
            else:
                v_create: dict[str, Any] = {
                    'name': vol_name,
                    'size': vol_size,
                    'imageRef': dst_img_id,
                }
                if vol_res.details.get('description'):
                    v_create['description'] = vol_res.details['description']
                cv_resp = post_with_field_fallback(
                    self._dst_conn.block_storage, '/volumes', 'volume',
                    v_create, 'volume', vol_name, self.state)
                dst_vol_id = str(cv_resp['volume']['id'])

            self._wait_cinder_status(
                self._dst_conn, '/volumes/%s' % dst_vol_id, 'volume',
                'available')
            self.state.record_id('volume', src_vol_id, dst_vol_id)

            # Remove temporary Glance staging image on target once volume is
            # materialized in Cinder.
            try:
                self._dst_conn.image.delete_image(
                    dst_img_id, ignore_missing=True)
            except Exception:
                pass
        finally:
            if stage_img_id:
                try:
                    self.src_admin.image.delete_image(
                        stage_img_id, ignore_missing=True)
                except Exception:
                    pass
            if tmp_vol_id:
                try:
                    self._wait_cinder_status(
                        self._src_conn, '/volumes/%s' % tmp_vol_id, 'volume',
                        'available', max_wait=120.0)
                    self._src_conn.block_storage.delete(
                        '/volumes/%s' % tmp_vol_id)
                except Exception:
                    pass
            if snap_id:
                # Wait briefly for tmp volume deletion before deleting snap.
                for _ in range(15):
                    dr = self._src_conn.block_storage.delete(
                        '/snapshots/%s' % snap_id)
                    if dr.status_code < 300 or dr.status_code == 404:
                        break
                    time.sleep(2)

    def _step_boot_server(self, step: planner.MigrationStep) -> None:
        src_srv_id = str(step.source_id)
        srv_res = self._unit_by_id[src_srv_id]
        existing_srvs = {
            s['name']: s for s in _json_of(
                self._dst_conn.compute.get('/servers/detail'),
            ).get('servers', [])
        }
        if step.name in existing_srvs:
            cur_st = str(
                existing_srvs[step.name].get('status') or '').upper()
            if cur_st == 'ACTIVE':
                dst_srv_id = str(existing_srvs[step.name]['id'])
                self.state.record_id('server', src_srv_id, dst_srv_id)
                self.state.mark_cutover_end()
                return
            if cur_st == 'ERROR':
                err_id = str(existing_srvs[step.name]['id'])
                LOG.info(
                    'Deleting prior ERROR server %s (%s) before retry',
                    step.name, err_id)
                self._dst_conn.compute.delete('/servers/%s' % err_id)
                deadline = time.time() + 120.0
                while time.time() < deadline:
                    chk = self._dst_conn.compute.get('/servers/%s' % err_id)
                    if chk.status_code == 404:
                        break
                    time.sleep(self.poll_interval)

        # Locate mapped compute port(s) for this server.
        dst_ports = []
        for pt in self.plan.unit.by_kind('port'):
            if (pt.details.get('device_id') == src_srv_id
                    and str(pt.details.get('device_owner') or '')
                    .startswith('compute')):
                mp = self.state.mapped_id('port', pt.id)
                if mp:
                    dst_ports.append({'port': mp})
        if not dst_ports:
            raise MigrationError(
                'No mapped target Neutron port found for server %r'
                % step.name)

        flv_ref = srv_res.details.get('flavor') or {}
        flv_key = str(
            flv_ref.get('id') or flv_ref.get('original_name') or ''
        ) if isinstance(flv_ref, dict) else ''
        dst_flv_id = self.state.mapped_id('flavor', flv_key)
        if not dst_flv_id:
            raise MigrationError(
                'No mapped target flavor for server %r' % step.name)

        body: dict[str, Any] = {
            'name': step.name,
            'flavorRef': dst_flv_id,
            'networks': dst_ports,
        }
        kname = srv_res.details.get('key_name')
        if kname and self.state.mapped_id('keypair', str(kname)):
            body['key_name'] = str(kname)
        if srv_res.details.get('metadata'):
            body['metadata'] = srv_res.details['metadata']

        # Read user_data via compute microversion 2.3 if available.
        try:
            ud_resp = self.src_admin.compute.get(
                '/servers/%s' % src_srv_id, microversion='2.3')
            if ud_resp.status_code < 300:
                s_obj = _json_of(ud_resp).get('server', {})
                ud = (s_obj.get('OS-EXT-SRV-ATTR:user_data')
                      or s_obj.get('user_data'))
                if ud:
                    body['user_data'] = ud
        except Exception:
            pass

        if step.params.get('boot_from_volume'):
            src_root_vol = step.params.get('root_volume_id')
            dst_root_vol = self.state.mapped_id('volume', src_root_vol)
            if not dst_root_vol:
                raise MigrationError(
                    'Missing target root volume for BFV server %r' % step.name)
            self._wait_cinder_status(
                self._dst_conn, '/volumes/%s' % dst_root_vol, 'volume',
                'available')
            body['block_device_mapping_v2'] = [{
                'uuid': dst_root_vol,
                'source_type': 'volume',
                'destination_type': 'volume',
                'boot_index': 0,
                'delete_on_termination': False,
            }]
        else:
            dst_img_id = self.state.mapped_id(
                'image', 'srv-snap:%s' % src_srv_id)
            if not dst_img_id:
                raise MigrationError(
                    'Missing transferred snapshot image for server %r'
                    % step.name)
            body['imageRef'] = dst_img_id

        # Scheduler hints for server group membership.
        req_json: dict[str, Any] = {'server': body}
        for sgp in self.plan.unit.by_kind('server_group'):
            members = (sgp.details.get('member_ids')
                       or sgp.details.get('members') or ())
            if src_srv_id in members:
                dst_sgp = self.state.mapped_id('server_group', sgp.id)
                if dst_sgp:
                    req_json['os:scheduler_hints'] = {'group': dst_sgp}
                break

        b_resp = self._dst_conn.compute.post('/servers', json=req_json)
        if b_resp.status_code >= 300:
            raise MigrationError(
                'Server create rejected for %r (HTTP %d): %s'
                % (step.name, b_resp.status_code, b_resp.text[:300]))
        dst_srv_id = str(_json_of(b_resp)['server']['id'])
        self._wait_compute_server(self._dst_conn, dst_srv_id, 'ACTIVE')
        self.state.record_id('server', src_srv_id, dst_srv_id)

        # Attach non-root data volumes.
        for src_dvol_id in step.params.get('data_volume_ids') or ():
            dst_dvol_id = self.state.mapped_id('volume', src_dvol_id)
            if not dst_dvol_id:
                continue
            att_resp = self._dst_conn.compute.post(
                '/servers/%s/os-volume_attachments' % dst_srv_id,
                json={'volumeAttachment': {'volumeId': dst_dvol_id}},
            )
            if att_resp.status_code >= 300:
                raise MigrationError(
                    'Failed attaching volume %s to server %s: %s'
                    % (dst_dvol_id, dst_srv_id, att_resp.text[:250]))
            self._wait_cinder_status(
                self._dst_conn, '/volumes/%s' % dst_dvol_id, 'volume',
                'in-use')

        self.state.mark_cutover_end()

    def _step_ensure_floating_ip(self, step: planner.MigrationStep) -> None:
        src_fip_id = str(step.source_id)
        dst_port_id = self.state.mapped_id('port', step.params.get('port_id'))
        dst_ext_id = step.params.get('dst_external_network_id')
        if not dst_ext_id:
            LOG.warning('No target external network available for FIP %s',
                        step.name)
            return

        existing_fips = _json_of(
            self._dst_conn.network.get(
                '/floatingips', params={'project_id': self._dst_project_id}),
        ).get('floatingips', [])
        if dst_port_id:
            for f in existing_fips:
                if f.get('port_id') == dst_port_id:
                    self.state.record_id('floating_ip', src_fip_id, f['id'])
                    self.state.floating_ips[step.name] = str(
                        f.get('floating_ip_address') or '')
                    return

        body: dict[str, Any] = {'floating_network_id': dst_ext_id}
        if dst_port_id:
            body['port_id'] = dst_port_id
        created = post_with_field_fallback(
            self._dst_conn.network, '/floatingips', 'floatingip', body,
            'floating_ip', step.name, self.state)
        fip_obj = created['floatingip']
        self.state.record_id('floating_ip', src_fip_id, fip_obj['id'])
        self.state.floating_ips[step.name] = str(
            fip_obj.get('floating_ip_address') or '')

    def _step_live_migrate_server(self, step: planner.MigrationStep) -> None:
        src_srv_id = str(step.source_id)
        self.state.mark_cutover_start()
        resp = self.src_admin.compute.post(
            '/servers/%s/action' % src_srv_id,
            json={'os-migrateLive': {'host': None,
                                     'block_migration': 'auto'}},
            microversion='2.25',
        )
        if resp.status_code >= 300:
            raise MigrationError(
                'Live migration failed for %r (HTTP %d): %s'
                % (step.name, resp.status_code, resp.text[:300]))
        self._wait_compute_server(self.src_admin, src_srv_id, 'ACTIVE')
        self.state.record_id('server', src_srv_id, src_srv_id)
        self.state.mark_cutover_end()

    # -- streaming image transfer & wait helpers ---------------------------

    def _stream_transfer_image(
        self,
        kind: str,
        source_ref_id: str,
        src_img_id: str,
        dst_img_name: str,
        disk_format: str,
        properties: dict[str, str],
    ) -> str:
        existing_id = self._find_image_id_by_name(self._dst_conn, dst_img_name)
        if existing_id:
            return existing_id

        t0 = time.time()
        local_file = os.path.join(self.work_dir, '%s.img' % src_img_id)
        md5_hash = hashlib.md5()
        sha_hash = hashlib.sha256()
        total_bytes = 0

        dl = self.src_admin.image.download_image(src_img_id, stream=True)
        with open(local_file, 'wb') as fh:
            if isinstance(dl, (bytes, bytearray)):
                fh.write(dl)
                md5_hash.update(dl)
                sha_hash.update(dl)
                total_bytes = len(dl)
            elif hasattr(dl, 'iter_content'):
                for chunk in dl.iter_content(chunk_size=4 * 1024 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    md5_hash.update(chunk)
                    sha_hash.update(chunk)
                    total_bytes += len(chunk)
            else:
                data = dl.read() if hasattr(dl, 'read') else bytes(dl)
                fh.write(data)
                md5_hash.update(data)
                sha_hash.update(data)
                total_bytes = len(data)

        try:
            dst_img = self._dst_conn.image.create_image(
                name=dst_img_name,
                filename=local_file,
                disk_format=disk_format,
                container_format='bare',
                visibility='private',
                allow_duplicates=True,
                meta=properties,
                wait=True,
                timeout=int(self.timeout_seconds),
            )
            dst_img_id = str(relations.attr(dst_img, 'id'))
            self._wait_glance_image(self._dst_conn, dst_img_id)
        finally:
            if os.path.exists(local_file):
                os.remove(local_file)

        elapsed = round(time.time() - t0, 3)
        self.state.transfers.append(state.TransferArtifact(
            kind=kind,
            source_id=source_ref_id,
            target_image_id=dst_img_id,
            bytes_transferred=total_bytes,
            md5=md5_hash.hexdigest(),
            sha256=sha_hash.hexdigest(),
            duration_seconds=elapsed,
        ))
        self.state.save()
        return dst_img_id

    def _find_image_id_by_name(self, conn: Any, name: str) -> str | None:
        try:
            for img in conn.image.images(name=name):
                if relations.attr(img, 'name') == name:
                    return str(relations.attr(img, 'id'))
        except Exception:
            pass
        return None

    def _wait_glance_image(self, conn: Any, image_id: str) -> Any:
        deadline = time.time() + self.timeout_seconds
        while time.time() < deadline:
            img = conn.image.get_image(image_id)
            st = str(relations.attr(img, 'status') or '').lower()
            if st == 'active':
                return img
            if st in ('killed', 'deleted', 'deactivated'):
                raise MigrationError(
                    'Glance image %s entered %s state' % (image_id, st))
            time.sleep(self.poll_interval)
        raise MigrationError(
            'Timed out waiting for Glance image %s active' % image_id)

    def _wait_cinder_status(
        self,
        conn: Any,
        path: str,
        key: str,
        wanted: str,
        max_wait: float | None = None,
    ) -> dict[str, Any]:
        deadline = time.time() + (max_wait or self.timeout_seconds)
        while time.time() < deadline:
            resp = conn.block_storage.get(path)
            if resp.status_code < 300:
                obj = _json_of(resp).get(key, {})
                st = str(obj.get('status') or '').lower()
                if st == wanted.lower():
                    return obj
                if st in ('error', 'error_deleting'):
                    raise MigrationError(
                        'Cinder %s %s failed with status %s'
                        % (key, path, st))
            time.sleep(self.poll_interval)
        raise MigrationError(
            'Timed out waiting for Cinder %s -> %s' % (path, wanted))

    def _wait_compute_server(
        self,
        conn: Any,
        server_id: str,
        wanted: str,
    ) -> dict[str, Any]:
        deadline = time.time() + self.timeout_seconds
        while time.time() < deadline:
            resp = conn.compute.get('/servers/%s' % server_id)
            if resp.status_code < 300:
                srv = _json_of(resp).get('server', {})
                st = str(srv.get('status') or '').upper()
                if st == wanted.upper():
                    return srv
                if st == 'ERROR':
                    fault = (srv.get('fault') or {}).get(
                        'message', 'unknown fault')
                    raise MigrationError(
                        'Server %s entered ERROR state: %s'
                        % (server_id, str(fault)[:300]))
            time.sleep(self.poll_interval)
        raise MigrationError(
            'Timed out waiting for server %s -> %s' % (server_id, wanted))

    def _start_source_server_best_effort(self, server_id: str) -> None:
        try:
            self.src_admin.compute.post(
                '/servers/%s/action' % server_id, json={'os-start': None})
        except Exception as exc:
            LOG.warning('Could not restart source server %s: %s',
                        server_id, exc)
