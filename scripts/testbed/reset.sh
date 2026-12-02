#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
source "$CONF_DIR/workload.env"
"$(dirname "$0")/prewarm.sh"
systemctl stop hyperion-loadgen hyperion-collector hyperion-fragment hyperion-statelog >/dev/null 2>&1 || true
systemctl reset-failed hyperion-loadgen hyperion-collector hyperion-fragment hyperion-statelog >/dev/null 2>&1 || true
SNAPSHOT_MODE="$(testbed_snapshot_mode)"
for vm in "${VMS[@]}"; do
    snapshot_revert "$vm"
done
while IFS=$'\t' read -r path value; do
    echo "$value" > "$path" 2>/dev/null || echo "warning: could not restore $path" >&2
done < "$STATE_DIR/host_baseline.tsv"
for irq in /proc/irq/[0-9]*/smp_affinity_list; do
    echo "$ALL_CPUS" > "$irq" 2>/dev/null || true
done
for vm in "${VMS[@]}"; do
    pin_vm "$vm" "$TESTBED_CPUS"
    vhost_pin "$vm" "$ALL_CPUS"
    cg="$(vm_cgroup "$vm")"
    echo "max 100000" > "$cg/cpu.max"
    echo 100 > "$cg/cpu.weight"
done
for vm in "${VMS[@]}"; do
    wait_for_guest "$vm"
    quiet_guest_timers "$vm"
    sync_guest_clock "$vm"
    log_guest_jobs "$vm" after_clock_sync
    ensure_dhcp_reservation "$vm"
    renew_dhcp "$vm"
done
for vm in "${VMS[@]}"; do
    log_guest_jobs "$vm" before_load
done
"$(dirname "$0")/decoys.sh" >/dev/null
rm -f "$LOADGEN_OUT"
: > "$STATE_DIR/metrics.jsonl"
start_loadgen "$LOADGEN_RATE"
systemd-run --unit=hyperion-statelog --quiet --property=CPUAffinity=0 "$REPO_DIR/scripts/testbed/state_log.sh"
systemd-run --unit=hyperion-collector --quiet --property=CPUAffinity=0 \
    "$REPO_DIR/.venv/bin/hyperion" collect --testbed "$CONF_DIR/testbed.yaml" --loadgen-file "$LOADGEN_OUT"
confirm_measurement
log "reset done"
