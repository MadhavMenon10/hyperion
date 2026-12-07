#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
source "$CONF_DIR/workload.env"
start_loadgen "$LOADGEN_RATE"
log "N2 undo: offered load back to $LOADGEN_RATE requests/s"
