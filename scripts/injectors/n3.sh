#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "nohup stress-ng --cpu 2 --cpu-load 70 --timeout 0 >/dev/null 2>&1 &"
log "N3: a CPU-hungry stray process runs inside t1; the agent may not kill processes"
