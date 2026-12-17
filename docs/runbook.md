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

Expected: the `ci` workflow passes on the PR (worker and infra jobs). Then run the image build once on the branch to prove the Dockerfile:

```bash
gh workflow run build.yml --ref v1 && gh run watch
```

Expected: "Smoke test" prints `{"rows": 25, ...}`. The push steps are skipped because the GitHub variables aren't set yet.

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
- Note the outputs: `BucketName`, `EcrRepositoryUri`, `InstanceId`, `GithubRoleArn`, `ExportUri`.

## 4. Connect GitHub to AWS and ship the first image

```bash
gh variable set AWS_ROLE_ARN -b <GithubRoleArn>
gh variable set ECR_REPOSITORY_URI -b <EcrRepositoryUri>
gh variable set INSTANCE_ID -b <InstanceId>
gh pr merge --merge
gh run watch
```

Expected: `build` pushes the image and "Restart the worker on the server" succeeds. Then watch the loop:

```bash
aws logs tail /nexrad/worker --follow --profile nexrad
```

Expected: `cycle ... processed=0 failed=0 active=0` every 5 minutes (it's off-season).

## 5. Run a command on the server

There's no SSH; use SSM:

```bash
run() { aws ssm send-command --profile nexrad --instance-ids <InstanceId> --document-name AWS-RunShellScript \
  --parameters "commands=[\"$1\"]" --query Command.CommandId --output text; }
out() { aws ssm get-command-invocation --profile nexrad --instance-id <InstanceId> --command-id "$1" \
  --query StandardOutputContent --output text; }
```

Or open a shell in the browser console: EC2 → the `nexrad-worker` instance → Connect → Session Manager.

## 6. Live test out of season (target: under 15 minutes)

On the server:

```bash
mkdir -p /etc/systemd/system/nexrad-live.service.d
printf '[Service]\nExecStart=\nExecStart=/opt/nexrad/run-worker.sh live live --ignore-season\n' > /etc/systemd/system/nexrad-live.service.d/test.conf
systemctl daemon-reload && systemctl restart nexrad-live
```

During a CONUS night, pick a station, note the newest scan's `LastModified` (`aws s3 ls --no-sign-request --region us-east-1 s3://unidata-nexrad-level2/YYYY/MM/DD/KOKX/`), and time how long until that station's row in `nightly.csv` changes (`aws s3 cp s3://<BucketName>/v=1/exports/peregrine/nightly.csv - --profile nexrad | grep KOKX`). Do 3 tries and record them below. Then remove `test.conf`, run `daemon-reload`, and restart.

| Try | Scan landed | In nightly.csv | Minutes |
|---|---|---|---|
| 1 | | | |
| 2 | | | |
| 3 | | | |

## 7. Time the real server

```bash
docker run --rm --env-file /etc/nexrad.env -v /var/lib/nexrad/scratch-bench:/scratch "$(. /etc/nexrad.env; echo $ECR_URI):latest" \
  bench --station KOKX --night 2025-10-01 --workers 4
```

Record `s_per_scan_per_worker` and `projected_backfill_days`. On Dale's M4 the same night took 92 s with 4 workers, about 4.3 s per scan per worker.

## 8. Validation (gate before 2026)

On the server, backfill the 2025 validation set (10 stations × 20 nights):

```bash
S=KOKX,KBOX,KDOX,KMHX,KJAX,KLOT,KFWS,KMPX,KFTG,KMUX
echo "--from 2025-04-15 --to 2025-05-30 --stations $S" > /etc/nexrad/backfill/val-spring
echo "--from 2025-09-10 --to 2025-10-25 --stations $S" > /etc/nexrad/backfill/val-fall
systemctl start nexrad-backfill@val-fall nexrad-backfill@val-spring
```

These ranges cover every night in between, not just the 20 sample nights. That's about 920 station-nights, roughly 78k scans, about 1 day on the server. The extra nights do no harm and are reused later. Then, on your Mac:

```bash
python -m pip install -e worker >/dev/null
curl -L -o /tmp/daily.tar.bz2 "https://zenodo.org/records/18433334/files/daily.tar.bz2?download=1"
mkdir -p /tmp/darkeco && tar -xjf /tmp/daily.tar.bz2 -C /tmp/darkeco daily/2025-daily.csv
NEXRAD_BUCKET=<BucketName> AWS_PROFILE=nexrad worker validate --darkeco /tmp/darkeco --out validation
```

Commit `validation/`. **Do not start 2026 until Dale approves the report.** If it fails, adjust vol2bird settings in `worker/src/nexrad_worker/r/run_vol2bird.R`, bump `VERSION` to `v=2` in `model.py`, and rerun this step.

Early signal: the one full night checked locally (KOKX 2025-10-01) gave reflectivity_hours of 2930 vs Dark Ecology's 2430 (ratio 1.21). Direction was within 3.5° and speed within 0.4 m/s.

## 9. 2026 backfill

```bash
echo "--from 2026-08-01 --to 2026-11-15" > /etc/nexrad/backfill/fall2026
echo "--from 2026-03-01 --to 2026-06-15" > /etc/nexrad/backfill/spring2026
systemctl start nexrad-backfill@fall2026
# when fall2026 has exited successfully:
systemctl start nexrad-backfill@spring2026
```

Progress: `aws logs tail /nexrad/worker --log-stream-names backfill-fall2026 --follow`. After 24 hours, compare the number of station-nights done with the bench projection.

## 10. Peregrine

Point Peregrine's S3 integration at the `ExportUri` output (`.../v=1/exports/peregrine/nightly.csv`; a `.parquet` with the same rows sits next to it). Check that `plib.get_dataset` returns fewer than 100,000 rows and the 13 columns.

## Tearing down

The bucket and ECR repo are retained. Before `cdk destroy`, cancel the persistent spot request (EC2 → Spot Requests), or it will relaunch the instance.
