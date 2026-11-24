#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
echo always > /sys/kernel/mm/transparent_hugepage/enabled
echo always > /sys/kernel/mm/transparent_hugepage/defrag
systemd-run --unit=hyperion-fragment --quiet --property=CPUAffinity=0 \
    stress-ng --vm 1 --vm-bytes 40% --vm-keep --vm-hang 0 --vm-madvise nohugepage
gssh t1 "sudo sysctl -q -w vm.drop_caches=3"
log "D4: host THP always with synchronous defrag; 40% of host memory held in 4K pages"
