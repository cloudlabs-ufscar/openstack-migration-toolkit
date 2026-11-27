# Live Multi-Cluster Validation on Magalu Cloud

**Date:** 2026-11-27  
**Region:** Magalu Cloud `br-se1` (nested Intel VT-x KVM enabled, `/dev/kvm`)  
**Harness:** [`tools/mgc-lab/`](../tools/mgc-lab/)

---

## 1. Deployed OpenStack Clusters

Three independent all-in-one KVM OpenStack clusters plus one `driver` node were
provisioned via OpenTofu (`prefix = "lucas-omt"`):

| Cloud | Host OS | OpenStack | QEMU / libvirt | Compute Max MV | Network Backend | Max Tenant MTU |
|---|---|---|---|---|---|---|
| `j-yoga` | Ubuntu 22.04 Jammy | **Yoga** (`2022.1`) | `6.2.0` / `8.0.0` | `2.90` | `ML2/OVS` (`vxlan`) | `1450` |
| `n-gazpacho` | Ubuntu 24.04 Noble | **Gazpacho** (`2026.1`) | `8.2.2` / `10.0.0` | `2.103` | `ML2/OVS` (`vxlan`) | `1450` |
| `n-gazpacho-ovn` | Ubuntu 24.04 Noble | **Gazpacho** (`2026.1`) | `8.2.2` / `10.0.0` | `2.103` | `ML2/OVN` (`geneve`) | `1442` |

`migration-toolkit check` fingerprinted all three clusters directly via their
public OpenStack APIs (`GET /` microversions, `/os-hypervisors/detail`,
`/v2.0/agents`, and `/v2.0/networks`) with zero manual hints.

---

## 2. Recon & Connectivity Grouping Validation

Project `acme` on `j-yoga` was seeded with **two disconnected applications**
inside the same Keystone project (sharing only the `admin`-owned `external`
network and public `jammy` Glance images):

1. **Application 1 (`acme`, 13 resources)**:
   - `app-net` (`10.77.1.0/24`), `app-subnet`, `app-router` -> `external`,
     `app-sg` (including a self-referencing `--remote-group app-sg` rule on
     TCP/5432);
   - `vm-bios`: Ubuntu 22.04 BIOS guest (`10.77.1.68`, MAC `fa:16:3e:b7:91:17`)
     with an attached `1 GB` Cinder volume `app-data` formatted `ext4`
     (`LABEL=data`), mounted at `/data`, containing `/data/marker` and a
     64 KiB random binary `/data/payload.bin` + `/data/payload.sha256`;
   - `vm-uefi`: Ubuntu 22.04 `q35` + `UEFI` guest (`10.77.1.65`, MAC
     `fa:16:3e:0c:3f:a0`);
   - 2 Floating IPs (`10.20.21.113`, `10.20.21.166`).
2. **Application 2 (`acme #2`, 10 resources)**:
   - `analytics-net` (`10.77.2.0/24`), `analytics-subnet`, `analytics-router`,
     `analytics-sg`;
   - `vm-bfv`: **Boot-from-volume** (`5 GB` Cinder root volume) Ubuntu 22.04
     guest (`10.77.2.242`, MAC `fa:16:3e:4e:c5:f6`) with `/var/lib/bfv-marker`
     and 1 Floating IP (`10.20.21.100`).

`migration-toolkit recon --source-cloud j-yoga` discovered `2` migration units
(`acme` and `acme #2`) from `35` scanned resources with `0` errors and reported
the unused `default` security group as `1` isolated resource.

---

## 3. Cross-Cluster Migration Matrix & Results

Four end-to-end cross-cluster migrations (plus a preflight pin-blocker check
and a state-file checkpoint resume test) were executed across all version and
backend combinations:

