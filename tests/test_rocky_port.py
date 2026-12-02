import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from hyperion.backend.kvm import TestbedConfig as BedConfig

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "testbed"
IMG = "/var/lib/libvirt/images"

STUB = r"""#!/usr/bin/env bash
name="$(basename "$0")"
line="$name"
if [[ "$name" == apt-get ]]; then line="$name DEBIAN_FRONTEND=${DEBIAN_FRONTEND:-unset}"; fi
if [[ "$name" == python3 ]]; then line="$name UV_PYTHON_INSTALL_DIR=${UV_PYTHON_INSTALL_DIR:-unset}"; fi
for a in "$@"; do line="$line $a"; done
echo "$line" >> "$CMDLOG"
case "$name" in
    uname) echo 5.15.0-test ;;
    getenforce) echo Enforcing ;;
    lscpu)
        case "$1" in
            -p=CPU,CORE) echo "# header"; cut -d, -f1,2 "$LSCPU_ROWS" ;;
            -p=CPU,CORE,SOCKET,NODE) echo "# header"; cat "$LSCPU_ROWS" ;;
        esac
        ;;
    virsh)
        case "$1" in
            domblklist) printf ' Type   Device   Target   Source\n----\n file   disk     vda      /x/t.qcow2\n file   cdrom    sda      /x/t.iso\n' ;;
            net-info) printf 'Name: default\nActive: %s\nAutostart: yes\n' "$(cat "$NETFILE")" ;;
            net-start)
                case "${NET_START:-ok}" in
                    ok) echo yes > "$NETFILE" ;;
                    race) echo yes > "$NETFILE"; echo "error: Requested operation is not valid: network is already active" >&2; exit 1 ;;
                    fail) echo "error: Failed to start network default" >&2; exit 1 ;;
                esac
                ;;
            dumpxml) [[ -r "${DUMPXML:-}" ]] && cat "$DUMPXML" ;;
        esac
        ;;
    systemctl)
        case "$1" in
            is-active)
                for last; do :; done
                [[ "$(cat "$UNITS/$last" 2>/dev/null || echo active)" == active ]]
                exit $?
                ;;
            show)
                if [[ -e "$RELABELED" ]]; then echo success; else echo "${EXEC_RESULT:-success}"; fi
                ;;
            status) echo "Active: failed (Result: exit-code)" ;;
        esac
        ;;
    semanage)
        if [[ "$1 $2" == "fcontext -a" && -n "${SEMANAGE_EXISTS:-}" ]]; then echo "ValueError: File context for $5 already defined" >&2; exit 1; fi
        touch "$RELABELED"
        ;;
    python3) ;;
esac
exit 0
"""

STUBBED = ["apt-get", "dnf", "kvm-ok", "virt-host-validate", "cloud-localds", "xorrisofs", "virt-install", "virsh", "qemu-img", "systemctl", "uname", "getenforce", "lscpu", "systemd-run", "restorecon", "semanage", "go", "install", "python3", "taskset", "sleep"]

M8I = ["0,0,0,0", "1,1,0,0", "2,0,0,0", "3,1,0,0"]
NO_SMT_4 = ["0,0,0,0", "1,1,0,0", "2,2,0,0", "3,3,0,0"]
BIG_2_SOCKET = [f"{i},{i % 60},{i // 60},{i // 60}" for i in range(120)]
INTERLEAVED = [f"{i},{i},0,{i % 2}" for i in range(8)]
SMT_4 = ["0,0,0,0", "1,0,0,0", "2,1,0,0", "3,1,0,0"]
TWO_CPUS = ["0,0,0,0", "1,1,0,0"]
OS = {
    "ubuntu": 'NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\nVERSION_ID="22.04"\n',
    "rocky": 'NAME="Rocky Linux"\nID="rocky"\nID_LIKE="rhel centos fedora"\nVERSION_ID="10.0"\n',
    "rhel": 'ID="rhel"\nID_LIKE="fedora"\n',
    "debian": "ID=debian\n",
    "arch": "ID=arch\n",
}


