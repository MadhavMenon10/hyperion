#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
log "G2: stock settings; t2's batch job is the stressng workload, started with the scenario's workloads, and its throughput is the goal"
