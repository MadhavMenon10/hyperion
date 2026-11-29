# Building a testbed in a new AWS account

This runbook takes a fresh AWS account to a working Hyperion testbed. It is written for Najam's account. Nothing here has been run by the author. Every command that creates, changes, stops, starts or deletes an AWS resource, or costs money, is yours to run on purpose.

Cost while the instance runs is about $0.21 an hour for the m8i.xlarge, plus the EBS volume. A budget alarm does not stop spending and AWS billing data lags, so the real control is stopping the instance (last step).

## Conventions

Each block says where it runs.

- Laptop: your own machine, in the repo checkout.
- CloudShell (admin): AWS CloudShell, logged in to the console as your admin user. Used only for one-time account work.
- CloudShell (hyperion): AWS CloudShell using the `hyperion` profile, which assumes the `HyperionOperator` role. Used for everything after section 2.
- Instance: a root shell on the testbed.

Placeholders. Set each one yourself, and never paste real values into the repo, a commit or a chat.

| Placeholder | Meaning |
| --- | --- |
| `$REGION` | The AWS region you chose |
| `$ACCOUNT_ID` | Your account ID, read at run time with `aws sts get-caller-identity` |
| `$ALERT_EMAIL` | Where budget alerts go |
| `$BUDGET_USD` | Monthly budget amount, your decision |
| `$VPC`, `$SUBNET`, `$SG` | Network IDs, looked up by the commands below |
| `$AMI` | The Ubuntu 22.04 image ID, looked up in section 4 |
| `$VOLUME_GIB` | Root disk size (see section 5) |
| `$IID`, `$IP`, `$MYIP` | Instance ID, its public address, and CloudShell's own address |
| `$SESSION` | A session name: lowercase letters, digits and dashes, 3 to 40 characters |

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

3. Budget alarm, before anything is launched. Pick `$BUDGET_USD` and `$ALERT_EMAIL`.

```bash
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
aws cloudformation deploy --template-file operator-role.yaml --stack-name hyperion-operator-role --capabilities CAPABILITY_NAMED_IAM
```

CloudShell (admin). Create the profile. CloudShell keeps its credentials in its container, so the profile takes them from there.

```bash
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
aws configure set role_arn "arn:aws:iam::${ACCOUNT_ID}:role/HyperionOperator" --profile hyperion
aws configure set credential_source EcsContainer --profile hyperion
aws configure set region "$REGION" --profile hyperion
aws sts get-caller-identity --profile hyperion --query Arn --output text
```

The last line must show `assumed-role/HyperionOperator`. If it fails with "Unable to locate credentials", the `credential_source` value is wrong for CloudShell. Stop and say so. A fallback that needs no profile is to switch to the role in the console, open CloudShell there, and set `P=""` wherever this runbook sets `P="--profile hyperion"`. Both options are unverified.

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

If the `ebs-gp3` name does not exist, try the same path ending in `ebs-gp2`. The role can read a named parameter under that path but cannot list the path, so it cannot show you the choices.

The role launches only images whose owner alias is `amazon`. The second command shows the alias. If it is not `amazon`, the launch will be denied. Stop and report it. Do not widen the role.

## 5. Launch (CloudShell, hyperion)

Run this only when you are ready to start paying. It creates one instance and one encrypted disk.

The role cannot resize or attach volumes later (it has no volume-modify permission), so choose `$VOLUME_GIB` now. The repo does not record a size. Three 20 GiB thin VM disks, the base image and the results need room, and 60 is my estimate for the least that is comfortable. Ask Madhav what his instance used.

```bash
aws ec2 run-instances $P \
  --image-id "$AMI" --instance-type m8i.xlarge --count 1 \
  --cpu-options "NestedVirtualization=enabled" \
  --subnet-id "$SUBNET" --security-group-ids "$SG" \
  --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=$VOLUME_GIB,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}" \
  --instance-initiated-shutdown-behavior stop \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Project,Value=hyperion},{Key=Name,Value=hyperion-testbed}]' 'ResourceType=volume,Tags=[{Key=Project,Value=hyperion}]'
```

Notes on the flags. Both tag specifications are required: the role denies an untagged instance and an untagged volume. Do not tag the network interface; the role cannot. There is no key pair and no instance profile. Access is by EC2 Instance Connect, and the instance gets no AWS credentials. The shutdown behavior is stop, not terminate, so `unattended.sh` can never delete the machine.

Then wait and verify. The lookups in the README find only a running instance, so wait first.

```bash
IID=$(aws ec2 describe-instances $P --filters Name=tag:Project,Values=hyperion Name=instance-state-name,Values=pending,running --query 'Reservations[].Instances[].InstanceId' --output text)
aws ec2 wait instance-running $P --instance-ids "$IID" && aws ec2 wait instance-status-ok $P --instance-ids "$IID"
aws ec2 describe-instances $P --instance-ids "$IID" --query 'Reservations[0].Instances[0].CpuOptions' --output json
```

