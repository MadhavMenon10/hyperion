# Rocky Linux 10 dry run on Google Cloud

This is the runbook for one test: do the testbed scripts work on Rocky Linux 10? It runs on an ordinary Google Cloud VM (Intel N2, nested virtualization), not on the U4C bare-metal instance. Najam runs every `gcloud` command from Cloud Shell. Nothing here has been run by the author.

The VM bills until it is deleted. The last step deletes it.

## What changed in the scripts

- **One detection point.** `scripts/testbed/distro.sh` reads `/etc/os-release`. Ubuntu and Debian take the path the scripts always had. Rocky, RHEL and Alma take the Rocky path. Anything else stops `setup_host.sh` with a message. Set `HYPERION_DISTRO=ubuntu` or `rhel` to override while experimenting.
- **Packages.** Table below. Nothing needs EPEL.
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
| `linux-tools-$(uname -r)`, `linux-tools-common` | `perf` | AppStream |
| `golang-go` | `golang` | AppStream |
| `jq`, `git`, `python3-pip`, `stress-ng`, `fio`, `iperf3` | the same names | `jq` BaseOS, the rest AppStream |
| none | `firewalld` (BaseOS), `util-linux` (BaseOS, has `lscpu`) | |

These were checked against the published Rocky 10 repository metadata (BaseOS, AppStream, CRB), not in a container. Docker was not usable in the author's WSL. `genisoimage`, `mkisofs` and `cloud-utils` are not in the repositories. Step 3 checks that every package installs.

Firmware: on Rocky, `virt-install` is given `--boot firmware=bios`. The Ubuntu guest image boots either way. The open RHEL bugs about reverting running snapshots are about UEFI guests, and an external snapshot of a UEFI guest also has to keep the NVRAM file in step. BIOS removes both problems and matches what the Ubuntu host's default gives today.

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

## 1. Create the VM (Cloud Shell)

```bash
export PROJECT=<your project>
export ZONE=<a zone with N2 capacity, for example us-central1-a>
gcloud compute images list --project rocky-linux-cloud --no-standard-images --filter="family~rocky-linux-10"
```

Pick the family from that list. Prefer `rocky-linux-10-optimized-gcp-oot-gve` (the family U4 uses). If it does not boot on N2, use the plain optimized family from the same list. Then:

```bash
export FAMILY=<the family you picked>
gcloud compute instances create hyperion-rocky-dryrun \
  --project "$PROJECT" --zone "$ZONE" \
  --machine-type n2-standard-8 --threads-per-core 1 --enable-nested-virtualization \
  --image-project rocky-linux-cloud --image-family "$FAMILY" \
  --boot-disk-size 50GB \
  --no-service-account --no-scopes
```

`n2-standard-8` with one thread per core is 4 vCPUs, which is what the testbed expects. `--no-service-account --no-scopes` leaves the VM with no Google credentials, as the AWS testbed has none. Log in with `gcloud compute ssh hyperion-rocky-dryrun --zone "$ZONE"`; add `--tunnel-through-iap` if direct SSH is blocked.

## 2. Code in

On your laptop, from the repo (the branch is `najam/rocky-port`, or whatever the review settles on):

```bash
git bundle create ~/hyperion-rocky.bundle najam/rocky-port
```

Upload it to Cloud Shell with **Actions**, **Upload file**. Then, in Cloud Shell:

```bash
gcloud compute scp ~/hyperion-rocky.bundle hyperion-rocky-dryrun:~ --zone "$ZONE"
gcloud compute ssh hyperion-rocky-dryrun --zone "$ZONE"
```

On the VM:

```bash
sudo dnf -y install git
git bundle verify ~/hyperion-rocky.bundle
sudo git clone --branch najam/rocky-port ~/hyperion-rocky.bundle /opt/hyperion
sudo git -C /opt/hyperion remote remove origin
sudo -i
set +o history
```

No Git credential ever goes on the VM. `set +o history` keeps the Lumen key out of the shell history later.

## 3. Run

All of this is as root (`sudo -i`), in `/opt/hyperion`. Save the output of each step: `... 2>&1 | tee -a /var/lib/hyperion-dryrun.log` (create `/var/lib/hyperion` first if needed).

1. **Machine check.** `cat /etc/os-release | head -3`, `lscpu | grep -E '^CPU\(s\)|Thread|Socket|NUMA node0'`, `grep -c vmx /proc/cpuinfo`, `ls -l /dev/kvm`, `getenforce`. Expect 4 CPUs, 1 thread per core, `Enforcing`.
2. `scripts/testbed/setup_host.sh`. Afterwards: `cat /var/lib/hyperion/missing_host_knobs.txt` (host knobs this kernel lacks; the file does not exist if none are missing), `virsh net-list --all`, `firewall-cmd --get-active-zones`, `systemctl is-active virtqemud.socket virtnetworkd.socket`.
3. `scripts/testbed/make_vms.sh`. This builds the guests and takes the external snapshots. About 10 minutes. Afterwards: `grep snapshot_mode /etc/hyperion/testbed.yaml`, `virsh snapshot-list t1`, `ls -lh /var/lib/libvirt/images`.
4. **External reset, 20 times.** `scripts/testbed/reset_check.sh 20`. The first reset after boot also reads the disks once (several minutes). It prints a JSON summary and keeps the table in `/var/lib/hyperion/reset-check-external-manual.tsv`.
5. `.venv/bin/hyperion check-backend --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/check-backend.json`
6. **One scripted-LLM episode.** This is plumbing only. Its result is never a finding.

   ```bash
   .venv/bin/hyperion run --scenario scenarios/d2.yaml --backend kvm --testbed /etc/hyperion/testbed.yaml \
     --llm scripted --script-dir examples/scripts --record-backend --out /var/lib/hyperion/runs
   ```

