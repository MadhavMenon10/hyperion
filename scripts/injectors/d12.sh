#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "sudo sed -i -E \"s/^-t [0-9]+/-t 1/\" /etc/memcached.conf && sudo systemctl restart memcached"
log "D12: memcached in t1 restarted with one worker thread"
