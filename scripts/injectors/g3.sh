#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
log "G3: stock settings, t1 comfortably within its latency target; goal is lower host CPU"
