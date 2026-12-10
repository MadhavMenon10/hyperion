#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
t2_ip="$(guest_ip t2)"
gssh t2 "nohup iperf3 -s >/dev/null 2>&1 &"
sleep 2
gssh t3 "nohup iperf3 -c $t2_ip -t 0 -b 0 -P 4 >/dev/null 2>&1 &"
virsh emulatorpin t3 "$SHARED_CPU,$T1_CPUS" --live >/dev/null
vhost_pin t3 "$T1_CPUS"
log "D7 injected"
