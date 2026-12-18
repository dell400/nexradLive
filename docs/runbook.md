# NEXRAD pipeline runbook

Everything runs in `us-east-1`, account `194722431875`, with the AWS CLI profile `nexrad` (signed in with `aws login --profile nexrad`).
Commands assume you're in the repo root with the Python venv active:

```bash
cd ~/migration_model && source .venv/bin/activate
```

## 1. One-time local setup

| Tool | Status | How |
|---|---|---|
| AWS CLI | done | `aws login --profile nexrad` when credentials expire |
| Node.js v26 LTS | done | installed in `~/.local/node`, on PATH via `~/.local/bin` |
| GitHub CLI | **to do** | Install the macOS `.pkg` from https://github.com/cli/cli/releases (latest), then `gh auth login` (GitHub.com → HTTPS → browser) |

Check it all:

```bash
aws sts get-caller-identity --profile nexrad && node --version && gh auth status
```

**If CDK can't read the `aws login` session**, add this to `~/.aws/config` and use `--profile nexrad-cdk` with every `cdk` command:

```ini
[profile nexrad-cdk]
region = us-east-1
credential_process = aws configure export-credentials --profile nexrad --format process
```

## 2. Push the code

The repo's first commit (spec + plan) becomes `main`; the code arrives as a PR from `v1`.

```bash
git push -u origin v1
git push origin "$(git rev-list --max-parents=0 HEAD)":refs/heads/main
gh pr create --base main --head v1 --title "v1 pipeline" --fill
```

Expected: the `ci` workflow passes on the PR (worker and infra jobs), and so does `build`, which builds the image and smoke-tests it. "Smoke test" prints `{"rows": 25, ...}`. The push and restart steps are skipped because the GitHub variables aren't set yet.

## 3. Deploy the stack

```bash
cd infra
npx aws-cdk@2 bootstrap aws://194722431875/us-east-1 --profile nexrad
npx aws-cdk@2 deploy --profile nexrad -c alert_email=YOUR_EMAIL \
  -c peregrine_principal_arn=ARN_FROM_PEREGRINE -c peregrine_external_id=EXTERNAL_ID_FROM_PEREGRINE
cd ..
```

- If Peregrine's S3 integration only accepts access keys, use `-c peregrine_mode=user` instead, then create one access key for the `PeregrineUserName` output in the IAM console and paste it into Peregrine.
- If you don't have the Peregrine values yet, leave those flags off and redeploy later.
- **Confirm the SNS subscription email** that AWS sends you.
- Note the outputs: `BucketName`, `EcrRepositoryUri`, `AutoScalingGroupName`, `GithubRoleArn`, `ExportUri`. Keep the bucket name handy:

```bash
B=$(aws cloudformation describe-stacks --stack-name Nexrad --profile nexrad \
  --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text)
```

The server is one spot instance owned by an Auto Scaling group (tag `Name=nexrad-worker`). If AWS reclaims it, the group launches a replacement that sets itself up from scratch and resumes from S3; nothing on the instance's disk matters. A `cdk deploy` always leaves the server running (see "Between seasons").

## 4. Connect GitHub to AWS and ship the first image

```bash
gh variable set AWS_ROLE_ARN -b <GithubRoleArn>
gh variable set ECR_REPOSITORY_URI -b <EcrRepositoryUri>
gh pr merge --merge
gh run watch
```

Expected: `build` pushes the image and "Restart the worker on the server" succeeds (it finds the instance by its tag). Then watch the loop:

```bash
aws logs tail /nexrad/worker --follow --profile nexrad
```

