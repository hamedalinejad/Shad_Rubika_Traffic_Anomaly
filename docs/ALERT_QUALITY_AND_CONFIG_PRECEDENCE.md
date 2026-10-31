# Alert quality and configuration precedence

This guide describes the current production decision path in Core. Official alerts are persisted by Core and appear in Core Alerts; a chart-side estimate is not an independent alert.

## 1. Configuration: which value actually wins?

### Baseline detector and policy precedence

For each series ID, Core resolves detector and alert-policy values in this order. Later layers override earlier values field-by-field:

1. Built-in detector and policy defaults.
2. baseline_detect.defaults — legacy global layer.
3. defaults — canonical global layer.
4. baseline_detect.series.SERIES_ID — legacy per-series layer.
5. series.SERIES_ID — canonical per-series layer and highest priority.

A field omitted at a per-series layer inherits from the previous effective layer; it is not reset to a hidden hard-coded value. A canonical per-series value wins over a same-field global default and over a legacy per-series value. The Core Config page uses this same precedence and displays the source of the saved L1/L2 thresholds.

Baseline execution has three independent gates:

- baseline_detect.enabled is the global master switch.
- The canonical per-series enabled value (or legacy enabled value when canonical is absent) controls the series.
- alert_policy.enabled controls whether the per-series detector policy can emit alerts.

All applicable gates must be enabled. Editing a threshold must not implicitly re-enable a disabled legacy series.

### Operational, HARD, DRIFT and Multi-window precedence

These engines use a global rule block plus an optional per-series override. Only fields present in the override replace global values.

Operational cadence and source-lag overrides live at the series root:

- ops_monitor.series_overrides.SERIES_ID.interval_seconds
- ops_monitor.series_overrides.SERIES_ID.expected_lag_seconds

When no Core per-series lag is present, the monitored-series catalog uses the corresponding Collector schedule and then the Core default. missing_data.lag_slack_seconds is a separate additional allowance. The duplicate nested missing_data.expected_lag_seconds field was not the active source of source lag and has been removed from the current config.

HARD, DRIFT and Multi-window use the same global-block-plus-series-override concept. The dashboard per-series forms write to those same config paths.

### Fixed Baseline time contract

The current Baseline feature key is fixed to:

- Time zone: Asia/Tehran
- Weekday origin: Saturday (weekday_index 0)
- Slot duration: 2 minutes (slot_index 0 through 719)
- Weekly key space: 7 × 720 = 5,040 keys per series

core.features derives weekday and slot keys using these fixed rules. The validator and UI prevent changing time.slot_minutes, time.timezone or time.weekday_start independently. Changing operational polling cadence does not change the Baseline grid; per-series source cadence and expected lag remain configurable separately.

## 2. Baseline decision: from source point to alert

For each finite, non-stale observation, Core derives the Tehran weekday and two-minute slot, then looks up that exact series/weekday/slot in BaselineStore.

A Baseline row must be READY. A missing, invalid or insufficient slot cannot create a Baseline anomaly. HARD and DRIFT also ignore an explicitly non-READY slot.

The Core loader validates readiness, not just the text label:
- The production baseline builder's minimum READY count is **7 historical observations** for the matching weekday/slot. Core and the builder now read this from the same `config/baseline.json` contract; it is not a separately hard-coded Core threshold. The Core loader reads this contract when the Baseline module is loaded; after changing `config/baseline.json`, restart Core so its in-memory readiness threshold is refreshed, then regenerate/revalidate Baselines with the same setting.
- A row labelled READY with a missing count or count below 7 is downgraded to INSUFFICIENT.
- Legacy rows without a status column are inferred as READY only when count is at least 7; otherwise they are INSUFFICIENT.
- Unknown status labels and malformed statistics are rejected rather than treated as READY.
- Source diagnostics include inferred-status, downgraded-status and insufficient-row counts. Detection details expose the minimum count and the reason a row was downgraded.


The detector set is:

| Detector | Calculation | Important SKIP condition |
|---|---|---|
| L1 Percent | Deviation from the matching slot median as a percentage of the absolute median | Median is zero or numeric input is invalid |
| L2 Robust Z | Absolute residual divided by mad_scale × MAD | MAD or robust scale is unusable |
| L3 Quantile | Value outside configured low_field / high_field, default P10/P90 | Quantile is missing, invalid or inverted |
| L4 IQR | Optional Tukey-style lower/upper fence | Disabled by default; IQR is missing or non-positive |

A SKIP is not a NORMAL vote. Core requires at least min_methods_agree evaluable detectors before a point can be treated as NORMAL or anomalous.

### Directional consensus

Detector votes are grouped by direction, not merely counted as anomaly votes:

