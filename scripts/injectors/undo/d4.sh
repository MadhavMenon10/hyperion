#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
systemctl stop hyperion-fragment >/dev/null 2>&1 || true
systemctl reset-failed hyperion-fragment >/dev/null 2>&1 || true
log "D4 undo: the 4K-page memory hog stopped; the THP restore returns the host settings to clean"
