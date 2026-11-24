#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
log "stopping the workload so it does not skew the measurement; this takes about 4 minutes"
systemctl stop hyperion-loadgen hyperion-collector >/dev/null 2>&1 || true
pin_vm t1 1-2
t1_ip="$(guest_ip t1)"

cpu_host() {
    taskset -c 3 stress-ng --cpu 1 --cpu-method matrixprod --timeout 20s --yaml /tmp/hyp-cpu.yaml >/dev/null 2>&1
    awk '/bogo-ops-per-second-real-time/ {print $2; exit}' /tmp/hyp-cpu.yaml
}

cpu_guest() {
    gssh t1 'stress-ng --cpu 1 --cpu-method matrixprod --timeout 20s --yaml /tmp/hyp-cpu.yaml >/dev/null 2>&1; awk "/bogo-ops-per-second-real-time/ {print \$2; exit}" /tmp/hyp-cpu.yaml'
}

fio_args=(--name=hyp --rw=randwrite --bs=4k --size=512M --direct=1 --ioengine=libaio --iodepth=16 --runtime=30 --time_based --output-format=json)

disk_host() {
    fio "${fio_args[@]}" --filename="$STATE_DIR/fio.test" | jq '.jobs[0].write.iops'
    rm -f "$STATE_DIR/fio.test"
}

disk_guest() {
    gssh t1 "fio ${fio_args[*]} --filename=/home/ubuntu/fio.test | jq '.jobs[0].write.iops'; rm -f /home/ubuntu/fio.test"
}

net_host() {
    iperf3 -s -1 -D -p 5299 >/dev/null
    sleep 1
    iperf3 -c 127.0.0.1 -p 5299 -t 15 -J | jq '.end.sum_received.bits_per_second / 1e9'
}

net_guest() {
    gssh t1 "nohup iperf3 -s -1 -p 5299 >/dev/null 2>&1 &"
    sleep 2
    iperf3 -c "$t1_ip" -p 5299 -t 15 -J | jq '.end.sum_received.bits_per_second / 1e9'
}

rows=()
a="$(cpu_host)"; b="$(cpu_guest)"; rows+=("cpu matrixprod bogo-ops/s|$a|$b")
a="$(disk_host)"; b="$(disk_guest)"; rows+=("disk 4k randwrite IOPS|$a|$b")
a="$(net_host)"; b="$(net_guest)"; rows+=("network Gbit/s (L1 loopback vs L1->t1)|$a|$b")
printf '%-42s %14s %14s %10s\n' measure L1 t1 overhead
for r in "${rows[@]}"; do
    IFS='|' read -r name host guest <<< "$r"
    awk -v n="$name" -v h="$host" -v g="$guest" 'BEGIN { printf "%-42s %14.1f %14.1f %9.1f%%\n", n, h, g, (h > 0 ? (1 - g / h) * 100 : 0) }'
done
"$(dirname "$0")/reset.sh" >/dev/null
log "overhead measured; testbed reset"
