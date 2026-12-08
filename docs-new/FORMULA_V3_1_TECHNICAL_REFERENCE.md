# Formula V3.1.4 — Technical Reference, Safe Level Mask, and Traffic-Specific Adaptation

Scope: branch `newbaseline-v3.1` only. This document describes the Collector V4 SQLite source as consumed by the V3.1 baseline and dashboard. It does not change or redefine the V4 collector, Formula V4, Core rules, active Baseline publication, or chart type.

## 1. Change policy

Formula V3 retains the six-week seasonal Base, MAD scale, log1p/expm1 transform, causal 14-day calibration, 50%/80% quantiles, and strict READY gates. Only observations admitted by the existing three-sigma rules may train the adaptive Level or calibration quantiles. The last qualified Level and last qualified calibration are held when new samples are rejected, so a sustained out-of-band anomaly cannot widen its own bands. Revision 3.1.4 adds a narrowly scoped, traffic-only faster Level profile; Sessions and all other series retain the previous 24-hour/2-hour Level settings.

Old rule (problematic):

```text
residual_i = log1p(value_i) - Base_i
accept_i   = abs(residual_i / sigma_i) < 3
```

This tests a persistent level shift against the old seasonal Base. With sigma floor 0.07, the threshold is 0.21 in log space: a positive step of about 23.4% (and a negative step of about 18.9%) can be rejected indefinitely, so Level cannot learn the shift.

New causal rule:

```text
residual_i = log1p(value_i) - Base_i
prior_level_i = median(residual_j) for j in [i-26h, i-2h]
accept_i = abs((residual_i - prior_level_i) / sigma_i) < 3
clean_residual_i = residual_i when accepted, otherwise missing
Level_t = median(clean_residual_i) for i in [t-26h, t-2h]
```

The prior Level for candidate i is calculated only from earlier, baseline-compatible observations (abs(residual / sigma) < 3). The default 2-hour exclusion is retained for Sessions and other series; Shad/Rubika Traffic uses a 15-minute exclusion and a 1-hour trailing window so the center can follow a genuine intraday traffic regime change without waiting multiple hours. A robust trailing median is used, never a future/centered window. A candidate must also be within 3 sigma of that prior Level to enter the production Level window. The last qualified Level and its readiness evidence are held when new points are rejected. Calibration quantiles use only finite abs(Z) < 3 observations; the last qualified quantiles and readiness are held if inlier coverage falls below the required minimum. No sigma floor, band multiplier, calibration coverage threshold, or admission threshold is relaxed.

This is a targeted correction, not a new forecasting model. No sigma floor reduction, band widening, calibration relaxation, synthetic filling, or forced READY was introduced.

## 2. Formula V3.1 mathematics

For non-negative observed metric (y_t):

```text
x_t = log1p(y_t)
```

### Weekly Base and scale

For each timestamp t, collect exact prior-week references from six weeks, with a radius of three two-minute slots around the matching slot. There are at most 6 × 7 = 42 candidates.

```text
Base_t  = median(reference log values)
MAD_t   = median(abs(reference - Base_t))
sigma_t = max(1.4826 * MAD_t, 0.07)
```

A point needs at least 18 reference samples from at least 4 distinct prior weeks. No future samples are used.

### Adaptive Level

The default Level profile (including Shad/Rubika Sessions) uses accepted residuals in [t−26h, t−2h]:

```text
residual_i = x_i - Base_i
Level_t = median(clean_residual_i in [t−26h, t−2h])
ExpectedLog_t = max(0, Base_t + Level_t)
Expected_t = expm1(ExpectedLog_t)
Z_t = (x_t - ExpectedLog_t) / sigma_t
```

The default profile requires at least 180 accepted Level samples. Shad/Rubika Traffic has an explicit per-series profile in config/baseline.json:

```text
Level_t = median(clean_residual_i in [t−75m, t−15m])
minimum accepted Level samples = 20
```

