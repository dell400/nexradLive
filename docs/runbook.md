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

Results from 2026-12-17/18 (KOKX 2025-10-01, 85 scans, 0 failures):

| Server | Physical cores | Night | Scans/hour (4 workers) | s/scan/worker |
|---|---|---|---|---|
| m6i.xlarge (Intel) | 2 (hyperthreaded) | 365 s | 838 | 17.2 |
| m7a.xlarge (AMD) | 4 | 225 s | 1,358 | 10.6 |
| Dale's M4 | — | 92 s | — | 4.3 |

One scan alone on the m7a takes about 10.4 s: about 0.2 s to download, 0.7 s for R to start, about 7.1 s for vol2bird, and 2.6 s for MistNet. Workers don't slow each other down, so throughput grows with core count. The 2026 backfill is about 7,700 core-hours whichever server runs it, roughly $165–180 at spot prices. That's why it runs on its own 16-core server (about 20 days) while the live server stays at 4 cores.

## Backfill jobs and the backfill server

Backfills and the validation gate run as **jobs** on a separate **backfill server**: an `m7a.4xlarge` spot instance in the Auto Scaling group `nexrad-backfill`, which is normally at 0.

- A job is a small file at `s3://$B/jobs/backfill/<name>` holding a whole `worker` command, such as `backfill --from 2026-08-01 --to 2026-11-15`.
- The server splits the command on spaces with no quoting, so no single argument may contain a space.
- Every 5 minutes, the backfill server starts the first queued job (in name order) if none is running. It runs one job at a time.
- A job that finishes cleanly is deleted from the queue and you get an email. A job that keeps failing emails you once, on its 3rd failure, and keeps retrying every 2 minutes.
- When the queue is empty, the backfill server emails you and **turns itself off** (sets its group to 0).
- Jobs survive spot interruptions: a replacement server picks up the queue, and the S3 ledger skips finished scans.

The easiest control needs no AWS sign-in: the GitHub **ops** workflow, run as GitHub Actions with the deploy role.

```bash
gh workflow run ops.yml --repo dell400/nexradLive -f action=status && sleep 5 && gh run watch --repo dell400/nexradLive
```

`action` is one of the following:
- `status`: servers, queue, nightly rows written per month, the last 2 hours of backfill log, and the latest validation report.
- `queue` with `name` and `command`.
- `unqueue` with `name`.
- `start`: brings the backfill server up.

With an AWS sign-in, the same things look like this:
- Queue a job: `printf '%s' "<command>" | aws s3 cp - "s3://$B/jobs/backfill/<name>" --profile nexrad`.
- Start the server: `aws autoscaling set-desired-capacity --auto-scaling-group-name nexrad-backfill --desired-capacity 1 --profile nexrad`.

## 8. Validation gate (before 2026)

Validation runs as two queued jobs on the backfill server:
1. `0-val` backfills the 20 validation nights for the 10 validation stations (200 station-nights, about 17k scans, roughly 3 hours).
2. `0-validate-gate` runs `worker gate`, which does the following:
   - Compares our nightly output with Dark Ecology's 2025 night rows. Their CSV is copied to `s3://$B/reference/darkeco/2025-daily.csv`.
   - Saves the report to `s3://$B/v=1/validation/<timestamp>/` and `.../latest/`.
   - Emails the result.
   - **On PASS only**, queues `1-fall2026` and `2-spring2026`, so the 2026 backfill starts by itself.

The two job commands, exactly as queued:
- `0-val`: `backfill --stations KOKX,KBOX,KDOX,KMHX,KJAX,KLOT,KFWS,KMPX,KFTG,KMUX --dates 2025-09-10,2025-09-15,2025-09-20,2025-09-25,2025-09-30,2025-10-05,2025-10-10,2025-10-15,2025-10-20,2025-10-25,2025-04-15,2025-04-20,2025-04-25,2025-04-30,2025-05-05,2025-05-10,2025-05-15,2025-05-20,2025-05-25,2025-05-30`
- `0-validate-gate`: `gate --darkeco-key reference/darkeco/2025-daily.csv --on-pass-backfill 1-fall2026:2026-08-01:2026-11-15 --on-pass-backfill 2-spring2026:2026-03-01:2026-06-15`

On FAIL, nothing is queued, and the backfill server turns itself off when the queue is empty. The tolerance is: log r ≥ 0.93, median ratio of ours to theirs within 0.9–1.15, and mean direction difference ≤ 15°.

Reflectivity is scaled by `DARKECO_SCALE` (0.74) onto Dark Ecology's scale. The gate reads Dark Ecology's direction from their `u` and `v`, because their `direction` column is wrong on northward nights. See [calibration.md](calibration.md).

To change vol2bird settings, edit `worker/src/nexrad_worker/r/run_vol2bird.R`, bump `VERSION` in `model.py` to `v=2`, merge, then queue both jobs again. Changes that only touch aggregation (`aggregate.py`) don't need a new version: re-running `0-val` re-aggregates every night from the stored profiles without re-running vol2bird.

The validation can still be run by hand from a Mac with `NEXRAD_BUCKET=$B AWS_PROFILE=nexrad worker validate --darkeco <dir with 2025-daily.csv> --out validation`. Install the worker first with `uv pip install -q -e "worker[local]"`.

## 9. 2026 backfill

The gate queues these when validation passes. To queue them by hand, use the ops workflow with `queue`:
- `1-fall2026`: `backfill --from 2026-08-01 --to 2026-11-15`
- `2-spring2026`: `backfill --from 2026-03-01 --to 2026-06-15`

Then run `start`. Fall runs first because of the name order. A backfill job refreshes the Peregrine export every 30 minutes and when it finishes, so new nights reach Peregrine even while the live server is parked. For progress, run `status`: it shows the nightly rows per month and the last 2 hours of backfill log. The full log is in CloudWatch `/nexrad/worker`, stream `backfill-1-fall2026`.

## 10. Peregrine

Point Peregrine's S3 integration at the `ExportUri` output (`.../v=1/exports/peregrine/nightly.csv`; a `.parquet` with the same rows sits next to it). Check that `plib.get_dataset` returns fewer than 100,000 rows and the 13 columns.

## Between seasons

The live server's Auto Scaling group scales to 0 at noon Eastern on Jun 16 and Nov 16, and back to 1 on Mar 1 and Aug 1. Alarm actions switch off and on with it.

**Winter 2026–27:** the live server was parked early, on Dec 18, with alarm actions off. The Mar 1 schedule brings both back. A `cdk deploy` resets the live group to 1 and starts the server. If that happens off-season, park it again:

```bash
aws autoscaling update-auto-scaling-group --profile nexrad --auto-scaling-group-name <AutoScalingGroupName> \
  --min-size 0 --max-size 0 --desired-capacity 0
```

```bash
aws cloudwatch disable-alarm-actions --profile nexrad \
  --alarm-names nexrad-heartbeat-missing nexrad-stalled nexrad-export-too-large
```

A deploy never starts the backfill server: its group has no desired capacity in the template.

## Tearing down

The bucket and ECR repo are retained. `cdk destroy` removes both Auto Scaling groups and their instances.
