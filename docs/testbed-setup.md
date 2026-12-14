# Building a testbed in a new AWS account

This runbook takes a fresh AWS account to a working Hyperion testbed. It is written for Najam's account. Nothing here has been run by the author. Every command that creates, changes, stops, starts or deletes an AWS resource, or costs money, is yours to run on purpose.

Cost while the instance runs is about $0.21 an hour for the m8i.xlarge, plus the EBS volume. A budget alarm does not stop spending and AWS billing data lags, so the real control is stopping the instance (last step).

## Conventions

Each block says where it runs.

- Laptop: your own machine, in the repo checkout.
- CloudShell (admin): AWS CloudShell, logged in to the console as your admin IAM user (section 0). Used only for one-time account work.
- CloudShell (hyperion): AWS CloudShell using the `hyperion` profile, which assumes the `HyperionOperator` role. Used for everything after section 2.
- Instance: a root shell on the testbed.

Placeholders. Set each one yourself, and never paste real values into the repo, a commit or a chat.

| Placeholder | Meaning |
| --- | --- |
| `$REGION` | The AWS region you chose |
| `$ACCOUNT_ID` | Your account ID, read at run time with `aws sts get-caller-identity` |
| `$ALERT_EMAIL` | Where budget alerts go |
| `$BUDGET_USD` | Monthly budget amount, set to 30 where it is used |
| `$VPC`, `$SUBNET`, `$SG` | Network IDs, looked up by the commands below |
| `$AMI` | The Ubuntu 22.04 image ID, looked up in section 4 |
| `$VOLUME_GIB` | Root disk size, set to 60 where it is used |
| `$IID`, `$IP`, `$MYIP` | Instance ID, its public address, and CloudShell's own address |
| `$SESSION` | A session name: lowercase letters, digits and dashes, 3 to 40 characters |

## 0. Admin login

Every "CloudShell (admin)" step uses an IAM user with MFA and the AdministratorAccess policy. Do not use the root user, except for tasks only root can do (such as turning on IAM access to billing). The root user cannot assume IAM roles, so it cannot create the `hyperion` profile in section 2 either.

## 1. Prechecks (CloudShell, admin)

1. Account plan. The Free plan rejects m8i.xlarge. In the console, open Billing and Cost Management and check the account plan is Paid. There is no CLI check. Upgrading is a billing change, so you do it yourself.
2. Quota. The instance needs 4 vCPUs of "Running On-Demand Standard instances". A default of 5 allows exactly one such instance.

```bash
export AWS_DEFAULT_REGION="$REGION"
aws service-quotas get-service-quota --service-code ec2 --quota-code L-1216C47A --query Quota.Value --output text
```

If the number is below 4, ask for more (AWS may take a while to approve):

```bash
aws service-quotas request-service-quota-increase --service-code ec2 --quota-code L-1216C47A --desired-value 8
```

The quota code is from memory. Check the name in the console's Service Quotas page if the output looks wrong.

3. Budget alarm, before anything is launched. The budget is $30 a month. Set `$ALERT_EMAIL` yourself.

```bash
BUDGET_USD=30
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
cat > budget.json <<EOF
{"BudgetName":"hyperion-monthly","BudgetLimit":{"Amount":"$BUDGET_USD","Unit":"USD"},"TimeUnit":"MONTHLY","BudgetType":"COST"}
EOF
cat > notify.json <<EOF
[{"Notification":{"NotificationType":"ACTUAL","ComparisonOperator":"GREATER_THAN","Threshold":80,"ThresholdType":"PERCENTAGE"},"Subscribers":[{"SubscriptionType":"EMAIL","Address":"$ALERT_EMAIL"}]}]
EOF
aws budgets create-budget --account-id "$ACCOUNT_ID" --budget file://budget.json --notifications-with-subscribers file://notify.json
rm budget.json notify.json
```

If this is denied, IAM access to billing information may be off. Only the account's root user can turn that on.

4. The instance type is offered in your region:

```bash
aws ec2 describe-instance-type-offerings --location-type availability-zone --filters Name=instance-type,Values=m8i.xlarge --query 'InstanceTypeOfferings[].Location' --output text
```

## 2. The operator role and the `hyperion` profile

The role is the only thing used after this section. The template is `infra/operator-role.yaml`. It creates a named IAM role, so the deploy needs the named-IAM capability.

