#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
pin_vm t1 1-2
pin_vm t2 3
pin_vm t3 3
log "N1: healthy, each VM on its own CPUs, neighbors idle"
