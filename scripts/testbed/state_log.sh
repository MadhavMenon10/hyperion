#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
out="$STATE_DIR/raw/state-log.txt"
mkdir -p "$STATE_DIR/raw"
cpu_totals() {
    awk '/^cpu / {print $9, $2 + $3 + $4 + $5 + $6 + $7 + $8 + $9}' /proc/stat
}
t1_threads() {
    local qpid
    qpid="$(cat /run/libvirt/qemu/t1.pid 2>/dev/null || true)"
    [[ -n "$qpid" ]] || { echo "vcpu= vhost="; return; }
    ps -L -o psr=,comm= -p "$qpid" | awk '
        $2 == "CPU" && $3 ~ /\/KVM$/ {v = v (v ? "," : "") $1}
        $2 ~ /^vhost-/ {h = h (h ? "," : "") $1}
        END {print "vcpu=" v " vhost=" h}'
}
t1_memory() {
    local qpid
    qpid="$(cat /run/libvirt/qemu/t1.pid 2>/dev/null || true)"
    if [[ -n "$qpid" && -r "/proc/$qpid/smaps_rollup" ]]; then
        awk '/^Rss:/ {r = $2} /^AnonHugePages:/ {h = $2} END {printf "t1_rss_kb=%s t1_huge_kb=%s", r, h}' "/proc/$qpid/smaps_rollup"
    else
        printf "t1_rss_kb= t1_huge_kb="
    fi
    awk '$3 == "zone" && $4 != "DMA" {f += $14 + 2 * $15} END {printf " host_free_2m_blocks=%d\n", f}' /proc/buddyinfo
}
echo "$(date -u +%FT%TZ) start" >> "$out"
prev="$(cpu_totals)"
n=0
while true; do
    sleep 5
    now="$(cpu_totals)"
    steal="$(awk -v a="$prev" -v b="$now" 'BEGIN {split(a, x, " "); split(b, y, " "); d = y[2] - x[2]; printf "%.2f", (d > 0) ? (y[1] - x[1]) * 100 / d : 0}')"
    prev="$now"
    echo "$(date -u +%FT%TZ) l1_steal_pct=$steal t1 $(t1_threads)" >> "$out"
    if (( n % 12 == 0 )); then
        echo "$(date -u +%FT%TZ) $(t1_memory)" >> "$out"
    fi
    n=$((n + 1))
done
