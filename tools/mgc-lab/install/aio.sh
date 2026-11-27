#!/bin/bash
# All-in-one OpenStack from Ubuntu packages, for the portability study.
#
# The OpenStack release is chosen by the Ubuntu release plus an optional
# Ubuntu Cloud Archive pocket:
#
#   Ubuntu 22.04, UCA=""         -> Yoga      (distro default)
#   Ubuntu 22.04, UCA=caracal    -> 2024.1
#   Ubuntu 24.04, UCA=""         -> 2024.1    (distro default)
#   Ubuntu 24.04, UCA=gazpacho   -> 2026.1
#
# Services: Keystone, Glance (file store), Placement, Nova (libvirt/KVM),
# Neutron (ML2/OVS with VXLAN tenant networks by default, or ML2/OVN with Geneve
# when NET_DRIVER=ovn; flat external network on br-ex),
# Cinder (LVM on a loop file, iSCSI).
#
# Usage (as root):
#   OS_PASS=<password> UCA=<pocket|""> EXT_OCTET=<n> ./aio.sh all
#   ./aio.sh <step>            # run one step: prep base keystone glance
#                              # placement nova neutron cinder post livemig
#   ROLE=compute CONTROLLER_IP=<ip> ./aio.sh all   # compute-only node
#
# Optional: APT_MIRROR=http://br.archive.ubuntu.com/ubuntu (one of the default
# mirror IPs was throttled to ~2 KB/s from MGC br-se1 on 2026-11-10).
#
# Every step is safe to re-run.
set -euo pipefail

: "${OS_PASS:?set OS_PASS}"
UCA="${UCA:-}"
EXT_OCTET="${EXT_OCTET:-10}"          # external net = 10.20.<EXT_OCTET>.0/24
ROLE="${ROLE:-aio}"                   # aio | compute
NET_DRIVER="${NET_DRIVER:-ovs}"       # ovs (ML2/OVS + agents) | ovn (ML2/OVN)
IFACE="${IFACE:-$(ip -4 route show default | awk '{print $5; exit}')}"
IP="${MY_IP:-$(ip -4 -o addr show dev "$IFACE" | awk '{print $4}' | cut -d/ -f1 | head -1)}"
CTL="${CONTROLLER_IP:-$IP}"           # controller address (differs for ROLE=compute)
REGION=RegionOne
EXT_NET="10.20.${EXT_OCTET}"

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a NEEDRESTART_SUSPEND=1
APT="apt-get -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"

log()  { echo "[$(date +%H:%M:%S)] $*"; }
cset() { crudini --set "$@"; }          # cset <file> <section> <key> <value>
cdel() { crudini --del "$@" 2>/dev/null || true; }

