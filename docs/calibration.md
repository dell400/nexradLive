# Calibration against Dark Ecology (December 2026)

Before the validation gate ran, I compared our pipeline with Dark Ecology on 9 station-nights from the 2025 validation set:

- **Stations:** KOKX, KLOT, KFWS.
- **Nights:** 2025-05-10, 2025-09-20, 2025-10-10.

For each station-night, I ran our real pipeline locally (vol2birdR + MistNet with the same settings as production). I then compared it with Dark Ecology's 2025 daily rows and with their per-scan vertical profiles (`profiles_2025.tar.bz2`, Zenodo record 18436969).

## Findings

**1. The night windows and dates match exactly.** I integrated Dark Ecology's own profiles over our sunset-to-sunrise windows, linearly interpolated to 5 minutes. That reproduces their published `reflectivity_hours` to the unit on 5 of 5 station-nights (for example, KFWS 2025-09-20 gives 2,237 vs 2,236.8). Our night `D` is their row dated `D`.

**2. Our aggregation matches theirs.** On every night, the ratio of the scan-level sums equals the ratio of the nightly totals. So the difference is in the profiles, not in our 5-minute or nightly steps.

**3. vol2bird's profiles integrate to about 1.35× Dark Ecology's.**

The ratio is stable within a night: on busy scans it is 1.33–1.54 in May and 0.98–1.75 in the fall. It comes from the two profile algorithms. vol2bird puts more reflectivity in the lowest layer above the radar and less above about 400 m than Dark Ecology's profiles do.

None of these vol2bird settings moved it by more than 0.03:
- `rangeMax` 37.5 km
- `dualPol` off
- `dbzThresMin` −100
- all elevations up to 5°

| Station | Night | Scans | Ours (raw) | Dark Ecology | Ratio | Ours × 0.74 | Direction, ours / DE (from u, v) |
|---|---|---|---|---|---|---|---|
| KFWS | 2025-05-10 | 88 | 5,738 | 4,264 | 1.35 | 1.00 | 326° / 319° |
| KLOT | 2025-05-10 | 83 | 572 | 407 | 1.41 | 1.04 | 262° / 262° |
| KOKX | 2025-05-10 | 82 | 6,468 | 4,253 | 1.52 | 1.13 | 59° / 60° |
| KFWS | 2025-09-20 | 232 | 2,651 | 2,237 | 1.19 | 0.88 | 337° / 334° |
| KLOT | 2025-09-20 | 171 | 11,117 | 7,578 | 1.47 | 1.09 | 121° / 110° |
| KOKX | 2025-09-20 | 101 | 1,546 | 1,334 | 1.16 | 0.86 | 254° / 247° |
| KFWS | 2025-10-10 | 107 | 9,891 | 9,943 | 0.99 | 0.74 | 215° / 209° |
| KLOT | 2025-10-10 | 131 | 7,610 | 6,200 | 1.23 | 0.91 | 171° / 168° |
| KOKX | 2025-10-10 | 89 | 231 | 114 | 2.03 | 1.50 | 350° / 358° |

Reflectivity values are `reflectivity_hours` (cm²/km² · h). Across the 9 nights, the median and geometric mean of the ratio are both 1.35.

**4. Dark Ecology's daily `direction` column is wrong on northward nights.** It doesn't match their own `u` and `v`. For example, on KFWS 2025-09-20, u = −3.24 and v = 6.72 give a bearing of 334°, but the column says 247°. It looks like a plain average of angles that breaks when headings cross north. Their profiles agree with ours scan by scan, and with the bearing from their `u` and `v`.

## What changed

- **`DARKECO_SCALE = 0.74`** (`worker/src/nexrad_worker/model.py`), equal to 1 / 1.35, is applied to each scan's vertically integrated reflectivity in `aggregate.summarize_scan`.
  - It scales `reflectivity`, `bird_density`, and `reflectivity_hours` (all labeled relative intensity) onto Dark Ecology's 1995–2025 scale.
  - u, v, speed, direction, and height are unaffected.
  - The raw vol2bird profiles in S3 stay unscaled, so the constant can be changed later by re-aggregating, without re-running vol2bird.
- **The validation reads Dark Ecology's direction from their `u` and `v`** (`validate.load_darkeco_daily`). That's the same way ours is computed, and the way their schema documents it.

## Is the gate still a real test?

The constant was estimated on 9 station-nights. Those 9 are also in the gate's set of 200 (10 stations × 20 nights), so the gate's median ratio is about 95% out-of-sample. The gate's other two checks can't be affected by a constant factor:
- log correlation ≥ 0.93
- direction error ≤ 15°

## Gate result (2026-12-18)

The full gate (10 stations × 20 nights from 2025, reflectivity re-aggregated with the 0.74 scale) **passed**:

| Scope | n | r (log) | Median ratio | Mean Δ direction |
|---|---|---|---|---|
| All | 199 | 0.981 | 0.994 | 4.4° |

The tolerance applies to the pooled set. Per station, every r is ≥ 0.93 and every direction is within 13°, but two stations sit outside the ratio band on their own:
- KFTG (Denver): 1.39
- KFWS (Dallas–Fort Worth): 0.82

That spread is what one national constant leaves behind. Per-radar differences between vol2bird and Dark Ecology's processing (calibration, beam blockage, clutter masks) aren't modeled. Compare stations by their own night-to-night pattern, not by absolute level across stations, as with any "relative intensity" product.
