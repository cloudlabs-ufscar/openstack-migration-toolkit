# Design Notes — `openstack-migration-toolkit`

## 1. Core Engineering Decisions

### D1 — Pure Data Model Between Discovery, Planning, and Execution
`recon.py` is the only discovery layer that touches `openstacksdk`. Every
discovered object is converted into a frozen `Resource` carrying both its
graph `links` and a plain JSON-safe `details` dictionary (`compare=False,
hash=False`). Downstream modules (`grouping.py`, `graph.py`,
`compatibility.py`, `planner.py`, `console.py`) are pure functions over
immutable data and are unit-tested in milliseconds without a live cloud.

### D2 — Minimal-Downtime `warm` Pre-Staging Without Proprietary Hooks
True cross-cluster live migration (`virDomainMigrate3`) requires stretched L2
segments, shared or live-mirrored block storage, and forward-only QEMU/CPU
compatibility across clusters — infrastructure that independent OpenStack
deployments rarely share. By separating **control-plane topology pre-staging**
(projects, users, flavors, keypairs, two-pass security groups, networks,
subnets, routers, and MAC/IP-preserved Neutron ports) from **final block
cutover**, `warm` mode eliminates control-plane provisioning latency from the
VM outage window while using 100% public OpenStack APIs.

### D3 — Port-First Fixed-IP and MAC Preservation
Ubuntu guests configured by `cloud-init` / `netplan` match their primary NIC
by `macaddress`. Booting a migrated disk on a newly generated MAC leaves the
guest unroutable inside the new cloud. `migrator.py` pre-creates each server's
Neutron port under project-scoped admin privileges with the exact source
`mac_address` and `fixed_ips`, then boots the server with `networks: [{"port":
dst_port_id}]`.

### D4 — Two-Pass Security Group Replication
Security group rules frequently reference `remote_group_id` (for example,
database port `5432` open to members of `app-sg` itself). Creating rules inline
with group creation fails or points at stale source UUIDs. The planner emits a
two-pass sequence: `ensure_security_group` (mapping `default` and clearing
auto-created egress rules on fresh groups) followed by
`sync_security_group_rules` using `state.id_map['security_group']`.

### D5 — Resumable Idempotency via `MigrationStateMachine`
Every step checks both `state.id_map` and existing resources in the destination
project (matching networks/subnets/routers/flavors/volumes by name and compute
ports by `mac_address`) before issuing `POST` calls. Interrupted runs resume
cleanly from `--state-file` without duplicating resources.

### D6 — Layered Schema-Drift Resilience
Cross-version migrations combine **proactive treatments** (from empirical rules
in `compatibility.py`) with **reactive REST field fallback**
(`migrator.post_with_field_fallback`). If an unforeseen site extension or API
microversion rejects an attribute with HTTP 400/403, the offending key is
parsed from the error response, dropped, audited in `applied_treatments`, and
retried automatically.