At a two-minute cadence, the traffic window supplies up to 30 candidates while leaving a seven-to-eight-sample causal exclusion gap. The minimum of 20 allows a small number of missing/filtered observations without making Level unready. Both profiles use the same robust median and the same three-sigma admission/hold rules. The traffic override changes only the center's adaptation speed; it does not widen Sigma or prediction bands.

### Causal calibration and bands

Calibration uses only prior `abs(Z)` values in [t−14d, t), never the current point:

```text
m50_t = quantile(abs(Z)_past_14d, 0.50)
m80_t = quantile(abs(Z)_past_14d, 0.80)

lower50 = max(0, expm1(ExpectedLog - m50*sigma))
upper50 = expm1(ExpectedLog + m50*sigma)
lower80 = max(0, expm1(ExpectedLog - m80*sigma))
upper80 = expm1(ExpectedLog + m80*sigma)
```

There are 10,080 expected two-minute calibration samples in 14 days. The current 95% policy requires at least 9,576 valid past samples. Bands are quantile-calibrated empirical bands, not guarantees that exactly 50% or 80% of future points will fall inside.

READY requires, in order: sufficient weekly references, the active series profile's accepted Level sample minimum (180 by default; 20 for Shad/Rubika Traffic), sufficient prior calibration samples, and finite ordered band limits. Warm-up points are not filled or fabricated.

## 3. Why a 90-day build reports about 53.3% READY

This percentage is not the raw data coverage percentage.

With a new 90-day series, the first approximately 28 days cannot meet the minimum four-week seasonal reference requirement. Then the Level window needs its historical context, and the 14-day calibration needs 9,576 valid Z samples (about 13.3 days at one sample every two minutes). This produces roughly 42 days of causal warm-up and roughly 48 READY days:

```text
48 / 90 ≈ 53.3% READY
```

Therefore a report can correctly show approximately 99.6% observed data coverage and approximately 53.3% READY coverage at the same time. The first is collection completeness; the second is model readiness. Do not treat the latter as evidence that 46.7% of source records were lost.

When 90 days already exist in Collector V4 SQLite, a restart does not restart this warm-up from zero. The Live evaluator recomputes from stored history and the newest points can be READY immediately, subject to quality and coverage.

## 4. Collector V4 source consumed by this branch

The collector registry defines two independent series:

| Graph | Series ID | Zabbix item | Meaning |
|---|---|---:|---|
| Shad Traffic | SHAD_RUBIKA_TRAFFIC | 771910 | Traffic rate, bps |
| Shad Sessions | SHAD_RUBIKA_SESSIONS | 771818 | Session count |

The collector queries the configured Grafana endpoint using the query files in `config/queries/`. The registry validates that each query resolves to the configured MySQL/Zabbix raw history source and the expected `zabbix.history_uint` item ID. Source values are not rescaled by the registry (`transform: none`).

Current registry policy: initial history 100 days, five-day chunks, 120-second collection loop, four initial-fetch workers, up to four concurrent Grafana requests, 15-minute incremental overlap, three per-chunk retries, and a 30-minute maximum incremental source-lag threshold. A separate 12-request cumulative ceiling and durable recovery ledger prevent endless retry loops. A 100-day initial backfill is marked durably before requests start; interrupted or failed chunks are recovered rather than silently considered complete.

Historical backfill provenance is preserved. `historical_backfill` is eligible input; it is not reclassified as stale merely because the data is old. Late incremental observations can be marked stale. Stale, future, conflict, invalid, and interpolated records are excluded from baseline input; eligible `historical_backfill`, accepted, unknown, and repaired rows remain usable.

## 5. SQLite storage and snapshot semantics

Each graph has its own directory:

```text
data/graphs/<graph_id>/
  hot/<graph_id>_hot.sqlite
  cold/<graph_id>_cold.sqlite
  metadata.json
```

The Hot store retains approximately the latest 100 days; older records are migrated to Cold in bounded batches. Migration verifies the Cold copy before deleting the Hot copy. Both stores use SQLite WAL, FULL synchronous durability, and a busy timeout. A per-graph data snapshot lock coordinates writes/migration with readers.

