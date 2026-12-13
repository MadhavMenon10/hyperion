#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/../testbed/common.sh"
require_root
standard_pins
balloon_mib="${D6_BALLOON_MIB:-640}"
[[ "$balloon_mib" =~ ^[0-9]+$ && "$balloon_mib" -ge 512 ]] || { echo "D6_BALLOON_MIB must be a number of MiB, at least 512" >&2; exit 2; }
virsh setmem t1 $((balloon_mib * 1024)) --live >/dev/null
log "D6: t1 balloon shrunk to $balloon_mib MiB under a working set of about 730 MiB, so memcached pages swap"
