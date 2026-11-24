#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
gssh t2 "nohup stress-ng --matrix 1 --timeout 0 >/dev/null 2>&1 &"
log "G2: t2 runs a matrix batch job on stock settings; goal is its throughput"
