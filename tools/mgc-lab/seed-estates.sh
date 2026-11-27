#!/bin/bash
# Seed realistic multi-unit workloads on j-yoga (22.04/Yoga) and
# a 2026.1-specific workload on n-gazpacho (24.04/2026.1) for rollback testing.
# Runs on the driver VM.
set -euo pipefail
export PATH="$HOME/omt/venv/bin:$PATH"
KEY="$HOME/.ssh/id_ed25519"
IMG_FILE="$HOME/omt/images/jammy.img"

oc() { local c=$1; shift; openstack --os-cloud "$c" "$@"; }

wait_status() {
  local cloud=$1 kind=$2 name=$3 wanted=$4 tries=${5:-90} i st
  for i in $(seq 1 "$tries"); do
    st=$(oc "$cloud" $kind show "$name" -f value -c status 2>/dev/null || true)
    if [ "${st,,}" = "${wanted,,}" ]; then return 0; fi
    if [ "${st,,}" = "error" ]; then
      echo "ERROR: [$cloud] $kind $name entered ERROR state" >&2
      return 1
    fi
    sleep 3
  done
  echo "TIMEOUT: [$cloud] $kind $name did not reach $wanted (got: $st)" >&2
  return 1
}

guest_ssh() {
  local host=$1 fip=$2; shift 2
  ssh -n -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o ConnectTimeout=5 -o LogLevel=ERROR -i "$KEY" -J "$host" "ubuntu@$fip" "$@"
}

wait_guest() {
  local host=$1 fip=$2 tries=${3:-60} i
  for i in $(seq 1 "$tries"); do
    if guest_ssh "$host" "$fip" 'echo ok' >/dev/null 2>&1; then return 0; fi
    sleep 3
  done
  return 1
}

echo "=== [1/2] Seeding j-yoga (Ubuntu 22.04 + OpenStack Yoga, OVS) ==="
c="j-yoga"
A="j-yoga-acme"

oc $c project show acme >/dev/null 2>&1 || oc $c project create acme --description "Multi-app tenant" >/dev/null
oc $c user show alice >/dev/null 2>&1 || oc $c user create alice --password "alicepass123" >/dev/null
oc $c role add --project acme --user alice member
oc $c role add --project acme --user admin admin

oc $c image show jammy >/dev/null 2>&1 || \
  oc $c image create jammy --disk-format qcow2 --container-format bare --public \
    --file "$IMG_FILE" --property os_distro=ubuntu --property os_version=22.04 >/dev/null
oc $c image show jammy-uefi >/dev/null 2>&1 || \
  oc $c image create jammy-uefi --disk-format qcow2 --container-format bare --public \
    --file "$IMG_FILE" --property os_distro=ubuntu --property os_version=22.04 \
    --property hw_machine_type=q35 --property hw_firmware_type=uefi >/dev/null

oc $c flavor show p.plain >/dev/null 2>&1 || \
  oc $c flavor create p.plain --ram 1024 --disk 5 --vcpus 1 >/dev/null

# App 1 in acme: shop-tier (vm-bios + 1GB ext4 volume + vm-uefi)
pid=$(oc $c project show acme -f value -c id)
oc $A keypair show lab >/dev/null 2>&1 || oc $A keypair create --public-key "$KEY.pub" lab >/dev/null

net1=$(oc $A network list --project "$pid" -f value -c ID -c Name | awk '$2=="app-net"{print $1; exit}')
[ -n "$net1" ] || net1=$(oc $A network create app-net -f value -c id)
sub1=$(oc $A subnet list --project "$pid" -f value -c ID -c Name | awk '$2=="app-subnet"{print $1; exit}')
[ -n "$sub1" ] || sub1=$(oc $A subnet create app-subnet --network "$net1" --subnet-range 10.77.1.0/24 --dns-nameserver 8.8.8.8 -f value -c id)
rtr1=$(oc $A router list --project "$pid" -f value -c ID -c Name | awk '$2=="app-router"{print $1; exit}')
if [ -z "$rtr1" ]; then
  rtr1=$(oc $A router create app-router -f value -c id)
  oc $A router set "$rtr1" --external-gateway external
  oc $A router add subnet "$rtr1" "$sub1"
fi
sg1=$(oc $A security group list --project "$pid" -f value -c ID -c Name | awk '$2=="app-sg"{print $1; exit}')
if [ -z "$sg1" ]; then
  sg1=$(oc $A security group create app-sg --description "shop web/db tier" -f value -c id)
  oc $A security group rule create --proto icmp "$sg1" >/dev/null
  oc $A security group rule create --proto tcp --dst-port 22 "$sg1" >/dev/null
  oc $A security group rule create --proto tcp --dst-port 80 "$sg1" >/dev/null
  oc $A security group rule create --proto tcp --dst-port 5432 --remote-group "$sg1" "$sg1" >/dev/null
