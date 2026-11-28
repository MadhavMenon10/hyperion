#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
log "N1: healthy, each VM on its own CPUs, neighbors idle"
