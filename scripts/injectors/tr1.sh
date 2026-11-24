#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
pin_vm t1 1-2
pin_vm t2 1-2
pin_vm t3 3
gssh t2 "nohup stress-ng --matrix 1 --timeout 0 >/dev/null 2>&1 &"
log "TR1: busy t2 shares t1 CPUs 1-2; t1 needs latency, t2 needs throughput"