class Host:
    def __init__(self, tmp_path, os_name="ubuntu", rows=M8I):
        self.tmp = tmp_path
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name in STUBBED:
            f = self.bin / name
            f.write_text(STUB)
            f.chmod(0o755)
        self.log = tmp_path / "commands.log"
        self.log.write_text("")
        self.os_release = tmp_path / "os-release"
        self.os_release.write_text(OS[os_name])
        self.rows = tmp_path / "rows"
        self.rows.write_text("\n".join(rows) + "\n")
        self.conf = tmp_path / "etc"
        self.state = tmp_path / "state"
        self.conf.mkdir()
        self.state.mkdir()
        self.net = tmp_path / "net-active"
        self.net.write_text("yes\n")
        self.units = tmp_path / "units"
        self.units.mkdir()
        self.python_dir = tmp_path / "python"
        self.repo = tmp_path / "repo"
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "CMDLOG": str(self.log),
            "LSCPU_ROWS": str(self.rows),
            "OS_RELEASE_FILE": str(self.os_release),
            "CONF_DIR": str(self.conf),
            "STATE_DIR": str(self.state),
            "NETFILE": str(self.net),
            "UNITS": str(self.units),
            "RELABELED": str(tmp_path / "relabeled"),
            "PYTHON_DIR": str(self.python_dir),
            "REPO_DIR": str(self.repo),
            "NET_WAIT_S": "0",
        }
        for k in ("HYPERION_DISTRO", "SNAPSHOT_MODE", "EXTERNAL_REVERT", "RESULTS_USER", "SUDO_USER", "FIRMWARE", "NET_START", "EXEC_RESULT", "DUMPXML", "SEMANAGE_EXISTS", "METRICS_WAIT_S"):
            self.env.pop(k, None)

    def run(self, snippet, **env):
        r = subprocess.run(
            ["bash", "-c", f'source "{SCRIPTS}/common.sh"; {snippet}'],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
        )
        return r

    def commands(self):
        return [line for line in self.log.read_text().splitlines()]


def ok(r):
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.mark.parametrize("name,expected", [("ubuntu", "ubuntu"), ("debian", "ubuntu"), ("rocky", "rhel"), ("rhel", "rhel"), ("arch", "unknown")])
def test_one_detection_point_reads_os_release(tmp_path, name, expected):
    h = Host(tmp_path, name)
    assert ok(h.run("echo $DISTRO")) == expected
    assert ok(h.run("default_snapshot_mode")) == ("external" if expected == "rhel" else "internal")


def test_a_distro_can_be_forced_for_an_experiment(tmp_path):
    h = Host(tmp_path, "ubuntu")
    assert ok(h.run("echo $DISTRO", HYPERION_DISTRO="rhel")) == "rhel"


def test_an_unknown_distribution_stops_package_installation(tmp_path):
    h = Host(tmp_path, "arch")
    r = h.run("host_install_packages")
    assert r.returncode == 1 and "unsupported distribution" in r.stderr and h.commands() == []


def test_ubuntu_installs_exactly_the_packages_and_checks_it_always_did(tmp_path):
    h = Host(tmp_path, "ubuntu")
    ok(h.run("host_install_packages; host_check_kvm; host_prepare_libvirt"))
    assert h.commands() == [
        "apt-get DEBIAN_FRONTEND=noninteractive update -q",
        "uname -r",
        (
            "apt-get DEBIAN_FRONTEND=noninteractive install -y -q qemu-kvm libvirt-daemon-system libvirt-clients virtinst cloud-image-utils cpu-checker "
            "linux-tools-5.15.0-test linux-tools-common golang-go jq git python3-pip stress-ng fio iperf3"
        ),
        "kvm-ok",
    ]


def test_ubuntu_builds_the_guests_with_the_same_commands(tmp_path):
    h = Host(tmp_path, "ubuntu")
    ok(h.run('make_seed_iso t1-seed.iso /tmp/t1-user-data /tmp/t1-meta-data; install_vm t1; SNAPSHOT_MODE=internal; snapshot_take t1'))
    assert h.commands() == [
        "cloud-localds t1-seed.iso /tmp/t1-user-data /tmp/t1-meta-data",
        (
            f"virt-install --name t1 --memory 4096 --vcpus 2 --cpuset 1-3 --import --disk {IMG}/t1.qcow2 --disk {IMG}/t1-seed.iso,device=cdrom "
            "--os-variant ubuntu22.04 --network network=default --graphics none --noautoconsole --channel unix,target_type=virtio,name=org.qemu.guest_agent.0"
        ),
        "virsh snapshot-create-as t1 clean --atomic",
    ]


