# NEXRAD bird migration pipeline: v1 design

Date: 2026-12-17
Source brief: `~/Downloads/HANDOFF.md`. This design follows it, except where noted under "Changes from the handoff".
Code repo: https://github.com/dell400/nexradLive (empty today)

## Intent

Turn NEXRAD Level II radar scans into nightly bird-migration values for each of the contiguous-US weather radars. The values land in Peregrine as a Warehouse dataset that dashboards read with `plib.get_dataset`. The pipeline backfills the 2026 seasons and then keeps up with live scans during each migration season.

## Goals

- Process **every** night scan from every station during the seasons, with vol2birdR and MistNet rain filtering.
- Keep a vertical profile per scan, a 5-minute series, and a nightly table per station.
- Get a new live scan into the nightly output within 15 minutes of it appearing in the bucket.
- Backfill 2026 (spring and fall) in full, aiming to finish before spring 2027 starts on Mar 1 (see the backfill section for what happens if it doesn't).
- Validate against the Dark Ecology Dataset on 2025 nights, to an agreed tolerance.
- Produce a nightly Peregrine CSV under 100,000 rows that loads cleanly.
- Stay within the account's existing $100/month budget alarm in normal months.

## Non-goals (v1)

- SNS → SQS event-driven processing. v1 checks the bucket on a 5-minute loop. SNS/SQS is a v2 option.
- Alaska, Hawaii, Puerto Rico, Guam, and any non-NEXRAD radars.
- Daytime processing and data outside the two seasons (except when testing with the season filter turned off).
- Creating Peregrine entities. The output is a dataset only.
- Real-time chunks (`unidata-nexrad-level2-chunks`). v1 uses completed volume scans only.

## Anti-goals (a failure even if it "works")

- Silently falling behind. If the loop stalls or stops processing during the season, someone must find out.
- Unlabeled units. Values are either labeled "relative intensity" or converted to bird counts with the assumption stated.
- Surprise AWS bills. No NAT gateways, no on-demand fleets, nothing that runs without a stop date.
- Building on the retired `noaa-nexrad-level2` bucket.

## Changes from the handoff (decided with Dale)

| Handoff | v1 |
|---|---|
| Terraform or CDK | **AWS CDK**, Python |
| Containers built anywhere | Built in **GitHub Actions**, never locally |
| SNS → SQS → worker | **One EC2 server, always-on loop, checks every 5 minutes** |
| "Backfilled 2026 nights match Dark Ecology" | Dark Ecology only covers 1995–2025. **Validate on 2025 nights**; 2026 is backfilled without a reference. |
| "A live scan appears within 15 minutes" | Seasons are closed until Mar 1, 2027, so the live path is **tested with the season filter turned off**. |

## Measurements behind the sizing (spike, 2026-11-24)

vol2birdR 1.3.2 with MistNet, on 8 KOKX scans from 2025-10-01 02:00–03:05 UTC, one core of an Apple M4:

- 2.5 s per scan without MistNet and 3.3 s with it. Peak memory is about 2.5 GB per R process.
- Night scans are about 12.6 MB each. A station produces a scan about every 8.6 minutes, so about 85 new scans arrive across all stations per 5-minute cycle, or about 12,000 a night.
- The planning figure is **7 s per scan on EC2** (2× the M4 number). This hasn't been measured on EC2. Measure it on the real server before the backfill starts.

The spike code is in `spike/` (throwaway; delete it once the worker exists).

## Approaches considered

1. **Timer-started runs.** A systemd timer starts the container every 10 minutes, and the container exits when it's done. Crash-safe by design. Not chosen.
2. **Always-on loop (chosen).** One container runs continuously: check, process, sleep, repeat. Dale's pick. It needs explicit hang protection (below), which the timer approach would have gotten for free.
3. **Scheduled ECS/Fargate tasks.** Ruled out because v1 is one EC2 server. The container would be the same, so this is an easy later move.

## Architecture

```
GitHub (dell400/nexradLive)
  └─ Actions: build image → push to ECR → tell the server to pull and restart (SSM Run Command)

AWS us-east-1 (account 194722431875), all defined in CDK
  ├─ S3 bucket (ours): profiles, 5-minute, nightly Parquet, Peregrine CSV
  ├─ ECR repository: worker image
  ├─ EC2 m7i.xlarge spot (4 vCPU, 16 GB), Amazon Linux 2023, 50 GB gp3
  │    └─ systemd → docker: `worker live` (always on), `worker backfill` (when running)
  ├─ CloudWatch: logs, heartbeat metric, alarms → SNS email
  ├─ IAM: instance role; GitHub OIDC role (push image, trigger restart)
  └─ EventBridge Scheduler: stop the instance after each season, start it before the next

Public input: s3://unidata-nexrad-level2/YYYY/MM/DD/SITE/  (anonymous read; clients must set region us-east-1, or the bucket answers NoSuchBucket)
```

### Worker loop (`worker live`)

Every 5 minutes, measured from the start of the previous cycle (no extra wait if a cycle overruns). Worst case for a new scan: up to 5 minutes waiting for the next check, plus up to about 3–4 minutes in the queue (about 85 scans × 7 s ÷ 3 workers), so roughly 9 minutes, inside the 15-minute target. Dale chose 5 minutes over 10 for this reason.

1. For each station where it's currently inside the night or season window (see "Definitions"), list the bucket prefixes for the current and previous UTC dates.
2. Keep only `*_V06` volume scans. Skip `_MDM` and anything else. Keep scans whose timestamp falls inside that station's night.
3. Skip any scan whose per-scan profile already exists in our bucket. **The output is the ledger:** no separate state store.
4. Process new scans in a pool of **3 workers**. Each worker downloads the scan to local scratch, runs vol2birdR with MistNet, writes the profile Parquet to S3, and deletes the scratch file.
5. As each scan finishes, recompute the 5-minute series and the nightly row for that station-night, so a scan doesn't wait for the rest of the cycle. *(Builder's call.)*
6. At the end of every cycle, rewrite the Peregrine export (see "Peregrine delivery"). It's about 30k rows, so this is cheap, and Peregrine is never more than one cycle behind. *(Builder's call.)*
7. Write a heartbeat (file + CloudWatch metric) and sleep until the next cycle.

