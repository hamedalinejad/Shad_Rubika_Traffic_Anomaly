# Phase 0 — Findings, Risks and Gaps

## 1. Executive assessment

The current repository is a feature-rich implementation, but its architecture does not yet enforce one authoritative path from source data to detection result. The most serious correctness risk is that the Core and the dedicated Dashboard can make separate anomaly decisions from different Baseline sources.

The project should not proceed directly to a broad code rewrite. First freeze the contracts for time, raw point, registry, storage, Baseline publication and rule evaluation. Then simplify in small reversible changes.

## 2. Findings register

### F-001 — Dashboard independently computes anomaly decisions
**P0 · confirmed**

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
**P0 · confirmed**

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
**P0 · confirmed**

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
**P0 · confirmed**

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
**P0 · confirmed**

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
**P1 · confirmed**

**Evidence**
`TrafficPoint` includes `original_timestamp_ms` and `snapped`; PointBus table and SQL persist only timestamp, value, source and collected_at_utc.

**Impact**
After ingestion, Core cannot audit how much a point moved during normalization or reconstruct the original source timestamp.

**Required direction**
Define a versioned RawPoint contract and persist original timestamp, normalized timestamp, snap offset/flag, source/query identity and collection timestamp. Do not silently coerce or convert units.

### F-007 — Bus DB path is duplicated across Collector and Core
**P1 · confirmed duplication; currently aligned**

**Evidence**
`config/collector.json:bus.sqlite_path` and `config/core.json:bus.sqlite_path` both currently equal `data/bus/points.sqlite`.

**Impact**
The present snapshot is aligned, but the two process configs can diverge and create a split queue with no obvious failure.

**Required direction**
One canonical Bus storage setting, consumed by both processes. Add startup diagnostics that report the resolved absolute path and table mapping.

### F-008 — Series registry is duplicated
**P1 · confirmed duplication; current values aligned**

**Evidence**
40 Collector series definitions (28 enabled), 28 History panel files/catalog rows, 28 Core series, 28 Baseline mappings. All active IDs match in this snapshot.

**Impact**
Adding/renaming a series requires coordinated edits to multiple files and query metadata. Count equality is not a future consistency guarantee.

**Required direction**
One canonical Series Registry. Other components derive or validate their view from it. Keep query definition separate from series identity metadata.

### F-009 — Baseline value_policy is not honored by the inspected statistics path
**P1 · confirmed in inspected calculation**

**Evidence**
`src.config` loads `ROUND_STATS_TO_INT` and `PERCENTILE_METHOD`; `src.baseline._group_stats` rounds values and calls `np.percentile(..., method="linear")` directly.

**Impact**
Changing the config can appear successful while having no effect on generated statistics.

**Required direction**
Either wire the options into calculation and test each supported value, or remove the ineffective options from config/UI. Never leave decorative settings.

### F-010 — Historical storage contract differs between producer and Dashboard reader
**P1 · confirmed**

**Evidence**
Automatic Creator creates per-panel raw/historical/baseline folders through PanelContext. Dashboard historical helper searches flat root-level filenames.

**Impact**
Dashboard may show no historical reference or an older root-level file even when fresh per-panel data exists.

**Required direction**
One HistoricalStore API keyed by series_id; no filesystem path discovery duplicated in UI services.

### F-011 — Launcher points at Baseline Creator, not Core
**P1 · confirmed**

**Evidence**
`scripts/run_core.bat` ends with `"%PY%" main.py`. Root `main.py` identifies itself as Baseline Creator and shows the baseline workflow menu. Actual Core entrypoint is `run_core.py`.

**Impact**
An operator following the script name can start the wrong application instead of the Core worker.

**Required direction**
Correct launcher mapping during a dedicated implementation change and add a smoke test asserting the intended entrypoint. Do not change it in Phase 0.

### F-012 — Table-name validation differs between Collector and Core
**P2 · confirmed**

**Evidence**
Collector PointBus regex requires an initial letter/underscore; Core catalog regex accepts any alphanumeric/underscore first character.

**Impact**
A table name can pass Core-side validation but fail when Collector constructs the bus.

**Required direction**
One shared identifier validator and one contract test.

### F-013 — Dynamic globals-based Dashboard service injection
**P2 · confirmed**

**Evidence**
`dashboard_api.shad_rubika.read_shad_rubika_dashboard` and historical helpers update module globals from a service namespace; `server.py` provides compatibility wrappers.

**Impact**
Hidden dependencies, cross-request/module state leakage risk, harder tests and unclear dependency boundaries.

**Required direction**
Explicit typed service context passed to functions. Refactor after behavior tests exist.

