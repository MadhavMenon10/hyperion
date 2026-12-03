#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
if [[ -z "${TESTBED_ID:-}" || ! "$TESTBED_ID" =~ ^[a-z0-9]+-[0-9]+$ ]]; then
    echo "usage: TESTBED_ID=madhav-1 (or najam-1) scripts/testbed/setup_host.sh; the id names this machine in every result, e.g. madhav-1" >&2
    exit 2
fi
log "checking KVM"
grep -qw vmx /proc/cpuinfo
test -e /dev/kvm
log "installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q qemu-kvm libvirt-daemon-system libvirt-clients virtinst cloud-image-utils cpu-checker \
    "linux-tools-$(uname -r)" linux-tools-common golang-go jq git python3-pip stress-ng fio iperf3
kvm-ok
mountpoint -q /sys/kernel/debug || mount -t debugfs debugfs /sys/kernel/debug
mkdir -p "$STATE_DIR" "$CONF_DIR"
chmod 700 "$STATE_DIR"
echo "$TESTBED_ID" > "$CONF_DIR/testbed_id"
log "installing uv and the hyperion environment from the lockfile"
python3 -m pip install --quiet --only-binary :all: --require-hashes -r "$REPO_DIR/scripts/testbed/uv-requirements.txt"
cd "$REPO_DIR"
python3 -m uv sync --frozen --no-dev --python 3.13
log "building the load generator"
(cd "$REPO_DIR/tools/loadgen" && go build -o /usr/local/bin/hyperion-loadgen .)
log "recording host baseline settings"
: > "$STATE_DIR/host_baseline.tsv"
for f in "${HOST_KNOBS[@]}"; do
    printf '%s\t%s\n' "$f" "$(read_selected "$f")" >> "$STATE_DIR/host_baseline.tsv"
done
printf '%s\t%s\n' /proc/irq/default_smp_affinity "$(cat /proc/irq/default_smp_affinity)" >> "$STATE_DIR/host_baseline.tsv"
lscpu -e=CPU,CORE,SOCKET | tee "$STATE_DIR/cpu_topology.txt"
log "host ready"
