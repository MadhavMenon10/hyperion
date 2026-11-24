#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
pin_vm t1 1-2
pin_vm t2 3
pin_vm t3 3
cg="$(vm_cgroup t1)"
echo "60000 100000" > "$cg/cpu.max"
log "D1: t1 capped at 0.6 CPU through cpu.max"