CloudShell (admin). Upload `infra/operator-role.yaml` with CloudShell's Actions, Upload file. Then:

```bash
aws cloudformation deploy --template-file operator-role.yaml --stack-name hyperion-access --capabilities CAPABILITY_NAMED_IAM
```

CloudShell (admin). Create the profile. CloudShell keeps its credentials in its container, so the profile takes them from there.

```bash
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
aws configure set role_arn "arn:aws:iam::${ACCOUNT_ID}:role/HyperionOperator" --profile hyperion
aws configure set credential_source EcsContainer --profile hyperion
aws configure set region "$REGION" --profile hyperion
aws sts get-caller-identity --profile hyperion --query Arn --output text
```

The last line must show `assumed-role/HyperionOperator`. This profile setting worked in all three of Madhav's sessions.

The role allows 4 hours per session. If your console login is itself an assumed role, AWS caps a chained session at 1 hour, and you will need to repeat the profile check each hour.

From here on, everything runs with `P="--profile hyperion"`.

## 3. The security group (CloudShell, hyperion)

The group must be named `hyperion-testbed`, because the README looks it up by that name. It must carry the `Project=hyperion` tag, or the role cannot use it. A new group has no inbound rules, and that is the intended state: SSH is opened for one /32 at a time and closed again.

```bash
P="--profile hyperion"
VPC=$(aws ec2 describe-vpcs $P --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$(aws ec2 create-security-group $P --group-name hyperion-testbed --description "hyperion testbed, no standing inbound" --vpc-id "$VPC" --tag-specifications 'ResourceType=security-group,Tags=[{Key=Project,Value=hyperion}]' --query GroupId --output text)
aws ec2 describe-security-groups $P --group-ids "$SG" --query 'SecurityGroups[0].IpPermissions'
```

The last command must print `[]`. If `$VPC` is `None`, the account has no default VPC. Stop and ask; creating a VPC is outside the role.

Pick a subnet in an availability zone that offers the instance type (from step 1.4). A default subnet gives the instance a public address, which the copy steps need:

```bash
SUBNET=$(aws ec2 describe-subnets $P --filters Name=vpc-id,Values="$VPC" Name=default-for-az,Values=true --query 'Subnets[0].SubnetId' --output text)
```

## 4. Find the image (CloudShell, hyperion)

The role may read only Canonical's public image parameters.

```bash
AMI=$(aws ssm get-parameter $P --name /aws/service/canonical/ubuntu/server/22.04/stable/current/amd64/hvm/ebs-gp3/ami-id --query Parameter.Value --output text)
aws ec2 describe-images $P --image-ids "$AMI" --query 'Images[0].[OwnerId,ImageOwnerAlias,Name]' --output text
```

Madhav launched this image with this role in sessions 1 and 2 (session 3 reused the session 2 image), so it worked there. The role launches only images whose owner alias is `amazon`, and the second command shows the alias. This check confirms it for your account and region. If the `ebs-gp3` parameter is not found, try the same path ending in `ebs-gp2`, and if neither exists, stop and report it. If the alias is not `amazon`, the launch will be denied. Stop and report it. Do not widen the role.

## 5. Launch (CloudShell, hyperion)

Run this only when you are ready to start paying. It creates one instance and one encrypted disk.

The role cannot resize or attach volumes later (it has no volume-modify permission), so the size is fixed at launch. The root disk is 60 GiB.

```bash
VOLUME_GIB=60
aws ec2 run-instances $P \
  --image-id "$AMI" --instance-type m8i.xlarge --count 1 \
  --cpu-options "NestedVirtualization=enabled" \
  --subnet-id "$SUBNET" --security-group-ids "$SG" \
  --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=$VOLUME_GIB,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}" \
  --metadata-options "HttpTokens=required,HttpEndpoint=enabled" \
  --instance-initiated-shutdown-behavior stop \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Project,Value=hyperion},{Key=Name,Value=hyperion-testbed}]' 'ResourceType=volume,Tags=[{Key=Project,Value=hyperion}]'
```

Notes on the flags. Both tag specifications are required: the role denies an untagged instance and an untagged volume. Do not tag the network interface; the role cannot. The metadata options require IMDSv2. There is no key pair and no instance profile. Access is by EC2 Instance Connect, and the instance gets no AWS credentials. The shutdown behavior is stop, not terminate, so `unattended.sh` can never delete the machine.

