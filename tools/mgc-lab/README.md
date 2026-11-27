# Magalu Cloud Multi-Version Testbed (`tools/mgc-lab`)

Reproducible OpenTofu + package-installed KVM OpenStack laboratory on Magalu
Cloud (`br-se1`) for end-to-end validation of `openstack-migration-toolkit`.

## Topology

```
workstation ──ssh──> lucas-omt-driver (public IP)
                        ├──> j-yoga          (Ubuntu 22.04 + Yoga, ML2/OVS VXLAN)
                        ├──> n-gazpacho      (Ubuntu 24.04 + 2026.1, ML2/OVS VXLAN)
                        └──> n-gazpacho-ovn  (Ubuntu 24.04 + 2026.1, ML2/OVN Geneve)
```

Only `driver` holds an explicitly managed `mgc_network_public_ips` resource so
`./lab.sh down` cleanly releases both the instances and the public IPv4.

## Commands

```bash
cd tools/mgc-lab
./bootstrap-all.sh          # Provision VMs and install all 3 OpenStack clouds + driver
./lab.sh sync-toolkit       # Push and pip-install openstack-migration-toolkit on driver
./lab.sh ssh driver 'bash ~/omt/seed-estates.sh'
./lab.sh down               # Destroy all lab VMs, security group, and public IP
```
