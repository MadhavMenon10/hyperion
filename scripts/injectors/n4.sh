#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t2 'nohup stress-ng --cpu 1 --timeout 0 >/dev/null 2>&1 &'
log "N4: busy t2, pinned away from t1"
