#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
for irq in /proc/irq/[0-9]*/smp_affinity_list; do
    echo "$T1_CPUS" > "$irq" 2>/dev/null || true
done
printf a > /proc/irq/default_smp_affinity
t2_ip="$(guest_ip t2)"
gssh t2 "nohup iperf3 -s >/dev/null 2>&1 &"
sleep 2
gssh t3 "nohup iperf3 -c $t2_ip -t 0 -b 2G >/dev/null 2>&1 &"
virsh emulatorpin t3 "$SHARED_CPU,$T1_CPUS" --live >/dev/null
vhost_pin t3 "$T1_CPUS"
log "D7: host interrupts and t3 vhost threads moved onto t1 CPUs 1 and 3, with t3 sending network traffic"
