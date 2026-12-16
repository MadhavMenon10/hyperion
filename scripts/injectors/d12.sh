#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "sudo sed -i -E \"s/^-t [0-9]+/-t 1/\" /etc/memcached.conf && sudo systemctl restart memcached"
started=$(date +%s)
systemctl restart hyperion-loadgen
if ! loadgen_window_after "$started" 140 || [[ ! -s "$LOADGEN_OUT" ]]; then
    echo "D12: the load generator wrote no window within 140 s of its restart" >&2
    exit 1
fi
log "D12 injected"
