#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../../testbed/common.sh"
require_root
gssh t3 "sudo pkill -x iperf3 || true"
gssh t2 "sudo pkill -x iperf3 || true"
standard_pins
log "D7 undo: t3's iperf3 client and t2's server stopped, standard pins (t3's emulator thread included) restored; the IRQ and vhost restores return the rest"