have_unit() { systemctl list-unit-files "$1.service" 2>/dev/null | grep -q "^$1.service"; }
# WSGI_MAX_REQUESTS=<n>: make Apache recycle each WSGI worker after n requests.
# Workaround for Ubuntu 26.04 (Python 3.14), where Keystone leaks one database
# connection per request and dies when its pool is exhausted.
wsgi_recycle() {
  [ -n "${WSGI_MAX_REQUESTS:-}" ] || return 0
  sed -i -E "/WSGIDaemonProcess/{/maximum-requests/! s/\$/ maximum-requests=$WSGI_MAX_REQUESTS/}" \
    /etc/apache2/sites-available/*.conf /etc/apache2/conf-available/*.conf 2>/dev/null || true
}
restart() {
  local u
  wsgi_recycle
  for u in "$@"; do
    if have_unit "$u"; then systemctl restart "$u"; systemctl enable "$u" >/dev/null 2>&1 || true; fi
  done
}
wait_http() {  # wait_http <url> [tries]
  local i
  for i in $(seq 1 "${2:-60}"); do
    curl -s -o /dev/null --max-time 3 "$1" && return 0
    sleep 2
  done
  log "TIMEOUT waiting for $1"; return 1
}
os() { openstack --os-cloud admin "$@"; }

authtoken() {  # authtoken <conf> <service-user>
  local f=$1 u=$2
  cset "$f" keystone_authtoken www_authenticate_uri "http://$CTL:5000"
  cset "$f" keystone_authtoken auth_url "http://$CTL:5000"
  cset "$f" keystone_authtoken memcached_servers "$CTL:11211"
  cset "$f" keystone_authtoken auth_type password
  cset "$f" keystone_authtoken project_domain_name Default
  cset "$f" keystone_authtoken user_domain_name Default
  cset "$f" keystone_authtoken project_name service
  cset "$f" keystone_authtoken username "$u"
  cset "$f" keystone_authtoken password "$OS_PASS"
  cset "$f" keystone_authtoken service_token_roles service
  cset "$f" keystone_authtoken service_token_roles_required true
}
svc_creds() {  # svc_creds <conf> <section> <user>
  local f=$1 s=$2 u=$3
  cset "$f" "$s" auth_url "http://$CTL:5000/v3"
  cset "$f" "$s" auth_type password
  cset "$f" "$s" project_domain_name Default
  cset "$f" "$s" user_domain_name Default
  cset "$f" "$s" project_name service
  cset "$f" "$s" username "$u"
  cset "$f" "$s" password "$OS_PASS"
  cset "$f" "$s" region_name "$REGION"
}
service_user() {  # service_user <conf> <user>
  svc_creds "$1" service_user "$2"
  cdel "$1" service_user region_name
  cset "$1" service_user send_service_user_token true
}

# ---------------------------------------------------------------------------
step_prep() {
  log "prep: apt (IPv4 only), cloud archive '${UCA:-none}'"
  printf 'Acquire::ForceIPv4 "true";\nAcquire::Retries "5";\nAcquire::http::Timeout "30";\n' \
    > /etc/apt/apt.conf.d/99force-ipv4
  if [ -n "${APT_MIRROR:-}" ]; then   # e.g. http://br.archive.ubuntu.com/ubuntu
    sed -i -E "s#http://(archive|security)\.ubuntu\.com/ubuntu/?#$APT_MIRROR/#g" \
      /etc/apt/sources.list /etc/apt/sources.list.d/ubuntu.sources 2>/dev/null || true
  fi
  apt-get update -q >/dev/null
  $APT install software-properties-common crudini curl jq >/dev/null
  if [ -n "$UCA" ]; then
    add-apt-repository -y "cloud-archive:$UCA" >/dev/null
    apt-get update -q >/dev/null
  fi
  $APT dist-upgrade >/dev/null
  mkdir -p /etc/openstack
  cat > /etc/openstack/clouds.yaml <<EOF
clouds:
  admin:
    auth:
      auth_url: http://$CTL:5000/v3
      username: admin
      password: $OS_PASS
      project_name: admin
      user_domain_name: Default
      project_domain_name: Default
    region_name: $REGION
    interface: public
    identity_api_version: 3
EOF
  chmod 644 /etc/openstack/clouds.yaml
}

step_base() {
  log "base: mariadb, rabbitmq, memcached, client"
  $APT install mariadb-server python3-pymysql rabbitmq-server memcached python3-memcache \
       python3-openstackclient >/dev/null
  cat > /etc/mysql/mariadb.conf.d/99-openstack.cnf <<EOF
[mysqld]
bind-address = 0.0.0.0
default-storage-engine = innodb
innodb_file_per_table = on
max_connections = 4096
collation-server = utf8_general_ci
character-set-server = utf8
EOF
  systemctl restart mariadb
  local db
  for db in keystone glance placement nova nova_api nova_cell0 neutron cinder; do
    local user=${db%%_*}
    mysql -e "CREATE DATABASE IF NOT EXISTS $db;
              GRANT ALL PRIVILEGES ON $db.* TO '$user'@'localhost' IDENTIFIED BY '$OS_PASS';
              GRANT ALL PRIVILEGES ON $db.* TO '$user'@'%' IDENTIFIED BY '$OS_PASS';"
  done
  rabbitmqctl list_users | grep -q '^openstack' || rabbitmqctl add_user openstack "$OS_PASS"
  rabbitmqctl change_password openstack "$OS_PASS" >/dev/null
  rabbitmqctl set_permissions openstack ".*" ".*" ".*" >/dev/null
  sed -i "s/^-l .*/-l 0.0.0.0/" /etc/memcached.conf
  systemctl restart memcached
}

