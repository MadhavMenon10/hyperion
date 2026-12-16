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
LOADGEN_RATE="${LOADGEN_RATE:-5000}"
T1_CPUS="1,3"
SHARED_CPU=2
LOADGEN_CONNS="${LOADGEN_CONNS:-8}"
LOADGEN_OUT=/var/lib/hyperion-loadgen/loadgen.jsonl
IPERF3_OUT=/var/lib/hyperion-iperf3/iperf3.jsonl
IPERF3_BITRATE="${IPERF3_BITRATE:-500M}"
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
    local ip
    ip="$(virsh domifaddr "$1" --source lease 2>/dev/null | awk '/ipv4/ {split($4, a, "/"); print a[1]; exit}')"
    if [[ -z "$ip" ]]; then
        ip="$(virsh domifaddr "$1" --source agent 2>/dev/null | awk '/ipv4/ && $4 !~ /^127\./ {split($4, a, "/"); print a[1]; exit}')"
    fi
    echo "$ip"
}

ensure_dhcp_reservation() {
    local vm="$1" mac ip
    mac="$(virsh domiflist "$vm" | awk '$2 == "network" {print $5; exit}')"
    ip="$(guest_ip "$vm")"
    if [[ -z "$mac" || -z "$ip" ]]; then
        echo "cannot reserve an address for $vm (mac=$mac ip=$ip)" >&2
        return 1
    fi
    if ! virsh net-dumpxml default | grep -q "mac='$mac'"; then
        virsh net-update default add ip-dhcp-host "<host mac='$mac' name='$vm' ip='$ip'/>" --live --config >/dev/null
    fi
}

renew_dhcp() {
    gssh "$1" 'sudo networkctl renew $(ls /sys/class/net | grep -v "^lo$")' >/dev/null 2>&1 || true
}

check_topology() {
    local map
    map="$(lscpu -p=CPU,CORE | grep -v '^#' | tr '\n' ' ')"
    if [[ "$map" != "0,0 1,1 2,0 3,1 " ]]; then
        echo "expected CPU map '0,0 1,1 2,0 3,1' (CPUs 0 and 2 share a core); got '$map'" >&2
        exit 1
    fi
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

vhost_tids() {
    local qpid comm
    qpid="$(cat "/run/libvirt/qemu/$1.pid")"
    for comm in /proc/"$qpid"/task/*/comm; do
        if [[ "$(cat "$comm" 2>/dev/null)" == vhost-* ]]; then
            basename "$(dirname "$comm")"
        fi
    done
}

vhost_pin() {
    local vm="$1" cpus="$2" tid
    for tid in $(vhost_tids "$vm"); do
        taskset -pc "$cpus" "$tid" >/dev/null
    done
}

standard_pins() {
    check_topology
    pin_vm t1 "$T1_CPUS"
    pin_vm t2 "$SHARED_CPU"
    pin_vm t3 "$SHARED_CPU"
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
        /usr/local/bin/hyperion-loadgen -addr "$T1_IP:11211" -rate "$rate" -conns "$LOADGEN_CONNS" -out "$LOADGEN_OUT" "${@:2}"
}

loadgen_window_after() {
    local since="$1" limit="$2" end
    for _ in $(seq 1 "$limit"); do
        end="$(tail -n 1 "$LOADGEN_OUT" 2>/dev/null | jq -r '.window_end // 0' 2>/dev/null || echo 0)"
        [[ "$end" =~ ^[0-9]+$ ]] && (( end > since )) && return 0
        sleep 1
    done
    journalctl -u hyperion-loadgen --since "@$since" --no-pager -n 20 >&2 || true
    return 1
}

quiet_guest_timers() {
    local vm="$1" stopped
    mkdir -p "$STATE_DIR/raw"
    stopped="$(gssh "$vm" 'bash -s' < "$REPO_DIR/scripts/testbed/guest_quiet.sh" 2>/dev/null || echo unknown)"
    echo "$(date -u +%FT%TZ) $vm $stopped" >> "$STATE_DIR/raw/guest-timers.txt"
}

log_guest_jobs() {
    local vm="$1" when="$2" jobs
    mkdir -p "$STATE_DIR/raw"
    jobs="$(gssh "$vm" 'systemctl list-jobs --plain --no-legend | tr "\n" ";"' 2>/dev/null || echo unknown)"
    echo "$(date -u +%FT%TZ) $vm $when jobs: ${jobs:-none}" >> "$STATE_DIR/raw/guest-jobs.txt"
}

sync_guest_clock() {
    local vm="$1" guest sync
    mkdir -p "$STATE_DIR/raw"
    guest="$(virsh domtime "$vm" 2>/dev/null | awk '/Time:/ {print $2}' || true)"
    if [[ "$guest" =~ ^[0-9]+$ ]]; then
        echo "$(date -u +%FT%TZ) $vm guest_clock_behind_s $(( $(date +%s) - guest ))" >> "$STATE_DIR/raw/clock-offsets.txt"
    fi
    virsh domtime "$vm" --now >/dev/null 2>&1 || echo "warning: could not set the clock of $vm" >&2
    sync="$(gssh "$vm" 'timedatectl show -p NTPSynchronized -p NTP --value | tr "\n" " "' 2>/dev/null || echo unknown)"
    echo "$(date -u +%FT%TZ) $vm guest_time_sync ntp_synchronized_then_ntp_enabled: $sync" >> "$STATE_DIR/raw/clock-offsets.txt"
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
