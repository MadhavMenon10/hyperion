#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "nohup stress-ng --vm 1 --vm-bytes 1200M --vm-keep --vm-hang 0 >/dev/null 2>&1 &"
sleep 10
virsh setmem t1 1572864 --live >/dev/null
log "D6: t1 balloon shrunk to 1536 MiB with 1200 MiB held by another process, so memcached pages swap"
