# Phase 0 — Findings, Risks and Gaps

## 1. Executive assessment

The current repository is a feature-rich implementation, but its architecture does not yet enforce one authoritative path from source data to detection result. The most serious correctness risk is that the Core and the dedicated Dashboard can make separate anomaly decisions from different Baseline sources.

The project should not proceed directly to a broad code rewrite. First freeze the contracts for time, raw point, registry, storage, Baseline publication and rule evaluation. Then simplify in small reversible changes.

## 2. Findings register

### F-001 — Dashboard independently computes anomaly decisions
<badge> P0 · confirmed </badge>

**Evidence**
- `web-dashboard/dashboard_api/shad_rubika.py:26` defines `_live_detection`.
- `_read_shad_rubika_dashboard_impl` at approximately lines 220–294 loads a Baseline CSV and calls `_live_detection` for each live point.
- Core separately evaluates through `core.pipeline.process_point`, detectors and policy.

**Impact**
- Dashboard may display an anomaly that Core did not persist.
- Dashboard logic can drift from Core when thresholds, enabled detectors, policy, hysteresis or detector semantics change.
- Persisted Core alerts and dashboard-generated labels can disagree.

**Required direction**
Core is the sole evaluation authority. Dashboard must render Core Evaluation Records and may not calculate anomaly labels.

### F-002 — Time Grid has three incompatible interpretations
<badge> P0 · confirmed </badge>

**Evidence**
- `config/collector.json`: 120-second slot, phase_sec=70; main series phase_minute_mod=1.
- `collector/time_normalize.py`: epoch grid phase 70 seconds.
- `collector/schedule.py`: odd-minute scheduling, no seconds phase in its grid key.
- `core/features.py`: slot index from hour/minute only.
- `history_collector/config.json`: sample historical range uses :01/:59 values with seconds zero.
- `dashboard_api.historical`: separate odd/even minute fallback.

**Impact**
A timestamp can be snapped to a different sample time while all downstream systems silently assign it to the same minute bucket. Incorrect weekday/slot grouping contaminates Baseline and increases false positives/negatives.

**Required direction**
Define one explicit TimeGrid contract: timezone, epoch/wall-clock anchor, interval, phase, allowed snap tolerance, slot-index formula, weekday convention, and behavior for off-grid points. Verify with raw source timestamps before changing code.

### F-003 — Dashboard Baseline source differs from Core BaselineStore
<badge> P0 · confirmed </badge>

**Evidence**
- Core loads per-panel Baseline through `core.baseline_store.BaselineStore`, using root + panel_map + discovery + legacy paths.
- SHAD Dashboard uses `_load_baseline_csv()` and local min-sample logic.
- Historical Dashboard searches flat root-level files.
- Automatic Creator writes per-panel directories via `PanelContext`.

**Impact**
Dashboard and Core may read different versions, different formats or no Baseline at all. The same sample may receive different readiness/decision.

**Required direction**
One versioned Baseline Store and one metadata contract; Dashboard reads Core's published metadata/results only.

### F-004 — Readiness threshold is an import-time global
<badge> P0 · confirmed </badge>

**Evidence**
- `src/config.py` reads `baseline.json` into module constants.
- `core/baseline_store.py` reads the same file into `MIN_BASELINE_READY_SAMPLES` at import.
- Worker watches Baseline data file signatures and hot reloads `core.json`; it does not watch `baseline.json` itself.
- Dashboard has another local min-sample read with fallback 7.

**Impact**
A config change may be active in the Builder but stale in a running Core or Dashboard. Readiness may differ by process.

**Required direction**
Persist effective readiness policy in the Baseline version Manifest; Core evaluates using the policy attached to the exact active Baseline version.

### F-005 — Baseline Creator may lower minimum samples but artifact contract does not prove effective value
<badge> P0/P1 · requires code-path completion </badge>

**Evidence**
- `config/baseline_creator.json` explicitly says minimum samples may be lowered for short history.
- `src/baseline.py` receives `min_samples` in Builder constructor.
- The inspected BaselineStore uses a global minimum at runtime.
- No immutable version Manifest was established in the inspected publish/read contract.

**Impact**
A Builder may publish a READY row using a different minimum than the Core uses to accept it.

**Required direction**
Persist effective `min_samples_ready`, window, timezone, Grid, input coverage, builder version, build timestamp, schema version and checksums in a Baseline Manifest.

### F-006 — TrafficPoint provenance is lost at Bus persistence boundary
<badge>P1 · confirmed</badge>

**Evidence**
`TrafficPoint` includes `original_timestamp_ms` and `snapped`; PointBus table and SQL persist only timestamp, value, source and collected_at_utc.

**Impact**
After ingestion, Core cannot audit how much a point moved during normalization or reconstruct the original source timestamp.

**Required direction**
Define a versioned RawPoint contract and persist original timestamp, normalized timestamp, snap offset/flag, source/query identity and collection timestamp. Do not silently coerce or convert units.

### F-007 — Bus DB path is duplicated across Collector and Core
<badge>P1 · confirmed duplication; currently aligned</badge>

**Evidence**
`config/collector.json:bus.sqlite_path` and `config/core.json:bus.sqlite_path` both currently equal `data/bus/points.sqlite`.

**Impact**
The present snapshot is aligned, but the two process configs can diverge and create a split queue with no obvious failure.

**Required direction**
One canonical Bus storage setting, consumed by both processes. Add startup diagnostics that report the resolved absolute path and table mapping.

### F-008 — Series registry is duplicated
<badge>P1 · confirmed duplication; current values aligned</badge>

**Evidence**
40 Collector series definitions (28 enabled), 28 History panel files/catalog rows, 28 Core series, 28 Baseline mappings. All active IDs match in this snapshot.

