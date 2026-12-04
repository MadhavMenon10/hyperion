#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t2 "pkill -f '^stress-ng' || true"
standard_pins
log "TR1 undo: t2's stress-ng stopped, standard pins (t2's emulator thread included) restored"