Then wait and verify. The lookups in the README find only a running instance, so wait first.

```bash
IID=$(aws ec2 describe-instances $P --filters Name=tag:Project,Values=hyperion Name=instance-state-name,Values=pending,running --query 'Reservations[].Instances[].InstanceId' --output text)
aws ec2 wait instance-running $P --instance-ids "$IID" && aws ec2 wait instance-status-ok $P --instance-ids "$IID"
aws ec2 describe-instances $P --instance-ids "$IID" --query 'Reservations[0].Instances[0].CpuOptions' --output json
```

The output must show nested virtualization enabled. If the field is missing or says disabled, stop: the CPU flag was not applied and nothing later will work.

## 6. Get the code onto the instance

Follow the README section "Moving code and results without credentials", steps 1 to 3: [Moving code and results without credentials](../README.md#moving-code-and-results-without-credentials). That section is the single source for the bundle, the CloudShell variables and the `eic` helper. On a fresh instance, run only the clone-from-bundle line from step 3 (`git clone /home/ubuntu/hyperion-main.bundle /opt/hyperion`, as root), then `git -C /opt/hyperion remote remove origin`. Skip the `git bundle verify`, `git fetch` and `uv sync` lines: `uv sync` needs uv, which `setup_host.sh` installs in section 8, and it runs the sync itself.

Two additions.

The console's Connect button will not work for this instance. The group has no rule for the EC2 Instance Connect service addresses, and that is intended: the only way in is CloudShell with a temporary /32 rule.

Close the door right after every copy. The README's step 2 opens SSH to CloudShell's address. Do not leave it open. Run this in the same CloudShell tab, where `$P`, `$SG` and `$MYIP` are still set:

```bash
aws ec2 revoke-security-group-ingress $P --group-id "$SG" --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$MYIP/32}]"
aws ec2 describe-security-groups $P --group-ids "$SG" --query 'SecurityGroups[0].IpPermissions'
```

The second command must print `[]`. If the shell was restarted and `$MYIP` is lost, read the CIDR from that output and put it in the first command. Do this after the bundle copy, after the results copy, and before you stop for the day.

Logging in is a separate access, so open the door again for it: run the README's authorize line, then give the connection a 60-second key and start the revoke in the background so it fires after you are connected:

```bash
( sleep 20; aws ec2 revoke-security-group-ingress $P --group-id "$SG" --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$MYIP/32}]" >/dev/null 2>&1 ) &
eic && ssh -i ~/eic -o StrictHostKeyChecking=accept-new ubuntu@"$IP"
```

An SSH session that is already open should survive the revoke, because security groups track established connections. This is from AWS documentation, not tested here. If your session drops, open the door again. If the CloudShell tab closes within the 20 seconds, the background revoke never runs and the rule stays open. So always run the verify command after you log out, and check it prints `[]`.

The instance uses a public address that changes every time it is stopped and started. Look up `$IP` again after each start, and wait for the instance to be running first.

Long steps (`setup_host.sh`, `make_vms.sh`, the noise and qualify runs) can outlive a CloudShell session. Start them in the background as root and follow the log, so a dropped connection does not kill them. Here `COMMAND` stands for the step you are running:

```bash
sudo -i
cd /opt/hyperion
nohup COMMAND > /var/lib/hyperion-step.log 2>&1 &
tail -f /var/lib/hyperion-step.log
```

## 7. Check the kernel (Instance)

Madhav's sessions ran this image on kernel `6.8.0-1070-aws` (session 3 reused the session 2 image). This check confirms yours matches before you build:

```bash
uname -r
```

If it is not 6.8, stop and ask before installing a kernel. The repo has no script for that step, and the testbed results depend on the kernel.

## 8. Build (Instance, root, in /opt/hyperion)

Order matters. Every reset applies the decoy settings, which differ from stock (KSM scan rate, swappiness and others). `testbeds/madhav-1/stock.yaml` says stock was captured "before any reset or injector". So capture the stock profile before the first reset, and note that `validate_cgroups.sh` and `qualify` both reset.

```bash
TESTBED_ID=najam-1 scripts/testbed/setup_host.sh
scripts/testbed/make_vms.sh
```

`TESTBED_ID` is required and must look like `madhav-1` or `najam-1` (lowercase letters or digits, a dash, a number). `setup_host.sh` writes it to `/etc/hyperion/testbed_id`, and `make_vms.sh` copies it into `testbed.yaml` as the `testbed_id:` line. Every result, recording and stock profile names this id, and `KvmBackend` refuses to start if `/etc/hyperion/testbed_id` and `testbed.yaml` disagree. An AMI carries `/etc/hyperion/testbed_id` with it, so a testbed launched from an AMI of another testbed must have that file rewritten (and the `testbed_id:` line in `testbed.yaml`) before anything runs. A build from stock Ubuntu, as this runbook does, is not affected.

`make_vms.sh` takes several minutes per VM, and each VM reboots once. It prints each VM's kernel, the cpuidle governor and the memcached state at the end of its wait. Then, before any reset:

```bash
mkdir -p /var/lib/hyperion/raw
uname -r > /var/lib/hyperion/raw/versions.txt
.venv/bin/hyperion capture-stock --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/stock-captured.yaml
```

This file is your testbed's own stock profile and carries a `testbed_id:` line next to `source`. Commit it as `testbeds/<your id>/stock.yaml` (for example `testbeds/najam-1/stock.yaml`). `reset_to_stock` reads that file for the testbed it runs on, and refuses to start if it is missing; it never uses another testbed's stock. Do not edit `testbeds/madhav-1/stock.yaml`.

Set the load rate. `common.sh` still defaults to 5,000 requests per second, and the rate applies from the next reset, so do this before the first one:

```bash
scripts/testbed/set_load.sh 2500
```

Then:

```bash
scripts/testbed/validate_cgroups.sh
.venv/bin/hyperion check-backend --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/check-backend.json
```

`validate_cgroups.sh` prints PASS or FAIL for each case and ends with a reset, so the load generator and collector are running afterward. `check-backend` prints a summary and one line per knob and probe. Madhav's reference: 19 of 20 probe runs worked in session 3.

### Testbeds built before the id existed (madhav-1, najam-1)

Both live testbeds were built before `testbed_id` existed. On each one, as root, once, with its own id (`madhav-1` on Madhav's, `najam-1` on Najam's):

```bash
ID=najam-1   # or madhav-1
echo "$ID" > /etc/hyperion/testbed_id
sed -i "1i testbed_id: $ID" /etc/hyperion/testbed.yaml
head -1 /etc/hyperion/testbed.yaml /etc/hyperion/testbed_id
```

Until the file is there, `KvmBackend` warns once and goes on; a `testbed.yaml` with no `testbed_id:` line is refused with a message that says this. `najam-1` also needs `testbeds/najam-1/stock.yaml` before `reset_to_stock` will run on it.

## 9. Noise and D2 (Instance)

These run many resets. After a stop and start, run `scripts/testbed/reset.sh` first (inferred from `reset.sh`, which reverts the snapshots and starts the load generator and collector). The first reset after a boot also re-reads the VM disks once (`prewarm.sh`), which takes several minutes.

Both commands below average 24 windows per run by default, as Madhav's session 3 references did, so no `--windows` flag is given. `noise` also drops the windows numbered 20 or below after each run's reset (`--skip-windows`), which adds 100 seconds per run. Six noise runs on the healthy scenario:

```bash
.venv/bin/hyperion noise --scenario scenarios/n1.yaml --runs 6 --backend kvm --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/noise-n1.json
```

Then qualify D2 with 6 runs:

```bash
.venv/bin/hyperion qualify --backend kvm --testbed /etc/hyperion/testbed.yaml --scenario scenarios/d2.yaml --clean scenarios/n1.yaml --runs 6 --attempt 1 | tee /var/lib/hyperion/qualify-najam-1-d2-attempt1.json
```

Under the new qualification rule, which needs PR #9, `--runs` counts blocks. Each block runs one clean, one faulted and one fixed run in a random order, so `--runs 6` is 18 runs, the same as before. Fewer than 6 is refused.

Name each output file `qualify-<testbed_id>-<scenario>-attempt<n>.json` with the same number as `--attempt`, so a second attempt never overwrites the first and results from the two testbeds never share a name. `qualify_queue.sh` names its files this way. `collect_results.sh` picks up every `qualify-*.json`. The output also carries `testbed_id` at the top level.

Measured noise floors go in `testbeds/<testbed_id>/noise-floors.yaml`, written by hand from `hyperion noise` output, one entry per scenario id:

```yaml
D2:
  noise_floor_pct: 3.4
  runs: 10
  windows: 24
  date: 2026-12-02
```

A scenario with no entry uses 3.0 and prints a warning once per run. A `noise_floor_pct` set in the scenario file itself wins over the testbed's entry.

Compare the printed `loss_pct`, `recovery` and `noise_log_sd_pct` with Madhav's reference: loss 106%, recovery 0.915 (same meaning as before), and noise about 6.8% under the new estimator (the sample SD of log values, recomputed from session 3's 4 clean runs, which were run in the old sequential order, so treat it as a rough guide). If yours are far off, find out why before Session 5. Check the CPU map (`/var/lib/hyperion/cpu_topology.txt` should show CPUs 0 and 2 on one core), the kernel, that the decoys applied, and the load rate. The file names above are the ones `collect_results.sh` picks up.

