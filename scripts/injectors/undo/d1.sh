#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
log "D1 undo: nothing outside the reference-fix knob to stop; the cpu.max restore returns t1 to clean"
