#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
source "$CONF_DIR/workload.env"
systemctl stop hyperion-loadgen hyperion-collector >/dev/null 2>&1 || true
systemctl reset-failed hyperion-loadgen hyperion-collector >/dev/null 2>&1 || true
for vm in "${VMS[@]}"; do
    virsh snapshot-revert "$vm" clean --running >/dev/null
done
while IFS=$'\t' read -r path value; do
    echo "$value" > "$path" 2>/dev/null || echo "warning: could not restore $path" >&2
done < "$STATE_DIR/host_baseline.tsv"
for irq in /proc/irq/[0-9]*/smp_affinity_list; do
    echo "0-$(($(nproc) - 1))" > "$irq" 2>/dev/null || true
done
for vm in "${VMS[@]}"; do
    pin_vm "$vm" 1-3
    cg="$(vm_cgroup "$vm")"
    echo "max 100000" > "$cg/cpu.max"
    echo 100 > "$cg/cpu.weight"
done
for vm in "${VMS[@]}"; do
    wait_for_guest "$vm"
done
rm -f "$LOADGEN_OUT"
: > "$STATE_DIR/metrics.jsonl"
systemd-run --unit=hyperion-loadgen --quiet --property=CPUAffinity=0 \
    --property=DynamicUser=yes --property=StateDirectory=hyperion-loadgen --property=NoNewPrivileges=yes \
    --property=ProtectSystem=strict --property=ProtectHome=yes --property=PrivateTmp=yes \
    /usr/local/bin/hyperion-loadgen -addr "$T1_IP:11211" -rate "$LOADGEN_RATE" -conns "$LOADGEN_CONNS" -out "$LOADGEN_OUT"
systemd-run --unit=hyperion-collector --quiet --property=CPUAffinity=0 \
    "$REPO_DIR/.venv/bin/hyperion" collect --testbed "$CONF_DIR/testbed.yaml" --loadgen-file "$LOADGEN_OUT"
log "reset done"
