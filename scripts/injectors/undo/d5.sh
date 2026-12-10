#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
echo 2 > /sys/kernel/mm/ksm/run
taskset -pc "0-$(( $(nproc) - 1 ))" "$(pgrep -x ksmd)" >/dev/null
log "D5 undo done"