step_keystone() {
  log "keystone"
  $APT install keystone >/dev/null
  local f=/etc/keystone/keystone.conf
  cset $f database connection "mysql+pymysql://keystone:$OS_PASS@$CTL/keystone"
  cset $f token provider fernet
  su -s /bin/sh -c "keystone-manage db_sync" keystone
  keystone-manage fernet_setup --keystone-user keystone --keystone-group keystone
  keystone-manage credential_setup --keystone-user keystone --keystone-group keystone
  keystone-manage bootstrap --bootstrap-password "$OS_PASS" \
    --bootstrap-admin-url "http://$CTL:5000/v3/" \
    --bootstrap-internal-url "http://$CTL:5000/v3/" \
    --bootstrap-public-url "http://$CTL:5000/v3/" \
    --bootstrap-region-id "$REGION"
  grep -q '^ServerName' /etc/apache2/apache2.conf || echo "ServerName $(hostname)" >> /etc/apache2/apache2.conf
  systemctl restart apache2
  wait_http "http://$CTL:5000/v3"

  os project show service >/dev/null 2>&1 || os project create --domain default --description "Service Project" service >/dev/null
  os role show service >/dev/null 2>&1 || os role create service >/dev/null
  os role show member  >/dev/null 2>&1 || os role create member >/dev/null
  local u
  for u in glance placement nova neutron cinder; do
    os user show "$u" >/dev/null 2>&1 || os user create --domain default --password "$OS_PASS" "$u" >/dev/null
    os role add --project service --user "$u" admin
    os role add --project service --user "$u" service
  done
  endpoint() {  # endpoint <name> <type> <description> <url>
    os service show "$2" >/dev/null 2>&1 || os service create --name "$1" --description "$3" "$2" >/dev/null
    local i
    for i in public internal admin; do
      os endpoint list --service "$2" --interface "$i" -f value -c ID | grep -q . ||
        os endpoint create --region "$REGION" "$2" "$i" "$4" >/dev/null
    done
  }
  endpoint glance    image     "OpenStack Image"         "http://$CTL:9292"
  endpoint placement placement "Placement API"           "http://$CTL:8778"
  endpoint nova      compute   "OpenStack Compute"       "http://$CTL:8774/v2.1"
  endpoint neutron   network   "OpenStack Networking"    "http://$CTL:9696"
  endpoint cinderv3  volumev3  "OpenStack Block Storage" "http://$CTL:8776/v3/%(project_id)s"
}

step_glance() {
  log "glance"
  $APT install glance >/dev/null
  local f=/etc/glance/glance-api.conf
  cset $f database connection "mysql+pymysql://glance:$OS_PASS@$CTL/glance"
  authtoken $f glance
  cset $f paste_deploy flavor keystone
  cset $f DEFAULT enabled_backends "fs:file"
  cset $f glance_store default_backend fs
  cset $f fs filesystem_store_datadir /var/lib/glance/images/
  su -s /bin/sh -c "glance-manage db_sync" glance >/dev/null 2>&1
  restart glance-api
  wait_http "http://$CTL:9292"
}

step_placement() {
  log "placement"
  $APT install placement-api >/dev/null
  local f=/etc/placement/placement.conf
  cset $f placement_database connection "mysql+pymysql://placement:$OS_PASS@$CTL/placement"
  cset $f api auth_strategy keystone
  authtoken $f placement
  su -s /bin/sh -c "placement-manage db sync" placement
  systemctl restart apache2
  wait_http "http://$CTL:8778"
}

