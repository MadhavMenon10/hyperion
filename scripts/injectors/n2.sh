#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
source "$CONF_DIR/workload.env"
standard_pins
start_loadgen 400000
log "N2: offered load raised to 400000 requests/s, above what t1 can serve"
