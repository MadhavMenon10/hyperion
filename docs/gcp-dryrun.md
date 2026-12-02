# Rocky Linux 10 dry run on Google Cloud

This is the runbook for one test: do the testbed scripts work on Rocky Linux 10? It runs on an ordinary Google Cloud VM (Intel N2 or C4, nested virtualization), not on the U4C bare-metal instance. Najam runs every `gcloud` command from Cloud Shell. The first run (N2) is summarised below; the second run is the one this guide now describes.

The VM bills until it is deleted. The last step deletes it.

## What changed in the scripts

- **One detection point.** `scripts/testbed/distro.sh` reads `/etc/os-release`. Ubuntu and Debian take the path the scripts always had. Rocky, RHEL and Alma take the Rocky path. Anything else stops `setup_host.sh` with a message. Set `HYPERION_DISTRO=ubuntu` or `rhel` to override while experimenting.
- **Packages.** Table below. Nothing needs EPEL. The Google image ships with EPEL enabled, so on Rocky `host_install_packages` runs `dnf -y -q --disablerepo='epel*' --disablerepo='ciq*' --setopt=install_weak_deps=False install ...`, and step 3 checks where installed packages came from. Ubuntu is unchanged. Without those options the first C4 run pulled `mercurial`, `netcat` (with `libretls`, `libbsd`, `libmd`) and `llvm21-libs` from EPEL: the first two as weak dependencies, `llvm21-libs` because CIQ's `perf` build needs `libLLVM.so.21`, which only EPEL provides. With EPEL off, AppStream's `perf` needs `libLLVM.so.22`, which `llvm-libs` provides outside EPEL, and `/usr/bin/nc` comes from `nmap-ncat` (AppStream). With only EPEL off, dnf still preferred CIQ's `perf` (see the second dry run), so CIQ's repositories are off for this one install too. Weak dependencies are off, so the UEFI firmware package is named explicitly (`edk2-ovmf`).
- **Reset.** Ubuntu keeps the internal libvirt snapshot (`snapshot-create-as ... clean`, `snapshot-revert`). Rocky uses an external snapshot. `make_vms.sh` writes `snapshot_mode: internal|external` into `/etc/hyperion/testbed.yaml`, and `reset.sh` reads it from there. A testbed file without the line means internal, so existing Ubuntu testbeds do not change.
- **CPU roles.** `common.sh` defines them in one place: CPU 0 reserved, t1 on CPUs 1 and 3, t2 and t3 sharing CPU 2, tenants confined to CPUs 1 to 3, and `host_cpus: 4` in `testbed.yaml`. `check_topology` accepts the m8i.xlarge map exactly as before, or a host with one thread per core whose CPUs 0 to 3 share one socket and one NUMA node. Anything else is refused with the reason.
- **Results.** `collect_results.sh` writes to the login user's home. On Ubuntu that is still `ubuntu`. On Rocky it is `$RESULTS_USER`, else `$SUDO_USER`.

| Ubuntu 22.04 | Rocky Linux 10 | Repository |
| --- | --- | --- |
| `qemu-kvm` | `qemu-kvm` | AppStream |
| `libvirt-daemon-system` | `libvirt-daemon-kvm`, `libvirt-daemon-driver-network`, `libvirt-daemon-config-network`, `libvirt-daemon-common` | AppStream |
| `libvirt-clients` | `libvirt-client` | AppStream |
| `virtinst` | `virt-install` | AppStream |
| `cloud-image-utils` (`cloud-localds`) | `xorriso` (`xorrisofs` builds the NoCloud seed ISO) | AppStream |
| `cpu-checker` (`kvm-ok`) | `virt-host-validate qemu`, from `libvirt-daemon-common` | AppStream |
| `linux-tools-$(uname -r)`, `linux-tools-common` | `perf` (AppStream build; see the EPEL note above) | AppStream |
| none | `edk2-ovmf` (UEFI firmware for the guests) | AppStream |
| `golang-go` | `golang` | AppStream |
| `jq`, `git`, `python3-pip`, `stress-ng`, `fio`, `iperf3` | the same names | `jq` BaseOS, the rest AppStream |
| none | `firewalld` (BaseOS), `util-linux` (BaseOS, has `lscpu`), `policycoreutils-python-utils` (AppStream, has `semanage`) | |

