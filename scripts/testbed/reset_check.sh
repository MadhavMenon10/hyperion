#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
if [[ $# -gt 1 || ( $# -eq 1 && ! "$1" =~ ^[1-9][0-9]*$ ) ]]; then
    echo "usage: reset_check.sh [RESETS] (default 20)" >&2
    exit 2
fi
count="${1:-20}"
SNAPSHOT_MODE="$(testbed_snapshot_mode)"
tag="$SNAPSHOT_MODE"
if [[ "$SNAPSHOT_MODE" == external ]]; then
    tag="external-${EXTERNAL_REVERT:-manual}"
fi
out="$STATE_DIR/reset-check-$tag.tsv"
summary="$STATE_DIR/reset-check-$tag.json"
source "$CONF_DIR/workload.env"
mkdir -p "$STATE_DIR"
printf 'reset\tvm\tmode\twall_s\tagent_ping\tmemcached\tboot_id\toverlay_bytes\tbase_bytes\n' > "$out"
memcached_answers() {
    local reply
    reply="$(timeout 5 bash -c 'exec 3<>/dev/tcp/$0/11211; printf "version\r\n" >&3; read -r -t 3 line <&3; echo "$line"' "$T1_IP" 2>/dev/null || true)"
    [[ "$reply" == VERSION* ]] && echo yes || echo no
}
file_bytes() {
    stat -c %s "$1" 2>/dev/null || echo 0
}
for ((n = 1; n <= count; n++)); do
    start="$(date +%s%N)"
    if ! "$(dirname "$0")/reset.sh" >/dev/null 2>"$STATE_DIR/reset-check-last-error.txt"; then
        echo "reset $n failed: $(tail -n 3 "$STATE_DIR/reset-check-last-error.txt")" >&2
        wall="failed"
    else
        wall="$(awk -v a="$start" -v b="$(date +%s%N)" 'BEGIN {printf "%.1f", (b - a) / 1e9}')"
    fi
    mem="$(memcached_answers)"
    for vm in "${VMS[@]}"; do
        ping=no
        if virsh qemu-agent-command "$vm" '{"execute":"guest-ping"}' >/dev/null 2>&1; then
            ping=yes
        fi
        boot="$(gssh "$vm" cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo unreachable)"
        if [[ "$SNAPSHOT_MODE" == external ]]; then
            overlay="$(file_bytes "$IMG_DIR/$vm-clean.qcow2")"
        else
            overlay=0
        fi
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$n" "$vm" "$tag" "$wall" "$ping" "$([[ $vm == t1 ]] && echo "$mem" || echo na)" "$boot" "$overlay" "$(file_bytes "$IMG_DIR/$vm.qcow2")" >> "$out"
    done
    log "reset $n of $count: ${wall}s"
done
jq -R -s --arg mode "$tag" --argjson count "$count" '
    split("\n")[1:-1] | map(split("\t")) as $rows
    | ($rows | map({reset: .[0], vm: .[1], wall: .[3], ping: .[4], mc: .[5], boot: .[6], overlay: (.[7] | tonumber), base: (.[8] | tonumber)})) as $r
    | ($r | map(select(.vm == "t1")) | map(.wall) | map(select(. != "failed") | tonumber) | sort) as $w
    | {
        mode: $mode,
        resets: $count,
        failed_resets: ($r | map(select(.vm == "t1" and .wall == "failed")) | length),
        all_guests_answered_ping: ($r | all(.ping == "yes")),
        memcached_answered_every_time: ($r | map(select(.vm == "t1")) | all(.mc == "yes")),
        boot_id_per_vm: ($r | group_by(.vm) | map({(.[0].vm): (map(.boot) | unique | length)}) | add),
        boot_ids_constant_across_resets: ($r | group_by(.vm) | all((map(.boot) | unique | length) == 1)),
        reset_wall_s: {min: ($w | first), median: ($w | .[length / 2 | floor]), max: ($w | last)},
        overlay_bytes_first_and_last: ($r | group_by(.vm) | map({(.[0].vm): [.[0].overlay, .[-1].overlay]}) | add),
        base_bytes_first_and_last: ($r | group_by(.vm) | map({(.[0].vm): [.[0].base, .[-1].base]}) | add)
      }' "$out" > "$summary"
cat "$summary"