Expected: `cycle ... processed=0 failed=0 active=0` every 5 minutes (it's off-season).

## 5. Run a command on the server

There's no SSH; use SSM. The instance ID changes whenever the instance is replaced, so look it up:

```bash
iid() { aws ec2 describe-instances --profile nexrad \
  --filters Name=tag:Name,Values=nexrad-worker Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text; }
run() { aws ssm send-command --profile nexrad --instance-ids "$(iid)" --document-name AWS-RunShellScript \
  --parameters "commands=[\"$1\"]" --query Command.CommandId --output text; }
out() { aws ssm get-command-invocation --profile nexrad --instance-id "$(iid)" --command-id "$1" \
  --query StandardOutputContent --output text; }
```

Or open a shell in the browser console: EC2 → the `nexrad-worker` instance → Connect → Session Manager.

## 6. Live test out of season (target: under 15 minutes)

The test writes under `v=test/`, never the real `v=1/` outputs, and covers two stations. On the server:

```bash
mkdir -p /etc/systemd/system/nexrad-live.service.d
printf '[Service]\nEnvironment=NEXRAD_VERSION=v=test\nExecStart=\nExecStart=/opt/nexrad/run-worker.sh live live --ignore-season --stations KOKX,KBOX\n' \
  > /etc/systemd/system/nexrad-live.service.d/test.conf
systemctl daemon-reload && systemctl restart nexrad-live
```

During a CONUS night, note the newest KOKX scan's `LastModified` (`aws s3 ls --no-sign-request --region us-east-1 s3://unidata-nexrad-level2/YYYY/MM/DD/KOKX/`). Then time how long until KOKX's row in the test export changes. Out-of-season nights never reach the export, so watch the nightly file directly:

```bash
aws s3 ls --profile nexrad "s3://$B/v=test/nightly/station=KOKX/"
```

Do 3 tries and record them below. Then clean up:

```bash
rm /etc/systemd/system/nexrad-live.service.d/test.conf && systemctl daemon-reload && systemctl restart nexrad-live
```

```bash
aws s3 rm --recursive --profile nexrad "s3://$B/v=test/"
```

Results from 2026-12-17, on a spot m6i.xlarge with 3 workers (UTC times; "landed" is the scan's `LastModified` in the public bucket):

| Try | Scan | Landed | Nightly file updated | Minutes |
|---|---|---|---|---|
| 1 | KBOX 23:40:07 | 23:48:25 | 23:52:27 | 4.0 |
| 2 | KOKX 23:43:50 | 23:52:20 | 23:57:28 | 5.1 |
| 3 | KBOX 23:48:32 | 23:57:04 | 23:57:25 | 0.3 |
| 4 | KOKX 23:52:27 | 00:00:58 | 00:02:28 | 1.5 |
| 5 | KBOX 23:57:13 | 00:05:31 | 00:07:24 | 1.9 |
| 6 | KOKX 00:01:06 | 00:09:37 | 00:12:25 | 2.8 |

All six were well under the 15-minute target, with 0 failures. Latency is at most one 5-minute cycle plus processing time. Scans themselves land in the public bucket about 8 minutes after the radar starts them, which is outside our control.

The first four cycles cleared a 270-scan catch-up backlog, newest first, at 55–76 scans per cycle. Each cycle stopped at its 4-minute budget, and the leftovers carried over as designed. That works out to about 10 s per scan per worker on this server, including download and upload, against 4.3 s on Dale's M4. Section 7's bench gives the number to plan the backfill with.

## 7. Time the real server

On the server:

```bash
docker run --rm --env-file /etc/nexrad.env -e VOL2BIRD_SLOT_DIR=/state/slots -v /var/lib/nexrad/state:/state \
  -v /var/lib/nexrad/scratch-bench:/scratch "$(. /etc/nexrad.env; echo $ECR_URI):latest" \
  bench --station KOKX --night 2025-10-01 --workers 4
```

Record `s_per_scan_per_worker` and `projected_backfill_days`. On Dale's M4 the same night took 92 s with 4 workers, about 4.3 s per scan per worker.

## Backfill jobs

Backfills are queued as small files in S3, one per job, holding the `worker backfill` arguments. Every 5 minutes the server starts the first queued job (in name order) if none is running. It runs one job at a time and deletes each job file when the job finishes cleanly. Jobs survive spot interruptions: a replacement instance picks the queue up again and the S3 ledger skips finished scans.

- Queue a job: `echo "<args>" | aws s3 cp - "s3://$B/jobs/backfill/<name>" --profile nexrad`. Names use lowercase letters, digits and `-`.
- See what's left: `aws s3 ls "s3://$B/jobs/backfill/" --profile nexrad`.
- Cancel a job: delete its file, then stop it on the server with `systemctl stop nexrad-backfill@<name>`.

## 8. Validation (gate before 2026)

Queue the 2025 validation set (10 stations × 20 nights), fall first:

```bash
S=KOKX,KBOX,KDOX,KMHX,KJAX,KLOT,KFWS,KMPX,KFTG,KMUX
echo "--from 2025-09-10 --to 2025-10-25 --stations $S" | aws s3 cp - "s3://$B/jobs/backfill/0-val-fall" --profile nexrad
```

```bash
echo "--from 2025-04-15 --to 2025-05-30 --stations $S" | aws s3 cp - "s3://$B/jobs/backfill/0-val-spring" --profile nexrad
```

These ranges cover every night in between, not just the 20 sample nights. That's about 920 station-nights, roughly 78k scans, about 1 day on the server. The extra nights do no harm and are reused later. When both job files are gone from the queue, run this on your Mac:

```bash
uv pip install -q -e "worker[local]"
curl -L -o /tmp/daily.tar.bz2 "https://zenodo.org/records/18433334/files/daily.tar.bz2?download=1"
mkdir -p /tmp/darkeco && tar -xjf /tmp/daily.tar.bz2 -C /tmp/darkeco daily/2025-daily.csv
NEXRAD_BUCKET=$B AWS_PROFILE=nexrad worker validate --darkeco /tmp/darkeco --out validation
```

Commit `validation/`. **Do not start 2026 until Dale approves the report.** If it fails, adjust vol2bird settings in `worker/src/nexrad_worker/r/run_vol2bird.R`, bump `VERSION` to `v=2` in `model.py`, and rerun this step.

Early signal: the one full night checked locally (KOKX 2025-10-01) gave reflectivity_hours of 2930 vs Dark Ecology's 2430 (ratio 1.21). Direction was within 3.5° and speed within 0.4 m/s.

## 9. 2026 backfill

Queue both seasons at once; fall runs first because of the name order:

```bash
echo "--from 2026-08-01 --to 2026-11-15" | aws s3 cp - "s3://$B/jobs/backfill/1-fall2026" --profile nexrad
```

```bash
echo "--from 2026-03-01 --to 2026-06-15" | aws s3 cp - "s3://$B/jobs/backfill/2-spring2026" --profile nexrad
```

Progress: `aws logs tail /nexrad/worker --log-stream-names backfill-1-fall2026 --follow --profile nexrad`. After 24 hours, compare the number of station-nights done with the bench projection. A backfill still running on Mar 1 keeps going at low priority beside the live loop.

## 10. Peregrine

Point Peregrine's S3 integration at the `ExportUri` output (`.../v=1/exports/peregrine/nightly.csv`; a `.parquet` with the same rows sits next to it). Check that `plib.get_dataset` returns fewer than 100,000 rows and the 13 columns.

## Between seasons

The Auto Scaling group scales to 0 at noon Eastern on Jun 16 and Nov 16 and back to 1 on Mar 1 and Aug 1. Alarm actions switch off and on with it. To stop the server early, once the backfill queue is empty and it's off-season:

```bash
aws autoscaling update-auto-scaling-group --profile nexrad --auto-scaling-group-name <AutoScalingGroupName> \
  --min-size 0 --max-size 0 --desired-capacity 0
```

```bash
aws cloudwatch disable-alarm-actions --profile nexrad \
  --alarm-names nexrad-heartbeat-missing nexrad-stalled nexrad-export-too-large
```

A later `cdk deploy` sets the group back to 1 and starts the server, so scale it down again afterwards if it's still off-season.

## Tearing down

The bucket and ECR repo are retained. `cdk destroy` removes the Auto Scaling group and its instance.