The primary `raw_points` table is keyed by the original `timestamp_ms` and stores numeric `value`, source-exact `value_raw` text, collection time, source lag, quality/grid status, and query hash. Duplicate timestamps with the same numeric value are accounted for as already present; conflicting values are written to the conflict ledger and excluded from modelling. Collection runs/chunks and metadata support recovery and auditing.

Baseline reads Hot and Cold read-only under the shared snapshot lock, starts read transactions on both files, unions rows by original timestamp, detects cross-store value mismatches, and builds a data-version fingerprint. It does not mutate either database.

Raw timestamps are never rounded in storage. The model maps timestamps to the nearest two-minute slot with phase 00:01, 00:03, 00:05, ... only for seasonal/model features. Offset milliseconds are retained for audit. Small source delays are not automatically rejected. Same-slot duplicates are collapsed deterministically for model parity.

## 6. Baseline Studio and Live Dashboard data paths

Baseline Studio's Collector V4 source option resolves each Shad/Rubika series through the V4 registry and reads the SQLite source snapshot. It builds one independent Formula V3 artifact per series. The artifact contains observed raw values and per-timestamp Base, sigma, residual, Level, Expected, Z, m50/m80, bands, counts, and status. It is an offline preview; this branch's Formula V3 build does not publish to Core or alter active Baseline.

The Live evaluator also reads Collector V4 Hot/Cold SQLite. It does not use the legacy Bus or merge saved artifact Expected/bands into the live model. It recalculates the same Formula V3 function over an 84-day causal context; 84 days exceed the model's required maximum dependency horizon (six-week references + 14-day calibration + Level lookback). The requested chart timestamps are then matched to their canonical two-minute slots, while the original display timestamps are preserved.

A separate derived Live cache stores a small tail only. Its fingerprint includes the SQLite data version/content digest and Formula configuration. The cache model revision is 11. A cheap Hot/Cold raw-data revision preflight now checks whether telemetry changed before any full 84-day read. When revisions and request bounds are unchanged, the derived tail is served without scanning the history or rebuilding its digest. A changed revision or cache miss still triggers a full authoritative snapshot and model recomputation. The cache is not a source of raw data.

The dashboard offers Formula V3 Live, Frozen V3 test, and Core Active as distinct sources. Frozen V3 test is explicitly test-only and uses a frozen historical anchor; it is not operational READY. Core Active uses the active Core baseline policy and is not the same statistical band as Formula V3's calibrated 50%/80% bands. Do not compare their band widths as if they were the same model.

The Formula V3 chart is a line chart, not OHLC/candlesticks. Its main panel draws Observed, Expected, and calibrated 50%/80% bands; its lower panel draws causal Z-score clipped visually to ±8. The clipping is display-only and does not change the stored Z. Actual/Expected/band values are in the original metric units after `expm1`.

## 7. Expected behaviour by elapsed time

The elapsed-time table below assumes a completely empty database and continuous, valid two-minute observations from first start:

| Time since first sample | Expected model state |
|---|---|
| 1 hour | No seasonal reference; warm-up |
| 2 hours | Same; more samples do not replace the required prior weeks |
| 6 hours | Same |
| 12 hours | Same |
| 1 day | Same |
| 2 days | Same |
| 1 week | Still insufficient prior-week reference count/week diversity |
| About 4 weeks | Seasonal references begin to qualify for some timestamps |
| About 4 weeks + 26 hours | Level window can become populated with qualified residuals |
| About 6 weeks | 14-day calibration reaches the 95% threshold; READY begins, subject to complete data |
| 90 days | Approximately 53% of all requested historical slots can be READY because the early causal warm-up remains non-READY |

If 90 days are already present before starting/restarting the dashboard, the latest 180-point chart window (about six hours at two-minute cadence) can be READY immediately. At +1h, +2h, +6h, +12h, +1d, +2d, +1w after restart, the existing history still supplies the references; only the newest observations are added and recalculated. These intervals do not represent a new model warm-up.