### F-014 — CI is failing on the audited main commit; root cause unresolved
**P0 · unresolved**

**Evidence**
- Python tests run 41224232247: failure on commit `bc1bfb6...`.
- Dashboard checks run 41224232128: failure on the same commit.
- Workflow definitions require pytest, npm lint and npm build.
- GitHub job-log download returned NOT_FOUND in this audit environment.

**Impact**
The repository has no verified green CI baseline for the current snapshot. A later implementation cannot safely use “CI passed before changes” as its regression reference.

**Required direction**
Deferred by owner: when CI is picked up, retrieve logs through GitHub Actions UI or rerun both workflows in an authorized environment and record exact failing step/error. Do not disable workflows or weaken tests to obtain green status.

### F-015 — Broad Baseline exceptions can be acknowledged without a Baseline result
**P0 · confirmed behavior; intended policy needs decision**

**Evidence**
- `core/worker.py` re-raises `BaselinePersistenceError` and `BaselineDecisionError`.
- Other exceptions from `process_point` are caught, counted as `baseline_errors`, and processing continues to state checkpoint and Bus acknowledgement.
- The same Worker catches HARD and DRIFT exceptions separately and continues.

**Impact**
A programming/schema/runtime error in a required Baseline rule can result in the point being acknowledged even though that rule did not produce a durable terminal result. This is different from an explicit SKIPPED result and can create silent false negatives.

**Required direction**
Define rule criticality and typed outcomes. A required rule ERROR must retry or be durably quarantined; optional/disabled rules must emit SKIPPED with reason. Never infer successful evaluation from the absence of an uncaught exception.

### F-016 — Adaptive Builder readiness conflicts with Core's fixed readiness threshold
**P0 · confirmed**

**Evidence**
- `src/baseline_creator.py` lowers `builder.min_samples` when no READY slots exist; the adaptive value can be 1 or 2.
- It records `min_samples_used` in its report.
- `core/baseline_store.py` independently applies module-level `MIN_BASELINE_READY_SAMPLES`, normally 7, and downgrades READY rows below that count.
- Core does not load the per-build `min_samples_used` from an immutable manifest.

**Impact**
The Creator can report successful READY rows that Core downgrades to INSUFFICIENT. The generated Baseline may appear healthy in the Builder report while being unusable for live detection.

**Required direction**
Do not silently lower the sample requirement. Either retain a single conservative minimum or publish a versioned Baseline Manifest and make Core validate against the exact effective policy attached to that version. The policy must be visible in Dashboard.

### F-017 — Baseline CSV and Parquet are not published as one atomic version
**P0 · confirmed**

**Evidence**
- `src.baseline.BaselineBuilder.save` writes temporary siblings then replaces CSV, Parquet and report sequentially.
- Core BaselineStore prefers Parquet.
- SHAD Dashboard independently reads CSV.

**Impact**
A crash between replacements can leave Core and Dashboard reading different generations. This is an additional concrete cause of decision disagreement beyond the duplicated detection code.

**Required direction**
Write immutable version directories, validate every artifact and checksum, then atomically switch a single active-version pointer. All readers must resolve the same version.

### F-018 — Dashboard series lookup can fall back to unrelated table rows
**P1 · confirmed**

**Evidence**
`_fetch_shad_point_rows` tries exact series ID, then LIKE, then selects the newest rows from the entire table (`table_latest`). The response builder labels prepared records with the SHAD series ID when row series_id is empty.

**Impact**
If the table is shared and the target series is missing, another series can be displayed as SHAD traffic. This is a data-integrity defect, not just a display issue.

**Required direction**
Remove table-wide fallback. A series-specific endpoint must return explicit missing-series/no-data state when no exact or explicitly configured alias matches.

### F-019 — Dashboard replaces invalid traffic values with zero
**P1 · confirmed**

**Evidence**
In `_read_shad_rubika_dashboard_impl`, failed numeric conversion assigns `0.0` before building the point response.

**Impact**
Malformed data becomes a plausible zero-traffic observation and may appear as a low anomaly or valid baseline comparison.

**Required direction**
Preserve invalidity, expose a data-quality status and exclude invalid values from rule evaluation. Never coerce unknown to zero.

### F-020 — Dashboard detector mirror omits Core semantics
**P0 · confirmed**

**Evidence**
- Core registry includes L1–L4; Dashboard mirror calculates only L1–L3.
- Core policy handles same-direction consensus, all-agree behavior, SKIP denominator, opposing votes and critical eligibility.
- Dashboard mirror counts flagged detectors and applies a simplified threshold; it does not execute Core's stateful consecutive-hit/recovery/multi-window gates.

