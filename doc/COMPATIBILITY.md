# Cross-Version Compatibility Treatments

`migration_toolkit/compatibility.py` encodes the empirical findings of the
CloudLabs [`openstack-versions-compatibility`](../../openstack-versions-compatibility)
study across Ubuntu `22.04` (QEMU 6.2 / libvirt 8.0), `24.04` (QEMU 8.2.2 /
libvirt 10.0), and `26.04` (QEMU 10.2.1 / libvirt 12.0) and OpenStack `Yoga`
(`2022.1`) through `2026.2`.

## Summary of Automated Treatments

| Rule Code | Trigger Condition | Automated Treatment |
|---|---|---|
| `API_MICROVERSION_NEGOTIATION` | Source/target compute max microversion differs or target `>= 2.102` (`2026.1+`). | Negotiates `min(src_max, dst_max)` and strips `rxtx_factor` / `OS-FLV-DISABLED:disabled` from flavor creation requests (`2.102+` schema removal). |
| `FLAVOR_UNSUPPORTED_EXTRA_SPECS` | Flavor carries newer `hw:*` specs (`hw:sound_model`, `hw:usb_model` `< 2026.1`; `hw:viommu_model`, `hw:locked_memory`, `hw:ephemeral_encryption`, `hw:virtio_packed_ring` `< 2024.1`). | Filters unsupported `hw:*` extra specs during `new -> old` migrations while keeping portable `hw:*`, `trait:*`, and `quota:*` specs. |
| `NETWORK_MTU_ENCAPSULATION` | Tenant encapsulation changes (e.g. `ML2/OVS VXLAN` MTU `1450` -> `ML2/OVN Geneve` max MTU `1442`) or source MTU exceeds target limit. | Strips `provider:*` attributes and omits/caps `mtu` so Neutron OVN accepts the network instead of failing with `Requested MTU is too big, maximum is 1442`. |
| `LINUXBRIDGE_REMOVED_TRANSLATE` | Source uses `ML2/LinuxBridge` and target is `>= 2025.1` (Epoxy+). | Strips `provider:network_type=linuxbridge` and provisions native target `OVS`/`OVN` networks. |
| `PORT_FIXED_IP_MAC_PRESERVATION` | Any server port (`device_owner=compute:*`). | Pre-creates target port with identical `fixed_ips` and `mac_address` so guest `netplan` MAC matching remains intact. |
| `ATTACHED_VOLUME_SNAPSHOT_366` | Source volume is `in-use` (attached to a VM). | Uses Cinder Block Storage microversion `3.66` to snapshot the `in-use` volume, materializes a temporary `available` volume, uploads to Glance, transfers, and cleans up temporary source artifacts. |
| `BFV_METADATA_CARRYOVER` | Boot-from-volume server whose guest ABI properties reside on `volume_image_metadata`. | Extracts `hw_*` / `os_*` keys from source Cinder `volume_image_metadata`, applies target hypervisor treatments, and attaches them to the staging Glance image before creating the target boot volume. |
| `MACHINE_TYPE_ROLLBACK_NORMALIZE` | Image carries a newer or distro-specific `hw_machine_type` (e.g. `pc-i440fx-noble` or `pc-q35-10.2`) unknown to an older target QEMU (`--machine-type-policy=auto` or `alias`). | Normalizes `hw_machine_type` to its portable chipset family alias (`pc` or `q35`) so the instance boots instead of failing asynchronously on `nova-compute` with `InvalidMachineType`. |
| `PINNED_MACHINE_TYPE_UNSUPPORTED` | `--machine-type-policy=pin` requested onto an older hypervisor lacking that versioned machine type. | Fails fast as a `BLOCKER` in `PREFLIGHT` (`check` / `plan` / `migrate`) before transferring gigabytes of disk data. |
| `UEFI_ON_UBUNTU_2604_SECURE_BOOT` | Plain UEFI guest (`hw_firmware_type=uefi` without `os_secure_boot=required`) targeting Ubuntu `26.04` (`QEMU >= 10.2`). | Injects `os_secure_boot=required` (selecting `OVMF_CODE_4M.ms.fd` instead of `OVMF.amdsev.fd` blocked by `virt-aa-helper` AppArmor) when `--uefi-2604-policy=require-secure-boot`. |
| `UBUNTU_2604_KEYSTONE_POOL_LEAK` | Target runs Ubuntu `26.04` stack (`QEMU >= 10.2` / Python 3.14). | Emits operational `WARNING` recommending Apache WSGI worker recycling (`maximum-requests=30`). |
| `LIVE_MIGRATION_OLDER_HYPERVISOR` | `--mode=live` requested from newer QEMU to older QEMU (`24.04 -> 22.04`). | Blocks in `PREFLIGHT` explaining `DestinationHypervisorTooOld` and `gds-no` CPU feature incompatibility, recommending `--mode=warm`. |

## Surfaced Silent Guest Changes (`SILENT_CHANGE`)

Even when every API call succeeds, cross-cloud moves cause guest-visible
differences that `migration-toolkit check` explicitly reports:

1. **New Nova `instance-id` & Regenerated SSH Host Keys**: `cloud-init` detects
   a new instance UUID on the target cluster and regenerates
   `/etc/ssh/ssh_host_*` keys on first boot.
2. **Virtual Chipset Alias Resolution Shift**: Under portable aliases (`pc` /
   `q35`), QEMU resolves `pc` to `pc-i440fx-6.2` on Ubuntu 22.04,
   `pc-i440fx-noble` on Ubuntu 24.04, and `pc-i440fx-10.2` on Ubuntu 26.04.
   Operators needing strict guest hardware ABI continuity on forward upgrades
   can pass `--machine-type-policy=pin`.
