#!/usr/bin/env bash
set -euo pipefail
REPO_DIR="${REPO_DIR:-/opt/hyperion}"
STATE_DIR="${STATE_DIR:-/var/lib/hyperion}"
CONF_DIR="${CONF_DIR:-/etc/hyperion}"
IMG_DIR="${IMG_DIR:-/var/lib/libvirt/images}"
SSH_KEY="$STATE_DIR/guest_key"
VMS=(t1 t2 t3)
declare -A VCPUS=([t1]=2 [t2]=1 [t3]=1)
declare -A MEM_MIB=([t1]=4096 [t2]=2048 [t3]=2048)
LOADGEN_RATE="${LOADGEN_RATE:-5000}"
RESERVED_CPU=0
T1_CPUS="1,3"
SHARED_CPU=2
TESTBED_CPUS="1-3"
HOST_CPUS=4
ALL_CPUS="0-$((HOST_CPUS - 1))"
AWS_CPU_MAP="0,0 1,1 2,0 3,1 "
LAYOUT_THREADS=""
source "${BASH_SOURCE[0]%/*}/distro.sh"
LOADGEN_CONNS="${LOADGEN_CONNS:-8}"
PROC_DIR="${PROC_DIR:-/proc}"
LIBVIRT_RUN_DIR="${LIBVIRT_RUN_DIR:-/run/libvirt/qemu}"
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
    local ip
    ip="$(virsh domifaddr "$1" --source lease 2>/dev/null | awk '/ipv4/ && !f {split($4, a, "/"); print a[1]; f = 1}')"
    if [[ -z "$ip" ]]; then
        ip="$(virsh domifaddr "$1" --source agent 2>/dev/null | awk '/ipv4/ && $4 !~ /^127\./ && !f {split($4, a, "/"); print a[1]; f = 1}')"
    fi
    echo "$ip"
}

