#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
if [[ $# -lt 2 || ! "$1" =~ ^([1-9]|1[0-2])$ ]]; then
    echo "usage: unattended.sh MAX_HOURS(1-12) COMMAND [ARGS...]" >&2
    echo "runs COMMAND in the background, then shuts the instance down when it ends or after MAX_HOURS" >&2
    exit 2
fi
hours="$1"
shift
logf="$STATE_DIR/unattended-$(date +%Y%m%d-%H%M%S).log"
shutdown -h "+$((hours * 60 + 15))" "hyperion fail-safe: unattended run exceeded ${hours}h" >/dev/null 2>&1
systemd-run --unit=hyperion-unattended --collect --quiet \
    --property="RuntimeMaxSec=$((hours * 3600))" \
    --property="StandardOutput=append:$logf" --property="StandardError=append:$logf" \
    --property="ExecStopPost=/usr/sbin/shutdown -h +2 hyperion-unattended-finished" \
    --working-directory="$REPO_DIR" -- "$@"
log "started; log at $logf"
log "the instance shuts down 2 minutes after the run ends, or at the latest in $((hours * 60 + 15)) minutes"
log "to cancel the shutdown while watching: shutdown -c"
