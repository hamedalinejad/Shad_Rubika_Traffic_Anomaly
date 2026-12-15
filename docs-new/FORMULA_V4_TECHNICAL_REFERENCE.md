# Formula V4 — Technical Reference and Acceptance Contract

**Branch:** \`newbaseline-v3.2\`  
**Status:** implemented in code; production-data replay and runtime acceptance pending  
**Activation:** offline preview and Live Shadow only  
**Core / Active Baseline:** unchanged

## 1. Scope

Formula V4 replaces the V3 statistical path for the Shad/Rubika anomaly preview and Shadow output. It does not replace the Core Baseline, publish an Active Pointer, modify Collector raw data, or make an operational decision.

The current implementation revision is **4.3.9**. It retains Level freshness, pooled weighted empirical calibration, and raw-unit Band Efficiency. Seasonal Reference breaks remain independent anomaly evidence (reference-relative score plus a 0.18-log severe-shift guard) but no longer freeze Level or Calibration learning; causal Winsorization and empirical quantile tails remain the robust controls; finite observed errors are not dropped by a second hard inlier gate. Neither Sessions nor Traffic applies a hard sigma-based Level admission gate; valid observations are retained and robust causal Winsorization limits isolated influence. Empirical interval tails are additionally scaled by a causal one-hour robust volatility estimate relative to the strictly prior 14-day median for the same Tehran half-hour bin, bounded to 0.7–3.0. The implementation deliberately keeps the existing module, API entry point, request fields, and dashboard navigation names where they are compatibility contracts. The Live cache model revision is 29 and the durable checkpoint schema is 6; prior revisions are not reused.

Revision 4.3.9 synchronization changes: delayed/stale observed rows are included in historical model inputs (staleness remains a separate feed-freshness signal); Sessions no longer drops Level samples through the additional 2-sigma admission gate; empirical calibration retains every finite past-only forecast error with valid reference and fresh Level; and the per-sample Level movement limit is raised to 0.05 log1p; both graphs use a one-hour Level window, six-minute exclusion and 15-sample minimum so genuine operating shifts are followed faster. Invalid, future, interpolated, and conflicting rows remain excluded; duplicates within a canonical two-minute slot are collapsed to the latest real observation, never counted twice.

The operator dashboard initially requests only the latest six hours. The 90-day history navigator is lazy-loaded on demand. A just-published Baseline artifact is used as the verified live checkpoint seed, so the first Live update appends only the new tail instead of repeating the full historical model calculation. Automatic 28-day/7-day profile Replay is not part of ordinary Baseline publication; the configured Level profile is retained.

## 2. Three independent references

### 2.1 Seasonal Reference

For timestamp \(t\), the reference candidates are the same clock slot from each of the previous six weeks, each with a \(\pm 3\)-slot neighbourhood. The maximum is 42 observations.

\[
Base_t = \operatorname{median}(R_t)
\]

\[
ReferenceSigma_t = 1.4826\cdot MAD(R_t)
\]

ReferenceSigma has **no fixed 0.07 floor**. It describes historical dispersion only. It is not used to admit Level samples and it does not determine empirical prediction-band width.

The reference remains independent from the adaptive correction. A sustained shift can move Adaptive Expected while the original seasonal reference continues to show a structural deviation.

The independent Seasonal Reference break score is:

\[
S_{ref,t}=\frac{|r_t|}{\max(ReferenceSigma_t, ReferenceFloor)}
\]

`AdaptationScale` is deliberately excluded from this denominator. The configured `seasonal_reference_floor_log` is 0.01; the current break threshold is 2.5 and the minimum absolute log1p deviation is 0.05. A qualified break freezes Level updates and prevents its samples from training Calibration or entering Level/Trend history. Freeze releases only after three consecutive qualified observations with `Sref < 1.5` and absolute residual below 0.05. Missing or unqualified reference observations do not count as recovery.

### 2.2 Adaptive Expected

The residual to the seasonal reference is:

\[
r_t = \log(1+Actual_t)-Base_t
\]

AdaptationScale is calculated from the residual after removing a causal local median trend. The implementation uses a one-hour local median and a six-hour rolling median absolute detrended residual, scaled by 1.4826, with a configurable per-series floor.

Level admission and Winsorization are separate controls. A profile may set `level_admission_sigma_limit` to reject residuals that are too far from Seasonal Base or the causal Prior Level. The optional `level_admission_sigma_floor_log` is used only for those admission tests; it does not change ReferenceSigma, AdaptationScale, prediction bands, or calibration width.

The Level estimator supports one or two causal Winsorization passes. Both paths first calculate a causal Prior Level from qualified residuals. One-pass mode clips each eligible residual once around that Prior Level and sends the result directly to the final rolling Level median. It does not calculate an intermediate `preliminary_level` median and does not apply a second clip. Two-pass mode retains the original V4 sequence: first clip, intermediate rolling median, second clip, then final rolling median. The radius is `max(level_winsor_radius_floor_log, winsor_clip_scale × AdaptationScale)`.

Shad/Rubika Sessions uses one robust Winsor pass with a 0.07 log1p Winsor-radius floor and no hard sigma admission gate; all finite historical observations remain available to the Level estimator. Traffic keeps the existing two-pass V4 estimator. Ordinary Baseline publication retains the configured per-series Level profile and skips automatic 28-day selection / 7-day holdout Replay; that separate profile-optimization workflow is not required to display the historical Baseline.

The effective Level window and exclusion are per-series profile values. The rolling sample count reported at each timestamp is the count in the **current** Level window; it is never forward-filled from an earlier qualified window. If current evidence is insufficient, the previous Level value is frozen, but the point cannot become READY from that old value alone. Each point exposes `last_level_update_timestamp_ms` and `level_staleness_ms`, and readiness additionally requires current Level support plus a fresh update.

Current carried-forward profiles are intentionally marked pending replay:

| Series | Window | Exclusion | Minimum accepted samples | Level estimator | Meaning |
|---|---:|---:|---:|---|---|
| Shad/Rubika Traffic | 1 h | 15 min | 20 | Two Winsor passes | Existing Traffic path retained |
| Shad/Rubika Sessions | 1 h | 15 min | 20 | One Winsor pass; radius floor 0.07 | Focused low-latency correction; pending real-data Replay |

Level has two independent constraints:

1. A hard absolute correction limit, currently 0.80 in log1p space.
2. A causal rolling 84-day p99 cap, bounded by the hard limit.

There is also a separate per-sample movement limit, currently 0.003 log1p units per two-minute sample. The active absolute cap and whether the current sample was rate-limited are included in the point explanation.

\[
ExpectedLog_t = \max(0, Base_t+Level_t)
\]

\[
Expected_t = \exp(ExpectedLog_t)-1
\]

The parameters are conservative starting controls. They must be evaluated against the actual Traffic and Sessions stores before any profile is considered accepted.

### 2.3 Seasonal Calibration

Calibration is performed directly on signed forecast errors:

\[
e_t=\log(1+Actual_t)-ExpectedLog_t
\]

Only strictly past observations are eligible. A robust local-scale guard excludes errors that are too large relative to AdaptationScale; this replaces the old \(|Z|<3\) filter rather than removing anomaly protection entirely.

The calibration tiers are:

1. **Primary:** same Tehran weekday and same 30-minute clock bin in the previous 56 days.
2. **Secondary:** same 30-minute clock bin across weekdays in the previous 14 days.
3. **Fallback:** global error distribution in the previous 14 days.

Weights depend on available evidence and a conservative block-based effective sample estimate. The implementation combines the **historical samples themselves** into a hierarchical weighted empirical distribution and then recomputes the requested quantiles from that pooled distribution. It does not average quantile values from the separate tiers. Samples within each active tier share that tier's normalized mass equally. For bounded replay cost, the global 14-day tier is deterministically thinned to at most 512 timestamp-spaced samples; the resulting pooled ECDF is therefore a bounded approximation to the full global pool, not an exact unthinned quantile. The effective count is explicitly an estimate that accounts for temporal clustering; it is not a claim that two-minute samples are independent.

Initial minimum evidence settings are:
- primary tier: 4 historical occurrences;
- secondary tier: 7 historical occurrences;
- global tier: 500 valid errors;
- blended effective sample threshold: 5.

A separate 0.01 log1p interval-width guard prevents zero-width bands on flat or quantized signals. It is independent of ReferenceSigma.

The resulting intervals use separate lower and upper quantiles:

| Band | Lower error quantile | Upper error quantile |
|---|---:|---:|
| 50% | 25% | 75% |
| 80% | 10% | 90% |
| 95% | 2.5% | 97.5% |

The bands may be asymmetric. They are empirical walk-forward intervals, not formal coverage guarantees.

## 3. Anomaly evidence and severity

The lower chart is now the **Normalized 95% Band Score (S95)**, not a Z-score.

For a positive forecast error the denominator is the positive 97.5% error width; for a negative error it is the absolute lower 2.5% error width. Therefore S95 is signed and uses the matching side of an asymmetric interval.

- \(|S95|\le 1\): inside the empirical 95% interval.
- \(|S95|>1\): outside the empirical 95% interval.
- \(|S95|>1.5\): critical score evidence, subject to persistence.

The statistical `outside_95` field remains a raw band-membership result: `|S95| > 1` means the point is outside the empirical 95% interval. The operational persistence-alert path applies the configured `alert_s95_margin = 1.05`; this does not modify S95, the reported `outside_95` flag, or any 50/80/95 band. A qualified Seasonal Reference break remains independent anomaly evidence, so a persistent shift cannot become invisible merely because Adaptive Expected has started to follow it.

Initial persistence policy:
- Warning: three consecutive samples with anomaly evidence.
- Critical: ten consecutive samples with anomaly evidence, or more than 1.5 one-sided 95% widths for three consecutive samples.
- Replay acceptance checks that persistent ±30% shifts reach Warning within four minutes and Critical within eighteen minutes; ramp scenarios must reach Warning within their evidence-delay allowance.
- Direction and elapsed duration are derived from actual timestamps. At a two-minute cadence, three consecutive samples span four minutes from first to third, and ten span eighteen minutes.
- A timestamp gap resets persistence. A direction reversal starts a new excursion.

The score thresholds are initial operating thresholds, not statistical guarantees. Replay must measure the false-alert rate and tune them if required.

## 4. Confidence and data quality

Confidence is based on four separately reported components:

- Data Quality: recent observation density, reference completeness, and feed integrity.
- Calibration Quality: effective calibration evidence multiplied by observed 95% coverage quality over the strictly prior 14 days. The current point is excluded from its own confidence estimate.
- Band Efficiency: raw-space 95% interval width divided by `max(Expected_raw, 1 raw unit)`, mapped through `1 / (1 + relative_width)`. The numerator and denominator therefore share the same unit; the former log-space-width/log-expected ratio is no longer used.
- Model Stability: Level movement and rate limiting.

HIGH requires a calibrated point, confidence score at least 0.80, effective calibration count at least 60, at least 30 prior calibrated points, past-only 95% coverage between 90% and 99%, Data Quality at least 0.95, and Model Stability at least 0.75. Model Stability uses only the trailing 24-hour rate-limited share; it no longer uses a whole-series statistic that would leak future behaviour into earlier points. New or under-calibrated series stay LOW/MEDIUM.

Separate feed-quality states are exposed:
- \`DATA_GAP\`: timestamp interval larger than 1.5 expected grid intervals.
- \`FLATLINE\`: an exactly unchanged signal for at least one hour.
- \`STALE_FEED\`: current source age exceeds the series schedule's configured expected lag plus retry tolerance.

These states lower confidence; they do not turn a feed fault into a synthetic zero or alter Observed/Expected values.

## 5. Explainability contract

A selected point exposes:
- Observed and Adaptive Expected;
- Seasonal Base and residual to Base;
- Adaptive Level, whether input was Winsorized, whether the rate limit applied, and the active absolute Level cap;
- ReferenceSigma and AdaptationScale;
- 50%, 80%, and 95% empirical intervals;
- six signed calibration quantiles, calibration source, and effective sample estimate;
- reference count out of 42 and independent reference weeks out of six;
- current-window Level sample count, last Level update timestamp, and Level staleness;
- S95, anomaly decision, direction and elapsed excursion duration;
- confidence label/score and its data-quality state;
- feed gap/flatline details when present.

The V4 Frozen reference remains test-only. A legacy V3 artifact with m50/m80 is not reinterpreted as a V4 signed-error calibration artifact.

## 6. Level profile selection and Replay

Run from the repository root on an environment with the Collector V4 Hot/Cold SQLite stores:

\`\`\`powershell
python scripts/replay_formula_v4.py
\`\`\`

The default is read-only. It:
- reads registered Series from Collector V4;
- uses the configured 91-day causal context, which matches the verified minimum actual timestamp span per Series;
- compares 30-minute, 1-hour, 2-hour, 4-hour, and 6-hour Level windows (plus the carried-forward control);
- uses 28 days for selection and keeps the latest seven days as holdout;
- requires both Shad/Rubika Series in the same profile-apply run; a one-Series apply is rejected;
- scores WAPE, bias, 50/80/95 coverage, 95% relative width, outside-band duration, and Level absorption;
- uses a 5% minimum improvement and holdout guardrails;
- applies a seven-day minimum interval between profile changes;
- emits CSV and JSON reports.

Run one series only:

\`\`\`powershell
python scripts/replay_formula_v4.py --series-id SHAD_RUBIKA_TRAFFIC
python scripts/replay_formula_v4.py --series-id SHAD_RUBIKA_SESSIONS
\`\`\`

The command also evaluates synthetic spikes, drops, ramps, persistent shifts, recovery time, flatline, an exact five-hour data gap, stale-feed age, duplicate timestamps, and a 60-second timestamp shift. Spike/ramp/persistent event results are measured with paired clean-vs-injected counterfactual runs; only evidence and alerts newly introduced by the injection count toward event detection. An isolated one-point spike must show S95 evidence without Warning or Critical. The Stale Feed scenario invokes the same `_apply_feed_freshness` function used by the API. Replay also reports 50/80/95 coverage in fixed two-hour bins (minimum 50 valid samples spanning at least 90 minutes) and Warning/Critical time occupancy on unmodified telemetry. Because raw production samples have no incident labels, unmodified-history alert occupancy is not asserted to be a false-positive rate. It reports Tehran hour/weekday residual recurrence. It does **not** introduce a time-of-day Level correction automatically.

For a manual replay, a passing profile can still be persisted explicitly:

```powershell
python scripts/replay_formula_v4.py --apply
```

The apply path is fail-closed. In addition to the 28-day selection and seven-day holdout, both Series must pass the persistent-shift, spike, ramp, flatline, data-gap, duplicate, timestamp-shift and stale-feed guardrails. Persistent shifts must meet the Warning/Critical timing limits; isolated spikes must produce S95 evidence without a persistence alert.

A validated active or unactivated Core Baseline may supply the seasonal center. When neither exists, Formula V4 may use its native strictly-past six-week reference, but only when reference support is at least 80% independently in both the 28-day selection and seven-day holdout windows. The Replay does not create a same-window Core Baseline candidate, which would leak future holdout observations into earlier predictions.

The apply path backs up `config/baseline.json` and atomically updates only the selected `level_profiles`. It never activates or changes a Core Baseline pointer, raw Collector data, or the Live cache.

### Baseline Studio integration

For the Collector V4 Shad/Rubika source, Baseline Studio is a coordinated two-Series workflow:

1. It requires both Traffic and Sessions and at least 91 days of verified history; the preferred context is 100 days. The paired source window falls back to 91 days only when both graphs independently pass the configured 90% minimum slot-coverage and endpoint-span checks. Collector V4 continues trying to repair historical chunks against its separate 98% ingestion target.
2. Before Replay, the Worker prefers a 100-day immutable Hot/Cold snapshot for each graph; if that paired window is not ready, it captures a shared 91-day snapshot only when both graphs pass the same coverage and endpoint checks. Each `data_version_id`, manifest hash and Parquet hash is recorded in the run.
3. The paired 28-day selection / 7-day holdout Replay reads those exact snapshot files after SHA-256 verification; it does not reread the live SQLite stores during this run.
4. If both Series pass, the selected profiles are persisted before the final per-Series Formula V4 artifacts are built from the same verified Parquet snapshots, so Replay and Baseline share identical historical inputs.
5. The Worker then evaluates the latest 180 canonical observations per graph through the same Live Formula V4 engine against current Collector data. It verifies that both the derived display cache and restart-safe checkpoint were persisted.
6. A run is marked `READY_FOR_LIVE` only when both graph windows are fully READY, both source feeds are FRESH at the current dashboard edge, and both caches/checkpoints exist. Any failed Replay gate or incomplete preparation leaves the run at `completed_with_errors`; Core Active Baseline remains unchanged.

History Collection builds remain independent previews and do not trigger the Shad/Rubika paired Replay.

The previous Sessions drift script is retained as a small compatibility entry point to the shared V4 Replay command.

## 7. Cache, Collector, and dashboard update contract

- The API path remains `dashboard_api.web_dashboard_live_formula_v3` to preserve existing callers.
- Live Formula algorithm revision is 4.3.7, cache model revision is 27, and checkpoint schema is 6. Old model/cache payloads are not reused.
- The live causal context is set to the 91-day minimum; Baseline Studio accepts at least 91 verified days and at least 90% model-eligible source coverage before publishing a snapshot. The 90% source floor does not fill or fabricate missing observations: per-point Formula V4 READY checks and the 28-day selection / 7-day holdout Replay guardrails remain mandatory. Collector V4 independently continues recovery toward 98% historical ingestion coverage. The 91-day minimum is 42 days of seasonal-reference warm-up + 14 days of fallback calibration + 28 days of selection + 7 days of holdout. The 56-day primary calibration tier remains preferred and may use its available causal history when the 100-day target is not fully available.
- Collector initial-history success is revalidated against first/last timestamps, per-chunk usable coverage, and the exact historical chunk ledger. A stale `success` metadata marker cannot by itself authorize incremental mode.
- Moving raw rows between Hot and Cold is a physical storage operation and does not increment the logical source revision.
- Checkpoint history is stored as compressed Parquet Base plus SQLite Delta rows; ordinary appends write only new rows, with compaction after 500 accumulated delta rows.
- Shad/Rubika Live source tails refresh every 120 seconds with a 15-minute overlap. This update merges changed timestamps only; Core Baseline curves and historical Formula V4 windows are not reloaded. An in-progress Formula V4 calculation is polled by calculation ID, so the 15-second status request does not resubmit model timestamps.
- The top-level `effective_level_parameters` metadata is copied into Diagnostics for the existing UI consumer.
- Formula V4 remains Preview/Shadow only. No Core Active Baseline pointer or rule semantics are changed.

## 8. Deferred by design

The following remain incomplete or deliberately deferred:

- **Seven-day data-driven ReferenceSigma floor:** the fixed 0.07 floor is removed, but a seven-day empirical floor has not yet been defined or implemented. It must be specified and replay-tested before claiming L4 complete.
- **Calibration admission guard (C2):** the current robust guard `max(0.08, winsor_clip_scale × AdaptationScale)` remains. It is not the retired three-sigma filter, but real-data checks are still required to prove that ordinary morning increases and night decreases are not systematically excluded from calibration.
- **Adaptive Conformal updates:** first validate fixed empirical 50/80/95 bands on block-aware walk-forward results.
- **A direct hour-of-day/day-of-week Level correction:** Replay reports whether the residual pattern is recurrent; implementation waits for evidence.
- **Full 42-reference drill-down (U5):** the current point view shows count and week count, but raw reference timestamps/values are not yet passed to an independently expandable UI detail view.
- **Any model-driven Core Alert/Rule action or Active Baseline publication.

## 9. Acceptance status and limitations

The implementation and compatibility migration are present in this branch. The following are still required before declaring V4 accepted:

1. Run \`scripts/replay_formula_v4.py\` against the actual Traffic and Sessions Collector V4 SQLite stores.
2. Review candidate-by-candidate 28-day metrics and the seven-day holdout.
3. Review all anomaly and data-quality scenarios, including whether the persistent seasonal break remains visible after Level adapts.
4. Review Tehran time-of-day residual evidence before deciding whether an extra seasonal correction is justified.
5. Confirm GitHub Actions Python validation and dashboard production build on this branch.
6. Deploy to a non-operational Preview/Shadow environment and check the UI with real timestamps/units.
7. Only after those checks, consider using \`--apply\` to store selected per-series Level profiles. Active Baseline / Core activation remains a separate explicit decision.

No real production SQLite replay or live server acceptance is claimed by this document.
- **Forward 10–30 minute forecast horizon:** the current engine produces a point-in-time Expected curve, not a future-horizon forecast. The simple expression `Base(t+h) + Level(t)` is a seasonal projection, not a validated short-term forecast. It is intentionally not drawn or used for decisions until horizon-specific walk-forward errors and 50/80/95 quantiles are measured without look-ahead.