- The configured number of detectors must support the same direction.
- HIGH and LOW votes are never added together to manufacture agreement.
- Equal opposing HIGH/LOW counts produce INCONCLUSIVE_MIXED and cannot open a Baseline anomaly alert.
- Where one direction has sufficient majority, the alert records agreeing detector IDs and opposing detector IDs separately.
- A skipped detector is reported as skipped, not as a normal vote.

The warning_when policy supports min_agree or any_agree, but there must still be enough evaluable methods. The critical_when policy supports all_agree or min_agree. Under all_agree, **every enabled detector must return a HIGH/LOW vote in the selected direction**. A detector that returns OK, SKIP, an opposing direction or an invalid/unknown status blocks Critical eligibility. In particular, SKIP is not removed from the denominator: two agreeing detectors plus one skipped enabled detector are not unanimous.

The policy layer returns a WARNING candidate and a separate critical_eligible decision. It does not directly issue CRITICAL.

### Baseline escalation and recovery

- WARNING opens after warn_after_hits consecutive anomalous observations in the same direction.
- CRITICAL requires all three applicable conditions: detector-policy Critical eligibility, critical_after_hits consecutive same-direction observations, and any enabled Multi-window confirmation.
- An INCONCLUSIVE or INSUFFICIENT observation breaks the consecutive-anomaly streak. It does not count as recovery and does not resolve an existing alert.
- A consensus-supported reversal from HIGH to LOW (or LOW to HIGH) resolves the previous directional Baseline alert with reason direction_reversed, resets the streak to 1 for the new direction, and prevents contradictory HIGH and LOW alerts remaining OPEN together.
- Only a sufficiently supported NORMAL observation advances resolve_after_ok_hits. The alert resolves after that many consecutive valid in-band observations.

This separation prevents a one-off detector agreement from bypassing the configured persistence requirement. It also prevents two anomaly observations separated by an inconclusive point from being counted as consecutive.

## 3. Multi-window Critical confirmation

The current global gate is enabled with the following configuration:

| Parameter | Current value |
|---|---:|
| Short window | 2 accepted source observations |
| Long window | 6 accepted source observations |
| Minimum short-window breaches | 2 |
| Minimum long-window breaches | 3 |
| Apply to severity | Critical |
| Apply to directions | All supported sample-based directions unless overridden |

The supported directions are **SPIKE_UP**, **SPIKE_DOWN**, **FLATLINE**, **HIGH**, **LOW**, **MIXED**, **DRIFT_UP** and **DRIFT_DOWN**. The configuration validator and dashboard do not offer directions that the gate does not actually evaluate.

Every window requires enough actual observations to fill both the short and long windows. A repeated worker poll is not a new source observation. A source timestamp can be recorded only once; if a detector evaluates the same timestamp after a direction was initially seeded as False, it may promote that timestamp to True but cannot append another slot. Per-series short_slots and long_slots are restored using that series' effective override, not the global window length.

Observation eligibility is family-specific:

- **Operational SPIKE/FLATLINE:** every accepted finite source point seeds the operational directions as non-breaches. Actual point-change/flatline signals promote their same-timestamp direction to a breach, including during their warning warm-up period.
- **Baseline HIGH/LOW/MIXED:** the pipeline seeds these directions only after the slot is READY and the detector policy produces either a supported NORMAL result or a same-direction warning consensus. A NORMAL result contributes False to all enabled Baseline directions. A directional anomaly also contributes False to all Baseline directions, then promotes the selected direction to True only when detector consensus is eligible for Critical. A point labelled INSUFFICIENT, NO_DETECTORS, INCONCLUSIVE_* or DISABLED contributes no Baseline window observation at all. In particular, a skipped or opposing detector vote is not silently interpreted as a normal vote.
- **DRIFT_UP/DRIFT_DOWN:** the Worker contributes an observation only if Drift actually evaluated a finite point against a READY weekday/slot Baseline and valid robust scale. Valid non-signalling observations contribute False; raw EWMA/CUSUM signals promote the direction to True even while its warning warm-up is pending. If method=both produces opposite EWMA and CUSUM directions on the same point, that point is conflicting evidence and contributes no window vote.
- **MISSING:** excluded. It is based on elapsed age, missed source slots, expected publication lag and never-seen grace. Polling during a silence is not an independent source observation.
- **HARD ZERO / HARD CLIP:** excluded. They are absolute guards, intentionally not demoted by this sample-count gate.

The same source timestamp cannot be appended twice. For a Baseline point that meets warning consensus but not Critical consensus, the point occupies the supported Baseline window as a non-breach for Critical confirmation; weak or opposing votes therefore cannot build a Critical window. A Baseline INCONCLUSIVE/INSUFFICIENT point is different: because there is no supported directional or normal decision, it does not fill the Baseline window.

