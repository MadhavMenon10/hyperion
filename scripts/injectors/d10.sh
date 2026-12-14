#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "sudo sysctl -q -w vm.dirty_bytes=8388608 vm.dirty_background_bytes=4194304"
log "D10: t1 dirty limits 8 MB (vm.dirty_bytes) and 4 MB (vm.dirty_background_bytes), so the write log is throttled; vm.dirty_ratio and vm.dirty_background_ratio now read 0"