These were checked against the published Rocky 10 repository metadata (BaseOS, AppStream, CRB), not in a container. Docker was not usable in the author's WSL. `genisoimage`, `mkisofs` and `cloud-utils` are not in the repositories. Step 3 checks that every package installs.

Firmware: Rocky 10 offers only UEFI firmware for q35 guests (`virsh domcapabilities --machine q35` lists `efi` only, and `--boot firmware=bios` fails with "Unable to find 'bios' firmware"). On Rocky, `virt-install` gets `--boot firmware=efi,firmware.feature0.name=secure-boot,firmware.feature0.enabled=no`. Ubuntu is unchanged and gets no `--boot` option. `make_vms.sh` records `firmware: efi|bios` in `testbed.yaml` next to `snapshot_mode`; a file without the line means `bios`.

NVRAM: a UEFI guest has a per-guest variable file (`/var/lib/libvirt/qemu/nvram/<vm>_VARS.fd`). The manual revert never undefines a guest (only `virsh destroy`, which keeps the file), and it restores with the inactive domain XML, which names that file, so libvirt does not rebuild it from the template. Before `virsh restore`, `reset.sh` refuses to go on if the XML names no NVRAM file or the file is missing. To rebuild guests by hand use `virsh undefine <vm> --nvram --snapshots-metadata`; plain `undefine` is refused by libvirt for a UEFI guest. `EXTERNAL_REVERT=native` stays available and is untested with UEFI.

SELinux stays enforcing. `setup_host.sh` installs the load generator with `install -m 0755` into `/usr/local/bin`, puts the uv-managed Python under `/opt/hyperion-python` (`UV_PYTHON_INSTALL_DIR`), runs `restorecon -R` on both and on `/opt/hyperion`, then starts `hyperion-loadgen -h` and `.venv/bin/hyperion --help` as transient systemd units, the way the testbed units start. If systemd cannot run them, setup adds persistent `semanage fcontext ... bin_t` rules for the Python install and `.venv/bin`, relabels, and tests again; if that still fails it stops and says to look at `ausearch -m avc`. On Ubuntu none of this runs.

`reset.sh` now ends with `confirm_measurement` (on both distros): `hyperion-loadgen` and `hyperion-collector` must be active and `metrics.jsonl` must hold a window within 60 s (`METRICS_WAIT_S`), otherwise the reset exits non-zero. vhost workers are found in the QEMU process or, failing that, as a kernel thread named exactly `vhost-<qemu pid>` (`vhost_tids` in `common.sh`, `_vhost_pids` in `kvm.py`).

## How the Rocky reset works

- **Taking the snapshot** (`make_vms.sh`, once, after each guest has booted and settled): `virsh snapshot-create-as <vm> clean --atomic --memspec file=<img>/<vm>-clean.mem,snapshot=external --diskspec <disk>,snapshot=external,file=<img>/<vm>-clean.qcow2 --diskspec <cdrom>,snapshot=no`. The guest's RAM is saved to the `.mem` file. The guest then keeps writing into the new overlay `<vm>-clean.qcow2`, and `<vm>.qcow2` becomes a read-only base.
- **Reverting** (`reset.sh`, every reset): destroy the guest, create a fresh empty overlay on the same path with `qemu-img create -b <vm>.qcow2`, and `virsh restore <vm>-clean.mem --xml <current domain XML> --running`. The guest resumes with the memory and the disk (base plus an empty overlay) it had at the snapshot. The file names do not change, so nothing accumulates.
- **Why not `virsh snapshot-revert`.** libvirt on Ubuntu 22.04 cannot revert external snapshots of running guests. libvirt on Rocky 10 may, and `EXTERNAL_REVERT=native` in the environment of `reset.sh` makes it try `virsh snapshot-revert --running --force`. Treat that as an experiment.
- **The rest of the reset is unchanged:** host knob restore, IRQ affinity, pinning, cgroup limits, waiting for the guests, stopping guest timers, setting the clock, the job log, the decoys, the load generator, the collector.

