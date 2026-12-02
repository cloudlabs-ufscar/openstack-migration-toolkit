# openstack-migration-toolkit

CLI toolkit for discovering, analyzing, planning, and migrating interconnected
workload units across independent OpenStack clusters with minimal downtime and
automated cross-version compatibility treatments.

Developed as part of the **CloudLabs (UFSCar)** inter-cluster migration
research front, unifying and extending:

- **`openstack-migration-mapper`** — graph-connectivity discovery of
  application-level migration units across projects and services;
- **`openstack-versions-compatibility`** — empirical portability rules and
  automated workarounds across Ubuntu LTS (`22.04` Jammy, `24.04` Noble,
  `26.04`) and OpenStack releases (`Yoga` through `2026.2`).

## Key Capabilities

1. **Connectivity-Based Recon & Wave Planning (`recon`)**:
   - Discovers instances, server groups, networks, subnets, ports, routers,
     security groups, floating IPs, volumes, snapshots, backups, images, load
     balancers, and Heat stacks across all non-system projects.
   - Groups connected resources into **migration units** (splitting multiple
     independent applications inside a single Keystone tenant while preventing
     shared admin infrastructure from bridging unrelated workloads).
   - Computes cross-unit dependency waves and renders unit graphs in terminal
     trees, Graphviz `dot`, or `mermaid`.
2. **Cross-Version Compatibility Engine (`check`)**:
   - Fingerprints source and target OpenStack releases, compute/volume API
     microversion windows, QEMU/libvirt hypervisor versions, and Neutron ML2
     backends (`OVS/VXLAN`, `OVN/Geneve`, `LinuxBridge`).
   - Automatically detects and treats cross-version incompatibilities:
     - Microversion negotiation & `rxtx_factor` schema removal at compute
       `>= 2.102` (`2026.1+`);
     - Release-gated `hw:*` flavor extra-spec filtering on `new -> old`
       rollbacks (`hw:sound_model`, `hw:usb_model`, `hw:viommu_model`, etc.);
     - `ML2/OVS (VXLAN, MTU 1450) -> ML2/OVN (Geneve, MTU 1442)` MTU
       adaptation and `LinuxBridge` translation (`>= 2025.1`);
     - Virtual hardware `hw_machine_type` normalization (`pc-i440fx-noble`,
       `pc-i440fx-10.2` -> `pc`/`q35`) vs strict ABI pinning;
     - Plain UEFI guest `os_secure_boot=required` injection for Ubuntu 26.04
       (`OVMF.amdsev.fd` AppArmor workaround);
     - Cinder `>= 3.66` online snapshot -> temporary volume -> Glance transfer
       for attached `in-use` volumes and boot-from-volume (`BFV`) hardware
       property carryover.
3. **Minimal-Downtime Pre-Staged (`warm`), `cold`, and `live` Migration
   (`plan`, `migrate`)**:
   - **`warm` mode (default)**: Pre-stages destination Keystone projects,
     owners, sanitized flavors, SSH keypairs, two-pass security groups,
     networks, subnets, routers, and **fixed-IP + MAC-preserved Neutron ports**
     while source VMs remain `ACTIVE` and serving traffic, stopping source
     instances only for the final snapshot and boot cutover.
   - **`cold` mode**: Stops source instances upfront prior to provisioning.
   - **`live` mode**: Preflights hypervisor/QEMU direction and invokes Nova
     live migration when source and target share hypervisor reachability.
   - Persists resumable state machine checkpoints (`--state-file`) and tracks
     transfer MD5/SHA256 checksums, total wall-clock time, and exact workload
     cutover downtime separately.
4. **Post-Migration Correctness Oracle (`verify`)**:
   - Validates destination project, networks, subnet CIDRs, routers, security
     group rule counts, exact port `MAC + fixed IP` preservation, volume sizes
     and attachment states, `ACTIVE` server status, and Floating IP bindings.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
```

## Usage

Authenticate via `clouds.yaml` (`--source-cloud` / `--target-cloud` or
`--os-cloud`) or via `OS_*` / `SOURCE_OS_*` / `TARGET_OS_*` environment
variables.

### Interactive Shell (default)

```bash
# Single-cloud recon & graph exploration (drop-in migration-mapper superset)
migration-toolkit --os-cloud j-yoga

# Dual-cloud interactive shell (recon, graph, check, plan, migrate, verify)
migration-toolkit --source-cloud j-yoga --target-cloud n-gazpacho-ovn
```

### Composable CLI Subcommands

```bash
# 1. Discover migration units and export Mermaid or JSON
migration-toolkit recon --source-cloud j-yoga
migration-toolkit recon --source-cloud j-yoga --unit 1 --show-graph --graph-format mermaid
migration-toolkit recon --source-cloud j-yoga --json --output-file inventory.json

# 2. Evaluate cross-version compatibility & treatments between clusters
migration-toolkit check --source-cloud j-yoga --target-cloud n-gazpacho-ovn --unit 1

# 3. Generate an ordered migration plan (warm pre-staged cutover)
migration-toolkit plan --source-cloud j-yoga --target-cloud n-gazpacho-ovn \
    --unit 1 --mode warm --output-file plan.json

# 4. Execute cross-cluster migration with state checkpointing
migration-toolkit migrate --source-cloud j-yoga --target-cloud n-gazpacho-ovn \
    --unit 1 --mode warm --state-file state-unit1.json

# 5. Run post-migration verification oracle
migration-toolkit verify --source-cloud j-yoga --target-cloud n-gazpacho-ovn --unit 1
```

## Documentation

- [`doc/GUIDE.md`](doc/GUIDE.md) — **Complete Educational & Technical Guide**
  (how the toolkit was built, how it works internally, architectural decisions,
  operator recipes, and Magalu Cloud validation).
- [`doc/ARCHITECTURE.md`](doc/ARCHITECTURE.md) — System architecture, module
  boundaries, and state machine lifecycle.
- [`doc/DESIGN.md`](doc/DESIGN.md) — Engineering decisions, warm vs cold
  cutover trade-offs, and OpenStack SDK/API idioms.
- [`doc/COMPATIBILITY.md`](doc/COMPATIBILITY.md) — Cross-version Ubuntu and
  OpenStack compatibility rules and automated treatments.
- [`doc/LIVE_VALIDATION.md`](doc/LIVE_VALIDATION.md) — Empirical validation
  campaign on multi-version KVM OpenStack clusters in Magalu Cloud.

## Testing & Style Checks

```bash
stestr run
flake8 migration_toolkit tests
# or via tox:
tox
```