ensure_dhcp_reservation() {
    local vm="$1" mac ip xml entry e_mac e_name e_ip present=0 want
    mac="$(virsh domiflist "$vm" | awk '$2 == "network" && !f {print $5; f = 1}')"
    ip="$(guest_ip "$vm")"
    if [[ -z "$mac" || -z "$ip" ]]; then
        echo "cannot reserve an address for $vm (mac=$mac ip=$ip)" >&2
        return 1
    fi
    want="<host mac='$mac' name='$vm' ip='$ip'/>"
    xml="$(virsh net-dumpxml default)"
    while read -r entry; do
        [[ -n "$entry" ]] || continue
        e_mac="" e_name="" e_ip=""
        [[ "$entry" =~ mac=\'([^\']*)\' ]] && e_mac="${BASH_REMATCH[1]}"
        [[ "$entry" =~ name=\'([^\']*)\' ]] && e_name="${BASH_REMATCH[1]}"
        [[ "$entry" =~ ip=\'([^\']*)\' ]] && e_ip="${BASH_REMATCH[1]}"
        if [[ "$e_mac" == "$mac" && "$e_name" == "$vm" && "$e_ip" == "$ip" ]]; then
            present=1
        elif [[ "$e_mac" == "$mac" || "$e_name" == "$vm" || "$e_ip" == "$ip" ]]; then
            virsh net-update default delete ip-dhcp-host "$entry" --live --config >/dev/null
        fi
    done < <(grep -o "<host [^>]*/>" <<<"$xml" || true)
    if [[ "$present" == 0 ]]; then
        virsh net-update default add ip-dhcp-host "$want" --live --config >/dev/null
    fi
}

renew_dhcp() {
    gssh "$1" 'sudo networkctl renew $(ls /sys/class/net | grep -v "^lo$")' >/dev/null 2>&1 || true
}

check_topology() {
    local map
    map="$(lscpu -p=CPU,CORE | grep -v '^#' | tr '\n' ' ')"
    if [[ "$map" == "$AWS_CPU_MAP" ]]; then
        layout_from_core_map "$map"
        return
    fi
    layout_from_rows "$(lscpu -p=CPU,CORE,SOCKET,NODE | grep -v '^#' | tr '\n' ' ')"
}

layout_from_core_map() {
    local pair cpu core shared="" others=()
    local -A core_of=()
    for pair in $1; do
        IFS=, read -r cpu core <<< "$pair"
        core_of[$cpu]="$core"
    done
    for cpu in $(printf '%s\n' "${!core_of[@]}" | sort -n); do
        if [[ $cpu -eq $RESERVED_CPU ]]; then
            continue
        elif [[ ${core_of[$cpu]} == "${core_of[$RESERVED_CPU]}" ]]; then
            shared="$cpu"
        else
            others+=("$cpu")
        fi
    done
    LAYOUT_THREADS=2
    SHARED_CPU="$shared"
    T1_CPUS="${others[0]},${others[1]}"
}

layout_from_rows() {
    local row cpu core socket node
    local -A core_of=() socket_of=() node_of=() seen=()
    for row in $1; do
        IFS=, read -r cpu core socket node <<< "$row"
        core_of[$cpu]="$core"
        socket_of[$cpu]="${socket:-0}"
        node_of[$cpu]="${node:-0}"
    done
    for cpu in "${!core_of[@]}"; do
        if [[ -n "${seen[${socket_of[$cpu]}-${core_of[$cpu]}]:-}" ]]; then
            echo "this host has hyperthreading on, and only the m8i.xlarge map '0,0 1,1 2,0 3,1' is supported with it. On a cloud VM, turn threads off (for example --threads-per-core=1)" >&2
            exit 1
        fi
        seen[${socket_of[$cpu]}-${core_of[$cpu]}]=1
    done
    for cpu in 0 1 2 3; do
        if [[ -z "${core_of[$cpu]:-}" ]]; then
            echo "the testbed needs CPUs 0 to 3 and this host has no CPU $cpu" >&2
            exit 1
        fi
        if [[ "${socket_of[$cpu]}" != "${socket_of[0]}" || "${node_of[$cpu]}" != "${node_of[0]}" ]]; then
            echo "CPUs 0 to 3 must be on one socket and one NUMA node: CPU $cpu is on socket ${socket_of[$cpu]} node ${node_of[$cpu]} and CPU 0 on socket ${socket_of[0]} node ${node_of[0]}. Using other CPU numbers needs a change in the gate" >&2
            exit 1
        fi
    done
    LAYOUT_THREADS=1
    SHARED_CPU=2
    T1_CPUS="1,3"
}

layout_describe() {
    echo "threads_per_core=$LAYOUT_THREADS reserved=$RESERVED_CPU t1=$T1_CPUS shared=$SHARED_CPU testbed_cpus=$TESTBED_CPUS all_cpus=$ALL_CPUS host_cpus=$HOST_CPUS"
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
    local qpid comm found=""
    qpid="$(cat "$LIBVIRT_RUN_DIR/$1.pid")"
    for comm in "$PROC_DIR/$qpid"/task/*/comm; do
        if [[ "$(cat "$comm" 2>/dev/null)" == vhost-* ]]; then
            found=1
            basename "$(dirname "$comm")"
        fi
    done
    if [[ -n "$found" ]]; then
        return 0
    fi
    # Some kernels (Rocky Linux 10) run the worker as a separate kernel thread named vhost-<qemu pid>.
    for comm in "$PROC_DIR"/[0-9]*/comm; do
        if [[ "$(cat "$comm" 2>/dev/null)" == "vhost-$qpid" ]]; then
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
        /usr/local/bin/hyperion-loadgen -addr "$T1_IP:11211" -rate "$rate" -conns "$LOADGEN_CONNS" -out "$LOADGEN_OUT"
}

confirm_measurement() {
    local unit n wait="${METRICS_WAIT_S:-60}"
    for ((n = 0; n < wait; n++)); do
        if [[ -s "$STATE_DIR/metrics.jsonl" ]]; then
            break
        fi
        sleep 1
    done
    for unit in hyperion-loadgen hyperion-collector; do
        if ! systemctl is-active --quiet "$unit"; then
            echo "$unit is not running after the reset: $(systemctl status "$unit" --no-pager --lines=3 2>&1 | tr '\n' ' ')" >&2
            return 1
        fi
    done
    if [[ ! -s "$STATE_DIR/metrics.jsonl" ]]; then
        echo "no metrics window appeared in $STATE_DIR/metrics.jsonl within ${wait}s of the reset" >&2
        return 1
    fi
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