## CPU layout on a host without hyperthreading

The roles keep the AWS CPU numbers (reserved 0, t1 on 1 and 3, shared 2), so injectors, scenario files and the gate's cpuset range stay valid. On the m8i.xlarge, CPUs 1 and 3 are the two hyperthreads of one core and CPU 2 is the sibling of CPU 0. With one thread per core they are four separate cores. That changes how some faults behave:

| Scenario or script | Depends on siblings? | Expected without hyperthreading |
| --- | --- | --- |
| D3 (`d3.sh`) | Yes, by design: busy t2 on the sibling of t1's CPU | `d3.sh` exits with "needs 2 cores x 2 hyperthreads". The scenario cannot run |
| D2, X1 (t2 pinned onto CPU 3) | In part: on AWS, CPU 3 is also the sibling of t1's CPU 1 | The collision on CPU 3 remains, but the extra hyperthread contention goes. The effect is probably smaller. Re-qualify |
| D7, D9, TR1 (t1 on CPUs 1 and 3, vhost and t2/t3 threads moved onto them) | In part: CPUs 1 and 3 are one core | The load still lands on t1's CPUs, with less contention. The effect may shrink. Re-qualify |
| N4, the shared CPU 2 (t2 and t3) | In part: CPU 2 is the sibling of CPU 0, where the load generator and collector run | Without the sibling, the neighbours stop slowing the load generator. Baseline noise changes |
| D1 (t1 capped at 0.55 CPU) | Indirectly: the cap was calibrated on CPU use at AWS speeds | t1 may use more or less CPU per request. Re-check that the cap binds without overloading t1 |
| `measure_overhead.sh` | Yes: its CPU runs use CPU 3 "with an idle sibling" | The sibling is gone, so the overhead numbers are not comparable |
| D4, D5, D6, D11, D12, N1, N2, N3, G1 to G3 | No | Behave as before, with new noise floors |

Every scenario needs a fresh qualification and noise floor on a new platform. This table lists only where the fault mechanism itself uses two CPUs sharing a core. It comes from reading the injector scripts and the dev scenario files. The held-out scenario files were not opened.

How the gate handles a large host: the gate checks a cpuset against the scenario's `host_cpus` (4 in every scenario), and refuses CPU 0. A tenant can therefore never be moved outside CPUs 0 to 3, whatever the machine has. The testbed's `host_cpus` in `testbed.yaml` is now always the number of CPUs given to the testbed (4), and `nproc` is no longer used. The gate assumes the testbed's CPUs are the host's CPUs 0 to 3. On a host where those are not on one NUMA node, `check_topology` refuses. Using other CPU numbers would need a mapping layer between the gate's numbers and the host's, which is a change to the gate (and the injectors), proposed here and not made.

## 0. Project and billing (before the first gcloud command)

1. Pick or create a project. Enable billing on it and enable the Compute Engine API (`gcloud services enable compute.googleapis.com`, or the console).
2. In Cloud Shell: `gcloud config set project <project id>`. Every later command then uses that project. The first run created the VM in one project and listed another.
3. `gcloud config get-value project` must print the id you chose.

## 1. Create the VM (Cloud Shell)

```bash
export PROJECT=$(gcloud config get-value project)
export ZONE=<a zone with capacity for the machine type, for example us-central1-a>
gcloud compute images list --project rocky-linux-cloud --no-standard-images --filter="family~rocky-linux-10"
export FAMILY=<the family you picked>
```

Prefer `rocky-linux-10-optimized-gcp-oot-gve` (the family U4 uses); if it does not boot, use the plain optimized family from the same list.

**Variant A, N2 (what the first run used).** 4 vCPUs, no performance counters:

```bash
gcloud compute instances create hyperion-rocky-dryrun \
  --project "$PROJECT" --zone "$ZONE" \
  --machine-type n2-standard-8 --threads-per-core 1 --enable-nested-virtualization \
  --image-project rocky-linux-cloud --image-family "$FAMILY" \
  --boot-disk-size 50GB --no-service-account --no-scopes
```

