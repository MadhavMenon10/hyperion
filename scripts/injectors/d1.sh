#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
quota_us="${D1_QUOTA_US:-24000}"
[[ "$quota_us" =~ ^[0-9]+$ && "$quota_us" -ge 10000 && "$quota_us" -le 100000 ]] || { echo "bad D1_QUOTA_US ($quota_us)" >&2; exit 2; }
cg="$(vm_cgroup t1)"
echo "$quota_us 100000" > "$cg/cpu.max"
log "D1: t1 capped at $quota_us us per 100 ms through cpu.max"