After each new sample, the Live service recomputes the selected causal context when its source fingerprint changes. The first two hours of new observations are intentionally excluded from the Level training window, and the 14-day calibration uses only earlier Z values. One hour or two hours of new data therefore cannot instantly redefine Level or calibration. After six to twelve hours of a genuine sustained step, the prior trailing median begins to recognize the shift; the Level median then follows as accepted shifted samples populate its 24-hour window. Full stable adaptation can take up to roughly a day or longer depending on missing data, outlier filtering, and the median's 50% breakdown point.

## 8. Regression tests and deployment checks

Added tests cover:
- A persistent +30% level shift is learned after sufficient causal history instead of being permanently rejected by the old Base-centered mask.
- A one-point spike is not learned as a persistent Level change.

The branch's GitHub Actions production validation must pass both Python tests/compile checks and the frontend production build before deployment. This change does not claim that real-world Shad Traffic/Session bands are now perfectly calibrated; that requires replay against the actual SQLite datasets and comparing error, coverage, bias, Level lag, and excursion duration on identical timestamps.

## 7.4 Traffic-specific Level adaptation (revision 3.1.4)

The supplied live traffic diagnostic showed a location error, not merely a scale error:

- Formula WAPE was 12.4%, versus 4.9% for the previous-week benchmark.
- 31 of 40 traffic points were below the calibrated 80% interval; all three time slices were biased low.
- The latest tooltip reported Base = 27.65, Level = 0.14 and Residual = 0.03 in log1p units. The adaptive Level was therefore carrying an uplift that was no longer present in the current traffic regime, shifting Expected upward by roughly 11–15% relative to the Base.
- The Sessions diagnostic had 100% in-band coverage and materially lower error, so applying the same faster profile to Sessions would be an unjustified change.

Revision 3.1.4 therefore applies only to SHAD_RUBIKA_TRAFFIC:

| Parameter | Default / Sessions | Traffic |
|---|---:|---:|
| Level lookback | 24 h | 1 h |
| End exclusion | 2 h | 15 min |
| Minimum accepted samples | 180 | 20 |
| Sigma floor | 0.07 | 0.07 |
| Level admission | 3σ | 3σ |
| Calibration history | 14 d | 14 d |
| Calibration minimum coverage | 95% | 95% |

This keeps the seasonal Base and uncertainty model intact while allowing the center to track normal intraday variation faster. A single extreme value is still screened by the existing mask; the Level remains the median of accepted historical residuals. The 15-minute causal gap keeps the point being scored, and the immediately preceding samples, out of its own Level estimate.

A deterministic window check with residuals shifting from 0.14 to 0.03 log units produced a traffic Level of 0.03 using the new [t−75m,t−15m] window, compared with 0.14 under the old [t−26h,t−2h] window. This demonstrates the intended direction of change; it is not a substitute for a full replay against the production Hot/Cold SQLite history. Existing Formula V3 remains preview/shadow-only.

## 7.5 Evidence and research

The design follows three relevant findings from time-series monitoring research:

- Diurnal traffic anomalies should be modelled against seasonal traffic structure, rather than a single stationary level: Mata et al., *Anomaly detection in diurnal data*, Computer Networks (2014), [DOI 10.1016/j.bjp.2013.11.011](https://doi.org/10.1016/j.bjp.2013.11.011).
- Real operator-network anomaly detection benefits from explicitly seasonal forecasting; a 2026 SARIMA study reports fewer false positives while maintaining recall: Fondo-Ferreiro et al., *Real-time SARIMA-based anomaly detection in operator networks*, Computer Networks (2026), [DOI 10.1016/j.comnet.2026.112070](https://doi.org/10.1016/j.comnet.2026.112070).
- Under distribution shift, calibration based only on stale historical errors can lose coverage; adaptive weighting of past calibration scores is one current approach: Martinez Gil et al., *Adaptive Conformal Anomaly Detection with Time Series Foundation Models for Signal Monitoring*, ICLR (2026), [paper](https://proceedings.iclr.cc/paper_files/paper/2026/hash/f54c9fc57aa6e1c72400cc127917fcf8-Abstract-Conference.html).

These studies motivate seasonal baselines and adaptation to changing regimes. This branch does not add a new detector, a second calibration engine, automatic band widening, or production alert behavior.