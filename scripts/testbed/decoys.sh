#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
echo 150 > /sys/kernel/mm/ksm/pages_to_scan
echo 30 > /sys/kernel/mm/ksm/sleep_millisecs
echo 50 > /proc/sys/vm/swappiness
for vm in "${VMS[@]}"; do
    gssh "$vm" "sudo sysctl -q -w vm.dirty_expire_centisecs=2500 net.core.netdev_max_backlog=2000 vm.swappiness=50 && echo 400000 | sudo tee /sys/kernel/debug/sched/migration_cost_ns >/dev/null"
done
log "decoys applied: harmless standing settings that differ from stock"
