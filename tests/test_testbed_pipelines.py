"""Pipelines in scripts/testbed must never end early under pipefail.

A reader that exits before its writer finishes (awk '... exit', grep -q, head) makes the
writer die of SIGPIPE, and set -euo pipefail then turns that into exit 141 with no message.
It is a race, so the fake virsh below writes one line at a time with a pause between them.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "testbed"

SLOW_VIRSH = r"""#!/usr/bin/env bash
slow() { while IFS= read -r l; do printf '%s\n' "$l"; sleep 0.15; done; }
echo "virsh $*" >> "$CMDLOG"
case "$1" in
    domblklist) slow <<'T'
 Type   Device   Target   Source
----
 file   disk     vda      /x/t.qcow2
 file   cdrom    sda      /x/t.iso
 file   disk     vdb      /x/extra.qcow2
T
        ;;
    domiflist) slow <<'T'
 Interface   Type   Source   Model   MAC
----
 vnet0   network   default   virtio   52:54:00:aa:bb:cc
 vnet1   network   default   virtio   52:54:00:dd:ee:ff
T
        ;;
    domifaddr)
        if [[ "$*" == *"--source lease"* && -n "${NO_LEASE:-}" ]]; then exit 0; fi
        slow <<'T'
 Name   MAC address   Protocol   Address
----
 vnet0  52:54:00:aa:bb:cc  ipv4  192.168.122.50/24
 -      -                  ipv4  192.168.122.51/24
T
        ;;
    net-dumpxml) cat "$NETXML" | slow ;;
    net-update)
        # virsh net-update default add|delete ip-dhcp-host "<host .../>" --live --config
        if [[ "$3" == delete ]]; then
            grep -vxF -- "    $5" "$NETXML" > "$NETXML.new" || true
            mv "$NETXML.new" "$NETXML"
        else
            sed -i "s|^  </dhcp>|    $5\n  </dhcp>|" "$NETXML"
        fi
        ;;