**Impact**
Even with identical CSV data and numeric thresholds, Dashboard labels cannot be assumed equal to Core results. Existing dashboard unit tests prove the mirror's own behavior, not parity with the Core pipeline.

**Required direction**
Delete dashboard-side detection. Display Core evaluation/alert records only.

### F-021 — Time normalization snaps beyond its configured warning tolerance
**P1 · confirmed code behavior; threshold intent needs approval**

**Evidence**
`collector.time_normalize.normalize_timestamp_ms` accepts `max_snap_sec` but does not branch on it; it always returns the nearest candidate. Caller logs a warning when offset reaches `snap_event_min_offset_sec`, but still publishes the snapped point.

**Impact**
A point far from the intended grid can be shifted into another slot/time and become an idempotency key, changing freshness and Baseline matching.

**Required direction**
Define explicit off-grid policy: reject/quarantine, retain unsnapped, or accept with quality flag. The maximum snap tolerance must be enforced, not merely documented.

### F-022 — First-write-wins can freeze revised Grafana samples
**P1 · confirmed behavior; source revision policy unknown**

**Evidence**
PointBus unique key is `(series_id, timestamp_ms)`; duplicate timestamp with a different value leaves the first value authoritative and reports a conflict.

**Impact**
If Grafana legitimately revises a recent sample after first collection, Core continues using the stale first value. Conversely, replacing it silently could invalidate already-evaluated decisions.

**Required direction**
Confirm source correction behavior. Choose an explicit immutable-sample or revisioned-sample contract. If revisions are supported, preserve revision history and re-evaluation semantics; never overwrite silently.

### F-023 — Core completion is split across multiple SQLite stores
**P1 · confirmed architecture**

**Evidence**
Bus queue, DetectionStore and AlertStore use separate SQLite files. The worker persists state/detections/alerts and acknowledges Bus rows in later transactions. A process crash can occur between these commits.

**Impact**
The implementation relies on idempotency markers and recovery logic rather than one atomic commit. This is complex and must be carried forward deliberately or simplified.

**Required direction**
For the target minimal engine, use a durable evaluation ledger with unique `(point_id, rule_id, rule_version)` and commit the evaluation plus rule-state/alert transition in one database transaction where possible. Bus acknowledgement follows durable completion.

### F-024 — CI runs on documentation-only commits and remains red
**P1 · confirmed trigger; failure root cause unresolved**

**Evidence**
- Python workflow triggers on push to every branch and has no path filter.
- Dashboard workflow triggers on every push to main and has no path filter.
- Latest run IDs on `bdfb770...`: Python 41245400716 and Dashboard 41245400690; both failed.
- Job logs returned GitHub BlobNotFound/404; step-level failure details remain unavailable.

**Impact**
Documentation changes trigger expensive build/test jobs, while a green baseline is still unavailable. This does not itself explain the failures.

**Required direction**
After retrieving exact failure logs, consider path filters for docs-only changes without weakening required checks for code/config changes. Preserve a full CI run before implementation.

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
- [x] Deep review of queue acknowledgement, retry/quarantine, Baseline publication, readiness and Dashboard parity completed (see PHASE_0_DEEP_TECHNICAL_REVIEW.md).
- [ ] CI failures root-caused — deferred by owner; not a Phase 0 gate.
- [ ] Raw Grafana timestamps inspected from an authorized live/source export.
- [ ] Production SQLite and Baseline artifact layout inspected read-only.
- [ ] TimeGrid, storage and Baseline publication contracts approved.

**The architecture review is closed. The unchecked operational items (raw Grafana export, read-only SQLite/Baseline inspection, owner approval of the six contracts) remain open and gate implementation of time, readiness, Baseline and queue changes. CI is excluded by owner decision.** This document is the current audit result, not a claim that the implementation is ready to be changed blindly.


---

## 6. Owner-confirmed TimeGrid correction — final Phase 0 disposition

The earlier F-021 / time-grid discussion was based on a repository assumption that the owner has now explicitly corrected. The owner's production behavior statement is authoritative for the target contract:

- Actual sample labels: `:01:00, :03:00, :05:00, :07:00, ...` (every 120 seconds, odd minute, second zero).
- At wall-clock `:10`, Grafana's latest point is `:05`.
- At wall-clock `:12`, Grafana's latest point is `:07`.
- Therefore the structural source publication lag is 300 seconds. A few additional seconds may be needed for the collector to fetch/extract the point.
- This is a known, previously tested production behavior. The project has successfully collected data before; the current mission is to bring Core/Dashboard back to the intended scope, not to prove that collection can work from scratch.

