#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
t3_ip="$(guest_ip t3)"
gssh t3 "nohup iperf3 -s >/dev/null 2>&1 &"
sleep 2
gssh t2 "nohup iperf3 -c $t3_ip -t 0 -P 4 >/dev/null 2>&1 &"
virsh emulatorpin t2 "$SHARED_CPU,$T1_CPUS" --live >/dev/null
vhost_pin t2 "$T1_CPUS"
virsh emulatorpin t3 "$SHARED_CPU,$T1_CPUS" --live >/dev/null
vhost_pin t3 "$T1_CPUS"
log "D9: iperf3 flood from t2 to t3; their vhost threads run on t1 CPUs 1 and 3"