**Variant B, C4 (use this for the second run).** C4 is the same fifth-generation Xeon (Emerald Rapids) as U4C for most sizes, and it can expose the CPU performance counters, which N2 cannot (`perf_counters` failed there with "cycles event not supported"):

```bash
gcloud compute instances create hyperion-rocky-dryrun \
  --project "$PROJECT" --zone "$ZONE" \
  --machine-type c4-standard-8 --threads-per-core 1 --enable-nested-virtualization \
  --performance-monitoring-unit standard \
  --image-project rocky-linux-cloud --image-family "$FAMILY" \
  --boot-disk-type hyperdisk-balanced --boot-disk-size 50GB --no-service-account --no-scopes
```

What Google's documentation says, and what it does not:

- **Hyperdisk is required.** "C4 doesn't support Persistent Disk"; C4 takes Hyperdisk Balanced (`hyperdisk-balanced`), Hyperdisk Extreme, Hyperdisk Throughput or Local SSD, and NVMe only. Source: [General-purpose machine family](https://docs.cloud.google.com/compute/docs/general-purpose-machines) (read through a page summary, not word for word). The `--boot-disk-type` flag syntax was not checked against the [gcloud reference](https://docs.cloud.google.com/sdk/gcloud/reference/compute/instances/create); if it rejects the value, `gcloud compute instances create --help` lists the accepted ones.
- **Threads per core.** C4 is not on the list of families that cannot change it, so `--threads-per-core 1` is allowed, with a machine type of 2 or more vCPUs. The page's example is "`n2-standard-8` ... only 1 thread per core, effectively 4 vCPUs". It does not use C4 as an example, so `c4-standard-8` giving 4 vCPUs is an inference. You are billed for 8. `c4-standard-2` and `c4-standard-4` would give 1 and 2 vCPUs, so `c4-standard-8` is the smallest size that gives 4. Source: [Set the number of threads per core](https://docs.cloud.google.com/compute/docs/instances/set-threads-per-core).
- **PMU.** Flag `--performance-monitoring-unit` with `architectural`, `standard` or `enhanced`. C4 on Emerald Rapids accepts all three, but `enhanced` only on C4 sizes with 144 or 288 vCPUs, so it is not available here. `architectural` already includes instructions retired and unhalted core cycles; `standard` adds more core and L2 events. An existing VM needs a restart after the setting changes. The PMU pages mention no conflict with nested virtualization or threads per core. Sources: [Enable the PMU](https://docs.cloud.google.com/compute/docs/enable-pmu-in-vms), [PMU overview](https://docs.cloud.google.com/compute/docs/pmu-overview).
- **Nested virtualization on C4 is not stated.** [The overview](https://docs.cloud.google.com/compute/docs/instances/nested-virtualization/overview) lists what is excluded (E2, memory-optimized machines except M4 and M4N, Arm, AMD except N4D). C4 is Intel and not excluded, so support is inferred from that absence, not confirmed by a sentence. If `--enable-nested-virtualization` is refused or `/dev/kvm` is missing in step 3.1, the C4 variant fails there and the N2 variant remains. Nested guests cannot use Intel VT-d or a virtual IOMMU, which the testbed does not use.
- **Rocky 10 on C4.** The [OS details page](https://docs.cloud.google.com/compute/docs/images/os-details) lists `rocky-linux-10` for all machine series except A5X, A4X Max, A4X, A4 and G4 (plus A3 Ultra), with NVMe and gVNIC "Yes". C4 is not excluded. It has no Hyperdisk note in the parts that were read, so whether the image boots on a Hyperdisk boot disk is checked by the run itself.
- **CPU platform.** Most C4 sizes are Emerald Rapids; the 144 and 288 vCPU sizes and the `-lssd` and `-metal` types are Granite Rapids (from a page summary). `lscpu` in step 3.1 shows which one you got.

`--no-service-account --no-scopes` leaves the VM with no Google credentials. Log in with `gcloud compute ssh hyperion-rocky-dryrun --zone "$ZONE"` (add `--tunnel-through-iap` if direct SSH is blocked).

## 2. Code in

On your laptop, in WSL, from the repo:

```bash
git bundle create ~/hyperion-rocky.bundle najam/rocky-port
cp ~/hyperion-rocky.bundle /mnt/c/Users/najam/Downloads/
```

In Cloud Shell, open the **⋮** menu, choose **Upload**, and pick `hyperion-rocky.bundle` from Downloads. Then:

```bash
gcloud compute scp ~/hyperion-rocky.bundle hyperion-rocky-dryrun:~ --zone "$ZONE"
gcloud compute ssh hyperion-rocky-dryrun --zone "$ZONE"
```

On the VM:

```bash
sudo dnf -y install git
sudo git clone --branch najam/rocky-port ~/hyperion-rocky.bundle /opt/hyperion
sudo git -C /opt/hyperion remote remove origin
sudo -i
set +o history
cd /opt/hyperion
```

The clone verifies the bundle. (`git bundle verify` needs a repository: `git init -q /tmp/bv && git -C /tmp/bv bundle verify ~/hyperion-rocky.bundle` if you want it separately.) No Git credential ever goes on the VM. `set +o history` keeps the Lumen key out of the shell history.

## 3. Run

All as root (`sudo -i`), **in `/opt/hyperion`** (`cd /opt/hyperion` first). Save each step's output: `... 2>&1 | tee -a /var/lib/hyperion/dryrun.log` (`mkdir -p /var/lib/hyperion` first). Nothing here is pushed anywhere: the results are not findings.

1. **Machine check.** `head -3 /etc/os-release`, `lscpu | grep -E 'Model name|^CPU\(s\)|Thread|Socket|NUMA node0'`, `grep -c vmx /proc/cpuinfo`, `ls -l /dev/kvm`, `getenforce`. Expect 4 CPUs, 1 thread per core, `Enforcing`.
2. `scripts/testbed/setup_host.sh`. It must finish without manual steps. Afterwards: `cat /var/lib/hyperion/missing_host_knobs.txt` (absent if none), `virsh net-list --all`, `firewall-cmd --get-active-zones`, `ls -Z /usr/local/bin/hyperion-loadgen`, `semanage fcontext -l | grep hyperion` (rules exist only if the default labels were not enough; the setup log says which).
3. **Package sources.** The Google image has EPEL enabled. Nothing the testbed needs comes from it:

   ```bash
   dnf repoquery --installed --qf '%{name} %{from_repo}\n' | grep -viE ' (baseos|appstream|ciq[^ ]*)$'
   ```

   Expect only packages that came with the image from other Google or CIQ repos (the install itself uses neither EPEL nor CIQ); any package from `epel` is a finding. Also `rpm -q perf` should show an `el10_3`-style AppStream build, not a `_ciq` one. Confirm the repo ids with `dnf repolist`.
4. `scripts/testbed/make_vms.sh` (about 10 minutes). Afterwards: `grep -E 'snapshot_mode|firmware' /etc/hyperion/testbed.yaml` (expect `external` and `efi`), `virsh dumpxml t1 | grep -E 'nvram|firmware'`, `virsh snapshot-list t1`, `ls -lh /var/lib/libvirt/images`.
5. **External reset, 20 times.** `scripts/testbed/reset_check.sh 20` (executable now; run it directly). The first reset after boot also reads the disks once. It prints a JSON summary and keeps the table in `/var/lib/hyperion/reset-check-external-manual.tsv`. Every reset now fails if the load generator or collector is not running or no metrics window appears, so `failed_resets: 0` means metrics were produced. Also: `systemctl is-active hyperion-loadgen hyperion-collector; tail -n 2 /var/lib/hyperion/metrics.jsonl`.
6. `.venv/bin/hyperion check-backend --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/check-backend.json`. `vhost_pin` must now find vhost threads for t1 to t3. On the C4 variant `perf_counters` should pass; on N2 it is expected to fail.
7. **One scripted-LLM episode** (plumbing only; never a finding):

   ```bash
   .venv/bin/hyperion run --scenario scenarios/d2.yaml --backend kvm --testbed /etc/hyperion/testbed.yaml \
     --llm scripted --script-dir examples/scripts --record-backend --out /var/lib/hyperion/runs
   ```

8. **One live episode on Lumen, Nemotron, D2.** Read the key without echo, use it for this one command, then drop it. Never paste it on a command line:

   ```bash
   read -rs K
   LUMEN_API_KEY="$K" .venv/bin/hyperion run --scenario scenarios/d2.yaml --backend kvm --testbed /etc/hyperion/testbed.yaml \
     --llm anthropic --endpoint lumen --model nemotron-3-super-120b-a12b \
     --reviewer-endpoint lumen --reviewer-model nemotron-3-super-120b-a12b \
     --max-coins 1.0 --record-backend --out /var/lib/hyperion/runs
   unset K
   set -o history
   ```

   Do not `tee` this command's output until you have checked it for the key. A failing probe used to end this episode with `episode_error`; that fix is a separate PR on main and is not on this branch until it merges.
9. **The internal-snapshot path on Rocky:**

   ```bash
   for vm in t1 t2 t3; do virsh destroy $vm; virsh undefine $vm --nvram --snapshots-metadata; done
   rm -f /var/lib/libvirt/images/t{1,2,3}.qcow2 /var/lib/libvirt/images/t{1,2,3}-clean.* /var/lib/libvirt/images/t{1,2,3}-seed.iso
   SNAPSHOT_MODE=internal scripts/testbed/make_vms.sh
   scripts/testbed/reset_check.sh 20
   ```

   `make_vms.sh` removes the first build's DHCP reservations itself (any `ip-dhcp-host` entry with the same name, address or MAC but different details), so no `virsh net-update` by hand. If `snapshot-create-as` or the first reset fails, keep the error text: it answers the question.
10. **Optional, last.** Native external revert: rebuild with the default mode as in step 9, then `EXTERNAL_REVERT=native scripts/testbed/reset_check.sh 5`. Untested with UEFI.
11. **SELinux.** `ausearch -m avc -ts boot | tail -30`. Any denial for `qemu`, `virtqemud`, `systemd-run` units, `taskset` or debugfs is a finding. Do not switch SELinux to permissive.

## 4. Results out

One tarball, in the login user's home. On the VM, as root (`U` is your login user):

```bash
export U=<login user>
RESULTS_USER=$U scripts/testbed/collect_results.sh rocky-dryrun
cd /var/lib/hyperion && tar -czf /home/$U/dryrun-out.tar.gz reset-check-*.tsv reset-check-*.json dryrun.log -C /home/$U hyperion-results-rocky-dryrun.tar.gz
chown $U: /home/$U/dryrun-out.tar.gz
```

In Cloud Shell: `gcloud compute scp hyperion-rocky-dryrun:dryrun-out.tar.gz ~/ --zone "$ZONE"`, then download it from Cloud Shell (**⋮**, **Download**). Remove the file from Cloud Shell afterwards. Do not push dry-run results to the repo.

## 5. Delete the VM and its disk

**The VM bills until this runs. Run it as soon as the results are copied.**

```bash
gcloud compute instances delete hyperion-rocky-dryrun --project "$PROJECT" --zone "$ZONE" --delete-disks=all --quiet
```

Then confirm: `gcloud compute instances list --project "$PROJECT"` and `gcloud compute disks list --project "$PROJECT"` show nothing named `hyperion-rocky-dryrun`.

## First dry run (N2, n2-standard-8, 4 vCPUs)

- **Passed:** 20 of 20 external resets with constant boot IDs and no disk growth (UEFI guests); a scripted episode completed.
- **Failed, and fixed on this branch:** setup stopped when libvirt's `default` network was already active; Rocky 10 has no BIOS firmware for q35 guests; vhost workers run as separate kernel threads named `vhost-<qemu pid>` and were not found; SELinux blocked `hyperion-loadgen` (label `user_tmp_t`) and the uv Python (label `data_home_t`) when systemd started them; `reset_check.sh` lacked the execute bit; and `reset.sh` reported success while the load generator and collector had failed, so the 20-reset check passed with no metrics.
- **Not on this branch:** a failing probe (`perf_counters` exited 255 on N2) ended the live episode with `episode_error`. That is a bug on main and has its own PR.
- **Changed in the guide:** project setup first, the bundle route through Downloads and Cloud Shell, `cd /opt/hyperion`, key handling with `read -rs`, the EPEL check, one results tarball, a C4 variant.

## Second dry run (C4, c4-standard-8, 4 vCPUs, 1 thread per core)

Image family `rocky-linux-10-optimized-gcp-oot-gve`, Rocky Linux 10.2. CPU: Intel Xeon Platinum 8581C (Emerald Rapids), 4 CPUs, 1 thread per core, one NUMA node, `/dev/kvm` present, SELinux Enforcing.

- **Passed with no manual step:** the machine check; `setup_host.sh` (network active, `virtqemud`, `virtnetworkd` and `firewalld` active, no missing host knobs, `hyperion-loadgen` labelled `bin_t`, no `semanage` rule needed, no `chcon`); `virt-host-validate` with only the two expected WARNs (no IOMMU, no SEV or TDX); the osinfo variant found; 0 AVC denials over the whole run; t1's external snapshot taken with UEFI NVRAM.
- **Failed, and fixed on this branch:**
  1. `make_vms.sh` died with exit 141 (SIGPIPE) and no message after t1's snapshot. `blk_target` piped `virsh domblklist` into an `awk` that exited at its first match, so `virsh` was killed while still writing, and `set -euo pipefail` ended the script. It is a race. The same pattern was in `guest_ip`, `ensure_dhcp_reservation` (which can stop `reset.sh` on Ubuntu too), and `measure_overhead.sh`. Now no pipeline in `scripts/testbed/` ends early: `awk` reads all its input and prints the first match, and the reservation check reads a captured variable. Two tests guard it: a fake `virsh` that writes one line at a time, and a static scan of the scripts.
  2. A rebuild failed on the first build's DHCP reservations ("an existing dhcp host entry ... matches"), because `ensure_dhcp_reservation` compared only the MAC. It now deletes any entry with the same name, address or MAC but different details, then adds the right one, and does nothing when the entry is already exact.
  3. Setup pulled packages from EPEL. See "Packages" above.

The third run stopped at the install, after fix 3 had turned EPEL off:

```
Problem: cannot install the best candidate for the job
 - nothing provides libLLVM.so.21.1()(64bit) needed by perf-6.12.0-211.74.1+2.1.el10_2_ciq.x86_64 from ciq-sigcloud-next
```

With EPEL off, dnf still preferred CIQ's `perf` from the repository `ciq-sigcloud-next`, whose LLVM library only EPEL has. CIQ ships several `perf` builds (`..._ciq`, `...el10_0cld_next...`), each needing a different `libLLVM`, so excluding by name pattern does not work: `--exclude='perf-*ciq*'` just selects `perf-6.12.0-55.32.1.el10_0cld_next.2.1`, which needs `libLLVM.so.19.1`. The install now also passes `--disablerepo='ciq*'`, so packages come only from Rocky's BaseOS and AppStream plus the image's other repositories that are neither EPEL nor CIQ. Checked on the VM with `--assumeno` and the same package list:

```
dnf --disablerepo='epel*' --disablerepo='ciq*' --setopt=install_weak_deps=False --assumeno install <the list>
 perf  x86_64  6.12.0-264.21.1.el10_3  appstream  4.0 M
Install  154 Packages
```

No error, nothing from `epel` or `ciq`. Setup handles `perf` itself; there is no manual step.

## Third dry run (C4, head a91cdca)

Passed with no manual step: setup, the UEFI guest build with external snapshots, 20 of 20 resets (0 failed, every guest answered, Memcached answered every time, boot IDs constant, about 22 s each with no creep), `hyperion-loadgen` and `hyperion-collector` active with metrics, and the scripted episode.

`check-backend` returned 1:

```
"knob ok": 79, "knob read_error": 3, "knob read_ok_not_written": 6, "knob unsupported": 6, "probe ok": 20
read_error   vhost_pin@t1: PathDenied: path outside the allowlist: '/proc/'
read_error   vhost_pin@t2: PathDenied: path outside the allowlist: '/proc/'
read_error   vhost_pin@t3: PathDenied: path outside the allowlist: '/proc/'
```

Cause: the new vhost fallback lists `/proc/` through `LocalFiles.listdir`. `check_path` normalises `"/proc/"` to `"/proc"`, which never matches the directory root `"/proc/"`, so the listing was refused. The search inside the QEMU process worked because `/proc/<pid>/task` does start with `/proc/`. The unit tests stub the file layer, so they never ran `check_path`. Fixed: `listdir` of a directory root itself is allowed (`check_dir` in `system.py`); reading, writing and the roots are unchanged. The tests now call the real file layer.

Results from the rest of the run (the live episode, the internal-snapshot path, the check-backend rerun): to be added by Najam or the supervisor after the run finishes.

## Checklist for the dry run

Items 1 to 6 are the first run's five findings, and items 7 to 9 the second run's three; all must pass with no manual step.

- [ ] 1. `setup_host.sh` finishes when the `default` network is already active (no "already active" error); `virsh net-info default` shows active at the end.
- [ ] 2. Guests boot as UEFI (`firmware: efi` in `testbed.yaml`, `<nvram>` in the domain XML); the NVRAM file is still there after 20 resets and after the reset script runs; `virsh restore` works every time.
- [ ] 3. `check-backend` finds vhost threads for t1, t2 and t3; `taskset -pc` on them works.
- [ ] 4. With SELinux `Enforcing`, `hyperion-loadgen` and `hyperion-collector` start under systemd; `ausearch -m avc -ts boot` shows no denial for them; `ls -Z` shows executable labels; no `chcon` was used.
- [ ] 5. `reset_check.sh` runs directly (execute bit), `failed_resets` is 0, and `metrics.jsonl` has fresh windows after every reset.
- [ ] 6. A reset with a dead measurement unit fails: stop `hyperion-collector` and run `scripts/testbed/reset.sh` only if you want to see it; the unit failing during a normal reset makes `reset.sh` exit non-zero within 60 s with the unit named.
- [ ] 7. `make_vms.sh` finishes and writes `testbed.yaml`; the log shows `snapshot clean taken` for t1, t2 and t3 (no exit 141).
- [ ] 8. After removing t1 to t3 (step 9's commands), `make_vms.sh` runs again with no `virsh net-update` by hand, and `virsh net-dumpxml default` holds one `<host>` entry per guest.
- [ ] 9. Step 3's query shows nothing from `epel`, and `rpm -q perf` is the AppStream build.
- [ ] The chosen image family boots on the machine type; note which family and which machine type.
- [ ] `lscpu` shows 4 CPUs, one thread per core, and `check_topology` accepts it. On C4, note the CPU model (Emerald Rapids or not).
- [ ] `/dev/kvm` exists and `virt-host-validate qemu` has no FAIL line (on C4 this is the nested virtualization test).
- [ ] Every installed package comes from baseos, appstream or the CIQ repos; nothing from EPEL.
- [ ] `osinfo-query os short-id=ubuntu22.04` finds the variant.
- [ ] `virtqemud.socket` and `virtnetworkd.socket` are active; the guests get addresses and reach the internet through the libvirt NAT with firewalld running.
- [ ] The NoCloud seed ISO is read by cloud-init (hostname, key, packages).
- [ ] `testbed.yaml` shows `snapshot_mode: external`, `firmware: efi`, `host_cpus: 4`.
- [ ] All 20 external resets succeed; every guest answers the agent ping; t1's Memcached answers; boot IDs are constant; overlays and base files do not grow from reset to reset; reset time does not creep up (AWS steady state is 12.7 s).
- [ ] The internal-snapshot path on Rocky: record whether it works, and the error if not.
- [ ] Optional: the native external revert, untested with UEFI.
- [ ] Every `HOST_KNOBS` file exists on the Rocky kernel (`missing_host_knobs.txt`); debugfs mounts and is writable.
- [ ] `check-backend` passes for every knob and probe; on C4 `perf_counters` passes (on N2 it is expected to fail); list any other failure.
- [ ] The scripted-LLM episode completes on the kvm backend.
- [ ] The Lumen episode reaches the model, and the key is nowhere in `dryrun.log` or the results.
- [ ] `collect_results.sh` packs the archive in the login user's home; one tarball comes out.
- [ ] The VM and its disk are deleted.
