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
            net-info) printf 'Name: default\nActive: yes\nAutostart: yes\n' ;;
        esac
        ;;
esac
exit 0
"""

STUBBED = ["apt-get", "dnf", "kvm-ok", "virt-host-validate", "cloud-localds", "xorrisofs", "virt-install", "virsh", "qemu-img", "systemctl", "uname", "getenforce", "lscpu"]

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
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "CMDLOG": str(self.log),
            "LSCPU_ROWS": str(self.rows),
            "OS_RELEASE_FILE": str(self.os_release),
            "CONF_DIR": str(self.conf),
            "STATE_DIR": str(self.state),
        }
        for k in ("HYPERION_DISTRO", "SNAPSHOT_MODE", "EXTERNAL_REVERT", "RESULTS_USER", "SUDO_USER"):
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
    assert cmds[0].startswith("dnf -y -q install qemu-kvm libvirt-daemon-kvm") and "xorriso" in cmds[0] and "perf" in cmds[0] and "epel" not in cmds[0]
    assert "cpu-checker" not in cmds[0] and "cloud-image-utils" not in cmds[0]
    assert cmds[1] == "virt-host-validate qemu" and not any(c.startswith("apt-get") for c in cmds)


def test_rocky_starts_the_modular_daemons_the_default_network_and_firewalld(tmp_path):
    h = Host(tmp_path, "rocky")
    ok(h.run("host_prepare_libvirt"))
    cmds = h.commands()
    assert cmds[0] == "systemctl enable --now virtqemud.socket virtnetworkd.socket virtstoraged.socket virtnodedevd.socket virtsecretd.socket virtlogd.socket virtlockd.socket"
    assert "systemctl enable --now firewalld" in cmds and "virsh net-autostart default" in cmds
    assert "virsh net-start default" not in cmds and "virsh net-define /usr/share/libvirt/networks/default.xml" not in cmds


def test_rocky_builds_the_seed_iso_without_cloud_localds_and_picks_bios_explicitly(tmp_path):
    h = Host(tmp_path, "rocky")
    (h.tmp / "ud").write_text("u")
    (h.tmp / "md").write_text("m")
    ok(h.run(f'make_seed_iso {h.tmp}/seed.iso {h.tmp}/ud {h.tmp}/md; install_vm t3'))
    cmds = h.commands()
    assert cmds[0].startswith(f"xorrisofs -quiet -output {h.tmp}/seed.iso -volid cidata -joliet -rock ") and cmds[0].endswith("/user-data " + cmds[0].split()[-1])
    install = cmds[1]
    assert install.endswith("--boot firmware=bios") and "--cpuset 1-3" in install and "--vcpus 1" in install and "--memory 2048" in install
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
