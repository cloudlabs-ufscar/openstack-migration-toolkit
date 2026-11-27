# Architecture — `openstack-migration-toolkit`

## 1. Overview

`openstack-migration-toolkit` is an OpenStack-native Python CLI that discovers
application-level **migration units** in a source OpenStack cluster, analyzes
cross-version Ubuntu and OpenStack compatibility against a target cluster,
generates deterministic migration plans, executes minimal-downtime cross-cloud
migrations via a resumable state machine, and verifies resource equivalence on
the target cluster.

```mermaid
flowchart LR
    CLI["cli.py<br/>(Interactive & Subcommands)"] --> RECON["recon.py + catalog.py<br/>relations.py + grouping.py"]
    RECON --> GRAPH["graph.py<br/>(Unit Graph & Wave DAG)"]
    CLI --> COMPAT["compatibility.py<br/>(Fingerprinting & Treatments)"]
    GRAPH --> PLAN["planner.py<br/>(Ordered MigrationPlan)"]
    COMPAT --> PLAN
    PLAN --> MIG["migrator.py + state.py<br/>(Warm / Cold / Live Executor)"]
    MIG --> VERIFY["verifier.py<br/>(Post-Migration Oracle)"]
```

## 2. Module Responsibilities

| Module | Responsibility |
|---|---|
| `config.py` | `oslo.config` CLI/file options and `oslo.log` setup (`stderr` logging). |
| `connection.py` | `openstacksdk` connection factories supporting `clouds.yaml`, `OS_*`, `SOURCE_OS_*`, and `TARGET_OS_*`. |
| `models.py` | Immutable `Resource`, `MigrationUnit`, `ScanError`, and `Inventory` dataclasses. |
| `catalog.py` | Declarative `RESOURCE_CATALOG` across Nova, Neutron, Cinder, Glance, Octavia, and Heat. |
| `relations.py` | Reference link extraction and plain JSON-safe attribute snapshots (`details`). |
| `graph.py` | Unit relationship graphs, intra-unit provisioning tier order, and cross-unit dependency wave DAGs. |
| `grouping.py` | Pure connected-components unit builder excluding shared infrastructure bridges. |
| `recon.py` | Resilient read-only cloud discovery producing an `Inventory`. |
| `compatibility.py` | Live cloud fingerprinting (`CloudProfile`) and cross-version compatibility rules + payload sanitizers. |
| `planner.py` | Deterministic `MigrationPlan` builder ordering steps for `warm`, `cold`, or `live` execution. |
| `state.py` | `MigrationStateMachine` tracking phase timings, workload downtime, checksums, ID maps, and JSON checkpoints. |
| `migrator.py` | Idempotent cross-cluster executor using `openstacksdk` proxies and adaptive REST field fallback. |
| `verifier.py` | Post-migration correctness oracle validating target topology, IPs, MACs, volumes, and `ACTIVE` VMs. |
| `console.py` | Terminal table, tree/DOT/Mermaid graph, compatibility, plan, migration, and verification renderers. |
| `cli.py` | Entry point wiring both interactive drill-down shell and scriptable CLI subcommands. |

## 3. State Machine Lifecycle

Every unit migration progresses through explicit states in `state.py`:

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> PREFLIGHT
    PREFLIGHT --> TRANSLATING_METADATA
    TRANSLATING_METADATA --> PROVISIONING_NETWORK
    PROVISIONING_NETWORK --> PRE_STAGING_STORAGE
    PRE_STAGING_STORAGE --> STOPPING_SOURCE
    STOPPING_SOURCE --> SNAPSHOTTING
    SNAPSHOTTING --> TRANSFERRING_BLOCKS
    TRANSFERRING_BLOCKS --> PROVISIONING_TARGET
    PROVISIONING_TARGET --> VERIFYING
    VERIFYING --> COMPLETED
    PREFLIGHT --> FAILED
    STOPPING_SOURCE --> FAILED
    SNAPSHOTTING --> FAILED
    TRANSFERRING_BLOCKS --> FAILED
    PROVISIONING_TARGET --> FAILED
    VERIFYING --> FAILED
```

In **`warm` mode** (the default), `TRANSLATING_METADATA`,
`PROVISIONING_NETWORK` (Keystone project, flavors, keypairs, security groups,
networks, subnets, routers, and unbound Neutron ports with preserved fixed IPs
and MAC addresses), and `PRE_STAGING_STORAGE` execute **before**
`STOPPING_SOURCE`. Workload downtime only begins at `STOPPING_SOURCE` and ends
as soon as `PROVISIONING_TARGET` boots the destination server onto its
pre-staged port and reaches `ACTIVE`.