esac
exit 0
"""

NET_HEAD = "<network>\n  <name>default</name>\n  <dhcp>\n"
NET_TAIL = "  </dhcp>\n  <ip address='192.168.122.1'/>\n</network>\n"
MINE = "<host mac='52:54:00:aa:bb:cc' name='t1' ip='192.168.122.50'/>"


def bed(tmp_path, hosts=()):
    (tmp_path / "bin").mkdir()
    v = tmp_path / "bin" / "virsh"
    v.write_text(SLOW_VIRSH)
    v.chmod(0o755)
    netxml = tmp_path / "net.xml"
    netxml.write_text(NET_HEAD + "".join(f"    {h}\n" for h in hosts) + NET_TAIL)
    log = tmp_path / "log"
    log.write_text("")
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "NETXML": str(netxml), "CMDLOG": str(log), "CONF_DIR": str(tmp_path / "etc"), "STATE_DIR": str(tmp_path / "state")}
    return env, netxml, log


def run(env, snippet):
    return subprocess.run(["bash", "-c", f'set -euo pipefail; source "{SCRIPTS}/common.sh"; {snippet}'], env=env, capture_output=True, text=True, check=False, timeout=60)


def hosts_in(netxml):
    return re.findall(r"<host [^>]*/>", netxml.read_text())


def test_the_block_device_lookup_survives_a_writer_that_is_still_writing(tmp_path):
    env, _, _ = bed(tmp_path)
    r = run(env, f'source "{SCRIPTS}/distro.sh"; d="$(blk_target t1 disk)"; c="$(blk_target t1 cdrom)"; echo "$d $c"')
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["vda", "sda"]


def test_the_guest_address_lookup_survives_a_writer_that_is_still_writing(tmp_path):
    env, _, _ = bed(tmp_path)
    r = run(env, "guest_ip t1")
    assert r.returncode == 0 and r.stdout.strip() == "192.168.122.50", r.stderr


def test_the_guest_address_falls_back_to_the_agent_without_a_lease(tmp_path):
    env, _, _ = bed(tmp_path)
    r = run({**env, "NO_LEASE": "1"}, "guest_ip t1")
    assert r.returncode == 0 and r.stdout.strip() == "192.168.122.50", r.stderr


def test_a_reservation_is_added_once_and_a_second_call_does_nothing(tmp_path):
    env, netxml, log = bed(tmp_path)
    r = run(env, "ensure_dhcp_reservation t1; ensure_dhcp_reservation t1")
    assert r.returncode == 0, r.stderr
    assert hosts_in(netxml) == [MINE]
    updates = [line for line in log.read_text().splitlines() if line.startswith("virsh net-update")]
    assert len(updates) == 1 and " add " in updates[0]


@pytest.mark.parametrize(
    "stale",
    [
        "<host mac='52:54:00:cf:ee:35' name='t1' ip='192.168.122.57'/>",
        "<host mac='52:54:00:cf:ee:35' name='old' ip='192.168.122.50'/>",
        "<host mac='52:54:00:aa:bb:cc' name='t1' ip='192.168.122.99'/>",
        "<host mac='52:54:00:aa:bb:cc' name='gone' ip='192.168.122.50'/>",
    ],
)
def test_a_stale_entry_for_the_same_name_address_or_mac_is_replaced(tmp_path, stale):
    other = "<host mac='52:54:00:11:22:33' name='t9' ip='192.168.122.77'/>"
    env, netxml, log = bed(tmp_path, [stale, other])
    r = run(env, "ensure_dhcp_reservation t1")
    assert r.returncode == 0, r.stderr
    assert sorted(hosts_in(netxml)) == sorted([MINE, other])
    updates = [line.split()[3] for line in log.read_text().splitlines() if line.startswith("virsh net-update")]
    assert updates == ["delete", "add"]


def test_the_first_build_leftovers_for_all_three_guests_do_not_block_a_rebuild(tmp_path):
    old = [f"<host mac='52:54:00:d0:3b:0{i}' name='t{i}' ip='192.168.122.{70 + i}'/>" for i in (1, 2, 3)]
    env, netxml, _ = bed(tmp_path, old)
    r = run(env, "ensure_dhcp_reservation t1")
    assert r.returncode == 0, r.stderr
    assert MINE in hosts_in(netxml) and not any("name='t1'" in h and h != MINE for h in hosts_in(netxml))
    assert len(hosts_in(netxml)) == 3


def test_the_overhead_script_rate_reader_survives_a_writer_that_is_still_writing(tmp_path):
    text = (SCRIPTS / "measure_overhead.sh").read_text()
    fn = re.search(r"^bogo_rate\(\) \{\n.*?^\}", text, re.DOTALL | re.MULTILINE).group(0)
    r = subprocess.run(
        ["bash", "-c", f'set -euo pipefail; {fn}\n(echo "a cpu 400 x"; sleep 0.2; echo "b cpu 800 y"; sleep 0.2) | bogo_rate'],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert r.returncode == 0 and r.stdout.split() == ["20"], r.stderr


# awk programs that end with `exit` and no pipe in front of them. validate_cgroups.sh uses
# `BEGIN { ... exit !(...) }` only to turn a comparison into a status; it reads no input.
AWK_EXIT_ALLOWED = {("validate_cgroups.sh", "BEGIN")}
EARLY_READER = re.compile(r"[^|]\|\s*(grep\s+-[A-Za-z]*[qm]\b|head\b)")


def script_lines():
    for f in sorted(SCRIPTS.glob("*.sh")):
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if not line.lstrip().startswith("#"):
                yield f, n, line


def test_no_awk_program_in_the_testbed_scripts_exits_early():
    bad = []
    for f, n, line in script_lines():
        if re.search(r"\bawk\b.*\bexit\b", line) and not any(k[0] == f.name and k[1] in line for k in AWK_EXIT_ALLOWED):
            bad.append(f"{f.name}:{n}: {line.strip()}")
    assert not bad, "awk must read all input and print the first match with a flag:\n" + "\n".join(bad)


def test_no_pipeline_in_the_testbed_scripts_ends_in_grep_q_grep_m_or_head():
    bad = [f"{f.name}:{n}: {line.strip()}" for f, n, line in script_lines() if EARLY_READER.search(line)]
    assert not bad, "capture the output in a variable and test that instead:\n" + "\n".join(bad)