nova_common_conf() {
  local f=/etc/nova/nova.conf
  cset $f DEFAULT transport_url "rabbit://openstack:$OS_PASS@$CTL:5672/"
  cset $f DEFAULT my_ip "$IP"
  cset $f api auth_strategy keystone
  authtoken $f nova
  service_user $f nova
  cset $f vnc enabled true
  cset $f vnc server_listen 0.0.0.0
  cset $f vnc server_proxyclient_address "$IP"
  cset $f vnc novncproxy_base_url "http://$CTL:6080/vnc_auto.html"
  cset $f glance api_servers "http://$CTL:9292"
  cset $f oslo_concurrency lock_path /var/lib/nova/tmp
  svc_creds $f placement placement
  svc_creds $f neutron neutron
  cset $f neutron service_metadata_proxy true
  cset $f neutron metadata_proxy_shared_secret "$OS_PASS"
  cset $f cinder os_region_name "$REGION"
}

step_nova() {
  log "nova (controller + compute)"
  $APT install nova-api nova-conductor nova-scheduler nova-novncproxy >/dev/null
  local f=/etc/nova/nova.conf
  cset $f api_database connection "mysql+pymysql://nova:$OS_PASS@$CTL/nova_api"
  cset $f database connection "mysql+pymysql://nova:$OS_PASS@$CTL/nova"
  nova_common_conf
  cset $f scheduler discover_hosts_in_cells_interval 60
  su -s /bin/sh -c "nova-manage api_db sync" nova
  su -s /bin/sh -c "nova-manage cell_v2 map_cell0" nova
  su -s /bin/sh -c "nova-manage cell_v2 list_cells" nova 2>/dev/null | grep -q ' cell1 ' ||
    su -s /bin/sh -c "nova-manage cell_v2 create_cell --name=cell1 --verbose" nova
  su -s /bin/sh -c "nova-manage db sync" nova
  # Up to 2024.1 the nova-api service serves compute (8774) AND metadata (8775),
  # and nova-api-metadata conflicts with it. In 2026.1 nova-api is an Apache
  # WSGI app on 8774 only: metadata needs the separate nova-api-metadata package.
  if ! apt-cache show --no-all-versions nova-api-metadata 2>/dev/null | grep -q '^Conflicts:.*nova-api'; then
    $APT install nova-api-metadata >/dev/null
    a2ensite -q nova-api-metadata >/dev/null 2>&1 || true
  fi
  restart nova-api nova-scheduler nova-conductor nova-novncproxy apache2
  wait_http "http://$CTL:8774"
  wait_http "http://$CTL:8775"
  step_nova_compute
  su -s /bin/sh -c "nova-manage cell_v2 discover_hosts --verbose" nova
}

step_nova_compute() {
  log "nova-compute"
  $APT install nova-compute open-iscsi >/dev/null
  nova_common_conf
  local virt=kvm
  [ -e /dev/kvm ] || virt=qemu
  cset /etc/nova/nova-compute.conf libvirt virt_type "$virt"
  # Without iscsid there is no initiator name and every Cinder attach fails with
  # "Connector doesn't have required information: initiator".
  systemctl enable --now iscsid >/dev/null 2>&1
  restart libvirtd nova-compute
}

neutron_agent_conf() {
  local f=/etc/neutron/neutron.conf
  cset $f DEFAULT transport_url "rabbit://openstack:$OS_PASS@$CTL:5672/"
  cset $f DEFAULT auth_strategy keystone
  cset $f DEFAULT core_plugin ml2
  authtoken $f neutron
  cset $f oslo_concurrency lock_path /var/lib/neutron/tmp
  local o=/etc/neutron/plugins/ml2/openvswitch_agent.ini
  cset $o ovs local_ip "$IP"
  cset $o agent tunnel_types vxlan
  cset $o securitygroup enable_security_group true
  cset $o securitygroup firewall_driver openvswitch
}