def test_ubuntu_resets_with_the_internal_snapshot_when_the_testbed_file_predates_the_mode(tmp_path):
    h = Host(tmp_path, "ubuntu")
    (h.conf / "testbed.yaml").write_text("domains: {t1: t1}\nhost_cpus: 4\n")
    assert ok(h.run("testbed_snapshot_mode")) == "internal"
    ok(h.run('SNAPSHOT_MODE="$(testbed_snapshot_mode)"; snapshot_revert t2'))
    assert h.commands() == ["virsh snapshot-revert t2 clean --running"]


def test_ubuntu_results_go_to_the_ubuntu_home_whoever_runs_sudo(tmp_path):
    h = Host(tmp_path, "ubuntu")
    assert ok(h.run("results_user", SUDO_USER="bob")) == "ubuntu"
    assert ok(h.run("results_user", RESULTS_USER="carol")) == "carol"


def test_ubuntu_check_topology_runs_the_one_query_it_always_ran(tmp_path):
    h = Host(tmp_path, "ubuntu", M8I)
    ok(h.run("check_topology"))
    assert h.commands() == ["lscpu -p=CPU,CORE"]


def test_rocky_installs_from_the_base_repos_and_validates_kvm(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("host_install_packages; host_check_kvm"))
    cmds = h.commands()
    assert cmds[0].startswith("dnf -y -q --disablerepo=epel* --disablerepo=ciq* --setopt=install_weak_deps=False install qemu-kvm libvirt-daemon-kvm") and "policycoreutils-python-utils" in cmds[0] and "xorriso" in cmds[0] and "perf" in cmds[0] and "epel" not in cmds[0].split(" install ", 1)[1]
    assert "cpu-checker" not in cmds[0] and "cloud-image-utils" not in cmds[0]
    assert cmds[1] == "virt-host-validate qemu" and not any(c.startswith("apt-get") for c in cmds)


def test_rocky_leaves_epel_ciq_and_weak_dependencies_out_and_names_the_uefi_firmware_package(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("host_install_packages"))
    (cmd,) = [c for c in h.commands() if c.startswith("dnf")]
    words = cmd.split()
    assert words.count("--disablerepo=epel*") == 1 and words.count("--disablerepo=ciq*") == 1
    assert words.index("--disablerepo=epel*") < words.index("install") and words.index("--disablerepo=ciq*") < words.index("install") and words.index("--setopt=install_weak_deps=False") < words.index("install")
    assert "edk2-ovmf" in words and "perf" in words


def test_rocky_starts_the_modular_daemons_the_default_network_and_firewalld(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("host_prepare_libvirt"))
    cmds = h.commands()
    assert cmds[0] == "systemctl enable --now virtqemud.socket virtnetworkd.socket virtstoraged.socket virtnodedevd.socket virtsecretd.socket virtlogd.socket virtlockd.socket"
    assert "systemctl enable --now firewalld" in cmds and "virsh net-autostart default" in cmds
    assert "virsh net-start default" not in cmds and "virsh net-define /usr/share/libvirt/networks/default.xml" not in cmds


def test_rocky_builds_the_seed_iso_without_cloud_localds_and_boots_uefi_with_secure_boot_off(tmp_path):
    h = Host(tmp_path, "rocky")
    (h.tmp / "ud").write_text("u")
    (h.tmp / "md").write_text("m")
    ok(h.run(f'make_seed_iso {h.tmp}/seed.iso {h.tmp}/ud {h.tmp}/md; install_vm t3'))
    cmds = h.commands()
    assert cmds[0].startswith(f"xorrisofs -quiet -output {h.tmp}/seed.iso -volid cidata -joliet -rock ") and cmds[0].endswith("/user-data " + cmds[0].split()[-1])
    install = cmds[1]
    assert install.endswith("--boot firmware=efi,firmware.feature0.name=secure-boot,firmware.feature0.enabled=no") and "--cpuset 1-3" in install and "--vcpus 1" in install and "--memory 2048" in install
    assert not any("cloud-localds" in c for c in cmds)


def test_rocky_takes_an_external_snapshot_of_the_disk_and_memory_and_leaves_the_seed_cdrom(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("SNAPSHOT_MODE=external; snapshot_take t1"))
    assert h.commands() == [
        "virsh domblklist t1 --details",
        "virsh domblklist t1 --details",
        (
            f"virsh snapshot-create-as t1 clean --atomic --memspec file={IMG}/t1-clean.mem,snapshot=external "
            f"--diskspec vda,snapshot=external,file={IMG}/t1-clean.qcow2 --diskspec sda,snapshot=no"
        ),
    ]


