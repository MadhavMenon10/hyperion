#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
marker=/run/hyperion-prewarmed
if [[ -e "$marker" ]]; then
    exit 0
fi
log "first run since boot: reading the VM images once so a disk restored from an AMI is fast (several minutes)"
start=$SECONDS
for f in "$IMG_DIR"/*.qcow2; do
    fio --name=prewarm --filename="$f" --rw=read --bs=1M --iodepth=32 --ioengine=libaio --direct=1 --readonly >/dev/null &
done
wait
touch "$marker"
log "prewarm done in $((SECONDS - start)) s"
