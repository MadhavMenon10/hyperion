#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
cg="$(vm_cgroup t1)"
echo "55000 100000" > "$cg/cpu.max"
log "D1: t1 capped at 0.55 CPU through cpu.max, about 87% of the ~0.48 CPU it used at 2,500 requests/s in session 4b"