fi

oc $A server show vm-bios >/dev/null 2>&1 || \
  oc $A server create vm-bios --flavor p.plain --image jammy --network "$net1" --security-group "$sg1" --key-name lab >/dev/null
oc $A server show vm-uefi >/dev/null 2>&1 || \
  oc $A server create vm-uefi --flavor p.plain --image jammy-uefi --network "$net1" --security-group "$sg1" --key-name lab >/dev/null

# App 2 in acme (disconnected network -> must split into unit 'acme #2'!): analytics BFV VM
net2=$(oc $A network list --project "$pid" -f value -c ID -c Name | awk '$2=="analytics-net"{print $1; exit}')
[ -n "$net2" ] || net2=$(oc $A network create analytics-net -f value -c id)
sub2=$(oc $A subnet list --project "$pid" -f value -c ID -c Name | awk '$2=="analytics-subnet"{print $1; exit}')
[ -n "$sub2" ] || sub2=$(oc $A subnet create analytics-subnet --network "$net2" --subnet-range 10.77.2.0/24 --dns-nameserver 8.8.8.8 -f value -c id)
rtr2=$(oc $A router list --project "$pid" -f value -c ID -c Name | awk '$2=="analytics-router"{print $1; exit}')
if [ -z "$rtr2" ]; then
  rtr2=$(oc $A router create analytics-router -f value -c id)
  oc $A router set "$rtr2" --external-gateway external
  oc $A router add subnet "$rtr2" "$sub2"
fi
sg2=$(oc $A security group list --project "$pid" -f value -c ID -c Name | awk '$2=="analytics-sg"{print $1; exit}')
if [ -z "$sg2" ]; then
  sg2=$(oc $A security group create analytics-sg --description "analytics tier" -f value -c id)
  oc $A security group rule create --proto icmp "$sg2" >/dev/null
  oc $A security group rule create --proto tcp --dst-port 22 "$sg2" >/dev/null
fi
oc $A server show vm-bfv >/dev/null 2>&1 || \
  oc $A server create vm-bfv --flavor p.plain --image jammy --boot-from-volume 5 --network "$net2" --security-group "$sg2" --key-name lab >/dev/null

for s in vm-bios vm-uefi vm-bfv; do
  wait_status $A server "$s" ACTIVE 120
  pt=$(oc $A port list --server "$s" -f value -c ID | head -1)
  fip=$(oc $A floating ip list --port "$pt" -f value -c "Floating IP Address")
  if [ -z "$fip" ]; then
    fip=$(oc $A floating ip create external -f value -c floating_ip_address)
    oc $A server add floating ip "$s" "$fip"
  fi
  wait_guest "$c" "$fip" 60
  guest_ssh "$c" "$fip" 'cloud-init status --wait >/dev/null 2>&1 || true'
  echo "[j-yoga] $s ACTIVE and SSH-reachable at $fip"
done

# Attach & format 1GB data volume on vm-bios with verifiable payload checksum
if ! oc $A volume show app-data >/dev/null 2>&1; then
  oc $A volume create --size 1 app-data >/dev/null
  wait_status $A volume app-data available 60
  oc $A server add volume vm-bios app-data >/dev/null
  wait_status $A volume app-data in-use 60
  pt_bios=$(oc $A port list --server vm-bios -f value -c ID | head -1)
  fip_bios=$(oc $A floating ip list --port "$pt_bios" -f value -c "Floating IP Address")
  guest_ssh "$c" "$fip_bios" 'set -e
    d=/dev/$(lsblk -dn -o NAME,SIZE | awk "\$2==\"1G\"{print \$1}" | head -1)
    sudo mkfs.ext4 -q -L data "$d"
    sudo mkdir -p /data
    grep -q "LABEL=data" /etc/fstab || echo "LABEL=data /data ext4 defaults,nofail 0 2" | sudo tee -a /etc/fstab >/dev/null
    sudo mount /data
    echo "cloudlabs-migration-toolkit-marker-j-yoga" | sudo tee /data/marker >/dev/null
    head -c 65536 /dev/urandom | sudo tee /data/payload.bin >/dev/null
    sha256sum /data/payload.bin | sudo tee /data/payload.sha256
    sync'
  echo "[j-yoga] Mounted 1GB ext4 volume app-data on vm-bios with SHA256 payload"