# ML2/OVN: no L3/DHCP/OVS agents. OVN central + controller on the same host,
# Geneve tenant networks, the OVN metadata agent.
step_neutron_ovn() {
  log "neutron (ML2/OVN, geneve)"
  $APT install neutron-server neutron-plugin-ml2 ovn-central ovn-host neutron-ovn-metadata-agent >/dev/null
  local f=/etc/neutron/neutron.conf
  cset $f database connection "mysql+pymysql://neutron:$OS_PASS@$CTL/neutron"
  cset $f DEFAULT transport_url "rabbit://openstack:$OS_PASS@$CTL:5672/"
  cset $f DEFAULT auth_strategy keystone
  cset $f DEFAULT core_plugin ml2
  cset $f DEFAULT service_plugins ovn-router
  cset $f DEFAULT notify_nova_on_port_status_changes true
  cset $f DEFAULT notify_nova_on_port_data_changes true
  authtoken $f neutron
  svc_creds $f nova nova
  cset $f oslo_concurrency lock_path /var/lib/neutron/tmp
  local m=/etc/neutron/plugins/ml2/ml2_conf.ini
  cset $m ml2 type_drivers flat,vlan,geneve
  cset $m ml2 tenant_network_types geneve
  cset $m ml2 mechanism_drivers ovn
  cset $m ml2 extension_drivers port_security
  cset $m ml2_type_flat flat_networks physnet1
  cset $m ml2_type_geneve vni_ranges 1:65536
  cset $m ml2_type_geneve max_header_size 38
  cset $m securitygroup enable_security_group true
  cset $m ovn ovn_nb_connection "tcp:$CTL:6641"
  cset $m ovn ovn_sb_connection "tcp:$CTL:6642"
  cset $m ovn ovn_l3_scheduler leastloaded
  cset $m ovn ovn_metadata_enabled true
  systemctl enable --now ovn-central ovn-host >/dev/null 2>&1
  ovn-nbctl set-connection ptcp:6641:0.0.0.0 -- set connection . inactivity_probe=60000
  ovn-sbctl set-connection ptcp:6642:0.0.0.0 -- set connection . inactivity_probe=60000
  step_extnet
  ovs-vsctl set open . external-ids:ovn-remote="tcp:$CTL:6642" external-ids:ovn-encap-type=geneve \
     external-ids:ovn-encap-ip="$IP" external-ids:ovn-bridge-mappings=physnet1:br-ex \
     external-ids:ovn-cms-options=enable-chassis-as-gw
  # Nova's os-vif plugs ports through OVSDB on tcp:127.0.0.1:6640. With ML2/OVS
  # the Neutron agent opens that listener; with OVN nobody does.
  ovs-vsctl set-manager ptcp:6640:127.0.0.1
  local a=/etc/neutron/neutron_ovn_metadata_agent.ini
  cset $a DEFAULT nova_metadata_host "$CTL"
  cset $a DEFAULT metadata_proxy_shared_secret "$OS_PASS"
  cset $a ovs ovsdb_connection unix:/var/run/openvswitch/db.sock
  cset $a ovn ovn_sb_connection "tcp:$CTL:6642"
  su -s /bin/sh -c "neutron-db-manage --config-file /etc/neutron/neutron.conf \
     --config-file /etc/neutron/plugins/ml2/ml2_conf.ini upgrade head" neutron >/dev/null 2>&1
  restart ovn-host neutron-server neutron-api neutron-rpc-server neutron-periodic-workers apache2 \
          neutron-ovn-metadata-agent
  restart nova-api nova-scheduler nova-conductor nova-compute
  wait_http "http://$CTL:9696"
}