### F-025 — Collector's timestamp phase is wrong for the confirmed source contract

**P0 · confirmed mismatch between current code/tests and owner-confirmed production behavior**

**Evidence in current main**
- `collector/time_normalize.py`: `DEFAULT_PHASE_SEC = 70`, which represents an epoch phase of 70 seconds and is documented as :01:10/:03:10.
- `config/collector.json`: `time_grid.phase_sec = 70`.
- `tests/test_collector_freshness.py`: asserts the production sample `1783197070000` is :01:10 and asserts default phase 70.
- `collector.runner._collect_series_once`: normalizes the extracted source timestamp before computing lag and writing the bus point.
- `core.features.features_from_timestamp_ms` and `src.prepare_historical.stage3_build_time_features` derive two-minute slots from local hour/minute but do not validate that source minute is odd and seconds are zero.

**Impact**
The current test suite makes the wrong :01:10 assumption look correct. A point on the actual :01:00 grid can be shifted by 10 seconds to the :01:10 grid; this changes the timestamp used for freshness, identity and downstream processing. It can also conceal off-grid source data instead of exposing it.

**Required direction**
- Replace the 70-second assumption with the exact odd-minute :00 grid. For current Asia/Tehran epoch alignment this is 60 seconds modulo 120 seconds; confirm with timezone-aware boundary tests rather than string comments.
- Preserve exact raw source timestamp. For canonical samples, normalized/grid timestamp must equal source timestamp; no 10-second or five-minute adjustment.
- Validate odd-minute + second=0 (+ millisecond=0 where source precision supports it). Reject or explicitly mark off-grid samples; never silently snap them.
- Update Core and historical slot validation to enforce the same grid.
- Replace tests that encode :01:10 with fixtures for :01:00, :03:00 and boundary cases.

### F-026 — Collector polling phase is conflated with sample phase

**P0 · confirmed inconsistency with owner examples**

**Evidence in current main**
- `collector.schedule.SeriesSchedule` defaults to `phase_minute_mod=1` (odd minute).
- SHAD/RUBIKA series config sets `phase_minute_mod=1` and `collect_delay_seconds=22`.
- The confirmed examples show a point labelled :07 is available around wall-clock :12 (even minute + 300 seconds), so the collector must schedule around the *availability boundary*, not the source sample's odd-minute phase.

**Impact**
Polling on the odd-minute phase can run at the wrong point in the publication cycle, produce repeated reads of the previous point, and spend retries against a sample that is not yet expected to be visible.

**Required direction**
- Model source sample cadence and expected availability cadence as separate concepts.
- For this source, poll shortly after the even-minute availability boundary corresponding to the preceding odd-minute sample, with a small configurable delay and jitter tolerance.
- Calculate freshness from raw sample timestamp and actual collection time; expected lag is 300 seconds plus observed retrieval delay.
- Add fake-clock tests proving examples: at 00:10 latest expected source point is 00:05; at 00:12 latest expected source point is 00:07; a fetch a few seconds after :12 is acceptable and must not shift the source timestamp.

### F-027 — Source timestamp, collection time and lag need separate persisted semantics

**P1 · confirmed design gap**

**Evidence**
- Current collector computes lag from `norm.normalized_ms`, not the untouched source timestamp.
- `TrafficPoint` receives `original_timestamp_ms` only when a snap occurred; canonical raw timestamp provenance is not uniformly persisted as a first-class field.
- The owner explicitly distinguishes a stable source sample label from a few seconds of retrieval delay.

**Impact**
A timestamp adjustment can contaminate freshness and point identity. Operators cannot reliably distinguish Grafana's five-minute publication lag from the collector's own polling/network delay.

**Required direction**
Persist source timestamp unchanged and collected_at_utc independently. Derive source_lag_seconds from those two values. Track request/extraction duration separately if needed. Never apply the five-minute lag as a timestamp correction.

### Phase 0 closure and CI disposition

The owner explicitly asked that the existing CI failures be set aside for this redesign. F-014 and F-024 remain historical observations (the failure root cause was not diagnosed), but CI is **deferred and is not a Phase 0 exit gate**. Do not spend this phase attempting to repair workflows.

The owner also confirmed that the project previously collected data and had been tested. Treat this as owner-confirmed operational history; this audit did not independently inspect production Grafana exports or live SQLite contents. The current Phase 0 objective is to freeze the correct behavior and identify the contradictions in code/tests before controlled implementation.

**Final Phase 0 status:** architecture and scope discovery complete; implementation remains untouched. The first implementation priority is to repair the time contract and deterministic tests before relying on freshness, scheduling or baseline slot matching.