### Backfill (`worker backfill --from DATE --to DATE [--stations ...]`)

- The same code path as live, steps 2–5, walking dates instead of "now". The skip-if-done rule makes it resumable after any interruption.
- Runs as its own systemd service while needed. Off-season it uses all 4 vCPUs, since the live loop has nothing to do. In season the live loop always comes first: the backfill gets whatever workers the live loop isn't using (all of them during the daytime hours when no station is in its night, about 1 at night).
- Order: (1) a 1-station, 1-night check, plus timing on the real server; (2) the 2025 validation nights; (3) **gate:** Dale reviews the validation report, and any vol2bird setting changes happen now; (4) all of fall 2026; (5) all of spring 2026. Fall goes first because it's the most recent season.
- **If it isn't done by Mar 1** (decided by Claude at Dale's request): it keeps running into the season at the lower priority above. No extra servers or spend. After the timing in step (1), the builder reports the projected finish date to Dale.
- The vol2bird settings and the pipeline version are frozen at the gate. Every output path carries a version key (`v=1/…`), so a later settings change can reprocess into `v=2` without mixing results. *(Builder's call.)*
- Expected: about 2.6M scans, about 5,000 vCPU-hours, about 52 days on the one server, and about $100 at the current spot price ($0.08/h). A late-December start finishes around mid-February, but the real speed on EC2 is unmeasured and may be slower: the m7i.xlarge's 4 vCPUs are 2 physical cores with hyperthreading.
- The Dark Ecology 2025 daily file (`daily.tar.bz2`, 167 MB on Zenodo) is the comparison source.

### Hang and failure protection (needed for the always-on loop)

- **Per-scan timeout** of 180 s. The R process is killed and the scan is logged as failed. It's retried on the next cycle, up to 3 times. After that, a `failed/` marker keeps it from blocking the loop, and it's counted in the logs.
- **Heartbeat watchdog:** a systemd timer on the host restarts the `live` service if the heartbeat is older than 30 minutes.
- **Alarms (email via SNS):** no heartbeat for 30 minutes, and zero scans processed in 60 minutes while any station is in its night during a season.
- **Spot interruption:** the instance is set to *stop*, not terminate, so the disk survives. On start, systemd brings the loop back and the ledger fills any gap.

### Deploys

- On push to `main`, GitHub Actions builds the image, tags it with the git SHA and `latest`, and pushes it to ECR. Authentication is OIDC (no stored AWS keys in GitHub). Actions then runs an SSM command on the instance to pull and restart.
- The image is x86_64. vol2birdR's MistNet installer downloads libtorch, which is believed to be published for x86 Linux only. Confirm this during the build; if ARM works, Graviton is cheaper.
- The image bakes in R, vol2birdR, libtorch and the MistNet model (about 1 GB), plus Python for the loop, aggregation and tests. Base: `rocker/r-ver` at a pinned 4.x version.

## Definitions

- **Stations:** the CONUS NEXRAD stations in Dark Ecology's `nexrad-stations.csv` (145 rows outside AK/HI/PR/GU), minus any that have no data in `unidata-nexrad-level2` in 2026. The handoff says 143, so the builder confirms the final list and records why any were dropped. Station lat/lon and timezone come from that file.
- **Night:** from local sunset to the next sunrise at the station's location (sun at −0.833°).
- **Night date:** the local calendar date at the *start* of the night. This matches Dark Ecology's `period_date`. Note that Dark Ecology's daily `date` field is described as a UTC date: the builder checks how their daily `date` lines up with `period_date` before comparing.
- **Season:** the night date falls in Mar 1–Jun 15 or Aug 1–Nov 15. Live mode has `--ignore-season` for testing.

## Outputs (our S3 bucket)

```
(all paths below sit under v=1/)
profiles/station=KOKX/date=2025-10-01/KOKX20251001_030416_V06.parquet   one per scan, all height layers (vol2bird vp)
fivemin/station=KOKX/date=2025-10-01/part.parquet                       5-minute series for one station-night
nightly/season=2025-fall/part-*.parquet                                 one row per station-night
exports/peregrine/nightly.csv                                           Peregrine table (all history)
failed/station=KOKX/date=.../KOKX..._V06.json                           scans that failed 3 times
```

The per-scan profile keeps all vol2bird columns (u, v, w, ff, dd, dens, eta, dbz, n, gap, height, etc.) plus the station and the scan time.

### 5-minute series (mirrors Dark Ecology's 5-minute definitions)

Regular 5-minute steps across each night, using each step's nearest scan. A step is marked `filled` if the nearest scan is more than 10 minutes away, and `missing` if no scan is close enough.
- `reflectivity`: vertically integrated η (cm²/km²).
- `bird_density`: vertically integrated density (birds/km²). This is `reflectivity / 11 cm²`, vol2bird's default bird radar cross-section.
- `u`, `v`, `speed`: reflectivity-weighted over height. `direction` comes from u and v.
- `mean_height`: reflectivity-weighted mean layer height (m above sea level).
- `rain_fraction`: share of scattering volume removed as precipitation. The builder picks the exact vol2bird fields for this (for example from `dbz_all` against `dbz`, or `n_all` against `n`) to match Dark Ecology's `fraction_rain` as closely as possible, and documents the choice.

### Nightly table (Peregrine columns)

| Column | Definition | Unit |
|---|---|---|
| station | 4-letter ID | |
| date | night date (above) | |
| season | `spring` or `fall` | |
| bird_density | mean over the night of the 5-minute `bird_density` | birds/km², **assumes 11 cm² radar cross-section per bird** |
| reflectivity | mean over the night of the 5-minute `reflectivity` | cm²/km², "relative intensity" |
| u, v | reflectivity-weighted over the night | m/s |
| direction | from nightly u and v | degrees clockwise from north |
| speed | reflectivity-weighted over the night | m/s |
| mean_height | reflectivity-weighted over the night | m above sea level |
| rain_fraction | simple mean over the night | 0–1 |
| lat, lon | station location | degrees |

For comparison with Dark Ecology, the validation script also computes `reflectivity_hours` (reflectivity integrated over the night), the same quantity as their daily file. That stays out of the Peregrine CSV.

**Row count:** about 143 stations × 214 season nights ≈ 30,600 rows per year. The full-history CSV stays under 100,000 rows into 2029. The export job fails loudly (alarm) if it would pass 95,000 rows; at that point, switch to a rolling window.

## Validation

- Nights: about 10 stations spread across regions × about 10 fall-2025 and 10 spring-2025 nights, including heavy-migration and rainy nights.
- Compare our nightly reflectivity, u, v, speed and direction (all reflectivity-based) against Dark Ecology's daily `period=night` rows. Dark Ecology has no `bird_density` or `mean_height`, so those aren't compared.
- **Tolerance (set by Dale):** nightly reflectivity correlation r ≥ 0.93 on a log scale; median ratio (ours/theirs) within 0.9–1.15; mean direction within 15° on nights with reflectivity above the 25th percentile.
- If it fails, vol2bird settings may be tuned and the validation nights rerun before the gate. Nothing from 2026 runs until it passes or Dale accepts the result.
- The output is a short report (table + scatter plots) saved in the repo.

## Tests (required for the aggregation step)

pytest, run in GitHub Actions on every push, against small saved fixture profiles:
- Night window and night-date across timezones and DST changes.
- Season filter edges (Mar 1, Jun 15, Aug 1, Nov 15).
- Vertical integration of η and density, and reflectivity weighting of u, v, speed and height.
- Direction from u and v (including wrap-around at 0/360).
- 5-minute filled/missing rules.
- Nightly averaging with gaps.
- CSV columns, types and the row cap.

## Cost (us-east-1, prices checked 2026-11-24)

| Item | Cost |
|---|---|
| m7i.xlarge spot, $0.08/h | ~$58/month while running |
| 50 GB gp3 disk | ~$4/month |
| S3 storage (profiles ~10–20 GB/year), requests, CloudWatch, ECR | a few dollars/month |
| Reading the NEXRAD bucket in-region | free |
| 2026 backfill (one-time, spread over ~2 months) | ~$100 total, inside the server's running cost |

The instance stops automatically after Jun 15 and Nov 15 and starts before Aug 1 and Mar 1, unless a backfill is running. The existing $100/month budget alarm stays as is.

## Peregrine delivery (Claude's recommendation; Dale left this open)

**Peregrine pulls straight from S3.** No copying, no manual uploads, nothing to break on our side.
- Each cycle, the worker replaces the whole table at two fixed keys: `exports/peregrine/nightly.csv` (the handoff's format) and `exports/peregrine/nightly.parquet` (same rows, with types kept). Peregrine connects to whichever its S3 integration handles best; the CSV is the one checked against "loads cleanly".
- **Full replace, not append.** At about 30k rows a year, re-reading the whole table is trivial. It also means late scans and any reprocessing show up automatically, with no duplicates to manage.
- **Access:** CDK creates a read-only IAM role, limited to `exports/peregrine/*`, that Peregrine's AWS account can assume with an external ID. No long-lived keys. Peregrine's AWS account ID (or role ARN) and the external ID are supplied at deploy time as CDK parameters; Dale gets them from Peregrine's S3 integration setup.
- **Fallback:** if Peregrine's S3 integration only takes access keys, CDK instead creates an IAM user with the same read-only policy, and Dale copies its key into Peregrine once.

## Local prerequisites (Dale's Mac)

- AWS CLI with the `nexrad` profile via `aws login`. Done.
- Node.js, for the CDK command-line tool. Not installed.
- GitHub CLI (`gh`), signed in to the account that owns `dell400/nexradLive`. Not installed.
- No Docker needed locally.

## Left to the builder

- The project layout, and how Python calls vol2birdR: per scan, or a long-lived R process fed a queue of files.
- The exact vol2bird fields for `rain_fraction`, matching Dark Ecology's definition.
- The final station list and the reason for each dropped station.
- Parquet partitioning details and compaction of per-scan files, if listing gets slow.
- CloudWatch metric names, log retention (proposed: 30 days), and alarm wording.
