OS_RELEASE_FILE="${OS_RELEASE_FILE:-/etc/os-release}"

detect_distro() {
    local id="" like=""
    if [[ -r "$OS_RELEASE_FILE" ]]; then
        id="$(. "$OS_RELEASE_FILE"; echo "${ID:-}")"
        like="$(. "$OS_RELEASE_FILE"; echo "${ID_LIKE:-}")"
    fi
    case "$id" in
        ubuntu | debian) echo ubuntu ;;
        rocky | rhel | almalinux | centos) echo rhel ;;
        *)
            case " $like " in
                *" rhel "* | *" fedora "*) echo rhel ;;
                *" debian "* | *" ubuntu "*) echo ubuntu ;;
                *) echo unknown ;;
            esac
            ;;
    esac
}

DISTRO="${HYPERION_DISTRO:-$(detect_distro)}"

require_known_distro() {
    if [[ "$DISTRO" != ubuntu && "$DISTRO" != rhel ]]; then
        echo "unsupported distribution (see $OS_RELEASE_FILE): the testbed scripts support Ubuntu 22.04 and Rocky Linux 10" >&2
        exit 1
    fi
}

default_snapshot_mode() {
    if [[ "$DISTRO" == rhel ]]; then
        echo external
    else
        echo internal
    fi
}

testbed_snapshot_mode() {
    local key value mode=internal
    if [[ -r "$CONF_DIR/testbed.yaml" ]]; then
        while read -r key value; do
            if [[ "$key" == "snapshot_mode:" && -n "$value" ]]; then
                mode="$value"
            fi
        done < "$CONF_DIR/testbed.yaml"
    fi
    echo "$mode"
}

host_install_packages() {
    require_known_distro
    if [[ "$DISTRO" == rhel ]]; then
        dnf -y -q install qemu-kvm libvirt-daemon-kvm libvirt-daemon-driver-network libvirt-daemon-config-network libvirt-daemon-common libvirt-client virt-install \
            xorriso perf golang jq git python3-pip stress-ng fio iperf3 firewalld util-linux
        return
    fi
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    apt-get install -y -q qemu-kvm libvirt-daemon-system libvirt-clients virtinst cloud-image-utils cpu-checker \
        "linux-tools-$(uname -r)" linux-tools-common golang-go jq git python3-pip stress-ng fio iperf3
}

host_check_kvm() {
    if [[ "$DISTRO" == rhel ]]; then
        virt-host-validate qemu
        return
    fi
    kvm-ok
}

host_prepare_libvirt() {
    if [[ "$DISTRO" != rhel ]]; then
        return
    fi
    systemctl enable --now virtqemud.socket virtnetworkd.socket virtstoraged.socket virtnodedevd.socket virtsecretd.socket virtlogd.socket virtlockd.socket
    systemctl enable --now firewalld
    virsh net-info default >/dev/null 2>&1 || virsh net-define /usr/share/libvirt/networks/default.xml
    virsh net-autostart default >/dev/null
    virsh net-info default | grep -Eq '^Active: +yes' || virsh net-start default >/dev/null
    log "SELinux: $(getenforce); libvirt network default: $(virsh net-info default | awk '/^(Active|Autostart):/ {printf "%s%s ", $1, $2}')"
}

host_knob_missing_is_ok() {
    [[ "$DISTRO" == rhel && ! -e "$1" ]]
}

make_seed_iso() {
    local out="$1" userdata="$2" metadata="$3" stage
    if [[ "$DISTRO" == rhel ]]; then
        stage="$(mktemp -d)"
        cp "$userdata" "$stage/user-data"
        cp "$metadata" "$stage/meta-data"
        xorrisofs -quiet -output "$out" -volid cidata -joliet -rock "$stage/user-data" "$stage/meta-data"
        rm -rf "$stage"
        return
    fi
    cloud-localds "$out" "$userdata" "$metadata"
}

install_vm() {
    local vm="$1" extra=()
    if [[ "$DISTRO" == rhel ]]; then
        extra=(--boot firmware=bios)
    fi
    virt-install --name "$vm" --memory "${MEM_MIB[$vm]}" --vcpus "${VCPUS[$vm]}" --cpuset "$TESTBED_CPUS" --import \
        --disk "$IMG_DIR/$vm.qcow2" --disk "$IMG_DIR/$vm-seed.iso,device=cdrom" \
        --os-variant ubuntu22.04 --network network=default --graphics none --noautoconsole \
        --channel unix,target_type=virtio,name=org.qemu.guest_agent.0 "${extra[@]}"
}

blk_target() {
    virsh domblklist "$1" --details | awk -v kind="$2" '$2 == kind {print $3; exit}'
}

snapshot_take() {
    local vm="$1" disk cdrom specs=()
    if [[ "$SNAPSHOT_MODE" == internal ]]; then
        virsh snapshot-create-as "$vm" clean --atomic >/dev/null
        return
    fi
    disk="$(blk_target "$vm" disk)"
    cdrom="$(blk_target "$vm" cdrom)"
    specs=(--diskspec "$disk,snapshot=external,file=$IMG_DIR/$vm-clean.qcow2")
    if [[ -n "$cdrom" ]]; then
        specs+=(--diskspec "$cdrom,snapshot=no")
    fi
    rm -f "$IMG_DIR/$vm-clean.mem" "$IMG_DIR/$vm-clean.qcow2"
    virsh snapshot-create-as "$vm" clean --atomic --memspec "file=$IMG_DIR/$vm-clean.mem,snapshot=external" "${specs[@]}" >/dev/null
}

snapshot_revert() {
    local vm="$1" xml="$STATE_DIR/$1-restore.xml"
    if [[ "$SNAPSHOT_MODE" == internal ]]; then
        virsh snapshot-revert "$vm" clean --running >/dev/null
        return
    fi
    if [[ "${EXTERNAL_REVERT:-manual}" == native ]]; then
        virsh snapshot-revert "$vm" clean --running --force >/dev/null
        return
    fi
    virsh destroy "$vm" >/dev/null 2>&1 || true
    qemu-img create -q -f qcow2 -F qcow2 -b "$IMG_DIR/$vm.qcow2" "$IMG_DIR/$vm-clean.qcow2"
    virsh dumpxml --inactive "$vm" > "$xml"
    virsh restore "$IMG_DIR/$vm-clean.mem" --xml "$xml" --running >/dev/null
}

results_user() {
    local user
    if [[ "$DISTRO" == rhel ]]; then
        user="${RESULTS_USER:-${SUDO_USER:-}}"
        if [[ -z "$user" || "$user" == root ]]; then
            echo "set RESULTS_USER to the login user that will copy the archive off (or run with sudo from that user)" >&2
            exit 2
        fi
        echo "$user"
        return
    fi
    echo "${RESULTS_USER:-ubuntu}"
}
