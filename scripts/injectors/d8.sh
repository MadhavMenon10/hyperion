#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "sudo sysctl -q -w net.core.rmem_max=4096 net.core.somaxconn=16"
log "D8: t1 socket receive buffer limit 4096 bytes and listen backlog 16"
