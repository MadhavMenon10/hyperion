#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t1 "pkill -f '^stress-ng .*--timeout 0' || true"
log "N3 undo done"
