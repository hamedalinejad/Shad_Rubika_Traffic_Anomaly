# Alert thresholds, confidence gates and resolution

This document describes the current Core alert path. An official alert is persisted by Core and appears in Core Alerts; a chart-side estimate is not an independent alert.

For the full decision model, configuration precedence and investigation evidence, see [ALERT_QUALITY_AND_CONFIG_PRECEDENCE.md](ALERT_QUALITY_AND_CONFIG_PRECEDENCE.md).

## Where to configure

| Engine | Global defaults | Per-series override |
|---|---|---|
| Operational SPIKE / MISSING / FLATLINE | ops_monitor.point_change / missing_data / flatline | ops_monitor.series_overrides.SERIES_ID |
| Baseline detectors and policy | defaults, baseline_detect.defaults (legacy) | series.SERIES_ID (canonical), baseline_detect.series.SERIES_ID (legacy) |
| HARD ZERO / CLIP | hard_rules.zero / clip | hard_rules.series_overrides.SERIES_ID |
| DRIFT | drift | drift.series_overrides.SERIES_ID |
| Critical confirmation windows | multi_window | multi_window.series_overrides.SERIES_ID |

Ops, HARD, DRIFT and Multi-window overrides merge field-by-field over the global rule. Baseline has a separate, explicit precedence: built-in → legacy global → canonical global → legacy per-series → canonical per-series. The last layer wins for a field it explicitly contains.

## Point-change / SPIKE_UP and SPIKE_DOWN

The detector compares only adjacent accepted samples of the same series. A gap greater than:

    interval_seconds × max_comparison_gap_slots

breaks the comparison streak. Duplicate or out-of-order timestamps do not rewind the state.

For a non-zero previous value:

    percent_change = (current - previous) / abs(previous) × 100

When the previous value is within zero_epsilon, percentage change is not mathematically meaningful, so the detector uses a separate zero-transition path.

### WARNING and CRITICAL are separate conditions

- WARNING requires a change outside the high_pct / low_pct band and warn_after_hits consecutive hits in the same direction.
- CRITICAL requires critical_after_hits consecutive same-direction hits, or an absolute change magnitude at/above critical_pct.
- critical_pct is an immediate magnitude threshold; it is not another name for critical_after_hits. Validation requires it to be no lower than either warning magnitude threshold.
- alert_zero_transition=true creates a SPIKE on a zero/non-zero transition. It is not immediate Critical by default. Set zero_transition_critical=true only when that transition is independently an outage-level event for that metric.

Current global safety defaults are +20% / -20% for warning, one hit for warning, two consecutive hits for Critical, 30% for immediate magnitude Critical, and two in-band samples for recovery. Zero-transition Critical is disabled by default. Existing explicit per-series overrides remain authoritative.

The alert evidence records the actual Critical trigger: consecutive_hits, configured_magnitude_threshold, or configured_zero_transition_override. If none was met, the alert remains WARNING and the evidence says Critical was not triggered.

### Recovery

A comparable in-band point advances the OK streak. The alert resolves after resolve_after_ok_hits consecutive in-band observations. Direction reversal and comparison-gap recovery have explicit reason codes. A duplicate or stale point never resolves an alert.

## Missing data / MISSING

The active source lag is resolved from ops_monitor.expected_lag_seconds globally or ops_monitor.series_overrides.SERIES_ID.expected_lag_seconds per series; when Core has no override, the monitored-series catalog uses the Collector schedule. missing_data.lag_slack_seconds is a separate extra allowance.

The duplicate nested field missing_data.expected_lag_seconds is not the active source of lag and has been removed from the current config. Do not use it for new configuration.

    effective_age = max(0, now - last_point_ts - expected_lag_seconds - lag_slack_seconds)
    missed_slots  = floor(effective_age / interval_seconds)

- WARNING: missed_slots >= warn_after_missed_slots
- CRITICAL: missed_slots >= critical_after_missed_slots

For a series that has never delivered a point, never_seen_warn_after_seconds and never_seen_critical_after_seconds are measured from the time Core began monitoring it. The first newly accepted point resolves an open MISSING alert.

## FLATLINE

FLATLINE is disabled by default. When enabled, it requires exact equality with the previous value on adjacent source samples. warn_after_hits and critical_after_hits count consecutive unchanged intervals. Enable it only for metrics where a constant value is operationally abnormal; quiet counters or sessions can legitimately remain unchanged.

## Baseline detection

Baseline detection compares a value with the historical row for the same series, Saturday-first weekday and two-minute slot in Asia/Tehran. A slot must be READY. Missing, invalid or insufficient slots cannot create a Baseline anomaly; HARD and DRIFT also ignore explicitly non-READY slots.