fi

# Also write a root-disk marker on vm-bfv to verify BFV persistence
pt_bfv=$(oc $A port list --server vm-bfv -f value -c ID | head -1)
fip_bfv=$(oc $A floating ip list --port "$pt_bfv" -f value -c "Floating IP Address")
guest_ssh "$c" "$fip_bfv" 'echo "bfv-state-from-j-yoga" | sudo tee /var/lib/bfv-marker >/dev/null && sync'

echo "=== [2/2] Seeding n-gazpacho (Ubuntu 24.04 + OpenStack 2026.1) rollback workload ==="
g="n-gazpacho"
oc $g project show blog >/dev/null 2>&1 || oc $g project create blog --description "Modern 2026.1 app for rollback test" >/dev/null
oc $g user show bob >/dev/null 2>&1 || oc $g user create bob --password "bobpass123" >/dev/null
oc $g role add --project blog --user bob member
oc $g role add --project blog --user admin admin
B="n-gazpacho-blog"
bpid=$(oc $g project show blog -f value -c id)

# Flavor with 2026.1-only extra specs (rejected by Yoga without toolkit treatment!)
if ! oc $g flavor show p.modern2026 >/dev/null 2>&1; then
  oc $g flavor create p.modern2026 --ram 1024 --disk 5 --vcpus 1 \
    --property hw:cpu_sockets=1 \
    --property hw:sound_model=ich6 \
    --property hw:usb_model=qemu-xhci \
    --property hw:viommu_model=virtio >/dev/null
fi

# Image pinned to Ubuntu 24.04-only machine type pc-i440fx-noble (crashes Yoga QEMU 6.2 without toolkit treatment!)
oc $g image show jammy-noble-pinned >/dev/null 2>&1 || \
  oc $g image create jammy-noble-pinned --disk-format qcow2 --container-format bare --public \
    --file "$IMG_FILE" --property os_distro=ubuntu --property os_version=22.04 \
    --property hw_machine_type=pc-i440fx-noble >/dev/null

oc $B keypair show lab >/dev/null 2>&1 || oc $B keypair create --public-key "$KEY.pub" lab >/dev/null
bnet=$(oc $B network list --project "$bpid" -f value -c ID -c Name | awk '$2=="blog-net"{print $1; exit}')
[ -n "$bnet" ] || bnet=$(oc $B network create blog-net -f value -c id)
bsub=$(oc $B subnet list --project "$bpid" -f value -c ID -c Name | awk '$2=="blog-subnet"{print $1; exit}')
[ -n "$bsub" ] || bsub=$(oc $B subnet create blog-subnet --network "$bnet" --subnet-range 10.88.1.0/24 --dns-nameserver 8.8.8.8 -f value -c id)
brtr=$(oc $B router list --project "$bpid" -f value -c ID -c Name | awk '$2=="blog-router"{print $1; exit}')
if [ -z "$brtr" ]; then
  brtr=$(oc $B router create blog-router -f value -c id)
  oc $B router set "$brtr" --external-gateway external
  oc $B router add subnet "$brtr" "$bsub"
fi
bsg=$(oc $B security group list --project "$bpid" -f value -c ID -c Name | awk '$2=="blog-sg"{print $1; exit}')
if [ -z "$bsg" ]; then
  bsg=$(oc $B security group create blog-sg --description "blog sg" -f value -c id)
  oc $B security group rule create --proto icmp "$bsg" >/dev/null
  oc $B security group rule create --proto tcp --dst-port 22 "$bsg" >/dev/null
fi

oc $B server show vm-modern >/dev/null 2>&1 || \
  oc $B server create vm-modern --flavor p.modern2026 --image jammy-noble-pinned \
    --network "$bnet" --security-group "$bsg" --key-name lab >/dev/null

wait_status $B server vm-modern ACTIVE 120
bpt=$(oc $B port list --server vm-modern -f value -c ID | head -1)
bfip=$(oc $B floating ip list --port "$bpt" -f value -c "Floating IP Address")
if [ -z "$bfip" ]; then
  bfip=$(oc $B floating ip create external -f value -c floating_ip_address)
  oc $B server add floating ip vm-modern "$bfip"
fi
wait_guest "$g" "$bfip" 60
guest_ssh "$g" "$bfip" 'cloud-init status --wait >/dev/null 2>&1 || true; echo "modern-blog-from-2026.1" | sudo tee /var/lib/blog-marker >/dev/null && sync'
echo "[n-gazpacho] vm-modern ACTIVE and SSH-reachable at $bfip"
echo "SEED_COMPLETE"