step_neutron() {
  if [ "$NET_DRIVER" = ovn ]; then step_neutron_ovn; return; fi
  log "neutron (ML2/OVS, vxlan)"
  $APT install neutron-server neutron-plugin-ml2 neutron-openvswitch-agent neutron-l3-agent \
       neutron-dhcp-agent neutron-metadata-agent >/dev/null
  local f=/etc/neutron/neutron.conf
  cset $f database connection "mysql+pymysql://neutron:$OS_PASS@$CTL/neutron"
  cset $f DEFAULT service_plugins router
  cset $f DEFAULT notify_nova_on_port_status_changes true
  cset $f DEFAULT notify_nova_on_port_data_changes true
  svc_creds $f nova nova
  neutron_agent_conf
  local m=/etc/neutron/plugins/ml2/ml2_conf.ini
  cset $m ml2 type_drivers flat,vlan,vxlan
  cset $m ml2 tenant_network_types vxlan
  cset $m ml2 mechanism_drivers openvswitch
  cset $m ml2 extension_drivers port_security
  cset $m ml2_type_flat flat_networks physnet1
  cset $m ml2_type_vxlan vni_ranges 1:1000
  cset /etc/neutron/plugins/ml2/openvswitch_agent.ini ovs bridge_mappings physnet1:br-ex
  cset /etc/neutron/l3_agent.ini DEFAULT interface_driver openvswitch
  cset /etc/neutron/dhcp_agent.ini DEFAULT interface_driver openvswitch
  cset /etc/neutron/dhcp_agent.ini DEFAULT enable_isolated_metadata true
  cset /etc/neutron/metadata_agent.ini DEFAULT nova_metadata_host "$CTL"
  cset /etc/neutron/metadata_agent.ini DEFAULT metadata_proxy_shared_secret "$OS_PASS"
  su -s /bin/sh -c "neutron-db-manage --config-file /etc/neutron/neutron.conf \
     --config-file /etc/neutron/plugins/ml2/ml2_conf.ini upgrade head" neutron >/dev/null 2>&1
  step_extnet
  restart neutron-server neutron-api neutron-rpc-server neutron-periodic-workers apache2 \
          neutron-openvswitch-agent neutron-dhcp-agent neutron-metadata-agent neutron-l3-agent
  restart nova-api nova-scheduler nova-conductor nova-compute
  wait_http "http://$CTL:9696"
}

# External bridge: the host is the gateway of the external network and NATs it.
# Not persistent across reboots; re-run `aio.sh extnet` after one.
step_extnet() {
  ovs-vsctl --may-exist add-br br-ex
  ip addr show dev br-ex | grep -q "$EXT_NET.1/" || ip addr add "$EXT_NET.1/24" dev br-ex
  ip link set br-ex up
  sysctl -q -w net.ipv4.ip_forward=1
  iptables -t nat -C POSTROUTING -s "$EXT_NET.0/24" -o "$IFACE" -j MASQUERADE 2>/dev/null ||
    iptables -t nat -A POSTROUTING -s "$EXT_NET.0/24" -o "$IFACE" -j MASQUERADE
}

step_neutron_compute() {
  log "neutron-openvswitch-agent (compute)"
  $APT install neutron-openvswitch-agent >/dev/null
  neutron_agent_conf
  restart neutron-openvswitch-agent nova-compute
}

# Live migration between computes: libvirt over TCP without auth. Lab only
# (acceptable here because the hosts sit in a private VPC behind a security group).
step_livemig() {
  log "live migration: libvirt TCP listener"
  grep -q '^auth_tcp' /etc/libvirt/libvirtd.conf || echo 'auth_tcp = "none"' >> /etc/libvirt/libvirtd.conf
  systemctl stop libvirtd.service libvirtd.socket libvirtd-ro.socket libvirtd-admin.socket 2>/dev/null || true
  systemctl enable --now libvirtd-tcp.socket >/dev/null 2>&1
  systemctl start libvirtd.service
  cset /etc/nova/nova.conf libvirt live_migration_scheme tcp
  cset /etc/nova/nova.conf libvirt live_migration_inbound_addr "$IP"
  # Nested KVM (MGC): libvirt reports the host CPU as Icelake, but KVM can only
  # provide Snowridge, so Nova's own pre-check fails even between identical
  # hosts. libvirt still validates the guest CPU during the migration itself.
  cset /etc/nova/nova.conf workarounds skip_cpu_compare_on_dest true
  restart nova-compute
}