**Impact**
Adding/renaming a series requires coordinated edits to multiple files and query metadata. Count equality is not a future consistency guarantee.

**Required direction**
One canonical Series Registry. Other components derive or validate their view from it. Keep query definition separate from series identity metadata.

### F-009 — Baseline value_policy is not honored by the inspected statistics path
<badge>P1 · confirmed in inspected calculation</badge>

**Evidence**
`src.config` loads `ROUND_STATS_TO_INT` and `PERCENTILE_METHOD`; `src.baseline._group_stats` rounds values and calls `np.percentile(..., method="linear")` directly.

**Impact**
Changing the config can appear successful while having no effect on generated statistics.

**Required direction**
Either wire the options into calculation and test each supported value, or remove the ineffective options from config/UI. Never leave decorative settings.

### F-010 — Historical storage contract differs between producer and Dashboard reader
<badge>P1 · confirmed </badge>

**Evidence**
Automatic Creator creates per-panel raw/historical/baseline folders through PanelContext. Dashboard historical helper searches flat root-level filenames.

**Impact**
Dashboard may show no historical reference or an older root-level file even when fresh per-panel data exists.

**Required direction**
One HistoricalStore API keyed by series_id; no filesystem path discovery duplicated in UI services.

### F-011 — Launcher points at Baseline Creator, not Core
<badge>P1 · confirmed</badge>

**Evidence**
`scripts/run_core.bat` ends with `"%PY%" main.py`. Root `main.py` identifies itself as Baseline Creator and shows the baseline workflow menu. Actual Core entrypoint is `run_core.py`.

**Impact**
An operator following the script name can start the wrong application instead of the Core worker.

**Required direction**
Correct launcher mapping during a dedicated implementation change and add a smoke test asserting the intended entrypoint. Do not change it in Phase 0.

### F-012 — Table-name validation differs between Collector and Core
<badge>P2 · confirmed</badge>

**Evidence**
Collector PointBus regex requires an initial letter/underscore; Core catalog regex accepts any alphanumeric/underscore first character.

**Impact**
A table name can pass Core-side validation but fail when Collector constructs the bus.

**Required direction**
One shared identifier validator and one contract test.

### F-013 — Dynamic globals-based Dashboard service injection
<badge>P2 · confirmed</badge>

**Evidence**
`dashboard_api.shad_rubika.read_shad_rubika_dashboard` and historical helpers update module globals from a service namespace; `server.py` provides compatibility wrappers.

**Impact**
Hidden dependencies, cross-request/module state leakage risk, harder tests and unclear dependency boundaries.

**Required direction**
Explicit typed service context passed to functions. Refactor after behavior tests exist.

### F-014 — CI is failing on the audited main commit; root cause unresolved
<badge>P0 · unresolved</badge>

**Evidence**
- Python tests run 41224232247: failure on commit `bc1bfb6...`.
- Dashboard checks run 41224232128: failure on the same commit.
- Workflow definitions require pytest, npm lint and npm build.
- GitHub job-log download returned NOT_FOUND in this audit environment.

**Impact**
The repository has no verified green CI baseline for the current snapshot. A later implementation cannot safely use “CI passed before changes” as its regression reference.

**Required direction**
Before Phase 2, retrieve logs through GitHub Actions UI or rerun both workflows in an authorized environment and record exact failing step/error. Do not disable workflows or weaken tests to obtain green status.

## 3. Additional product-scope observations

The current Core config and UI expose feedback, replay, regression, profiles, shadow decisions, webhook notifications, retention maintenance, taxonomy, drift, multi-window and other operational features. These are real code paths, not merely unused documentation.

The target product discussed for the rebuild is intentionally smaller:
- Live data display and live rules;
- Baseline management and Baseline-based rules;
- Rule enable/disable and parameter configuration;
- Evaluation results and system status.

No ML, prediction, feedback/TP/FP, ACK, ticketing, replay, shadow, regression or automatic feedback tuning should be added to the new target architecture. Removing existing features must be staged and protected by a compatibility/decommission plan; do not delete them as part of Phase 0.

## 4. Contracts that must be frozen before implementation

1. **TimeGrid Contract** — source timezone, phase, interval, anchor, slot calculation, snapping tolerance and DST handling.
2. **RawPoint Contract** — raw value, timestamp, normalized timestamp, provenance, units and schema version.
3. **Series Registry Contract** — stable series ID, enabled state, source/query identity, table mapping and metadata.
4. **Storage Contract** — Bus queue vs history archive, retention, idempotency, recovery and ownership.
5. **Baseline Contract** — input coverage, grouping, stats, minimum samples, readiness, manifest, immutable version and active pointer.
6. **Rule/Evaluation Contract** — LIVE vs BASELINE family, deterministic result, SKIPPED vs NO_MATCH, reason, config revision and audit record.

## 5. Phase 0 exit criteria

- [x] Current main commit and tree SHA pinned.
- [x] Tracked file inventory captured.
- [x] Active series registries reconciled.
- [x] Critical live and historical code paths inspected.
- [x] Dashboard duplicate detection path identified.
- [x] Config and storage paths mapped.
- [x] Known time-contract conflict documented.
- [ ] All remaining critical modules reviewed line-by-line.
- [ ] CI failures root-caused.
- [ ] Raw Grafana timestamps inspected from an authorized live/source export.
- [ ] Production SQLite and Baseline artifact layout inspected read-only.
- [ ] TimeGrid, storage and Baseline publication contracts approved.

**Phase 0 is not fully closed until the unchecked operational verification items are completed.** This document is the current audit result, not a claim that the implementation is ready to be changed blindly.
