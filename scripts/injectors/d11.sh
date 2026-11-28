#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
echo 0 > /sys/module/kvm/parameters/halt_poll_ns
log "D11: host halt polling off"