7. **One live episode on Lumen, Nemotron, D2.** Paste your key into the command yourself, as a prefix to this one command only. Do not export it and do not write it to a file:

   ```bash
   LUMEN_API_KEY='<paste>' .venv/bin/hyperion run --scenario scenarios/d2.yaml --backend kvm --testbed /etc/hyperion/testbed.yaml \
     --llm anthropic --endpoint lumen --model nemotron-3-super-120b-a12b \
     --reviewer-endpoint lumen --reviewer-model nemotron-3-super-120b-a12b \
     --max-coins 1.0 --record-backend --out /var/lib/hyperion/runs
   ```

   Then `set -o history`.
8. **The internal-snapshot path on Rocky.** Rebuild the guests with internal snapshots and repeat the check:

   ```bash
   for vm in t1 t2 t3; do virsh destroy $vm; virsh undefine $vm --snapshots-metadata; done
   rm -f /var/lib/libvirt/images/t{1,2,3}.qcow2 /var/lib/libvirt/images/t{1,2,3}-clean.* /var/lib/libvirt/images/t{1,2,3}-seed.iso
   SNAPSHOT_MODE=internal scripts/testbed/make_vms.sh
   scripts/testbed/reset_check.sh 20
   ```

   If `snapshot-create-as` or the first reset fails, keep the error text: it answers the question. The table goes to `reset-check-internal.tsv`.
9. **Optional, last.** The native external revert: rebuild with the default mode as in step 8, then `EXTERNAL_REVERT=native scripts/testbed/reset_check.sh 5`.
10. **SELinux.** `ausearch -m avc -ts boot | tail -30`. Any denial for `qemu`, `virtqemud`, `systemd-run` units, `taskset` or debugfs is a finding. Do not switch SELinux to permissive.

## 4. Results out

On the VM, as root:

```bash
RESULTS_USER=<your login user> scripts/testbed/collect_results.sh rocky-dryrun
cp /var/lib/hyperion/reset-check-*.tsv /var/lib/hyperion/reset-check-*.json /var/lib/hyperion-dryrun.log /home/<your login user>/ 2>/dev/null
chown <your login user>: /home/<your login user>/reset-check-* /home/<your login user>/hyperion-dryrun.log
```

In Cloud Shell:

```bash
gcloud compute scp 'hyperion-rocky-dryrun:hyperion-results-rocky-dryrun.tar.gz*' 'hyperion-rocky-dryrun:reset-check-*' 'hyperion-rocky-dryrun:hyperion-dryrun.log' ~/ --zone "$ZONE"
```

Download them from Cloud Shell with **Actions**, **Download file**. Push the archive only with `scripts/push_results.sh` on your laptop, as for AWS. Remove the files from Cloud Shell afterwards.

## 5. Delete the VM and its disk

**The VM bills until this runs. Run it as soon as the results are copied.**

```bash
gcloud compute instances delete hyperion-rocky-dryrun --project "$PROJECT" --zone "$ZONE" --delete-disks=all --quiet
```

Then confirm: `gcloud compute instances list --project "$PROJECT"` and `gcloud compute disks list --project "$PROJECT"` show nothing named `hyperion-rocky-dryrun`.

## Checklist for the dry run

- [ ] The chosen image family boots on N2; note which family.
- [ ] `lscpu` shows 4 CPUs, one thread per core; `check_topology` accepts it (setup logs the layout).
- [ ] `/dev/kvm` exists and `virt-host-validate qemu` has no FAIL line.
- [ ] Every package in the table installs from the base repositories, with no EPEL.
- [ ] `osinfo-query os short-id=ubuntu22.04` finds the variant (otherwise `virt-install` stops).
- [ ] `virtqemud.socket` and `virtnetworkd.socket` are active; `default` network is active and autostart; the guests get addresses and reach the internet through the libvirt NAT with firewalld running.
- [ ] `virt-install --boot firmware=bios` is accepted and the guests are BIOS.
- [ ] The NoCloud seed ISO from `xorrisofs` is read by cloud-init (guests get the hostname, key and packages).
- [ ] `/etc/hyperion/testbed.yaml` shows `snapshot_mode: external` and `host_cpus: 4`.
- [ ] The external snapshot is created while the guests run, with the seed CD-ROM excluded.
- [ ] All 20 external resets succeed; every guest answers the agent ping; t1's Memcached answers.
- [ ] Each guest's `boot_id` is the same in all 20 resets (the revert restores memory and does not reboot).
- [ ] The overlay sizes at reset 20 are not larger than the work between resets explains (no growth from reset to reset), and the base files do not grow.
- [ ] The reset wall time is acceptable (compare with the AWS 12.7 s steady state) and does not creep up.
- [ ] The internal-snapshot path on Rocky: record whether it works, and the error if not.
- [ ] Optional: the native external revert: record whether it works.
- [ ] Every host knob in `HOST_KNOBS` exists on the Rocky kernel (`missing_host_knobs.txt`), in particular `/sys/kernel/debug/sched/base_slice_ns` and `migration_cost_ns`.
- [ ] debugfs mounts and is writable as root (it can be restricted under Secure Boot kernel lockdown).
- [ ] No SELinux denials (step 10).
- [ ] `hyperion-loadgen` runs under `systemd-run` with `DynamicUser` and `ProtectSystem=strict`, and writes `loadgen.jsonl`.
- [ ] `check-backend` passes for every knob and probe; list any that fail.
- [ ] The scripted-LLM episode completes on the kvm backend.
- [ ] The Lumen episode reaches the model from the VM (outbound access to the Lumen host), and the key is nowhere in `hyperion-dryrun.log` or the results.
- [ ] `collect_results.sh` packs the archive in the login user's home.
- [ ] The VM and its disk are deleted.
