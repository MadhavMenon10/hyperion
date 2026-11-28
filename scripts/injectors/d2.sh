#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
pin_vm t2 3
gssh t2 'nohup stress-ng --cpu 1 --timeout 0 >/dev/null 2>&1 &'
log "D2: busy t2 pinned onto CPU 3, one of t1's two CPUs"
