#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
umask 022

if (( EUID != 0 )) || [[ ! -f /var/lib/ship/ready ]]; then
    echo 'ship maintain: run as root on a server prepared by ship setup' >&2
    exit 1
fi

apt-get -o APT::Update::Error-Mode=any update </dev/null
apt-get -y -o DPkg::Lock::Timeout=180 -o DPkg::Options::=--force-confold --with-new-pkgs upgrade </dev/null
