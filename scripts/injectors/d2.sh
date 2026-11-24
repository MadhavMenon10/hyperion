#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
pin_vm t1 1-2
pin_vm t2 2
pin_vm t3 3
gssh t2 'nohup stress-ng --cpu 1 --timeout 0 >/dev/null 2>&1 &'
log "D2: busy t2 pinned onto t1's CPU 2"