- L1 Percent: percentage deviation from the slot median; median zero is SKIP.
- L2 Robust Z: median absolute deviation (MAD) scaled by mad_scale; unusable MAD is SKIP.
- L3 Quantile: value outside the configured low_field / high_field (default P10/P90).
- L4 IQR: optional Tukey fence, disabled by default in the current profiles.

SKIP is not a NORMAL vote. At least min_methods_agree detectors must be evaluable, even when warning_when=any_agree; any_agree changes the number of same-direction anomaly votes required after that minimum evaluation gate, not the minimum usable-method count. An anomaly requires same-direction detector consensus; HIGH and LOW votes are never added together. Balanced opposing directions become INCONCLUSIVE_MIXED and do not open an alert.

Baseline WARNING needs warn_after_hits consecutive anomalous samples in the same direction. CRITICAL additionally requires policy-level critical eligibility and critical_after_hits consecutive samples; if Multi-window is enabled, its complete short/long confirmation is a further independent gate. Under critical_when=all_agree, **every enabled detector must vote HIGH/LOW in the selected direction**. OK, SKIP, an opposing vote or an invalid/unknown vote blocks unanimity. A skipped detector is not silently removed from the denominator. An INCONCLUSIVE or INSUFFICIENT sample breaks the anomalous streak but does not resolve an existing alert. A consensus-supported HIGH↔LOW direction reversal resolves the previous Baseline alert (rule-scoped) before the new direction opens and restarts its hit count at one. Only sufficiently supported NORMAL observations advance resolve_after_ok_hits.

### Baseline row readiness and data quality

A READY label is never trusted without an explicit historical sample count. The builder and Core loader share a minimum of 7 samples per slot. This value comes from `config/baseline.json`; after changing it, restart Core (the loader caches it at module load) and rebuild/revalidate the Baseline files with the same threshold. Missing status in legacy files is inferred only from that count; an explicit READY row with fewer than 7 samples is downgraded to INSUFFICIENT. Unknown status names and invalid numeric/quantile rows are rejected. The Core dashboard and alert investigation expose inferred/downgraded row counts, minimum sample count and downgrade reason.

## Multi-window Critical confirmation

The current global Multi-window gate uses a 2-observation short window, a 6-observation long window, at least 2 breaches in the short window and at least 3 in the long window. Both windows must be full before confirmation. State restore honours each series' effective long_slots override, including windows longer than the global default.

Every accepted finite source point contributes true or false for each configured direction. Normal samples therefore occupy real positions in the window; this is not a list of alert events only. For Baseline alerts, only policy results eligible for Critical count as breaches; a Baseline sample blocked from Critical consensus remains a non-breach slot rather than being omitted. For point-change, FLATLINE and DRIFT, active WARNING/CRITICAL signals count as breaches. MISSING uses elapsed-age and missed-slot thresholds. HARD ZERO/CLIP intentionally bypass Multi-window by design.

Multi-window checkpoints use history_schema_version=2. Legacy sparse alert-only histories are discarded during migration, while valid last-timestamp cursors are retained for duplicate protection. Completed Detection records carry a per-series Multi-window snapshot, so an at-least-once replay after a Worker crash restores the original window decision without adding or losing that source observation.

## HARD and DRIFT

HARD ZERO requires a READY slot, historical median at least min_median, and abs(value) <= max(abs_epsilon, relative_to_median × abs(median)). HARD CLIP requires a READY slot and value above the first usable historical ceiling (max, then P90, then median fallback) multiplied by max_multiplier. Their detail payload carries the observed value, reference, derived threshold, baseline status and sample count.

DRIFT requires a READY slot and a sufficiently large median. It compares residual from the slot median against a robust scale. EWMA uses z_threshold; CUSUM uses cusum_h. If both are enabled, the alert identifies the exact triggering engine and its corresponding threshold. Warning/Critical use warn_after_hits / critical_after_hits, and Multi-window can withhold Critical. Shadow-mode signals are informational.

## Runtime and deployment

Dashboard saves use a revision check, validate the complete merged config, create a backup and atomically replace config/core.json. The read API computes its revision from the same bytes used to parse and validate the document, and stale saves are rejected before a backup or write. Operational, Baseline, HARD, DRIFT and Multi-window thresholds are hot-reloaded by Core on its next poll cycle. The Core Config page distinguishes disk-saved effective values from the configuration reported by the live Core runtime.

Changes to construction-time resources require a Core restart: bus.sqlite_path, bus.table, stores.detections_sqlite and stores.alerts_sqlite. The Baseline time key is fixed to two-minute slots, Asia/Tehran and Saturday-first weekdays. These are enforced by validation because changing only the polling interval would desynchronize live samples from the trained Baseline key.

The expandable Investigation evidence on each Core alert shows observed/previous values, applied thresholds, detector votes and skips, opposing votes, baseline statistics, streak requirements, the exact Critical trigger, short/long confirmation counts and the raw structured payload.
