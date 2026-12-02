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

default_firmware() {
    if [[ "$DISTRO" == rhel ]]; then
        echo efi
    else
        echo bios
    fi
}

testbed_firmware() {
    local key value firmware=bios
    if [[ -r "$CONF_DIR/testbed.yaml" ]]; then
        while read -r key value; do
            if [[ "$key" == "firmware:" && -n "$value" ]]; then
                firmware="$value"
            fi
        done < "$CONF_DIR/testbed.yaml"
    fi
    echo "$firmware"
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
        dnf -y -q --disablerepo='epel*' --disablerepo='ciq*' --setopt=install_weak_deps=False install qemu-kvm libvirt-daemon-kvm libvirt-daemon-driver-network libvirt-daemon-config-network libvirt-daemon-common libvirt-client virt-install \
            xorriso edk2-ovmf perf golang jq git python3-pip stress-ng fio iperf3 firewalld util-linux policycoreutils-python-utils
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

net_is_active() {
    local info
    info="$(virsh net-info default 2>/dev/null)" || return 1
    [[ "$info" =~ Active:[[:space:]]+yes ]]
}

ensure_default_network() {
    local err="" n
    if ! net_is_active; then
        err="$(virsh net-start default 2>&1)" || true
    fi
    for ((n = 0; n < ${NET_WAIT_S:-10}; n++)); do
        net_is_active && break
        sleep 1
    done
    if ! net_is_active; then
        echo "libvirt network default is not active${err:+ (net-start said: ${err%%$'\n'*})}" >&2
        exit 1
    fi
}

host_prepare_libvirt() {
    if [[ "$DISTRO" != rhel ]]; then
        return
    fi
    systemctl enable --now virtqemud.socket virtnetworkd.socket virtstoraged.socket virtnodedevd.socket virtsecretd.socket virtlogd.socket virtlockd.socket
    systemctl enable --now firewalld
    virsh net-info default >/dev/null 2>&1 || virsh net-define /usr/share/libvirt/networks/default.xml
    virsh net-autostart default >/dev/null
    ensure_default_network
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
    local vm="$1" extra=() firmware="${FIRMWARE:-$(default_firmware)}"
    if [[ "$firmware" == efi ]]; then
        extra=(--boot firmware=efi,firmware.feature0.name=secure-boot,firmware.feature0.enabled=no)
    fi
    virt-install --name "$vm" --memory "${MEM_MIB[$vm]}" --vcpus "${VCPUS[$vm]}" --cpuset "$TESTBED_CPUS" --import \
        --disk "$IMG_DIR/$vm.qcow2" --disk "$IMG_DIR/$vm-seed.iso,device=cdrom" \
        --os-variant ubuntu22.04 --network network=default --graphics none --noautoconsole \
        --channel unix,target_type=virtio,name=org.qemu.guest_agent.0 "${extra[@]}"
}

blk_target() {
    virsh domblklist "$1" --details | awk -v kind="$2" '$2 == kind && !f {print $3; f = 1}'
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

require_nvram_file() {
    local vm="$1" xml="$2" nvram
    if [[ "$(testbed_firmware)" != efi ]]; then
        return 0
    fi
    nvram="$(sed -n 's|.*<nvram[^>]*>\(.*\)</nvram>.*|\1|p' "$xml")"
    if [[ -z "$nvram" || ! -e "$nvram" ]]; then
        echo "UEFI guest $vm has no NVRAM file (${nvram:-not named in its XML}). Restoring now would make libvirt build a new one from the template, which does not match the saved memory" >&2
        return 1
    fi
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
    require_nvram_file "$vm" "$xml"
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

PYTHON_DIR="${PYTHON_DIR:-/opt/hyperion-python}"

install_loadgen() {
    local stage
    if [[ "$DISTRO" != rhel ]]; then
        go build -o /usr/local/bin/hyperion-loadgen .
        return
    fi
    stage="$(mktemp -d)"
    go build -o "$stage/hyperion-loadgen" .
    install -m 0755 "$stage/hyperion-loadgen" /usr/local/bin/hyperion-loadgen
    rm -rf "$stage"
}

uv_sync() {
    if [[ "$DISTRO" != rhel ]]; then
        python3 -m uv sync --frozen --no-dev --python 3.13
        return
    fi
    UV_PYTHON_INSTALL_DIR="$PYTHON_DIR" python3 -m uv sync --frozen --no-dev --python 3.13
    if [[ "$(readlink -f .venv/bin/python)" != "$PYTHON_DIR"/* ]]; then
        rm -rf .venv
        UV_PYTHON_INSTALL_DIR="$PYTHON_DIR" python3 -m uv sync --frozen --no-dev --python 3.13
    fi
}

exec_under_systemd() {
    local unit=hyperion-exec-check result rc=0
    systemctl reset-failed "$unit" >/dev/null 2>&1 || true
    systemd-run --quiet --wait --unit="$unit" "$@" >/dev/null 2>&1 || rc=$?
    result="$(systemctl show -p Result --value "$unit" 2>/dev/null || true)"
    systemctl reset-failed "$unit" >/dev/null 2>&1 || true
    [[ $rc -eq 0 && "$result" == success ]]
}

service_programs_start() {
    local bad=0
    if ! exec_under_systemd /usr/local/bin/hyperion-loadgen -h; then
        echo "systemd cannot start /usr/local/bin/hyperion-loadgen" >&2
        bad=1
    fi
    if ! exec_under_systemd "$REPO_DIR/.venv/bin/hyperion" --help; then
        echo "systemd cannot start $REPO_DIR/.venv/bin/hyperion" >&2
        bad=1
    fi
    return $bad
}

label_service_programs() {
    if [[ "$DISTRO" != rhel ]] || ! command -v restorecon >/dev/null 2>&1; then
        return 0
    fi
    restorecon -R /usr/local/bin/hyperion-loadgen "$PYTHON_DIR" "$REPO_DIR"
    if ! service_programs_start 2>/dev/null; then
        log "the default labels do not let systemd run the testbed programs; adding persistent bin_t rules for the Python install and the virtualenv"
        semanage fcontext -a -t bin_t "$PYTHON_DIR(/.*)?" 2>/dev/null || semanage fcontext -m -t bin_t "$PYTHON_DIR(/.*)?"
        semanage fcontext -a -t bin_t "$REPO_DIR/.venv/bin(/.*)?" 2>/dev/null || semanage fcontext -m -t bin_t "$REPO_DIR/.venv/bin(/.*)?"
        restorecon -R "$PYTHON_DIR" "$REPO_DIR"
        if ! service_programs_start; then
            echo "SELinux still blocks the service programs. See: ausearch -m avc -ts recent" >&2
            return 1
        fi
    fi
    log "service programs start under systemd: $(stat -c '%C' /usr/local/bin/hyperion-loadgen) $(stat -c '%C' "$(readlink -f "$REPO_DIR/.venv/bin/python")")"
}