step_cinder() {
  log "cinder (LVM on loop file)"
  $APT install cinder-api cinder-scheduler cinder-volume lvm2 thin-provisioning-tools tgt >/dev/null
  if ! vgs cinder-volumes >/dev/null 2>&1; then
    truncate -s 40G /var/lib/cinder-volumes.img
    local loop; loop=$(losetup -f --show /var/lib/cinder-volumes.img)
    pvcreate -q "$loop"; vgcreate -q cinder-volumes "$loop"
  fi
  local f=/etc/cinder/cinder.conf
  cset $f database connection "mysql+pymysql://cinder:$OS_PASS@$CTL/cinder"
  cset $f DEFAULT transport_url "rabbit://openstack:$OS_PASS@$CTL:5672/"
  cset $f DEFAULT auth_strategy keystone
  cset $f DEFAULT my_ip "$IP"
  cset $f DEFAULT enabled_backends lvm
  cset $f DEFAULT glance_api_servers "http://$CTL:9292"
  authtoken $f cinder
  service_user $f cinder
  svc_creds $f nova nova
  cset $f lvm volume_driver cinder.volume.drivers.lvm.LVMVolumeDriver
  cset $f lvm volume_group cinder-volumes
  cset $f lvm target_protocol iscsi
  cset $f lvm target_helper tgtadm
  cset $f lvm volume_backend_name lvm
  cset $f oslo_concurrency lock_path /var/lib/cinder/tmp
  # tgt must load the target definitions Cinder writes, or exports fail with
  # "Create export for volume failed (Resource could not be found.)".
  echo 'include /var/lib/cinder/volumes/*' > /etc/tgt/conf.d/cinder.conf
  su -s /bin/sh -c "cinder-manage db sync" cinder >/dev/null 2>&1
  restart tgt cinder-scheduler cinder-volume cinder-api apache2 nova-api
  wait_http "http://$CTL:8776"
}

step_post() {
  log "post: flavors, external network"
  os flavor show m1.tiny  >/dev/null 2>&1 || os flavor create --ram 512  --disk 1  --vcpus 1 m1.tiny  >/dev/null
  os flavor show m1.small >/dev/null 2>&1 || os flavor create --ram 1024 --disk 5  --vcpus 1 m1.small >/dev/null
  os flavor show m1.medium >/dev/null 2>&1 || os flavor create --ram 2048 --disk 10 --vcpus 2 m1.medium >/dev/null
  os network show external >/dev/null 2>&1 || os network create --external --share \
     --provider-network-type flat --provider-physical-network physnet1 external >/dev/null
  os subnet show external-subnet >/dev/null 2>&1 || os subnet create --network external --no-dhcp \
     --subnet-range "$EXT_NET.0/24" --gateway "$EXT_NET.1" \
     --allocation-pool "start=$EXT_NET.100,end=$EXT_NET.200" external-subnet >/dev/null
  log "services:"; os compute service list -f value -c Binary -c Host -c State
  os network agent list -f value -c "Agent Type" -c Alive
  ! command -v ovn-sbctl >/dev/null || ovn-sbctl show 2>/dev/null | head -5
  os volume service list -f value -c Binary -c State
}

run() {
  local s start
  for s in "$@"; do
    start=$(date +%s)
    "step_$s"
    echo "STEP_TIME $s $(( $(date +%s) - start ))s"
  done
}

case "${1:-all}" in
  all)
    if [ "$ROLE" = compute ]; then run prep nova_compute neutron_compute livemig
    else run prep base keystone glance placement nova neutron cinder post; fi
    log "DONE ($ROLE, UCA='${UCA:-none}', $(lsb_release -rs))" ;;
  *) run "$@" ;;
esac