| Scenario | Source -> Target | Unit & Workloads | Mode | Total Time | Cutover Downtime | Treatments Verified | Post-Move Verification |
|---|---|---|---|---|---|---|---|
| **M1: 4-Year Jump + OVS->OVN + BFV + Resume** | `j-yoga` (`22.04`/Yoga/OVS) -> `n-gazpacho-ovn` (`24.04`/`2026.1`/OVN) | `acme #2`: `vm-bfv` (`5 GB` BFV root disk) | `warm` (resumed via `--state-file`) | `33.31s` (resume) | `27.94s` (resume) | `rxtx_factor` stripped; `mtu(1450->1442)` omitted; Cinder `3.66` online snapshot -> temp vol -> Glance; `BFV_METADATA_CARRYOVER`; adaptive `keypair.type` fallback; `ERROR` instance auto-cleanup on resume | `PASSED` (`verifier` + SSH to `10.20.26.168`: `ens3` `mtu 1442`, MAC `fa:16:3e:4e:c5:f6`, IP `10.77.2.242`, `/var/lib/bfv-marker` intact) |
| **M2: Multi-VM + Attached Volume + UEFI** | `j-yoga` (`22.04`/Yoga/OVS) -> `n-gazpacho` (`24.04`/`2026.1`/OVS) | `acme`: `vm-bios` + `1 GB` `app-data` volume + `vm-uefi` (`q35`/OVMF) | `warm` | `173.29s` | `162.45s` (2 VMs + 1 vol) | Common MV `2.90`; `rxtx_factor` stripped; two-pass self-referencing `app-sg` (`6` rules); Cinder `3.66` attached volume pipeline; MAC & fixed-IP port pre-staging | `PASSED` (`verifier` + SSH to `10.20.24.116` & `10.20.24.151`: `sha256sum -c /data/payload.sha256` -> `OK`, `/sys/firmware/efi` confirmed on `vm-uefi`) |
| **M3a: Strict ABI Rollback Guard** | `n-gazpacho` (`24.04`/`2026.1`) -> `j-yoga` (`22.04`/Yoga) | `blog`: `vm-modern` (`pc-i440fx-noble`, `p.modern2026`) | `check --machine-type-policy pin` | `< 3s` | `0s` | Detected `PINNED_MACHINE_TYPE_UNSUPPORTED` (`pc-i440fx-noble` unknown to QEMU `6.2.0`) and exited with code `2` before moving data | Preflight blocker confirmed |
| **M3b: Reverse Rollback (`2026.1 -> Yoga`)** | `n-gazpacho` (`24.04`/`2026.1`) -> `j-yoga` (`22.04`/Yoga) | `blog`: `vm-modern` (`1.88 GB` disk) | `warm` (`auto` policy) | `73.48s` | **`66.22s`** | Stripped `2026.1`-only extra specs (`hw:sound_model`, `hw:usb_model`); normalized `pc-i440fx-noble -> pc`; preserved MAC `fa:16:3e:92:7b:5b` & IP `10.88.1.143` | `PASSED` (`verifier` + SSH to `10.20.21.143`: `/var/lib/blog-marker` intact) |
| **M4: Cold OVS -> OVN Comparison** | `n-gazpacho` (`2026.1` OVS) -> `n-gazpacho-ovn` (`2026.1` OVN) | `blog`: `vm-modern` (`1.88 GB` disk) | `cold` | `80.17s` | **`77.57s`** | Upfront stop (`cold`); `mtu(1450->1442)` omitted for Geneve; MAC & IP preserved | `PASSED` (`verifier` + SSH to `10.20.26.193`: `ens3` `mtu 1442`, marker intact) |

---

## 4. Key Empirical Takeaways

1. **`warm` pre-staging reduces workload outage time on identical workloads**:
   On the same `1.88 GB` `blog` unit (`vm-modern`), pre-staging target
   Keystone, Neutron, Security Group, Router, Flavor, Keypair, and MAC/IP port
   resources while the source VM remained online reduced workload cutover
   downtime from **`77.57s`** (`cold`) to **`66.22s`** (`warm` — saving
   `11.35s` of control-plane setup latency). Larger multi-network / multi-SG
   units save proportionally more downtime.
2. **Proactive + reactive schema handling eliminated cross-version failures**:
   Proactive rules stripped `rxtx_factor`, `hw:sound_model`, `hw:usb_model`,
   and VXLAN `mtu=1450`, and normalized `pc-i440fx-noble -> pc` on rollback,
   while `post_with_field_fallback` automatically handled `keypair.type='ssh'`
   microversion rejection (`HTTP 400`) without operator intervention.
3. **Checkpoint resumability recovered cleanly from target infrastructure
   faults**: When `n-gazpacho-ovn`'s `nova-scheduler` initially lacked cached
   cell host mappings (`NoValidHost`), `--state-file` preserved steps `1..11`
   (including the transferred `5 GB` Cinder root volume), automatically deleted
   the `ERROR` server instance upon resume, waited for the root volume to
   return from `reserved` to `available`, and completed steps `12..13` in
   `33.31s`.
4. **Target `recon` confirmed unit-graph preservation (`TOOL-3`)**: Running
   `migration-toolkit recon` against `n-gazpacho` and `n-gazpacho-ovn` after
   migration reconstructed matching connected-component units with `0` scan
   errors.