For a long run you will not watch, use `unattended.sh`. It runs the command in the background and shuts the instance down when it ends, or after the hours you give, so a forgotten run cannot cost much. Output goes to its own log, so redirect inside a shell:

```bash
scripts/testbed/unattended.sh 6 bash -c '.venv/bin/hyperion qualify --backend kvm --testbed /etc/hyperion/testbed.yaml --scenario scenarios/d2.yaml --clean scenarios/n1.yaml --runs 6 --attempt 1 > /var/lib/hyperion/qualify-najam-1-d2-attempt1.json'
```

Run time for the 18-run qualify at 24 windows: each run now measures from the first window after its warmup (about window 7) to window 45 (windows up to 20 are the post-reset spike and are dropped, window 21 is the first-window drop, windows 22 to 45 are measured), which is about 39 windows, so 18 x 39 x 5 s = 58.5 minutes. Each run also sleeps the testbed's `warmup_s` twice (30 s each, once after the reset and once in `settle`), which is 18 minutes. Add 18 resets. At the 2 to 3 minute reset target, the total is about 1.9 to 2.2 hours. If a reset still takes 13 minutes, as the first one did, it is about 5.2 hours. Six hours covers both. Change it once Session 4 has measured the reset time. After it shuts down, start the instance again (section 11) to collect results.

