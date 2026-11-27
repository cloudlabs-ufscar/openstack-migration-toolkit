#!/bin/bash
# Manage the Magalu Cloud multi-version OpenStack lab for migration-toolkit.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$ROOT/../.." && pwd)"
cd "$ROOT"
[ -f lab.env ] && . ./lab.env
SSH="ssh -F $ROOT/ssh_config"
SCP="scp -F $ROOT/ssh_config -q"

mkdir -p secrets logs results
[ -f secrets/os_pass ] || (umask 077; openssl rand -hex 12 > secrets/os_pass)
OS_PASS="$(cat secrets/os_pass)"

profile() {
  local line
  line=$(grep -E "^$1[[:space:]]" profiles.conf) || { echo "unknown host $1"; exit 1; }
  read -r _ UCA EXT_OCTET EXTRA <<<"$line"
  [ "$UCA" = "-" ] && UCA=""
  return 0
}

cmd="${1:-}"; shift || true
case "$cmd" in
  up)
    (cd terraform && tofu init -input=false >/dev/null && tofu apply -input=false -auto-approve)
    ;;
  down)
    (cd terraform && tofu destroy -input=false -auto-approve)
    ;;
  ssh)
    h="$1"; shift; $SSH "$h" "$@"
    ;;
  install)
    h="$1"; shift; profile "$h"
    $SSH "$h" 'mkdir -p ~/omt'
    $SCP install/aio.sh "$h:omt/"
    $SSH "$h" "set -o pipefail; sudo env OS_PASS='$OS_PASS' UCA='$UCA' EXT_OCTET='$EXT_OCTET' APT_MIRROR='${APT_MIRROR:-}' $EXTRA bash ~/omt/aio.sh ${*:-all} 2>&1 | sudo tee -a /var/log/omt-install.log"
    ;;
  driver)
    $SSH driver 'mkdir -p ~/omt ~/.config/openstack'
    $SCP -p install/driver.sh driver:omt/
    $SSH driver 'bash ~/omt/driver.sh'
    pub=$($SSH driver 'cat ~/.ssh/id_ed25519.pub')
    hosts=$(awk '/^Host /{h=$2} /HostName/{if (h!="*" && h!="driver") print h":"$2}' ssh_config)
    {
      echo "clouds:"
      for hp in $hosts; do
        h=${hp%%:*}; ip=${hp##*:}
        for proj in admin acme blog; do
          name=$h
          [ "$proj" != "admin" ] && name="$h-$proj"
          printf '  %s:\n    auth:\n      auth_url: http://%s:5000/v3\n      username: admin\n      password: %s\n      project_name: %s\n      user_domain_name: Default\n      project_domain_name: Default\n    region_name: RegionOne\n    interface: public\n    identity_api_version: 3\n' \
            "$name" "$ip" "$OS_PASS" "$proj"
        done
      done
    } > secrets/clouds.yaml
    {
      printf 'Host *\n  StrictHostKeyChecking no\n  UserKnownHostsFile /dev/null\n  LogLevel ERROR\n'
      for hp in $hosts; do
        printf 'Host %s\n  HostName %s\n  User ubuntu\n' "${hp%%:*}" "${hp##*:}"
      done
    } > secrets/driver_ssh_config
    for hp in $hosts; do
      $SSH "${hp%%:*}" "grep -q omt-lab ~/.ssh/authorized_keys || echo '$pub' >> ~/.ssh/authorized_keys"
    done
    $SCP secrets/clouds.yaml driver:.config/openstack/clouds.yaml.new
    $SCP secrets/driver_ssh_config driver:.ssh/config.new
    $SSH driver 'chmod 600 ~/.config/openstack/clouds.yaml.new ~/.ssh/config.new
                 mv ~/.config/openstack/clouds.yaml.new ~/.config/openstack/clouds.yaml
                 mv ~/.ssh/config.new ~/.ssh/config'
    ;;
  sync-toolkit)
    $SSH driver 'mkdir -p ~/omt/openstack-migration-toolkit'
    tar -C "$REPO" --exclude='.venv' --exclude='.tox' --exclude='.git' \
      --exclude='tools/mgc-lab/.terraform' --exclude='tools/mgc-lab/*.tfstate*' \
      --exclude='tools/mgc-lab/secrets' -czf - . | \
      $SSH driver 'tar -C ~/omt/openstack-migration-toolkit -xzf - && ~/omt/venv/bin/pip install -q -e ~/omt/openstack-migration-toolkit'
    ;;
  *)
    echo "Usage: $0 {up|down|ssh|install|driver|sync-toolkit}"
    exit 1
    ;;
esac
