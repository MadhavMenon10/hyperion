#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
echo 2 > /sys/kernel/mm/ksm/run
log "D5 undo: KSM stopped and every merged page unmerged; the ksm_run restore turns it off"
