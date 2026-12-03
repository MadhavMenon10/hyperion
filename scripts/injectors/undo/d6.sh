#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t1 "pkill -f '^stress-ng' || true"
log "D6 undo: t1's 1200 MiB stress-ng stopped; the balloon restore returns t1's memory to clean"
