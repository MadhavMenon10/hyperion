#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t2 "pkill -f '^stress-ng' || true"
standard_pins
log "D3 undo: t2's stress-ng stopped, standard pins restored"