def test_rocky_reverts_by_a_fresh_overlay_and_a_restore_of_the_memory_file(tmp_path):
    h = Host(tmp_path, "rocky")
    (h.conf / "testbed.yaml").write_text("host_cpus: 4\nsnapshot_mode: external\n")
    ok(h.run('SNAPSHOT_MODE="$(testbed_snapshot_mode)"; echo $SNAPSHOT_MODE > "$STATE_DIR/mode"; snapshot_revert t2'))
    assert (h.state / "mode").read_text().strip() == "external"
    assert h.commands() == [
        "virsh destroy t2",
        f"qemu-img create -q -f qcow2 -F qcow2 -b {IMG}/t2.qcow2 {IMG}/t2-clean.qcow2",
        "virsh dumpxml --inactive t2",
        f"virsh restore {IMG}/t2-clean.mem --xml {h.state}/t2-restore.xml --running",
    ]


def test_rocky_can_try_the_native_external_revert_and_the_internal_one(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("SNAPSHOT_MODE=external; snapshot_revert t1", EXTERNAL_REVERT="native"))
    ok(h.run("SNAPSHOT_MODE=internal; snapshot_take t1; snapshot_revert t1"))
    assert h.commands() == [
        "virsh snapshot-revert t1 clean --running --force",
        "virsh snapshot-create-as t1 clean --atomic",
        "virsh snapshot-revert t1 clean --running",
    ]


def test_rocky_results_need_a_named_login_user(tmp_path):
    h = Host(tmp_path, "rocky")
    r = h.run("results_user")
    assert r.returncode == 2 and "RESULTS_USER" in r.stderr
    assert ok(h.run("results_user", SUDO_USER="najam")) == "najam"
    assert ok(h.run("results_user", RESULTS_USER="op", SUDO_USER="najam")) == "op"
    assert h.run("results_user", SUDO_USER="root").returncode == 2


def test_a_host_knob_missing_from_the_kernel_is_tolerated_on_rocky_only(tmp_path):
    (tmp_path / "r").mkdir()
    (tmp_path / "u").mkdir()
    rocky = Host(tmp_path / "r", "rocky")
    ubuntu = Host(tmp_path / "u", "ubuntu")
    assert rocky.run("host_knob_missing_is_ok /nonexistent/knob").returncode == 0
    assert rocky.run(f"host_knob_missing_is_ok {SCRIPTS}/common.sh").returncode == 1
    assert ubuntu.run("host_knob_missing_is_ok /nonexistent/knob").returncode == 1


def roles(tmp_path, rows):
    h = Host(tmp_path, "rocky", rows)
    r = h.run("check_topology; layout_describe")
    return r, h


def test_the_m8i_xlarge_map_gives_the_roles_it_always_had(tmp_path):
    r, h = roles(tmp_path, M8I)
    assert ok(r) == "threads_per_core=2 reserved=0 t1=1,3 shared=2 testbed_cpus=1-3 all_cpus=0-3 host_cpus=4"
    assert h.commands() == ["lscpu -p=CPU,CORE"]


def test_a_4_vcpu_host_without_hyperthreading_keeps_the_same_cpu_numbers(tmp_path):
    r, h = roles(tmp_path, NO_SMT_4)
    assert ok(r) == "threads_per_core=1 reserved=0 t1=1,3 shared=2 testbed_cpus=1-3 all_cpus=0-3 host_cpus=4"
    assert h.commands() == ["lscpu -p=CPU,CORE", "lscpu -p=CPU,CORE,SOCKET,NODE"]


def test_a_120_vcpu_two_socket_host_uses_only_cpus_0_to_3_on_its_first_node(tmp_path):
    r, _ = roles(tmp_path, BIG_2_SOCKET)
    assert ok(r) == "threads_per_core=1 reserved=0 t1=1,3 shared=2 testbed_cpus=1-3 all_cpus=0-3 host_cpus=4"


@pytest.mark.parametrize(
    "rows,message",
    [
        (SMT_4, "hyperthreading on"),
        (INTERLEAVED, "one socket and one NUMA node"),
        (TWO_CPUS, "no CPU 2"),
    ],
)
def test_a_machine_the_roles_do_not_fit_is_refused_with_the_reason(tmp_path, rows, message):
    r, _ = roles(tmp_path, rows)
    assert r.returncode == 1 and message in r.stderr


