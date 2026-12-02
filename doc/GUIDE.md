# Building `openstack-migration-toolkit`: An Educational & Technical Guide

This document explains the complete engineering story behind
`openstack-migration-toolkit` — why it exists, how it was built step by step,
how every internal layer works, the architectural decisions and trade-offs made
along the way, how to operate and extend it, and how it was validated on real
multi-version KVM OpenStack clusters in Magalu Cloud.

It is written both as an onboarding manual for **CloudLabs (UFSCar)** members
joining the migration research front and as a reference for operators migrating
workloads across OpenStack deployments.

---

## Table of Contents

1. [Problem Statement & Research Context](#1-problem-statement--research-context)
2. [How the Tool Was Built: Milestone by Milestone](#2-how-the-tool-was-built-milestone-by-milestone)
3. [How It Works Under the Hood](#3-how-it-works-under-the-hood)
4. [Key Architectural Decisions & Trade-Offs](#4-key-architectural-decisions--trade-offs)
5. [How to Use the Toolkit](#5-how-to-use-the-toolkit)
6. [How to Extend the Toolkit](#6-how-to-extend-the-toolkit)
7. [Testing & Live Validation on Magalu Cloud](#7-testing--live-validation-on-magalu-cloud)
8. [Lessons Learned & Path Toward Zero-Downtime Live Migration](#8-lessons-learned--path-toward-zero-downtime-live-migration)

---

## 1. Problem Statement & Research Context

### 1.1 Why "Migrating a VM" Is the Wrong Abstraction

In OpenStack, a running virtual machine is never an isolated object. A real
workload is a **connected system of API resources** spanning at least five
services:

- **Keystone (Identity)**: the owning project (tenant), users, and role
  assignments;
- **Neutron (Networking)**: tenant networks, subnets, routers connected to an
  external provider network, security groups (often containing rules that
  reference the group itself), Neutron ports holding fixed IPs and MAC
  addresses, and public Floating IPs;
- **Glance (Image)**: base operating system images and virtual hardware
  properties (`hw_machine_type`, `hw_firmware_type`, `hw_disk_bus`,
  `os_secure_boot`);
- **Cinder (Block Storage)**: persistent data volumes and boot-from-volume
  (`BFV`) root disks;
- **Nova (Compute)**: instances, flavors (CPU, RAM, disk, and hardware `extra
  specs`), SSH keypairs, and placement server groups.

Moving a server disk alone produces a broken workload: without its MAC address,
modern Linux guests using `cloud-init` and `netplan` fail to match their NIC
and never configure networking; without its fixed IP and security group rules,
peer tiers (such as a web server talking to a PostgreSQL volume-backed VM on
TCP/5432) lose connectivity; without its attached Cinder volumes, application
state is left behind.

### 1.2 Why OpenStack Has No Native Cross-Cluster Migration

`nova live-migration` works inside a **single** OpenStack cluster because every
compute host shares one Keystone, one Nova database, one Neutron control plane,
and typically one Ceph RBD pool and L2 domain. Across **two independent
OpenStack clusters**, none of those assumptions hold:

| Structural Gap | Intra-Cluster (`nova live-migration`) | Cross-Cluster (Independent Clouds) |
|---|---|---|
| **Authentication** | Single Keystone token valid everywhere | Distinct Keystones, project UUIDs, and user UUIDs |
| **Network State** | Neutron rebinds existing port (`migrating_to`) | Networks, subnets, routers, SGs, and ports must be recreated |
| **Storage** | Shared Ceph RBD or libvirt block copy | Independent Cinder/Glance backends; explicit block transfer required |
| **Version Skew** | Narrow rolling-upgrade window (`OLDEST_SUPPORTED_SERVICE_VERSION`) | Source may run Ubuntu 22.04 + Yoga while target runs Ubuntu 24.04 + 2026.1 |

### 1.3 Unifying Prior CloudLabs Research

Before `openstack-migration-toolkit`, CloudLabs built two foundational pieces:

1. **`openstack-migration-mapper`**: A read-only discovery tool that proved
   OpenStack's public REST APIs already store foreign-key references between
   resources (`port -> network/subnet/server/security_group`, `volume ->
   server`, `server -> image`, `router -> external_network`). By computing
   connected components over those links — while excluding infrastructure
   projects like `admin` and `service` — it automatically discovers
   application-level **migration units**, even when a single Keystone project
   hosts multiple unrelated applications.
2. **`openstack-versions-compatibility`**: An empirical test campaign on real
   KVM hypervisors across Ubuntu `22.04` (QEMU 6.2), `24.04` (QEMU 8.2.2), and
   `26.04` (QEMU 10.2.1) and OpenStack `Yoga` (`2022.1`), `2024.1`, and
   `2026.1` (`ML2/OVS` and `ML2/OVN`). It cataloged what moves cleanly, what
   breaks (such as `rxtx_factor` removal at compute microversion `>= 2.102`,
   newer `hw:*` flavor extra specs on older targets, `VXLAN` MTU `1450`
   rejected by `OVN/Geneve` MTU `1442`, Ubuntu-specific `pc-i440fx-noble`
   machine types crashing older QEMU, plain UEFI AppArmor failures on `26.04`,
   and Cinder refusing direct Glance uploads of `in-use` volumes), and what
   changes silently inside the guest.

`openstack-migration-toolkit` combines both fronts into a single OpenStack-style
Python CLI that **discovers** units, **checks and treats** cross-version
incompatibilities, **plans** dependency-ordered waves, **migrates** workloads
with minimal cutover downtime (`warm` pre-staging), and **verifies** the result.

---

## 2. How the Tool Was Built: Milestone by Milestone

Rather than writing a monolithic script, the project was developed in
self-contained milestones on `main`, each verified with OpenStack's `hacking`
linter (`flake8` at 79 columns max, Apache-2.0 headers, strict import grouping)
and parallel `stestr` unit tests before committing:

```mermaid
flowchart TD
    M1["Milestone 1 (40be7c8)<br/>OpenStack Scaffold, oslo.config/log,<br/>Multi-Cloud Auth & Frozen Models"] --> M2["Milestone 2 (b5d9f8c)<br/>Recon Catalog, Relations, Graph,<br/>Wave DAG & Connectivity Grouping"]
    M2 --> M3["Milestone 3 (a012c15)<br/>Live Cloud Fingerprinting &<br/>Cross-Version Compatibility Engine"]
    M3 --> M4["Milestone 4 (75d9da4)<br/>Warm/Cold/Live Planner, State Machine,<br/>Streaming Migrator & Verifier"]
    M4 --> M5["Milestone 5 (77105fa)<br/>Interactive Shell, Subcommands<br/>(recon/check/plan/migrate/verify) & Docs"]
    M5 --> M6["Milestones 6-7 (a0515da..37cafa3)<br/>Live Magalu Cloud Validation,<br/>Resume Hardening & Lab Harness"]
```

### Milestone 1 — OpenStack Project Scaffold & Core Models (`40be7c8`)
- Established the OpenStack repository structure: `pyproject.toml`,
  `requirements.txt`, `test-requirements.txt`, `tox.ini` (`pep8` + `py3`),
  `.stestr.conf`, `HACKING.rst`, and `LICENSE` (Apache-2.0).
- Configured `oslo.config` and `oslo.log` in `config.py`, forcing
  `use_stderr=True` so diagnostic logs never corrupt `stdout` when piping JSON,
  Graphviz DOT, or Mermaid output.
- Built `connection.py` to create source and target `openstacksdk` connections
  from `clouds.yaml` (`--source-cloud`, `--target-cloud`, `--os-cloud`) or
  environment variables (`OS_*`, `SOURCE_OS_*`, `TARGET_OS_*`).
- Designed immutable `@dataclasses.dataclass(frozen=True)` models in
  `models.py` (`Resource`, `MigrationUnit`, `ScanError`, `Inventory`). Crucially,
  `Resource` gained a `details` dictionary (`compare=False, hash=False,
  repr=False`) so downstream compatibility and planning layers can read raw
  resource attributes (CIDRs, MTUs, MACs, flavor refs, volume attachments)
  without losing hashability or touching the network.

### Milestone 2 — Recon, Graph, Wave DAG & Unit Grouping (`b5d9f8c`)
- Ported and expanded `migration-mapper`'s declarative `RESOURCE_CATALOG`
  (`catalog.py`) covering 14 resource types across 6 OpenStack services, plus
  bidirectional link extractors (`relations.py`) so boot-from-volume servers and
  server groups connect cleanly from both ends.
- Implemented `graph.py` with `build_graph()`, `connected_components()`,
  intra-unit `provisioning_order()` (ensuring security groups, networks,
  subnets, routers, and ports are created before servers and floating IPs), and
  cross-unit `unit_dependency_waves()` (scheduling provider units in earlier
  waves when another unit references their resources).
- Updated `grouping.py` so system-owned resources (`admin`, `service`) still
  never bridge unrelated tenant workloads into one giant component, while
  preserving them in `Inventory.shared_resources` so the planner can resolve
  public images and external gateway networks by name.

### Milestone 3 — Cross-Version Compatibility Engine (`a012c15`)
- Created `compatibility.py` with `ReleaseConstraint` tables from `ussuri`
  through `2026.2` and `inspect_cloud()`, which probes live clouds using only
  standard OpenStack endpoints:
  - Queries `GET /` on Compute, Block Storage, and Image to determine supported
    microversion ranges and infer the OpenStack release (`2.90 -> yoga`, `2.96
    -> 2024.1`, `2.100 -> 2025.1`, `2.103 -> 2026.1`);
  - Queries `/os-hypervisors/detail` and decodes Nova's integer
    `hypervisor_version` (`major * 1_000_000 + minor * 1_000 + patch`, e.g.,
    `6002000 -> QEMU 6.2.0 -> Ubuntu 22.04`, `8002002 -> QEMU 8.2.2 -> Ubuntu
    24.04`, `10002001 -> QEMU 10.2.1 -> Ubuntu 26.04`);
  - Queries `/v2.0/agents` and `/v2.0/networks` to detect `ML2/OVS` (`vxlan`,
    MTU `1450`), `ML2/OVN` (`geneve`, max MTU `1442`), or `ML2/LinuxBridge`.
- Implemented rule evaluation (`evaluate_compatibility()`) classifying findings
  into `BLOCKER`, `TREATMENT`, `WARNING`, and `SILENT_CHANGE`, paired with pure
  payload sanitizers (`sanitize_flavor_spec`, `sanitize_network_spec`,
  `transform_image_properties`).

### Milestone 4 — Planner, State Machine, Migrator & Verifier (`75d9da4`)
- Built `state.py` (`MigrationStateMachine`) to track phase transitions, per-step
  ID mappings (`src_uuid -> dst_uuid`), block-transfer byte counts and
  MD5/SHA256 hashes, total runtime vs workload cutover downtime, and atomic JSON
  checkpoint files (`--state-file`).
- Built `planner.py` (`build_plan()`) to emit ordered `MigrationStep` sequences
  tailored to `warm`, `cold`, or `live` execution modes.
- Built `migrator.py` (`UnitMigrator`) to execute every step idempotently
  against real Keystone, Nova, Neutron, Cinder, and Glance APIs, including
  `post_with_field_fallback()` to automatically strip unexpected attributes on
  HTTP 400/403 schema mismatches.
- Built `verifier.py` (`verify_unit_migration()`) as an automated post-migration
  correctness oracle checking target project, networks, subnet CIDRs, routers,
  security group rule counts, exact port `MAC + fixed IP` preservation, volume
  sizes and `in-use` states, and `ACTIVE` server statuses.

### Milestone 5 — CLI Subcommands, Interactive Shell & Docs (`77105fa`)
- Wired `cli.py` to support both an interactive operator loop (extending
  `migration-mapper` with `c` check, `p` plan, `m` migrate, and `v` verify) and
  five scriptable subcommands (`recon`, `check`, `plan`, `migrate`, `verify`)
  with `--json` and `--output-file` support.

### Milestones 6 & 7 — Live MGC Validation & Hardening (`a0515da`..`37cafa3`)
- Deployed three real KVM OpenStack clouds (`Yoga/22.04 OVS`, `2026.1/24.04
  OVS`, `2026.1/24.04 OVN`) on Magalu Cloud via `tools/mgc-lab/`.
- Caught and fixed real-world edge cases that only surface against live clouds
  (detailed in [Section 8.1](#81-real-bugs-caught-only-by-live-cloud-testing)),
  locked each fix in with regression unit tests, recorded empirical results in
  `doc/LIVE_VALIDATION.md`, and tore down all cloud resources cleanly.

---

## 3. How It Works Under the Hood

### 3.1 End-to-End Pipeline

```mermaid
flowchart LR
    subgraph Discovery["1. Discovery (Read-Only)"]
        SDK_SRC["Source OpenStack API"] --> RECON["Reconciler<br/>(recon.py)"]
        RECON --> INV["Inventory &<br/>MigrationUnits"]
        INV --> WAVES["Graph & Wave DAG<br/>(graph.py)"]
    end

    subgraph Analysis["2. Compatibility & Planning (Pure)"]
        SDK_SRC --> PROF_S["Source CloudProfile"]
        SDK_DST["Target OpenStack API"] --> PROF_T["Target CloudProfile"]
        PROF_S --> COMPAT["Compatibility Engine<br/>(compatibility.py)"]
        PROF_T --> COMPAT
        WAVES --> PLAN["MigrationPlan<br/>(planner.py)"]
        COMPAT --> PLAN
    end

    subgraph Execution["3. Execution & Verification"]
        PLAN --> MIG["UnitMigrator + StateMachine<br/>(migrator.py / state.py)"]
        MIG --> SDK_DST
        SDK_DST --> VER["Verification Oracle<br/>(verifier.py)"]
    end
```

### 3.2 Connectivity Grouping Without Infrastructure Bridging

A naive grouping by `project_id` merges independent applications owned by the
same tenant. Conversely, a naive connected-components walk over *every* resource
in the cloud collapses the entire cloud into a single component because every
tenant router links to the `external` network and every VM links to public base
images (`ubuntu-jammy`).

`grouping.build_units()` solves both problems in four steps:

1. Identify projects matching `--system-projects` (default `admin,service`).
2. Separate system-owned resources into `Inventory.shared_resources` and exclude
   them from graph nodes. Links from tenant resources to `external` or public
   images become `ExternalRef` entries on the unit graph rather than bridging
   edges between tenants.
3. Run deterministic depth-first connected components over all remaining
   resources.
4. Components with `>= 2` resources become numbered `MigrationUnit`s (naming
   siblings within one project `<project>`, `<project> #2`, ordered by size);
   single-node components (such as an unused `default` security group) are
   counted as `isolated_resources` rather than polluting the unit list.

### 3.3 Minimal-Downtime `warm` Pre-Staging vs `cold` Migration

In a traditional `cold` migration script, the operator stops the source VM first
and then spends time creating target projects, flavors, security groups,
networks, subnets, routers, ports, and volumes while the application is down.

`openstack-migration-toolkit` defaults to `--mode warm`, which reorders the plan
so every control-plane and network resource — **including unbound Neutron ports
holding the exact same fixed IP and MAC address** — is provisioned on the target
cluster *while the source VM continues serving live traffic*:

```mermaid
sequenceDiagram
    autonumber
    participant Src as Source Cluster
    participant OMT as migration-toolkit
    participant Dst as Target Cluster

    Note over Src,Dst: Warm Pre-Stage Window (Source VM stays ACTIVE — 0s user impact)
    OMT->>Src: Recon unit + inspect CloudProfile
    OMT->>Dst: Ensure Keystone project & owner roles
    OMT->>Dst: Create sanitized flavors & replicate SSH keypairs
    OMT->>Dst: Two-pass Security Groups + remapped rules
    OMT->>Dst: Create Networks (MTU-adapted), Subnets, Routers + interfaces
    OMT->>Dst: Pre-create unbound Ports with identical Fixed IP & MAC
    OMT->>Dst: Transfer any unattached Cinder volumes

    Note over Src,Dst: Cutover Window (Workload downtime measured from here)
    OMT->>Src: Stop source VM (wait SHUTOFF)
    OMT->>Src: Snapshot root disk & in-use volumes (Cinder >= 3.66)
    OMT->>Dst: Stream image blocks (MD5/SHA256) + apply hw_*/os_* treatments
    OMT->>Dst: Boot server onto pre-created Port + attach volumes
    Note over Dst: Server reaches ACTIVE (Cutover timer stops)
    OMT->>Dst: Associate Floating IP & run Verification Oracle
```

### 3.4 Cross-Version Compatibility Treatments in Detail

Every rule in `compatibility.py` maps directly to a failure mode proven in
`openstack-versions-compatibility`:

1. **Compute Microversion & `rxtx_factor` (`API_MICROVERSION_NEGOTIATION`)**:
   OpenStack 2026.1 (`compute >= 2.102`) removed `rxtx_factor` and
   `OS-FLV-DISABLED:disabled` from the flavor creation schema, returning `HTTP
   400 ('rxtx_factor' was unexpected)`. The toolkit negotiates
   `min(src_max_mv, dst_max_mv)` for reads and caps flavor creation at `<=
   2.101` while stripping `rxtx_factor` when targeting `>= 2.102`.
2. **Release-Gated Flavor Extra Specs (`FLAVOR_UNSUPPORTED_EXTRA_SPECS`)**:
   Nova strictly validates the `hw:*` namespace. Moving a workload from `2026.1`
   back to `2024.1` or `Yoga` fails if the flavor carries `hw:sound_model` or
   `hw:usb_model` (`2026.1+`), or `hw:viommu_model`, `hw:locked_memory`,
   `hw:ephemeral_encryption`, and `hw:virtio_packed_ring` (`2024.1+`).
   `sanitize_flavor_spec()` compares each key against `EXTRA_SPEC_MIN_RANK` and
   drops unsupported specs while preserving portable `hw:*`, `quota:*`, and
   `trait:*` keys.
3. **Encapsulation & MTU Adaptation (`NETWORK_MTU_ENCAPSULATION`)**:
   `ML2/OVS` with VXLAN gives tenant networks `mtu: 1450` (50-byte overhead).
   `ML2/OVN` uses Geneve (58-byte overhead, maximum `mtu: 1442`). Replaying an
   exported `mtu: 1450` network onto an OVN cloud fails with `Requested MTU is
   too big, maximum is 1442`. `sanitize_network_spec()` strips deployment-local
   `provider:*` attributes and omits/caps `mtu` whenever encapsulation changes
   or `src_mtu > dst_max_mtu`.
4. **Virtual Chipset Machine Types (`MACHINE_TYPE_ROLLBACK_NORMALIZE` vs
   `PINNED_MACHINE_TYPE_UNSUPPORTED`)**:
   Ubuntu 22.04 resolves `pc` to `pc-i440fx-6.2`, Ubuntu 24.04 resolves `pc` to
   the Ubuntu-only `pc-i440fx-noble`, and Ubuntu 26.04 resolves `pc` to
   `pc-i440fx-10.2`. If an image carries `hw_machine_type=pc-i440fx-noble` to an
   Ubuntu 22.04 cloud, Nova accepts `server create` at the API and then crashes
   asynchronously on `nova-compute` (`Exceeded maximum number of retries`).
   - Under `--machine-type-policy=auto` (default), `transform_image_properties()`
     detects that target QEMU `6.2.0` does not support `pc-i440fx-noble` and
     normalizes it to the portable alias `pc` (or `q35`).
   - Under `--machine-type-policy=pin`, `evaluate_compatibility()` raises a
     `BLOCKER` during `PREFLIGHT` before a single byte is transferred.
5. **Plain UEFI on Ubuntu 26.04 (`UEFI_ON_UBUNTU_2604_SECURE_BOOT`)**:
   On Ubuntu 26.04 (`QEMU >= 10.2`), firmware descriptor sorting picks
   `OVMF.amdsev.fd` for plain UEFI guests, which `virt-aa-helper` AppArmor
   blocks. Under `--uefi-2604-policy=require-secure-boot`, the toolkit injects
   `os_secure_boot=required` (selecting `OVMF_CODE_4M.ms.fd`) so UEFI guests
   boot cleanly.
6. **Attached `in-use` Volumes & Boot-From-Volume (`ATTACHED_VOLUME_SNAPSHOT_366`
   & `BFV_METADATA_CARRYOVER`)**:
   Cinder rejects `os-volume_upload_image` on `in-use` volumes (`status must be
   available`). `UnitMigrator._step_transfer_volume()` snapshots the attached
   volume using Block Storage microversion `3.66`, creates a temporary
   `available` volume from that snapshot, uploads it to Glance, streams it to
   the target, creates the destination volume, and cleans up all temporary
   source artifacts in a `finally` block. For BFV root volumes, it also copies
   `hw_*`/`os_*` properties from `volume_image_metadata` so guest firmware/bus
   settings are never lost.

---

## 4. Key Architectural Decisions & Trade-Offs

| ID | Decision | Rationale & Trade-Off |
|---|---|---|
| **D1** | **Pure functional core, thin SDK shell** | `recon.py` and `migrator.py` are the only modules that issue network calls. `grouping.py`, `graph.py`, `compatibility.py`, `planner.py`, and `console.py` operate on frozen dataclasses, allowing 34 unit tests to execute in `~0.18s` with zero mocks of HTTP internals. |
| **D2** | **100% Public OpenStack APIs (no DB or SSH required)** | Like `OS-Migrate`, the toolkit never touches MariaDB or requires root SSH onto hypervisors. Optional hypervisor-level facts (such as exact libvirt domain machine types for `pin` mode) can be supplied via `--source-hypervisor-machine-types` when desired. |
| **D3** | **Project-scoped admin connections on target** | Setting a custom `mac_address` on `POST /v2.0/ports` requires `admin` role in Neutron, while resources must belong to the tenant project. Granting `admin` on the destination project and calling `conn.connect_as_project(target_project)` satisfies both constraints cleanly. |
| **D4** | **Two-pass Security Group sync** | Creating all groups first (`ensure_security_group`), stripping auto-created default egress rules on fresh groups, and then syncing rules (`sync_security_group_rules`) preserves self-referencing `remote_group_id` rules (`app-sg -> app-sg`) with 1:1 fidelity. |
| **D5** | **Proactive rules + reactive `post_with_field_fallback`** | Known version differences are handled deterministically in `compatibility.py`. Unforeseen vendor extensions or microversion quirks (`HTTP 400/403` naming an unexpected field) are caught by `post_with_field_fallback()`, which drops the rejected attribute, records it in `applied_treatments`, and retries. |
| **D6** | **Disk streaming via temporary file with dual hashing** | Rather than buffering multi-gigabyte qcow2 images in Python RAM, `_stream_transfer_image()` streams `4 MiB` chunks to `--work-dir` while computing `MD5` and `SHA256` on the fly, uploads to target Glance, and immediately unlinks the local file. |

---

## 5. How to Use the Toolkit

### 5.1 Installation

```bash
cd /home/lucas/Documents/cloudlabs/openstack-migration-toolkit
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
```

Both `migration-toolkit` and `openstack-migration-toolkit` console entry points
are installed (alongside `python -m migration_toolkit`).

### 5.2 Authentication

You can authenticate using either a standard OpenStack `clouds.yaml` file
(`~/.config/openstack/clouds.yaml` or `/etc/openstack/clouds.yaml`) or
environment variables:

```yaml
# ~/.config/openstack/clouds.yaml
clouds:
  legacy-yoga:
    auth:
      auth_url: http://172.18.2.223:5000/v3
      username: admin
      password: "<secret>"
      project_name: admin
      user_domain_name: Default
      project_domain_name: Default
    region_name: RegionOne
  modern-ovn:
    auth:
      auth_url: http://172.18.1.201:5000/v3
      username: admin
      password: "<secret>"
      project_name: admin
      user_domain_name: Default
      project_domain_name: Default
    region_name: RegionOne
```

Alternatively, export `SOURCE_OS_AUTH_URL`, `SOURCE_OS_USERNAME`, ... and
`TARGET_OS_AUTH_URL`, `TARGET_OS_USERNAME`, ... when working from `openrc`
files.

### 5.3 Interactive Mode (Default)

Running `migration-toolkit` without a subcommand launches the interactive
shell:

```bash
migration-toolkit --source-cloud legacy-yoga --target-cloud modern-ovn
```

Inside the prompt (`Select unit #, 'g' graph, 'c' check, 'p' plan, 'm' migrate,
'v' verify, 'b' list, 'q' quit:`):
- Enter `1` to inspect Unit 1's resources and `STATUS`;
- Enter `g` to draw its spanning-tree relationship graph, cross-links, and
  outward references;
- Enter `c` to run the cross-version compatibility report against the target
  cloud;
- Enter `p` to preview the exact step-by-step migration plan;
- Enter `m` to execute the migration (with confirmation prompt) and auto-verify;
- Enter `v` to re-run verification at any time.

### 5.4 Scriptable CLI Subcommands

```bash
# 1. Recon: list all units, export JSON, or pipe Graphviz DOT to SVG
migration-toolkit recon --source-cloud legacy-yoga
migration-toolkit recon --source-cloud legacy-yoga --json --output-file inv.json
migration-toolkit recon --source-cloud legacy-yoga --unit 1 \
    --show-graph --graph-format dot | dot -Tsvg -o unit1.svg

# 2. Check: evaluate compatibility & treatments (exits 2 on BLOCKER)
migration-toolkit check --source-cloud legacy-yoga --target-cloud modern-ovn --unit 1

# 3. Plan: inspect or export the ordered execution steps
migration-toolkit plan --source-cloud legacy-yoga --target-cloud modern-ovn \
    --unit 1 --mode warm --json --output-file plan-unit1.json

# 4. Migrate: execute with resumable checkpointing (single unit or --all-units)
migration-toolkit migrate --source-cloud legacy-yoga --target-cloud modern-ovn \
    --unit 1 --mode warm --state-file state-unit1.json

# Non-destructive validation run (restarts source VMs after target verification):
migration-toolkit migrate --source-cloud legacy-yoga --target-cloud modern-ovn \
    --unit 1 --mode warm --keep-source-running --state-file state-unit1.json

# 5. Verify: standalone post-migration correctness check
migration-toolkit verify --source-cloud legacy-yoga --target-cloud modern-ovn --unit 1
```

### 5.5 Key Policy Flags

| Flag | Values | Default | Purpose |
|---|---|---|---|
| `--mode` | `warm`, `cold`, `live` | `warm` | Pre-stage topology while online (`warm`), stop upfront (`cold`), or invoke Nova live-migration (`live`). |
| `--machine-type-policy` | `auto`, `alias`, `pin`, `default` | `auto` | Keep portable aliases and normalize unsupported rollback types (`auto`), force `pc`/`q35` (`alias`), lock exact hardware ABI (`pin`), or drop `hw_machine_type` (`default`). |
| `--uefi-2604-policy` | `require-secure-boot`, `warn`, `block` | `require-secure-boot` | How plain UEFI guests are treated when targeting Ubuntu `26.04` (`QEMU >= 10.2`). |
| `--target-project` / `--target-project-prefix` | string | source project name | Override or prefix destination Keystone project names (e.g., `--target-project-prefix migrated-`). |
| `--external-network-map` | `src:dst,...` | auto-match | Map external gateway networks when source and target name them differently. |
| `--dry-run` | boolean | `False` | Run `PREFLIGHT` and walk all state transitions without mutating either cloud. |

---

## 6. How to Extend the Toolkit

The codebase was structured so new OpenStack services and compatibility rules
can be added in isolated, data-driven edits:

1. **Adding a new resource type to discovery**:
   - Add one `ResourceSpec` entry to `RESOURCE_CATALOG` in `catalog.py` (the
     contract test in `tests/unit/test_catalog.py` automatically verifies that
     the proxy method exists on the installed `openstacksdk`!).
   - If the resource references other objects, add a link extractor in
     `relations.py` (`_EXTRACTORS` and `_DETAIL_FIELDS`).
   - Add its creation tier rank to `PROVISIONING_TIER_ORDER` in `graph.py`.
2. **Adding a new cross-version compatibility rule**:
   - Add detection logic in `compatibility.evaluate_compatibility()` emitting a
     `CompatibilityIssue(code=..., severity=..., category=..., summary=...,
     treatment=...)`.
   - Implement the corresponding payload transformation helper in
     `compatibility.py` and call it from `planner.py` / `migrator.py`.
3. **Adding a new migration execution action**:
   - Emit a `MigrationStep(action='<name>', ...)` in `planner.build_plan()`.
   - Implement `def _step_<name>(self, step)` on `UnitMigrator` in
     `migrator.py`, recording any created destination UUID via
     `self.state.record_id(bucket, src_id, dst_id)`.

---

## 7. Testing & Live Validation on Magalu Cloud

### 7.1 Fast Offline Test & Lint Suite

Every module is covered by deterministic offline tests (`tests/unit/`):

```bash
.venv/bin/flake8 migration_toolkit tests   # OpenStack hacking 8.1 (79 cols)
.venv/bin/stestr run                       # 34 unit & functional tests (~0.18s)
```

Notably:
- `test_catalog.py` introspects the real `openstacksdk` proxy classes to catch
  SDK method renames at test time rather than in production;
- `test_planner_and_migrator.py` drives `UnitMigrator` and `verifier` end-to-end
  against an in-memory `StatefulTargetCloud` that enforces real OpenStack failure
  modes (rejecting `mtu > 1442` on OVN, rejecting `rxtx_factor` on flavors, and
  testing recovery from `ERROR` server instances).

### 7.2 Live Multi-Cluster KVM Testbed on Magalu Cloud (`tools/mgc-lab`)

To validate against real hypervisors, databases, OVS/OVN bridges, and LVM/iSCSI
volumes, we built a reproducible OpenTofu + Ubuntu Cloud Archive harness in
`tools/mgc-lab/` and deployed four VMs in Magalu Cloud (`br-se1`, nested KVM
`/dev/kvm` active):

- **`driver`** (`BV2-4-40`, Ubuntu 24.04): holds the single managed public IPv4
  and runs `migration-toolkit` over private VPC networking;
- **`j-yoga`** (`BV4-16-100`, Ubuntu 22.04): OpenStack **Yoga (`2022.1`)**, QEMU
  `6.2.0`, compute max MV `2.90`, `ML2/OVS` (`vxlan`, MTU `1450`);
- **`n-gazpacho`** (`BV4-16-100`, Ubuntu 24.04): OpenStack **Gazpacho
  (`2026.1`)**, QEMU `8.2.2`, compute max MV `2.103`, `ML2/OVS` (`vxlan`, MTU
  `1450`);
- **`n-gazpacho-ovn`** (`BV4-16-100`, Ubuntu 24.04): OpenStack **Gazpacho
  (`2026.1`)**, QEMU `8.2.2`, compute max MV `2.103`, **`ML2/OVN` (`geneve`, max
  MTU `1442`)**.

### 7.3 Summary of Live Validation Campaigns

1. **Multi-Application Tenant Splitting (`recon`)**:
   Project `acme` on `j-yoga` was seeded with two independent applications
   sharing only the admin `external` network and public Glance images.
   `migration-toolkit recon` accurately split `acme` into **Unit 1 (`acme`, 13
   resources)** and **Unit 2 (`acme #2`, 10 resources)** with `0` errors.
2. **4-Year Upgrade + OVS-to-OVN + Boot-From-Volume + State Resume (`j-yoga ->
   n-gazpacho-ovn`)**:
   Migrated `acme #2` (`vm-bfv`, 5 GB Cinder bootable root disk). Verified
   Cinder `3.66` online snapshot -> temp volume -> Glance transfer,
   `mtu(1450->1442)` adaptation for OVN Geneve, `BFV_METADATA_CARRYOVER`,
   `--state-file` checkpoint resume (`33.31s` resume total / `27.94s` cutover),
   and SSH into the migrated VM (`10.20.26.168`), confirming `ens3` `mtu 1442`,
   preserved MAC `fa:16:3e:4e:c5:f6`, fixed IP `10.77.2.242/24`, and intact
   `/var/lib/bfv-marker`.
3. **Multi-VM + Attached `ext4` Volume + UEFI/q35 (`j-yoga -> n-gazpacho`)**:
   Migrated `acme` (`vm-bios` + 1 GB `in-use` `app-data` volume + `vm-uefi` +
   self-referencing `app-sg` with 6 rules) in `173.29s`. SSH verification into
   `vm-bios` (`10.20.24.116`) confirmed `/dev/vdb` mounted at `/data` with
   `sha256sum -c /data/payload.sha256 -> /data/payload.bin: OK`. SSH into
   `vm-uefi` (`10.20.24.151`) confirmed `/sys/firmware/efi` (`EFI_BOOT_CONFIRMED`),
   `enp3s0` MAC `fa:16:3e:0c:3f:a0`, and fixed IP `10.77.1.65/24`.
4. **Reverse Rollback (`2026.1 -> Yoga`) & `warm` vs `cold` Downtime
   Measurement**:
   Seeded `blog` (`vm-modern`, 1.88 GB disk) on `n-gazpacho` with `2026.1`-only
   flavor extra specs (`hw:sound_model=ich6`, `hw:usb_model=qemu-xhci`) and
   Ubuntu-24.04-only `hw_machine_type=pc-i440fx-noble`.
   - Running `check --machine-type-policy pin` blocked in `< 3s` (`exit 2`,
     `PINNED_MACHINE_TYPE_UNSUPPORTED`).
   - Running `migrate --mode warm` (default `auto` policy) stripped the two
     `2026.1`-only extra specs, normalized `pc-i440fx-noble -> pc`, booted
     `vm-modern` on Ubuntu 22.04 Yoga (`10.20.21.143`, SSH verified), and
     completed with **`66.22s` workload downtime** (`73.48s` total).
   - Migrating the same `1.88 GB` `blog` unit in `--mode cold` (`n-gazpacho OVS
     -> n-gazpacho-ovn OVN`) incurred **`77.57s` workload downtime** (`80.17s`
     total) — demonstrating **`11.35s` less workload outage** from `warm`
     control-plane pre-staging even on a small single-subnet unit.

All 12 temporary Magalu Cloud lab resources (including the managed public IPv4)
were destroyed via `./lab.sh down` and verified clean via `mgc`.

---

## 8. Lessons Learned & Path Toward Zero-Downtime Live Migration

### 8.1 Real Bugs Caught Only by Live Cloud Testing

Testing against three real OpenStack control planes uncovered subtle behaviors
that unit tests alone would never expose:

1. **Console-script `sys.argv` vs explicit test `argv`**: In `config.py`,
   `parse_args(argv=None)` initially treated `None` as `[]` (`['interactive']`)
   rather than `sys.argv[1:]`, which passed unit tests (because tests passed
   explicit lists) but broke console-script flags on `driver`. Fixed and guarded
   with a `sys.argv` unit test (`a0515da`).
2. **Keypair `type='ssh'` microversion drift**: Reading a keypair at microversion
   `2.10` returns `"type": "ssh"`, whereas `POST /os-keypairs` at default
   microversion `2.1` rejects `"type"` with HTTP 400 (`'type' was unexpected`).
   `post_with_field_fallback()` caught and recovered from this automatically on
   the first live run, and `_step_ensure_keypair` was further refined to omit
   default `'ssh'` or pass `microversion='2.2'` (`2607ad0`).
3. **Resuming after a target `ERROR` server with a BFV root volume**: When
   `n-gazpacho-ovn`'s `nova-scheduler` had not yet refreshed its `cell1` host
   cache (`NoValidHost`), Nova left an `ERROR` server record and held the
   transferred Cinder root volume in `reserved` status. Teaching
   `_step_boot_server` to delete prior `ERROR` instances of the same name and
   wait for the BFV root volume to return to `available` (`2607ad0`) made
   `--state-file` resume completely self-healing.
4. **Idempotent router subnet re-attachment**: On a resumed run where a subnet
   is already attached to a router, Neutron returns HTTP 400 `"Cidr ... overlaps
   with cidr ..."` rather than `"already attached"`. Handling `'overlaps'` kept
   resumed runs warning-free.

### 8.2 Next Steps Toward Sub-Second Cross-Cluster Cutover

`openstack-migration-toolkit` already separates pre-staging from cutover via its
`MigrationStateMachine` (`PRE_STAGING_STORAGE` -> `STOPPING_SOURCE` ->
`SNAPSHOTTING` -> `TRANSFERRING_BLOCKS` -> `PROVISIONING_TARGET`). Because
`66s` of the `warm` cutover on a `1.88 GB` VM is spent snapshotting and copying
disk blocks *after* `stop_server`, the natural next milestones on top of this
architecture are:

1. **Iterative Disk Pre-Copy (`PRE_STAGING_STORAGE` -> delta sync)**: Use Cinder
   incremental snapshots / `qemu-img` dirty bitmaps / NBD or direct Ceph
   `rbd export-diff` while the source VM is still `ACTIVE`, so the post-stop
   transfer copies only dirty blocks written during the last few seconds.
2. **BGP/EVPN Floating-IP Mobility**: Pair `ensure_floating_ip` with
   `neutron-dynamic-routing` BGP route withdrawal/announcement so public client
   sessions converge to the target cluster within `1–5s` without DNS TTL delays.
3. **Stretched OVN / Direct `libvirt` RAM Migration**: When operators connect
   clusters via `ovn-ic` (L2 stretch) and shared/mirrored Ceph pools, extend
   `_step_live_migrate_server` to drive `virDomainMigrate3` directly across
   compute hosts after `compatibility.py` validates forward QEMU and CPU flag
   compatibility.
