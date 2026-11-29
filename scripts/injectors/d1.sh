#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
cg="$(vm_cgroup t1)"
echo "50000 100000" > "$cg/cpu.max"
log "D1: t1 capped at 0.5 CPU through cpu.max, about 88% of the ~0.44 CPU it uses at 2,500 requests/s"
