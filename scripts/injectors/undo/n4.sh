#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t2 "pkill -f '^stress-ng .*--timeout 0' || true"
log "N4 undo done"