## 10. Results out

Follow the README's step 4, then close the door (section 6) as soon as the copy finishes. On the instance:

```bash
scripts/testbed/collect_results.sh $SESSION
```

It packs the results and prints the archive's SHA-256. Copy the archive off through CloudShell as the README shows, download it, and push it from your laptop with `scripts/push_results.sh`. It pushes only `results/$SESSION`, never `main`. There is no Git credential on the instance, and none must ever be put there. Delete the bundle, the archives and `~/eic*` from CloudShell and your laptop afterward.

## 11. Stop the instance (CloudShell, hyperion)

Do this at the end of every working session.

```bash
aws ec2 stop-instances $P --instance-ids "$IID"
aws ec2 wait instance-stopped $P --instance-ids "$IID"
aws ec2 describe-instances $P --instance-ids "$IID" --query 'Reservations[0].Instances[0].State.Name' --output text
aws ec2 describe-security-groups $P --group-ids "$SG" --query 'SecurityGroups[0].IpPermissions'
```

The state must read `stopped` and the rules must print `[]`. A stopped instance still bills for its disk. To start again:

```bash
aws ec2 start-instances $P --instance-ids "$IID"
aws ec2 wait instance-running $P --instance-ids "$IID"
```

## 12. Tear down (CloudShell, hyperion, then admin)

The repo has no teardown steps, so these are new. Do them when the testbed is finished. The order matters: the group cannot be deleted while the instance exists. The EBS volume goes with the instance because the launch sets `DeleteOnTermination=true`.

```bash
aws ec2 terminate-instances $P --instance-ids "$IID"
aws ec2 wait instance-terminated $P --instance-ids "$IID"
aws ec2 delete-security-group $P --group-id "$SG"
aws ec2 describe-images $P --owners self --filters Name=tag:Project,Values=hyperion --query 'Images[].[ImageId,Name]' --output text
aws ec2 describe-snapshots $P --owner-ids self --filters Name=tag:Project,Values=hyperion --query 'Snapshots[].[SnapshotId,Description]' --output text
```

