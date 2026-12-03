#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
log "D11 undo: nothing outside the reference-fix knobs to stop; their restore returns the testbed to clean"
