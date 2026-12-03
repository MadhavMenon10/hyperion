#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/common.sh"
require_root
BASE_URL=https://cloud-images.ubuntu.com/jammy/current
IMAGE=jammy-server-cloudimg-amd64.img
cd "$IMG_DIR"
log "downloading and verifying the Ubuntu 22.04 cloud image"
curl -fsSLO "$BASE_URL/$IMAGE"
curl -fsSL "$BASE_URL/SHA256SUMS" -o SHA256SUMS
grep " \*\?$IMAGE\$" SHA256SUMS | sha256sum -c -
if [[ ! -f "$SSH_KEY" ]]; then
    ssh-keygen -t ed25519 -N "" -C hyperion-guests -f "$SSH_KEY" >/dev/null
fi
chmod 600 "$SSH_KEY"
pub="$(cat "$SSH_KEY.pub")"
helper_b64="$(base64 -w0 "$REPO_DIR/scripts/guest/hyperion-irq-affinity")"
for vm in "${VMS[@]}"; do
    log "creating $vm"
    cat > "/tmp/$vm-user-data" <<CLOUD
#cloud-config
hostname: $vm
ssh_pwauth: false
users:
  - name: ubuntu
    lock_passwd: true
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    shell: /bin/bash
    ssh_authorized_keys: ["$pub"]
swap:
  filename: /swapfile
  size: 2G
package_update: true
packages: [qemu-guest-agent, memcached, stress-ng, sysstat, fio, iperf3, procps, jq]
write_files:
  - path: /usr/local/sbin/hyperion-irq-affinity
    permissions: "0755"
    encoding: b64
    content: $helper_b64
  - path: /etc/modules-load.d/haltpoll.conf
    content: "cpuidle-haltpoll\n"
  - path: /etc/modprobe.d/haltpoll.conf
    content: "options cpuidle-haltpoll force=1\n"
runcmd:
  - [bash, -c, "apt-get install -y linux-modules-extra-\$(uname -r) linux-tools-\$(uname -r)"]
  - [sed, -i, "s/^-l 127.0.0.1/-l 0.0.0.0/; s/^-m 64/-m 1024/", /etc/memcached.conf]
  - [bash, -c, "grep -q '^-t ' /etc/memcached.conf || echo '-t 4' >> /etc/memcached.conf"]
  - [bash, -c, "grep -q '^-c ' /etc/memcached.conf || echo '-c 1024' >> /etc/memcached.conf"]
  - [sed, -i, 's/^GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 cpuidle_sysfs_switch"/', /etc/default/grub]
  - [update-grub]
  - [systemctl, enable, --now, qemu-guest-agent]
  - [systemctl, restart, memcached]
power_state:
  mode: reboot
  condition: true
CLOUD
    printf 'instance-id: %s\nlocal-hostname: %s\n' "$vm-$(date +%s)" "$vm" > "/tmp/$vm-meta-data"
    rm -f "$vm.qcow2" "$vm-seed.iso"
    qemu-img create -q -f qcow2 -F qcow2 -b "$IMAGE" "$vm.qcow2" 20G
    cloud-localds "$vm-seed.iso" "/tmp/$vm-user-data" "/tmp/$vm-meta-data"
    virt-install --name "$vm" --memory "${MEM_MIB[$vm]}" --vcpus "${VCPUS[$vm]}" --cpuset 1-3 --import \
        --disk "$IMG_DIR/$vm.qcow2" --disk "$IMG_DIR/$vm-seed.iso,device=cdrom" \
        --os-variant ubuntu22.04 --network network=default --graphics none --noautoconsole \
        --channel unix,target_type=virtio,name=org.qemu.guest_agent.0
done
for vm in "${VMS[@]}"; do
    log "waiting for $vm (first boot runs package installs, then reboots)"
    sleep 60
    wait_for_guest "$vm"
    boot="$(gssh "$vm" cat /proc/sys/kernel/random/boot_id)"
    gssh "$vm" cloud-init status --wait >/dev/null || true
    for ((n = 0; n < 60; n++)); do
        now="$(gssh "$vm" cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)"
        if [[ -n "$now" && "$now" != "$boot" ]]; then
            break
        fi
        sleep 5
    done
    wait_for_guest "$vm"
    ensure_dhcp_reservation "$vm"
    gssh "$vm" 'uname -r; cat /sys/devices/system/cpu/cpuidle/current_governor_ro; systemctl is-active memcached'
done
for vm in "${VMS[@]}"; do
    pin_vm "$vm" 1-3
    virsh snapshot-create-as "$vm" clean --atomic >/dev/null
    log "snapshot clean taken for $vm"
done
t1_ip="$(guest_ip t1)"
testbed_id="$(cat "$CONF_DIR/testbed_id")"
cat > "$CONF_DIR/testbed.yaml" <<YAML
testbed_id: $testbed_id
domains: {t1: t1, t2: t2, t3: t3}
vcpus: {t1: 2, t2: 1, t3: 1}
metrics_file: $STATE_DIR/metrics.jsonl
repo_dir: $REPO_DIR
reset_script: scripts/testbed/reset.sh
warmup_s: 30
host_cpus: $(nproc)
YAML
printf 'T1_IP=%s\nLOADGEN_RATE=%s\n' "$t1_ip" "$LOADGEN_RATE" > "$CONF_DIR/workload.env"
log "VMs ready; t1 memcached at $t1_ip:11211"