The alert payload shows short and long hit counts, accepted-observation counts, window lengths, full-window readiness and final confirmation state. The explanation distinguishes detector-consensus blockers, consecutive-hit warm-up and Multi-window blockers; it never reports Multi-window as passed when its counters are not confirmed. A demoted Critical candidate remains WARNING (or the configured lower severity) and states exactly which gate is still pending.

Multi-window checkpoint payloads use history_schema_version=2. Older checkpoints contained only alert events, not every source observation; their sparse history is discarded during upgrade so it cannot immediately confirm Critical. The last-timestamp cursors are retained to keep at-least-once bus retries from being counted twice. New windows are filled only by fresh, eligible observations.

## 4. Operational rules

### SPIKE / point-change

Core compares adjacent source points only. The maximum accepted comparison gap is:

    interval_seconds × max_comparison_gap_slots

For a non-zero previous value:

    percent_change = (current - previous) / abs(previous) × 100

For a previous value within zero_epsilon, percentage change is mathematically unstable. Core uses the separate zero-transition path instead.

WARNING requires a same-direction streak of warn_after_hits. CRITICAL can occur by either:

1. critical_after_hits consecutive same-direction hits; or
2. an absolute percentage movement at or above critical_pct.

The validator requires critical_pct to be no lower than both warning magnitude thresholds. The dashboard labels this value as the immediate magnitude threshold so it is not mistaken for the consecutive-hit requirement.

alert_zero_transition=true creates a SPIKE for zero/non-zero transitions. zero_transition_critical is a separate opt-in and defaults to false. A zero transition is WARNING by default unless a configured Critical condition is met.

The evidence records the exact Critical trigger: consecutive hits, configured magnitude threshold or an explicitly enabled zero-transition override. If none is met, the alert remains WARNING and states that Critical was not triggered.

Recovery requires consecutive comparable in-band observations according to resolve_after_ok_hits. The alert may remain OPEN during that recovery window, but the first in-band point immediately breaks the anomaly hit streak; a later spike starts a new streak rather than being added to the pre-recovery hits. A direction reversal and a comparison gap have separate reason codes. Duplicate/out-of-order points never resolve an alert.

### MISSING / source silence

The active source lag is resolved from ops_monitor.expected_lag_seconds globally or ops_monitor.series_overrides.SERIES_ID.expected_lag_seconds per series. If Core has no override, the monitored-series catalog uses the Collector schedule, then the Core default. missing_data.lag_slack_seconds is added as a separate allowance.

The duplicate nested missing_data.expected_lag_seconds field is not the active source of source lag and has been removed from the current config. Do not use it for new configuration.

    effective_age = max(0, now - last_point_ts - expected_lag_seconds - lag_slack_seconds)
    missed_slots  = floor(effective_age / interval_seconds)

- WARNING begins when missed_slots reaches warn_after_missed_slots.
- CRITICAL begins when missed_slots reaches critical_after_missed_slots.

For a series that has never delivered a point, never_seen_warn_after_seconds and never_seen_critical_after_seconds are measured from the time Core began monitoring that series. The first newly accepted source point resolves an open MISSING alert.

### FLATLINE

FLATLINE is disabled by default. When enabled, it checks exact equality with the previous value on adjacent source samples. Warning and Critical use warn_after_hits and critical_after_hits. Enable it only for metrics where a constant value is operationally abnormal; quiet counters and sessions may legitimately remain unchanged.

## 5. HARD rules

HARD uses the same matching weekday/slot Baseline and requires a READY slot.

- HARD ZERO requires the historical median to be at least min_median. An observation is near-zero when abs(value) is no greater than max(abs_epsilon, relative_to_median × abs(median)).
- HARD CLIP selects the first usable positive historical reference in this order: max, then P90, then median fallback. It derives the ceiling using max_multiplier (the median fallback uses the wider multiplier-plus-one factor).

The evidence includes observed value, historical reference, derived threshold, Baseline status and historical sample count. HARD rules are intentionally not demoted by Multi-window. Keep them enabled only for metrics whose semantics make the absolute condition meaningful.

## 6. DRIFT

DRIFT detects gradual shifts against the same READY weekday/slot median. It computes:

    residual = live_value - slot_median

The robust scale is based on MAD with a configured median-relative floor. EWMA compares its normalized score against z_threshold; CUSUM compares its accumulated normalized score against cusum_h.

When method=both, the alert records the exact engine that triggered and the threshold belonging to that engine. A CUSUM alert must not be described using the EWMA Z threshold. Warning and Critical use warn_after_hits and critical_after_hits; Multi-window can further withhold Critical. Shadow-mode signals are informational and do not page.

## 7. What the alert card explains

Each Core alert card has an expandable Investigation evidence section. It displays:

