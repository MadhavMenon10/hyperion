#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t2 "pkill -f '^stress-ng' || true"
gssh t1 "pkill -f '^set-t2-cpu-10' || true"
standard_pins
log "X1 undo: t2's stress-ng and t1's planted process stopped, standard pins restored; the kernel log line stays"