The output must show nested virtualization enabled. If the field is missing or says disabled, stop: the CPU flag was not applied and nothing later will work.

## 6. Get the code onto the instance

Follow the README section "Moving code and results without credentials", steps 1 to 3: [Moving code and results without credentials](../README.md#moving-code-and-results-without-credentials). That section is the single source for the bundle, the CloudShell variables and the `eic` helper. On a new instance, step 3 uses its clone-from-bundle line instead of `git fetch`.

Two additions.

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

An SSH session that is already open should survive the revoke, because security groups track established connections. This is from AWS documentation, not tested here. If your session drops, open the door again. When you leave the session, run the verify command above and check it prints `[]`.

The instance uses a public address that changes every time it is stopped and started. Look up `$IP` again after each start, and wait for the instance to be running first.

Long steps (`setup_host.sh`, `make_vms.sh`, the noise and qualify runs) can outlive a CloudShell session. Start them in the background as root and follow the log, so a dropped connection does not kill them. Here `COMMAND` stands for the step you are running:

```bash
sudo -i
cd /opt/hyperion
nohup COMMAND > /var/lib/hyperion-step.log 2>&1 &
tail -f /var/lib/hyperion-step.log
```

## 7. Check the kernel (Instance)

Madhav's sessions ran kernel 6.8 (the session 2 record shows `6.8.0-1070-aws`). Confirm yours matches before building:

```bash
uname -r
```

If it is not 6.8, stop and ask before installing a kernel. The repo has no script for that step, and the testbed results depend on the kernel.

## 8. Build (Instance, root, in /opt/hyperion)

Order matters. Every reset applies the decoy settings, which differ from stock (KSM scan rate, swappiness and others). `data/profiles.yaml` says stock was captured "before any reset or injector". So capture the stock profile before the first reset, and note that `validate_cgroups.sh` and `qualify` both reset.

```bash
scripts/testbed/setup_host.sh
scripts/testbed/make_vms.sh
```

`make_vms.sh` takes several minutes per VM, and each VM reboots once. It prints each VM's kernel, the cpuidle governor and the memcached state at the end of its wait. Then, before any reset:

```bash
mkdir -p /var/lib/hyperion/raw
uname -r > /var/lib/hyperion/raw/versions.txt
.venv/bin/hyperion capture-stock --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/stock-captured.yaml
```

Keep this file as your testbed's own stock profile. Your values may differ from Madhav's. Do not copy it over `src/hyperion/data/profiles.yaml`, which is shared. Per-testbed profiles are a separate, planned change.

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

## 9. Noise and D2 (Instance)

These run many resets. After a stop and start, run `scripts/testbed/reset.sh` first (inferred from `reset.sh`, which reverts the snapshots and starts the load generator and collector). The first reset after a boot also re-reads the VM disks once (`prewarm.sh`), which takes several minutes.

Six noise runs on the healthy scenario:

```bash
.venv/bin/hyperion noise --scenario scenarios/n1.yaml --runs 6 --backend kvm --testbed /etc/hyperion/testbed.yaml --out /var/lib/hyperion/noise-n1.json
```

Then qualify D2 with 6 runs:

```bash
.venv/bin/hyperion qualify --backend kvm --testbed /etc/hyperion/testbed.yaml --scenario scenarios/d2.yaml --clean scenarios/n1.yaml --runs 6 | tee /var/lib/hyperion/qualify-d2.json
```

Compare the printed `loss_pct`, `recovery` and `noise_pct` with Madhav's reference: loss 106%, recovery 0.915, noise 5.95%. If yours are far off, find out why before Session 5. Check the CPU map (`/var/lib/hyperion/cpu_topology.txt` should show CPUs 0 and 2 on one core), the kernel, that the decoys applied, and the load rate. The file names above are the ones `collect_results.sh` picks up.

For a long run you will not watch, use `unattended.sh`. It runs the command in the background and shuts the instance down when it ends, or after the hours you give, so a forgotten run cannot cost much. Output goes to its own log, so redirect inside a shell:

```bash
scripts/testbed/unattended.sh 4 bash -c '.venv/bin/hyperion qualify --backend kvm --testbed /etc/hyperion/testbed.yaml --scenario scenarios/d2.yaml --clean scenarios/n1.yaml --runs 6 > /var/lib/hyperion/qualify-d2.json'
```

The run time is not recorded in the repo, so the first hour limit is a guess. After it shuts down, start the instance again (section 11) to collect results.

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
- [ ] `qualify` D2 with `--runs 6`, compared with loss 106%, recovery 0.915, noise 5.95%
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

Two things this check could not confirm without AWS access. Whether Canonical's current Ubuntu 22.04 image has the owner alias `amazon` (section 4 checks it at run time). Whether launching with an encrypted root volume needs any KMS permission the role lacks. The role has none, and the account's default EBS key normally does not need one. Madhav's sessions 1 to 3 launched with this role and an encrypted disk, per the project log.
