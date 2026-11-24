#!/usr/bin/env bash
set -euo pipefail
REPO_DIR="${REPO_DIR:-/opt/hyperion}"
STATE_DIR=/var/lib/hyperion
CONF_DIR=/etc/hyperion
IMG_DIR=/var/lib/libvirt/images
SSH_KEY="$STATE_DIR/guest_key"
VMS=(t1 t2 t3)
declare -A VCPUS=([t1]=2 [t2]=1 [t3]=1)
declare -A MEM_MIB=([t1]=4096 [t2]=2048 [t3]=2048)
LOADGEN_RATE="${LOADGEN_RATE:-20000}"
LOADGEN_CONNS="${LOADGEN_CONNS:-8}"
LOADGEN_OUT=/var/lib/hyperion-loadgen/loadgen.jsonl
HOST_KNOBS=(
    /sys/module/kvm/parameters/halt_poll_ns
    /sys/kernel/mm/ksm/run
    /sys/kernel/mm/ksm/pages_to_scan
    /sys/kernel/mm/ksm/sleep_millisecs
    /sys/kernel/mm/transparent_hugepage/enabled
    /sys/kernel/mm/transparent_hugepage/defrag
    /sys/kernel/debug/sched/base_slice_ns
    /sys/kernel/debug/sched/migration_cost_ns
    /proc/sys/vm/swappiness
)

require_root() {
    if [[ $EUID -ne 0 ]]; then
        echo "run as root" >&2
        exit 1
    fi
}

log() {
    echo "[$(date +%H:%M:%S)] $*"
}

guest_ip() {
    virsh domifaddr "$1" --source lease | awk '/ipv4/ {split($4, a, "/"); print a[1]; exit}'
}

gssh() {
    local vm="$1"
    shift
    ssh -i "$SSH_KEY" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$STATE_DIR/known_hosts" -o ConnectTimeout=10 -o BatchMode=yes "ubuntu@$(guest_ip "$vm")" -- "$@"
}

read_selected() {
    local text
    text="$(cat "$1")"
    if [[ "$text" =~ \[([^]]+)\] ]]; then
        echo "${BASH_REMATCH[1]}"
    else
        echo "$text"
    fi
}

pin_vm() {
    local vm="$1" cpus="$2" i
    for ((i = 0; i < VCPUS[$vm]; i++)); do
        virsh vcpupin "$vm" "$i" "$cpus" --live >/dev/null
    done
    virsh emulatorpin "$vm" "$cpus" --live >/dev/null
}

vm_cgroup() {
    local pid rel
    pid="$(cat "/run/libvirt/qemu/$1.pid")"
    rel="$(awk -F'::' '/^0::/ {print $2}' "/proc/$pid/cgroup")"
    rel="${rel%%.scope*}.scope"
    if [[ "$rel" != /machine.slice/* ]]; then
        echo "unexpected cgroup for $1: $rel" >&2
        return 1
    fi
    echo "/sys/fs/cgroup$rel"
}

vhost_pin() {
    local vm="$1" cpus="$2" qpid pid
    qpid="$(cat "/run/libvirt/qemu/$vm.pid")"
    for pid in $(pgrep -x "vhost-$qpid" || true); do
        taskset -pc "$cpus" "$pid" >/dev/null
    done
}

standard_pins() {
    pin_vm t1 1-2
    pin_vm t2 3
    pin_vm t3 3
}

guest_root() {
    local vm="$1"
    shift
    gssh "$vm" sudo "$@"
}

start_loadgen() {
    local rate="$1"
    systemctl stop hyperion-loadgen >/dev/null 2>&1 || true
    systemctl reset-failed hyperion-loadgen >/dev/null 2>&1 || true
    systemd-run --unit=hyperion-loadgen --quiet --property=CPUAffinity=0 \
        --property=DynamicUser=yes --property=StateDirectory=hyperion-loadgen --property=NoNewPrivileges=yes \
        --property=ProtectSystem=strict --property=ProtectHome=yes --property=PrivateTmp=yes \
        /usr/local/bin/hyperion-loadgen -addr "$T1_IP:11211" -rate "$rate" -conns "$LOADGEN_CONNS" -out "$LOADGEN_OUT"
}

wait_for_guest() {
    local vm="$1" n
    for ((n = 0; n < 90; n++)); do
        if virsh qemu-agent-command "$vm" '{"execute":"guest-ping"}' >/dev/null 2>&1 && gssh "$vm" true >/dev/null 2>&1; then
            return 0
        fi
        sleep 5
    done
    echo "$vm did not come up" >&2
    return 1
}
