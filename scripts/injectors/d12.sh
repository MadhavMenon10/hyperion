#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
gssh t1 "sudo sed -i -E \"s/^-t [0-9]+/-t 1/\" /etc/memcached.conf && sudo systemctl restart memcached"
before=$(wc -l < "$LOADGEN_OUT" 2>/dev/null || echo 0)
systemctl restart hyperion-loadgen
for _ in $(seq 1 60); do
    if (( $(wc -l < "$LOADGEN_OUT" 2>/dev/null || echo 0) > before )); then
        log "D12 injected"
        exit 0
    fi
    sleep 2
done
echo "D12: the load generator wrote no window within 120 s of its restart" >&2
exit 1
