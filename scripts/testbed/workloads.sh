source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

FIO_FSYNC="${FIO_FSYNC:-0}" # default 0: Dec 2 data shows the D10 fault at 40-50% impact without fsync vs 13-43% with fsync every 32 writes (Madhav/Najam, #34)
# fio --rate cap: a background log writer, not a disk benchmark; 0 = unthrottled.
# najam-1 sweep Dec 3 (2 passes, 18 windows each): t1 memcached p99 1.18-1.20 ms
# without fio; 1.28-1.32 ms at 4m, 2.1-2.6 ms at 16m, 2.5-2.8 ms at 64m, 9.2-9.7 ms
# unthrottled. At 4m a tight writeback limit (8 MB) moves wr_p999 +50-68% but
# wr_p99 only ~7%, so a writeback fault should be scored on wr_p999_us.
FIO_RATE="${FIO_RATE:-4m}"

FIO_LOOP='#!/usr/bin/env bash
mkdir -p /run/hyperion
while :; do
    out="$(fio --name=hyplog --rw=write --bs=4k --ioengine=psync --iodepth=1 --fsync="${FIO_FSYNC:-0}" --rate="${FIO_RATE:-0}" --size=1G --filesize=1G --runtime=5 --time_based --filename=/var/tmp/hyplog.bin --output-format=json 2>/dev/null | jq -c "{wr_mbps: (.jobs[0].write.bw_bytes / 1048576), wr_p50_us: (.jobs[0].write.clat_ns.percentile[\"50.000000\"] / 1000), wr_p99_us: (.jobs[0].write.clat_ns.percentile[\"99.000000\"] / 1000), wr_p999_us: (.jobs[0].write.clat_ns.percentile[\"99.900000\"] / 1000), ts: (now | floor)}")"
    if [[ -n "$out" ]]; then
        printf "%s\n" "$out" > /run/hyperion/.workload.tmp
        mv /run/hyperion/.workload.tmp /run/hyperion/workload.jsonl
    fi
done'

STRESSNG_LOOP='#!/usr/bin/env bash
mkdir -p /run/hyperion
while :; do
    ops="$(stress-ng --cpu 1 --cpu-method matrixprod --timeout 5 --metrics-brief 2>&1 | awk "\$4 == \"cpu\" {print \$(NF-1)}")"
    if [[ -n "$ops" ]]; then
        printf "{\"batch_ops_s\": %s, \"ts\": %s}\n" "$ops" "$(date +%s)" > /run/hyperion/.workload.tmp
        mv /run/hyperion/.workload.tmp /run/hyperion/workload.jsonl
    fi
done'


install_loop() {
    local vm="$1" name="$2" body="$3" b64
    b64="$(printf '%s' "$body" | base64 -w0)"
    gssh "$vm" "echo '$b64' | base64 -d | sudo tee /usr/local/bin/hyperion-$name.sh >/dev/null && sudo chmod +x /usr/local/bin/hyperion-$name.sh"
}

# pkill in the same ssh command line that launches the loop script kills the
# session itself (pkill -f matches the ssh shell too). Run each loop as a guest
# systemd unit instead: snapshot-revert wipes the unit, and stop is clean.
run_loop() {
    local vm="$1" name="$2"
    gssh "$vm" "sudo systemctl stop hyperion-$name 2>/dev/null || true; sudo systemctl reset-failed hyperion-$name 2>/dev/null || true; sudo systemd-run --unit=hyperion-$name --quiet --setenv=FIO_FSYNC=$FIO_FSYNC --setenv=FIO_RATE=$FIO_RATE /usr/local/bin/hyperion-$name.sh"
}

start_fio() {
    local vm="${1:-t1}"
    [[ "$FIO_RATE" =~ ^[0-9]+[kKmMgG]?$ && "$FIO_FSYNC" =~ ^[0-9]+$ ]] || { echo "bad FIO_RATE ($FIO_RATE) or FIO_FSYNC ($FIO_FSYNC)" >&2; return 2; }
    install_loop "$vm" fio "$FIO_LOOP"
    run_loop "$vm" fio
}

start_stressng() {
    local vm="${1:-t2}"
    install_loop "$vm" stressng "$STRESSNG_LOOP"
    run_loop "$vm" stressng
}

KV_LARGE_KEYS="${KV_LARGE_KEYS:-96000}"
KV_LARGE_VALUE_BYTES="${KV_LARGE_VALUE_BYTES:-8000}"

start_kvlarge() {
    local before
    source "$CONF_DIR/workload.env"
    before=$(wc -l < "$LOADGEN_OUT" 2>/dev/null || echo 0)
    start_loadgen "$LOADGEN_RATE" -keys "$KV_LARGE_KEYS" -value-size "$KV_LARGE_VALUE_BYTES"
    for _ in $(seq 1 60); do
        (( $(wc -l < "$LOADGEN_OUT" 2>/dev/null || echo 0) > before )) && return 0
        sleep 2
    done
    echo "kvlarge: no load generator window within 120 s (populate of $KV_LARGE_KEYS x $KV_LARGE_VALUE_BYTES B)" >&2
    return 1
}

KV_HIGH_RATE="${KV_HIGH_RATE:-20000}"

start_kvhigh() {
    local before
    source "$CONF_DIR/workload.env"
    [[ "$KV_HIGH_RATE" =~ ^[0-9]+$ && "$KV_HIGH_RATE" -ge 5000 && "$KV_HIGH_RATE" -le 100000 ]] || { echo "bad KV_HIGH_RATE ($KV_HIGH_RATE)" >&2; return 2; }
    before=$(wc -l < "$LOADGEN_OUT" 2>/dev/null || echo 0)
    start_loadgen "$KV_HIGH_RATE"
    for _ in $(seq 1 30); do
        (( $(wc -l < "$LOADGEN_OUT" 2>/dev/null || echo 0) > before )) && return 0
        sleep 2
    done
    echo "kvhigh: no load generator window within 60 s at $KV_HIGH_RATE requests/s" >&2
    return 1
}

start_iperf3_server() {
    local vm="${1:-t3}"
    gssh "$vm" "sudo pkill -x iperf3 2>/dev/null || true; sudo nohup iperf3 -s >/dev/null 2>&1 &"
}

start_iperf3_client() {
    # CPU 2 keeps the client off CPU 0: client-on-0 raised median t1 p99 by
    # ~137% on najam-1, CPU 2 by ~10% (costs t2 batch ~4%).
    local vm="${1:-t3}" cpu="${2:-2}" ip
    ip="$(guest_ip "$vm")"
    if [[ -z "$ip" ]]; then
        echo "no guest ip for $vm" >&2
        return 1
    fi
    systemctl stop hyperion-iperf3 >/dev/null 2>&1 || true
    systemctl reset-failed hyperion-iperf3 >/dev/null 2>&1 || true
    # iperf3 3.9's -b misfires above ~100M on this host (500M lands at 166M);
    # -b 0 --fq-rate shapes at the socket and measured 494-496 Mbps.
    systemd-run --unit=hyperion-iperf3 --quiet --property=CPUAffinity="$cpu" \
        --property=DynamicUser=yes --property=StateDirectory=hyperion-iperf3 \
        --property=NoNewPrivileges=yes --property=ProtectSystem=strict \
        --property=ProtectHome=yes --property=PrivateTmp=yes \
        /usr/bin/env bash -c "while :; do iperf3 -c $ip -t 5 -b 0 --fq-rate $IPERF3_BITRATE -J 2>/dev/null | jq -c '{net_gbps: (.end.sum_received.bits_per_second / 1e9), ts: (now | floor)}' >> $IPERF3_OUT; sleep 0.2; done"
}

stop_workloads() {
    local vm
    systemctl stop hyperion-iperf3 >/dev/null 2>&1 || true
    systemctl reset-failed hyperion-iperf3 >/dev/null 2>&1 || true
    for vm in "${VMS[@]}"; do
        gssh "$vm" "sudo systemctl stop hyperion-fio hyperion-stressng 2>/dev/null || true; sudo systemctl reset-failed hyperion-fio hyperion-stressng 2>/dev/null || true; sudo pkill -x iperf3 2>/dev/null || true" || true
    done
}
