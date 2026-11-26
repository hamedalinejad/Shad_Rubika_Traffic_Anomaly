# Baseline v2 — Robust Weighted Seasonal Model

## Purpose and scope

Baseline v2 replaces the previous pooled weekday/slot median builder with a recency- and time-distance-weighted seasonal estimator. It is still a **reference model**, not an alert engine. The existing Core baseline.median_deviation rule is deliberately unchanged in this phase; the new robust envelope is initially used for visualization and analysis only.

## Input and time grid

- Input is the selected immutable prepared History snapshot; Baseline creation does not query Grafana.
- Only finite timestamp/value pairs are used.
- Interpolated and conflict points remain excluded by the existing preparation policy. Repaired and legacy-unknown points follow the existing policy.
- Source timestamps are mapped to the project's fixed Asia/Tehran 2-minute grid (:01, :03, ...), then deduplicated to the latest observation per local date/slot.
- The model preserves the existing lookup key: series_id + weekday_index + slot_index.

## Seasonality selection

baseline.algorithm.seasonality supports auto, daily, and weekly.

In auto mode, the builder computes pairwise-observation autocorrelation at:
- 720 grid positions (one day)
- 5,040 grid positions (one week)

Weekly is selected when its autocorrelation is sufficiently strong and is not materially weaker than daily autocorrelation. A daily period is selected only when the daily recurrence clearly dominates. If neither period is reliable, the conservative telecom default is weekly. Both ACF values and the selected period are saved in the Baseline manifest and build report.

This is a deterministic first-pass selector, not proof that the chosen period is optimal. The saved ACF diagnostics must be reviewed on the real panels before treating auto-selection as final.

## Weighted seasonal center

For a target grid time \(t\), the weekly model uses the six prior weekly recurrences and a ±30-minute neighborhood. Daily mode uses fourteen prior daily recurrences. The defaults are configurable.

For a cycle index \(k\) and local offset \(j\):

\[
w_{k,j} = \exp[-\lambda(k-1)]
\left(1-\left(\frac{|j|}{W+1}\right)^2\right)
\]

with defaults \(\lambda=0.25\), \(W=15\) two-minute slots. Missing observations are omitted; they are never interpolated or forward-filled by this model. A recurrence counts toward READY only when at least five observations are present inside its local window (configurable with minimum_points_per_cycle).

For non-negative traffic series, the model uses \(u=\log(1+x)\). Negative or virtually constant series use the identity transform. The stored median is the inverse-transformed weighted median and remains in the source metric's units.

\[
m_t = \operatorname{WeightedMedian}(u_{t-kP+j},w_{k,j})
\]

The builder requires at least min_samples_ready independent recurrence cycles for a slot to be READY. Samples from the ±30-minute neighborhood improve the estimator but do **not** count as independent cycles. This replaces the old readiness interpretation based only on pooled sample count.

## Robust scale and visual envelope

The seasonal spread is calculated in the transformed model space:

\[
\sigma_{seasonal}=1.4826\cdot
\operatorname{WeightedMedian}(|u-m_t|,w)
\]

Short-term noise is estimated from robust residuals over the latest seven days for the same time-of-day, after subtracting each weekday's own seasonal center:

\[
\sigma_{noise}=1.4826\cdot MAD(residuals)
\]

The combined scale is:

\[
\sigma_t=\max\left(
\sqrt{\sigma_{seasonal}^2+\sigma_{noise}^2},
\sigma_{floor}
\right)
\]

For log1p series the default floor is 0.02 in log space. For identity-transformed series the floor is relative to the absolute center to avoid imposing a meaningless fixed unit.

The dashboard receives a visual envelope calculated by inverse-transforming \(m_t\pm3\sigma_t\). It is **not** described as a conformal or guaranteed 99.7% interval. Traffic residuals may be skewed, autocorrelated, heavy-tailed, or multimodal; real coverage must be measured by a rolling-origin backtest.

Weighted P10/P25/P75/P90 remain available as descriptive quantiles only. In particular, P10–P90 is still an 80% empirical envelope, not an alarm threshold.

## Artifact and compatibility

Baseline v2 artifacts add:
- cycle_count, period_samples
- robust_sigma, sigma_noise, sigma
- lower_bound, upper_bound
- value_transform, seasonality

The versioned manifest records algorithm version, ACF evidence, transform, selected period, weighting parameters, minimum independent cycles, scale floor, and model diagnostics. Publication still follows the existing atomic version-directory + manifest validation + active-pointer process.

The shared contract accepts legacy schema-v1 Baselines. Only artifacts marked builder_version=baseline_builder_v2 must satisfy the additional v2 fields. An unsuccessful v2 build must not replace the previously active Baseline.

## What this phase does not do

The following parts of the proposed design are runtime/backtest work and are not silently mixed into the static Baseline builder:

1. Delayed level adaptation delta_t, clipping, and freezing while a detector is active.
2. Online z-score spike detection, two-sided CUSUM, Theil–Sen ramp detection, no-data and flatline diagnostics.
3. k-of-n persistence, hysteresis, equipment incident grouping, and alert lifecycle.
4. Rolling-origin six-month backtesting, conformal calibration, and false-alarm-budget threshold selection.
5. Exclusion of previously confirmed incidents. The current product path has no authoritative incident-label store; source conflict/interpolation filtering remains active, and no unverified alarm labels are inferred.

These steps should be implemented as separate, observable Core/analysis stages after v2 output has been generated and inspected against real History. In particular, delta_t must not be baked into the historical artifact: it depends on recent live observations and must be computed causally at evaluation time.

## Recommended validation sequence

1. Build v2 from the same immutable History collection used for the previous Baseline.
2. Compare ACF selection, READY cycle counts, coverage, weighted center, robust scale and envelope against the prior version for each panel.
3. Inspect the two previously problematic panels first, including the full time span where the old P10–P90 band was exceeded.
4. Run rolling-origin diagnostics before claiming any alarm coverage or false-alarm rate.
5. Only after visual validation, implement delayed level adjustment and the score/detector layer in Core. Keep alarm delivery disabled until explicitly approved.