def test_the_scripts_no_longer_hard_code_the_distro_or_the_cpu_range():
    setup = (SCRIPTS / "setup_host.sh").read_text()
    make = (SCRIPTS / "make_vms.sh").read_text()
    reset = (SCRIPTS / "reset.sh").read_text()
    assert "apt-get" not in setup and "kvm-ok" not in setup
    assert "cloud-localds" not in make and "virt-install" not in make and "snapshot-create-as" not in make and "$(nproc)" not in make
    assert "nproc" not in reset and "snapshot-revert" not in reset and "1-3" not in reset
    assert "/home/ubuntu" not in (SCRIPTS / "collect_results.sh").read_text()


def test_the_testbed_file_names_its_snapshot_mode():
    base = {"domains": {"t1": "t1"}, "vcpus": {"t1": 2}, "metrics_file": "m"}
    assert BedConfig.model_validate(base).snapshot_mode == "internal"
    assert BedConfig.model_validate({**base, "snapshot_mode": "external"}).snapshot_mode == "external"
    with pytest.raises(ValueError):
        BedConfig.model_validate({**base, "snapshot_mode": "both"})


def test_the_reset_check_summary_reads_a_run_correctly(tmp_path):
    text = (SCRIPTS / "reset_check.sh").read_text()
    program = re.search(r"--argjson count \"\$count\" '(.*?)' \"\$out\"", text, re.DOTALL).group(1)
    rows = ["reset\tvm\tmode\twall_s\tagent_ping\tmemcached\tboot_id\toverlay_bytes\tbase_bytes"]
    for n, wall in ((1, "30.0"), (2, "32.5"), (3, "31.0")):
        for vm in ("t1", "t2", "t3"):
            rows.append(f"{n}\t{vm}\texternal-manual\t{wall}\tyes\t{'yes' if vm == 't1' else 'na'}\tboot-{vm}\t{n * 1000}\t5000")
    tsv = tmp_path / "r.tsv"
    tsv.write_text("\n".join(rows) + "\n")
    r = subprocess.run(["jq", "-R", "-s", "--arg", "mode", "external-manual", "--argjson", "count", "3", program, str(tsv)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["all_guests_answered_ping"] and out["memcached_answered_every_time"] and out["boot_ids_constant_across_resets"]
    assert out["reset_wall_s"] == {"min": 30.0, "median": 31.0, "max": 32.5}
    assert out["overlay_bytes_first_and_last"]["t1"] == [1000, 3000] and out["failed_resets"] == 0
    rows[-1] = rows[-1].replace("boot-t3", "boot-other")
    tsv.write_text("\n".join(rows) + "\n")
    r = subprocess.run(["jq", "-R", "-s", "--arg", "mode", "m", "--argjson", "count", "3", program, str(tsv)], capture_output=True, text=True, check=False)
    assert json.loads(r.stdout)["boot_ids_constant_across_resets"] is False


def test_the_new_scripts_parse():
    for name in ("common.sh", "distro.sh", "setup_host.sh", "make_vms.sh", "reset.sh", "collect_results.sh", "reset_check.sh"):
        assert subprocess.run(["bash", "-n", str(SCRIPTS / name)], check=False).returncode == 0


# ---- first dry run: the five findings ----

def test_the_default_network_start_is_skipped_when_it_is_already_active(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("host_prepare_libvirt"))
    assert "virsh net-start default" not in h.commands()


def test_an_inactive_default_network_is_started_once(tmp_path):
    h = Host(tmp_path, "rocky")
    h.net.write_text("no\n")
    ok(h.run("host_prepare_libvirt"))
    assert h.commands().count("virsh net-start default") == 1


def test_a_start_that_loses_the_race_with_autostart_counts_as_success(tmp_path):
    h = Host(tmp_path, "rocky")
    h.net.write_text("no\n")
    r = h.run("host_prepare_libvirt", NET_START="race")
    assert r.returncode == 0, r.stderr
    assert h.commands().count("virsh net-start default") == 1


def test_a_default_network_that_cannot_be_started_stops_setup_with_the_reason(tmp_path):
    h = Host(tmp_path, "rocky")
    h.net.write_text("no\n")
    r = h.run("host_prepare_libvirt", NET_START="fail")
    assert r.returncode == 1
    assert "libvirt network default is not active" in r.stderr and "Failed to start network default" in r.stderr


def test_the_guest_firmware_is_efi_on_rocky_and_the_host_default_on_ubuntu(tmp_path):
    (tmp_path / "r").mkdir()
    (tmp_path / "u").mkdir()
    rocky = Host(tmp_path / "r", "rocky")
    ubuntu = Host(tmp_path / "u", "ubuntu")
    assert ok(rocky.run("default_firmware")) == "efi" and ok(ubuntu.run("default_firmware")) == "bios"
    ok(ubuntu.run("install_vm t1"))
    assert "--boot" not in ubuntu.commands()[0]
    ok(rocky.run("install_vm t1", FIRMWARE="bios"))
    assert "--boot" not in rocky.commands()[-1]


def test_the_testbed_file_names_its_firmware_and_old_files_mean_bios(tmp_path):
    h = Host(tmp_path, "rocky")
    assert ok(h.run("testbed_firmware")) == "bios"
    (h.conf / "testbed.yaml").write_text("snapshot_mode: external\nfirmware: efi\n")
    assert ok(h.run("testbed_firmware")) == "efi"
    base = {"domains": {"t1": "t1"}, "vcpus": {"t1": 2}, "metrics_file": "m"}
    assert BedConfig.model_validate(base).firmware == "bios"
    assert BedConfig.model_validate({**base, "firmware": "efi"}).firmware == "efi"
    with pytest.raises(ValueError):
        BedConfig.model_validate({**base, "firmware": "both"})
    assert "firmware: $FIRMWARE" in (SCRIPTS / "make_vms.sh").read_text()


def nvram_host(tmp_path, present=True):
    h = Host(tmp_path, "rocky")
    (h.conf / "testbed.yaml").write_text("snapshot_mode: external\nfirmware: efi\n")
    nv = tmp_path / "t1_VARS.fd"
    if present:
        nv.write_bytes(b"vars-as-the-guest-left-them")
    xml = tmp_path / "t1.xml"
    xml.write_text(f"<domain>\n  <os>\n    <nvram template='/usr/share/edk2/ovmf/OVMF_VARS.fd' format='raw'>{nv}</nvram>\n  </os>\n</domain>\n")
    return h, nv, xml


def test_a_uefi_revert_restores_the_memory_and_leaves_the_nvram_file_alone(tmp_path):
    h, nv, xml = nvram_host(tmp_path)
    ok(h.run('SNAPSHOT_MODE=external; snapshot_revert t1', DUMPXML=str(xml)))
    assert h.commands() == [
        "virsh destroy t1",
        f"qemu-img create -q -f qcow2 -F qcow2 -b {IMG}/t1.qcow2 {IMG}/t1-clean.qcow2",
        "virsh dumpxml --inactive t1",
        f"virsh restore {IMG}/t1-clean.mem --xml {h.state}/t1-restore.xml --running",
    ]
    assert nv.read_bytes() == b"vars-as-the-guest-left-them"
    assert f"<nvram template='/usr/share/edk2/ovmf/OVMF_VARS.fd' format='raw'>{nv}</nvram>" in (h.state / "t1-restore.xml").read_text()


def test_a_uefi_revert_refuses_when_the_nvram_file_is_gone(tmp_path):
    h, _, xml = nvram_host(tmp_path, present=False)
    r = h.run('SNAPSHOT_MODE=external; snapshot_revert t1', DUMPXML=str(xml))
    assert r.returncode == 1 and "no NVRAM file" in r.stderr
    assert not any(c.startswith("virsh restore") for c in h.commands())


def test_no_testbed_script_undefines_a_guest_and_the_only_nvram_code_is_a_read_only_check():
    for path in SCRIPTS.glob("*.sh"):
        text = path.read_text()
        assert "undefine" not in text, path.name
        for line in text.splitlines():
            if "nvram" in line.lower() and path.name != "distro.sh":
                raise AssertionError(f"{path.name} mentions the NVRAM file: {line}")
    body = (SCRIPTS / "distro.sh").read_text().split("require_nvram_file() {")[1].split("\n}\n")[0]
    assert not re.search(r"\b(rm|cp|mv|dd|truncate|chmod|chown)\b|>>?\s*\"?\$nvram", body)


def proc_tree(tmp_path, in_process=None, own_thread=None, qemu_pid=1234):
    proc = tmp_path / "proc"
    run = tmp_path / "run"
    (run).mkdir(exist_ok=True)
    (run / "t1.pid").write_text(f"{qemu_pid}\n")
    (proc / str(qemu_pid) / "task" / str(qemu_pid)).mkdir(parents=True)
    (proc / str(qemu_pid) / "task" / str(qemu_pid) / "comm").write_text("qemu-system-x86\n")
    for tid, comm in (in_process or {}).items():
        (proc / str(qemu_pid) / "task" / str(tid)).mkdir(parents=True)
        (proc / str(qemu_pid) / "task" / str(tid) / "comm").write_text(comm + "\n")
    for pid, comm in (own_thread or {}).items():
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "comm").write_text(comm + "\n")
    return {"PROC_DIR": str(proc), "LIBVIRT_RUN_DIR": str(run)}


def test_vhost_threads_inside_the_qemu_process_are_found_as_before(tmp_path):
    h = Host(tmp_path, "ubuntu")
    env = proc_tree(tmp_path, in_process={1240: "vhost-1234", 1241: "CPU 0/KVM"}, own_thread={1300: "vhost-1234"})
    assert ok(h.run("vhost_tids t1", **env)) == "1240"


def test_a_vhost_worker_that_is_its_own_kernel_thread_is_found_by_its_exact_name(tmp_path):
    (tmp_path / "r").mkdir()
    (tmp_path / "u").mkdir()
    for name, sub in (("rocky", "r"), ("ubuntu", "u")):
        h = Host(tmp_path / sub, name)
        env = proc_tree(tmp_path / sub, in_process={1241: "CPU 0/KVM"}, own_thread={1300: "vhost-1234", 1301: "vhost-12345", 1302: "vhost-99", 1303: "bash"})
        assert ok(h.run("vhost_tids t1", **env)) == "1300"
        ok(h.run('vhost_pin t1 1,3', **env))
        assert h.commands() == ["taskset -pc 1,3 1300"]


def test_no_vhost_thread_anywhere_gives_no_thread_and_no_pin(tmp_path):
    h = Host(tmp_path, "rocky")
    env = proc_tree(tmp_path, own_thread={1302: "vhost-99"})
    assert ok(h.run("vhost_tids t1", **env)) == ""
    ok(h.run("vhost_pin t1 1,3", **env))
    assert h.commands() == []


def test_ubuntu_builds_the_load_generator_and_the_environment_with_the_same_commands(tmp_path):
    h = Host(tmp_path, "ubuntu")
    ok(h.run("install_loadgen; uv_sync; label_service_programs"))
    assert h.commands() == ["go build -o /usr/local/bin/hyperion-loadgen .", "python3 UV_PYTHON_INSTALL_DIR=unset -m uv sync --frozen --no-dev --python 3.13"]


def test_rocky_installs_the_load_generator_with_install_and_the_python_outside_roots_home(tmp_path):
    h = Host(tmp_path, "rocky")
    (h.repo / ".venv" / "bin").mkdir(parents=True)
    (h.python_dir / "cpython" / "bin").mkdir(parents=True)
    (h.python_dir / "cpython" / "bin" / "python3.13").write_text("")
    (h.repo / ".venv" / "bin" / "python").symlink_to(h.python_dir / "cpython" / "bin" / "python3.13")
    ok(h.run(f'install_loadgen; cd "{h.repo}"; uv_sync'))
    cmds = h.commands()
    assert re.fullmatch(r"go build -o /\S+/hyperion-loadgen \.", cmds[0])
    assert re.fullmatch(r"install -m 0755 /\S+/hyperion-loadgen /usr/local/bin/hyperion-loadgen", cmds[1])
    assert cmds[2:] == [f"python3 UV_PYTHON_INSTALL_DIR={h.python_dir} -m uv sync --frozen --no-dev --python 3.13"]


def test_rocky_rebuilds_a_virtualenv_that_still_points_at_a_python_in_roots_home(tmp_path):
    h = Host(tmp_path, "rocky")
    old = tmp_path / "root-home-python"
    old.write_text("")
    (h.repo / ".venv" / "bin").mkdir(parents=True)
    (h.repo / ".venv" / "bin" / "python").symlink_to(old)
    ok(h.run(f'cd "{h.repo}"; uv_sync'))
    assert len(h.commands()) == 2 and not (h.repo / ".venv").exists()


def relabel_cmds(h):
    return [c for c in h.commands() if c.startswith(("restorecon", "semanage"))]


def test_rocky_labels_the_programs_and_checks_systemd_can_start_both(tmp_path):
    h = Host(tmp_path, "rocky")
    (h.repo / ".venv" / "bin").mkdir(parents=True)
    ok(h.run("label_service_programs"))
    cmds = h.commands()
    assert cmds[0] == f"restorecon -R /usr/local/bin/hyperion-loadgen {h.python_dir} {h.repo}"
    runs = [c for c in cmds if c.startswith("systemd-run")]
    assert runs == [
        "systemd-run --quiet --wait --unit=hyperion-exec-check /usr/local/bin/hyperion-loadgen -h",
        f"systemd-run --quiet --wait --unit=hyperion-exec-check {h.repo}/.venv/bin/hyperion --help",
    ]
    assert not any(c.startswith("semanage") for c in cmds)


def test_rocky_adds_a_persistent_label_rule_only_when_the_default_label_is_not_enough(tmp_path):
    h = Host(tmp_path, "rocky")
    r = h.run("label_service_programs", EXEC_RESULT="exit-code")
    assert r.returncode == 0, r.stderr
    rules = [c for c in h.commands() if c.startswith("semanage")]
    assert rules == [f"semanage fcontext -a -t bin_t {h.python_dir}(/.*)?", f"semanage fcontext -a -t bin_t {h.repo}/.venv/bin(/.*)?"]
    assert len([c for c in h.commands() if c.startswith("restorecon")]) == 2
    assert not any(c.startswith("chcon") for c in h.commands())


def test_an_existing_label_rule_is_modified_not_added_twice(tmp_path):
    h = Host(tmp_path, "rocky")
    assert h.run("label_service_programs", EXEC_RESULT="exit-code", SEMANAGE_EXISTS="1").returncode == 0
    assert any(c.startswith("semanage fcontext -m -t bin_t") for c in h.commands())


def test_setup_stops_when_selinux_still_blocks_the_programs_after_relabelling(tmp_path):
    h = Host(tmp_path, "rocky")
    stub = h.bin / "semanage"
    stub.write_text("#!/usr/bin/env bash\nexit 0\n")
    r = h.run("label_service_programs", EXEC_RESULT="exit-code")
    assert r.returncode == 1 and "SELinux still blocks" in r.stderr and "systemd cannot start" in r.stderr


def metrics(h, text='{"window": 1}\n'):
    (h.state / "metrics.jsonl").write_text(text)


@pytest.mark.parametrize("os_name", ["ubuntu", "rocky"])
def test_a_reset_passes_only_with_both_units_active_and_a_metrics_window(tmp_path, os_name):
    h = Host(tmp_path, os_name)
    metrics(h)
    ok(h.run("confirm_measurement"))
    assert h.commands() == ["systemctl is-active --quiet hyperion-loadgen", "systemctl is-active --quiet hyperion-collector"]


@pytest.mark.parametrize("os_name", ["ubuntu", "rocky"])
@pytest.mark.parametrize("unit", ["hyperion-loadgen", "hyperion-collector"])
def test_a_reset_fails_when_a_measurement_unit_is_not_running(tmp_path, os_name, unit):
    h = Host(tmp_path, os_name)
    metrics(h)
    (h.units / unit).write_text("failed\n")
    r = h.run("confirm_measurement")
    assert r.returncode == 1 and f"{unit} is not running" in r.stderr


@pytest.mark.parametrize("os_name", ["ubuntu", "rocky"])
def test_a_reset_fails_when_no_metrics_window_appears_in_time(tmp_path, os_name):
    h = Host(tmp_path, os_name)
    metrics(h, "")
    r = h.run("confirm_measurement", METRICS_WAIT_S="3")
    assert r.returncode == 1 and "no metrics window" in r.stderr and "within 3s" in r.stderr
    assert h.commands().count("sleep 1") == 3


def test_the_reset_script_confirms_the_units_after_it_starts_them_and_before_it_reports_done():
    text = (SCRIPTS / "reset.sh").read_text()
    assert text.index("collect --testbed") < text.index("\nconfirm_measurement\n") < text.index('log "reset done"')


def test_every_script_with_a_shebang_is_executable_in_git():
    out = subprocess.run(["git", "ls-files", "-s", "scripts"], cwd=ROOT, capture_output=True, text=True, check=False)
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    for line in out.stdout.splitlines():
        mode, _, _, path = line.split(None, 3)
        with open(ROOT / path, "rb") as fh:
            head = fh.read(2)
        assert not (head == b"#!" and mode != "100755"), path
