#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
log "G1: stock settings, no fault; VMs float over CPUs 1-3"
