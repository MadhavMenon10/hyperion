source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

FIO_LOOP='#!/usr/bin/env bash
mkdir -p /run/hyperion
while :; do
    out="$(fio --name=hyplog --rw=write --bs=4k --ioengine=psync --iodepth=1 --fsync=32 --size=1G --filesize=1G --runtime=5 --time_based --filename=/var/tmp/hyplog.bin --output-format=json 2>/dev/null | jq -c "{wr_mbps: (.jobs[0].write.bw_bytes / 1048576), wr_p50_us: .jobs[0].write.lat.percentile[\"50.000000\"], wr_p99_us: .jobs[0].write.lat.percentile[\"99.000000\"], ts: (now | floor)}")"
    if [[ -n "$out" ]]; then
        printf "%s\n" "$out" > /run/hyperion/.workload.tmp
        mv /run/hyperion/.workload.tmp /run/hyperion/workload.jsonl
    fi
done'

STRESSNG_LOOP='#!/usr/bin/env bash
mkdir -p /run/hyperion
while :; do
    ops="$(stress-ng --cpu 1 --cpu-method matrixprod --timeout 5 --metrics-brief 2>/dev/null | awk "/bogo ops\\/s/ {print \$NF}")"
    if [[ -n "$ops" ]]; then
        printf "{\"batch_ops_s\": %s, \"ts\": %s}\n" "$ops" "$(date +%s)" > /run/hyperion/.workload.tmp
        mv /run/hyperion/.workload.tmp /run/hyperion/workload.jsonl
    fi
done'

IPERF3_OUT=/var/lib/hyperion-iperf3/iperf3.jsonl
IPERF3_BITRATE="${IPERF3_BITRATE:-500M}"

install_loop() {
    local vm="$1" name="$2" body="$3" b64
    b64="$(printf '%s' "$body" | base64 -w0)"
    gssh "$vm" "echo '$b64' | base64 -d | sudo tee /usr/local/bin/hyperion-$name.sh >/dev/null && sudo chmod +x /usr/local/bin/hyperion-$name.sh"
}

run_loop() {
    local vm="$1" name="$2"
    gssh "$vm" "sudo pkill -f 'hyperion-$name.sh' 2>/dev/null || true; sudo nohup /usr/local/bin/hyperion-$name.sh >/dev/null 2>&1 &"
}

start_fio() {
    local vm="${1:-t1}"
    install_loop "$vm" fio "$FIO_LOOP"
    run_loop "$vm" fio
}

start_stressng() {
    local vm="${1:-t2}"
    install_loop "$vm" stressng "$STRESSNG_LOOP"
    run_loop "$vm" stressng
}

start_iperf3_server() {
    local vm="${1:-t3}"
    gssh "$vm" "sudo pkill -x iperf3 2>/dev/null || true; sudo nohup iperf3 -s >/dev/null 2>&1 &"
}

start_iperf3_client() {
    local vm="${1:-t3}" cpu="${2:-0}" ip
    ip="$(guest_ip "$vm")"
    if [[ -z "$ip" ]]; then
        echo "no guest ip for $vm" >&2
        return 1
    fi
    systemctl stop hyperion-iperf3 >/dev/null 2>&1 || true
    systemctl reset-failed hyperion-iperf3 >/dev/null 2>&1 || true
    systemd-run --unit=hyperion-iperf3 --quiet --property=CPUAffinity="$cpu" \
        --property=DynamicUser=yes --property=StateDirectory=hyperion-iperf3 \
        --property=NoNewPrivileges=yes --property=ProtectSystem=strict \
        --property=ProtectHome=yes --property=PrivateTmp=yes \
        /usr/bin/env bash -c "while :; do iperf3 -c $ip -t 5 -b $IPERF3_BITRATE -J 2>/dev/null | jq -c '{net_gbps: (.end.sum_received.bits_per_second / 1e9), ts: (now | floor)}' >> $IPERF3_OUT; sleep 0.2; done"
}

stop_workloads() {
    local vm
    systemctl stop hyperion-iperf3 >/dev/null 2>&1 || true
    for vm in "${VMS[@]}"; do
        gssh "$vm" "sudo pkill -f 'hyperion-.*.sh' 2>/dev/null || true; sudo pkill -x iperf3 2>/dev/null || true" || true
    done
}
