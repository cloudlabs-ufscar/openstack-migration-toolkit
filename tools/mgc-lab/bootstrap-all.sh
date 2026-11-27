#!/bin/bash
# Provision MGC VMs and install all OpenStack profiles + driver in parallel.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

mkdir -p logs secrets results

cat > lab.env <<EOF
set -a; . /home/lucas/Documents/cloudlabs/k8s-mgc-deploy/.env; set +a
export TF_VAR_ssh_private_key_path="\$SSH_KEY_PATH"
export TF_VAR_allowed_cidr="$(curl -4 -s https://ifconfig.me)/32"
export APT_MIRROR="http://br.archive.ubuntu.com/ubuntu"
EOF

echo "[bootstrap] Running ./lab.sh up ..."
./lab.sh up

echo "[bootstrap] Waiting for SSH reachability ..."
for h in driver j-yoga n-gazpacho n-gazpacho-ovn; do
  ok=0
  for i in $(seq 1 45); do
    if ./lab.sh ssh "$h" 'echo ready' >/dev/null 2>&1; then
      ok=1
      echo "[bootstrap] SSH ready: $h"
      break
    fi
    sleep 5
  done
  if [ "$ok" != "1" ]; then
    echo "[bootstrap] ERROR: SSH timeout on $h"
    exit 1
  fi
done

echo "[bootstrap] Starting parallel OpenStack installations ..."
./lab.sh install j-yoga > logs/install-j-yoga.log 2>&1 &
pid1=$!
./lab.sh install n-gazpacho > logs/install-n-gazpacho.log 2>&1 &
pid2=$!
./lab.sh install n-gazpacho-ovn > logs/install-n-gazpacho-ovn.log 2>&1 &
pid3=$!
./lab.sh driver > logs/install-driver.log 2>&1 &
pid4=$!

rc=0
for p in $pid1 $pid2 $pid3 $pid4; do
  if ! wait "$p"; then
    rc=1
  fi
done

if [ "$rc" != "0" ]; then
  echo "[bootstrap] ERROR: One or more installations failed:"
  tail -n 30 logs/*.log
  exit 1
fi

# Re-run driver step at the end to ensure SSH keys & clouds.yaml are synced.
./lab.sh driver >> logs/install-driver.log 2>&1
echo "[bootstrap] ALL_MGC_CLUSTERS_READY"
