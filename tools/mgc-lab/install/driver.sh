#!/bin/bash
# Prepare the driver VM: client tools, SSH key, and Ubuntu cloud image.
set -euo pipefail
echo 'Acquire::ForceIPv4 "true";' | sudo tee /etc/apt/apt.conf.d/99force-ipv4 >/dev/null
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -q >/dev/null
sudo apt-get install -y -q python3-venv jq qemu-utils >/dev/null

mkdir -p ~/omt/images ~/omt/results ~/.config/openstack
cd ~/omt
[ -d venv ] || python3 -m venv venv
venv/bin/pip install -q -U pip
venv/bin/pip install -q python-openstackclient openstacksdk oslo.config oslo.log
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519 -C omt-lab

[ -f images/jammy.img ] || curl -4 -sSL -o images/jammy.img \
  https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img
venv/bin/openstack --version