- Rule family, series, panel/axis context and trigger reason.
- Observed and previous values, percentage deviation, applied threshold and distance beyond threshold.
- Historical slot median, Baseline status and historical sample count.
- For Baseline alerts: each detector status, score, reason and evidence; same-direction votes; opposing votes; and skipped methods.
- Warning/Critical hit requirements and the exact reason Critical fired, or why it was withheld.
- Multi-window short/long hit counts, required slots, readiness and confirmation state.
- Raw structured JSON for deeper investigation and audit.

The detailed evidence is persisted with the alert. It is not reconstructed from the dashboard current config.

Baseline retry/idempotency uses the per-series detector state and the DetectionStore timestamp. The pipeline persists the rule-aware AlertStore transition first, then writes the matching Detection row with the **final** post-hysteresis/post-Multi-window severity and the complete alert detail. The Detection detail carries a version-4 completion marker, the exact Baseline streak/direction/recovery state after that point, and a compact Multi-window snapshot for that series only. If the AlertStore transition fails, no Detection timestamp is written, so the same source timestamp remains retryable. If Detection persistence fails after the AlertStore transition succeeded, the point is still not marked complete; retry touches the same rule-aware alert fingerprint and then persists the Detection row. Webhook delivery begins only after both durable writes succeed. After a crash between Detection commit and the Worker checkpoint, replay of that exact bus timestamp restores the recorded Baseline and per-series Multi-window snapshots without counting the point twice or losing its Critical-window breach. Incomplete older Detection rows (including earlier completion-marker versions without both snapshots) remain retryable and are upgraded in place. Detection write errors and alert/decision persistence errors are retryable, not silently acknowledged.


## 8. Saving, hot reload and restart boundaries

The dashboard editor reads the current config and submits the revision it loaded. The API validates the complete merged document, rejects stale revisions (HTTP 409), writes a backup and atomically replaces config/core.json. The API parses and hashes the same open-file snapshot, so the revision shown by the page identifies the exact document that was validated. The API also resolves the expected Ops/HARD/DRIFT/Multi-window values by instantiating the same Core engine classes; the page compares each expected snapshot with the live Worker snapshot separately. The aggregate “all engines applied” badge is green only when the Core heartbeat/revision and every reported engine snapshot agree.

Operational, Baseline, HARD, DRIFT and Multi-window rule settings are hot-reloaded by the running Core on its next poll cycle. The Core Config page distinguishes saved disk values from the effective values reported by the running Core. A stopped Core cannot hot-reload; start it before expecting a runtime revision match.

Changes to construction-time resources require a Core restart:

- bus.sqlite_path
- bus.table
- stores.detections_sqlite
- stores.alerts_sqlite

The Baseline time grid remains fixed to two-minute slots, Asia/Tehran and Saturday-first weekdays. Changing these independently would desynchronize live observations from historical Baseline keys.

## 9. Accuracy limits and operating discipline

These are deterministic statistical/rule-based detectors; they cannot infer business meaning automatically. High precision still depends on:

- Correct series ID to Grafana panel/axis mapping and correct metric units.
- A representative historical Baseline with enough READY samples.
- Accurate per-series source cadence and publication lag.
- Thresholds calibrated to each metric normal volatility and known incidents.
- Reviewing false positives and false negatives before changing thresholds across many series.

An accurately explained alert is not automatically a true incident. Validate changes against recorded periods and known incidents before relaxing thresholds broadly.

## 10. Critical escalation state and configuration UI

Every Baseline alert now stores two separate layers of Critical eligibility:

- `critical_eligible` / `critical_blockers`: whether the enabled detector votes satisfy the configured `critical_when` rule.
- `critical_escalation_state` / `critical_escalation_blockers`: whether the complete escalation path is finished after adding the consecutive-hit and Multi-window gates.

Typical escalation states are `blocked_by_detector_consensus`, `waiting_for_consecutive_hits`, `waiting_for_multi_window`, `waiting_for_consecutive_hits_and_multi_window`, and `critical`. The alert detail also preserves every Detector's status, score, reason and evidence, along with the exact READY count and the minimum samples required for that slot.

The Core Config Series workspace uses the same per-field precedence as the Resolver. It shows field provenance, the values on disk, the latest values reported by Core, and each engine's runtime-match state. The global and per-series Multi-window selectors expose only sample-based directions: SPIKE_UP, SPIKE_DOWN, FLATLINE, HIGH, LOW, MIXED, DRIFT_UP and DRIFT_DOWN. MISSING is governed by age/lag thresholds; HARD ZERO/CLIP bypass sample confirmation as absolute guards. A newly discovered Collector series must be registered before it can run Baseline; the **Inherit all global Baseline defaults** action explicitly creates that series entry while leaving detector/policy fields inherited. The Series overview summarizes configured/active series, custom overrides and Core confirmations.
