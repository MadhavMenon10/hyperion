#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t2 "sudo pkill -x iperf3 || true"
gssh t3 "sudo pkill -x iperf3 || true"
standard_pins
log "D9 undo: the t2 to t3 iperf3 flood stopped, standard pins (both emulator threads included) restored; the vhost restores return the rest"
