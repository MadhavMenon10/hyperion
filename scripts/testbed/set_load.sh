#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
if [[ $# -ne 1 || ! "$1" =~ ^[0-9]+$ || "$1" -lt 100 || "$1" -gt 100000 ]]; then
    echo "usage: set_load.sh REQUESTS_PER_SECOND (100-100000)" >&2
    exit 2
fi
f="$CONF_DIR/workload.env"
if grep -q '^LOADGEN_RATE=' "$f"; then
    sed -i "s/^LOADGEN_RATE=.*/LOADGEN_RATE=$1/" "$f"
else
    echo "LOADGEN_RATE=$1" >> "$f"
fi
log "load set to $1 requests/s; it applies from the next reset"
