#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
cg="$(vm_cgroup t1)"
echo "50000 100000" > "$cg/cpu.max"
log "D1: t1 capped at 0.50 CPU through cpu.max, just above the ~0.48 CPU it used at 2,500 requests/s; 0.55 (Dec 4) did not bind, 0.50 (Session 4b) gave 50-72 ms bursts"
