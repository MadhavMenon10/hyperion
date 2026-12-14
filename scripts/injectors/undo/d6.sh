#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
log "D6 undo: nothing outside the reference-fix knob to stop; the balloon restore returns t1's memory, and swapped pages return as memcached reads them"