For each image the last two commands list, deregister it, then delete its snapshot (the role allows both for tagged ones):

```bash
aws ec2 deregister-image $P --image-id "$IMAGE_ID"
aws ec2 delete-snapshot $P --snapshot-id "$SNAPSHOT_ID"
```

Then, in CloudShell as admin, remove the role and delete the files you copied. Keep the budget until the December bill has closed: budgets are free, and billing data lags.

```bash
aws cloudformation delete-stack --stack-name hyperion-access
rm -f ~/eic ~/eic.pub ~/hyperion-main.bundle ~/hyperion-results-*
```

Last, check nothing is still billing: `aws ec2 describe-instances` and `describe-volumes` with the admin login should show no running or stopped instance and no volume for the project (terminated instances stay listed for about an hour).

## First session checklist

- [ ] Paid plan confirmed, quota at least 4 vCPUs, budget alarm created
- [ ] Operator role deployed, `hyperion` profile shows `assumed-role/HyperionOperator`
- [ ] `hyperion-testbed` security group created, tagged, no inbound rules
- [ ] Image found, owner alias is `amazon`
- [ ] Launch: m8i.xlarge, nested virtualization, tagged, encrypted gp3 root volume
- [ ] `CpuOptions` shows nested virtualization enabled, status checks OK
- [ ] Code copied in by bundle, rule revoked, rules print `[]`
- [ ] `uname -r` is 6.8
- [ ] `setup_host.sh`
- [ ] `make_vms.sh`
- [ ] `capture-stock`, before any reset
- [ ] `set_load.sh 2500`
- [ ] `validate_cgroups.sh`, all cases PASS
- [ ] `check-backend`
- [ ] 6 noise runs on N1
- [ ] `qualify` D2 with `--runs 6 --attempt 1`, compared with loss 106%, recovery 0.915, noise about 6.8% (rough guide)
- [ ] `collect_results.sh`, copy out, rule revoked, `push_results.sh`
- [ ] Instance stopped, state `stopped`, rules print `[]`

`capture-stock` and `set_load.sh` come before `validate_cgroups.sh`, because the first reset applies the decoys and the load rate.

## Appendix: what the role allows, step by step

This was checked against `infra/operator-role.yaml`. The role was not changed.

| Step | Calls | Role statement |
| --- | --- | --- |
| Look up network, image, instance | `ec2:Describe*`, `ssm:GetParameter` | ReadOnlyDescribe, UbuntuImageLookup (Canonical's path only) |
| Create the group | `ec2:CreateSecurityGroup`, `ec2:CreateTags` | CreateTaggedSecurityGroup (needs the Project tag), CreateSecurityGroupInVpc, TagOnCreateOnly |
| Launch | `ec2:RunInstances`, `ec2:CreateTags` | LaunchOnlyTaggedTestbed (tag and m8i.xlarge), LaunchOnlyTaggedVolumes, LaunchNetworkPieces, LaunchWithTaggedSecurityGroup, LaunchOnlyAmazonListedImages (owner alias `amazon`), TagOnCreateOnly |
| Open and close SSH | `ec2:AuthorizeSecurityGroupIngress`, `ec2:RevokeSecurityGroupIngress` | ManageTaggedSecurityGroup (tagged group only) |
| Copy and log in | `ec2-instance-connect:SendSSHPublicKey` | BrowserTerminalToTaggedInstances (tagged instance, user `ubuntu`) |
| Stop and start | `ec2:StopInstances`, `ec2:StartInstances` | OperateTaggedInstances |

Not covered by the role, so done with the admin login: CloudFormation, the budget, the service quota, and the plan check.

Things the role cannot do, which affect this runbook:

- It cannot read the console log (`ec2:GetConsoleOutput`), so a failed boot cannot be debugged from the CLI.
- It cannot resize, attach or modify volumes, so the disk size is fixed at launch.
- It cannot allocate an Elastic IP, so the public address changes on every start.
- It cannot create a key pair or pass an instance profile, which is intended.

Madhav launched with this role, an encrypted gp3 root volume and the Canonical 22.04 image from the SSM path in section 4 in sessions 1 and 2 (session 3 reused the session 2 image), so the image alias and the encrypted disk worked there with no extra KMS permission. Sections 4 and 5 check the same things in your account.
