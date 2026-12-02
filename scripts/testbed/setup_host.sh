#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
log "checking KVM"
grep -qw vmx /proc/cpuinfo
test -e /dev/kvm
log "installing packages"
host_install_packages
host_check_kvm
host_prepare_libvirt
mountpoint -q /sys/kernel/debug || mount -t debugfs debugfs /sys/kernel/debug
mkdir -p "$STATE_DIR" "$CONF_DIR"
chmod 700 "$STATE_DIR"
log "installing uv and the hyperion environment from the lockfile"
python3 -m pip install --quiet --only-binary :all: --require-hashes -r "$REPO_DIR/scripts/testbed/uv-requirements.txt"
cd "$REPO_DIR"
python3 -m uv sync --frozen --no-dev --python 3.13
log "building the load generator"
(cd "$REPO_DIR/tools/loadgen" && go build -o /usr/local/bin/hyperion-loadgen .)
log "recording host baseline settings"
: > "$STATE_DIR/host_baseline.tsv"
for f in "${HOST_KNOBS[@]}"; do
    if host_knob_missing_is_ok "$f"; then
        log "warning: $f does not exist on this kernel; it is left out of the baseline"
        echo "$f" >> "$STATE_DIR/missing_host_knobs.txt"
        continue
    fi
    printf '%s\t%s\n' "$f" "$(read_selected "$f")" >> "$STATE_DIR/host_baseline.tsv"
done
printf '%s\t%s\n' /proc/irq/default_smp_affinity "$(cat /proc/irq/default_smp_affinity)" >> "$STATE_DIR/host_baseline.tsv"
check_topology
log "CPU layout: $(layout_describe)"
lscpu -e=CPU,CORE,SOCKET | tee "$STATE_DIR/cpu_topology.txt"
log "host ready"
