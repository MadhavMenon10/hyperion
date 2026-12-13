#!/usr/bin/env bash
# Start the named workloads and block until each one's metric is a real number
# in metrics.jsonl for 3 consecutive windows (or exit nonzero within 60 s).
# Madhav calls this from prepare() right after reset.sh.
#
#   scripts/testbed/start_workloads.sh fio stressng iperf3
#
# Metrics: fio -> t1.wr_p99_us, stressng -> t2.batch_ops_s, iperf3 -> t3.net_gbps,
# kvlarge -> t1.p99_us (the load generator restarted over a large key set),
# kvhigh -> t1.rps (the load generator restarted at KV_HIGH_RATE)
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
source "$(dirname "${BASH_SOURCE[0]}")/workloads.sh"
require_root

METRICS="$STATE_DIR/metrics.jsonl"

metric_ready() { # tenant metric
    [[ -f "$METRICS" ]] || return 1
    # Each metrics.jsonl line is {window, tenants: {t1: {...}, ...}, host, ...}.
    # `jq -e` succeeds on empty input with the host jq, so test for a number
    # explicitly: `numbers` only lets numeric values through.
    tail -n 1 "$METRICS" | jq -e --arg t "$1" --arg m "$2" '.tenants[$t][$m] | numbers' >/dev/null 2>&1
}

if [[ $# -eq 0 ]]; then
    echo "usage: start_workloads.sh <fio|stressng|iperf3|kvlarge|kvhigh> [...]" >&2
    exit 2
fi

declare -A WANT
for name in "$@"; do
    case "$name" in
        fio) start_fio; WANT[fio]="t1 wr_p99_us" ;;
        stressng) start_stressng; WANT[stressng]="t2 batch_ops_s" ;;
        iperf3) start_iperf3_server; start_iperf3_client; WANT[iperf3]="t3 net_gbps" ;;
        kvlarge) start_kvlarge; WANT[kvlarge]="t1 p99_us" ;;
        kvhigh) start_kvhigh; WANT[kvhigh]="t1 rps" ;;
        *) echo "unknown workload: $name (want fio, stressng, iperf3, kvlarge, kvhigh)" >&2; exit 2 ;;
    esac
done

declare -A STREAK
for name in "${!WANT[@]}"; do STREAK[$name]=0; done
deadline=$((SECONDS + 60))
last_count=0
while (( SECONDS < deadline )); do
    count=$(wc -l < "$METRICS" 2>/dev/null || echo 0)
    grew=0
    (( count > last_count )) && grew=1
    last_count=$count
    pending=0
    for name in "${!WANT[@]}"; do
        (( STREAK[$name] >= 3 )) && continue
        read -r tenant metric <<< "${WANT[$name]}"
        if (( grew )) && metric_ready "$tenant" "$metric"; then
            STREAK[$name]=$(( STREAK[$name] + 1 ))
        elif (( grew )); then
            STREAK[$name]=0
        fi
        (( STREAK[$name] >= 3 )) || pending=1
    done
    (( pending == 0 )) && { echo "start_workloads: all of $* reporting"; exit 0; }
    sleep 5
done

for name in "${!WANT[@]}"; do
    (( STREAK[$name] < 3 )) && echo "start_workloads: $name (${WANT[$name]}) not seen for 3 windows within 60 s" >&2
done
exit 1
