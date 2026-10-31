# Phase 0 — Deep Technical Review (Round 2)

## Snapshot

- Repository: hamedalinejad/Shad_Rubika_Traffic_Anomaly
- Branch: main
- Audited HEAD: bdfb770b7b519840ebbc76e62bab9cf00d31b0b9
- Scope: static inspection of Collector → SQLite queue → Core → Baseline Builder/Store → Dashboard; tests and CI metadata inspected, not executed.
- No runtime code/config/database was changed in this review.

## A. Collector ingestion and queue semantics

### A1. Collection timestamp vs normalized source timestamp

In `collector.runner._collect_series_once`:
1. Grafana's last point is extracted.
2. `normalize_timestamp_ms(ts_raw, phase_sec=phase_sec)` snaps source timestamp to the configured epoch phase.
3. Freshness lag is computed from the normalized timestamp.
4. The point is published with normalized timestamp as primary key and original timestamp only when `snapped=True`.

This means freshness is assessed against the snapped time, not the raw source time. The offset is logged only when it crosses `snap_event_min_offset_sec`; the point model carries original timestamp but PointBus schema does not persist it.

**Risk:** a large or incorrect snap can change the calculated age and suppress/advance stale warnings. A snapped timestamp also becomes the idempotency key. The normalizer currently snaps even when offset exceeds max_snap_sec; the docstring says the caller may log a warning, but there is no rejection/quarantine path here. `max_snap_sec` is not enforced as a hard bound.

### A2. Idempotency is based on normalized timestamp

PointBus has UNIQUE(series_id, timestamp_ms). A repeat with same value is treated as duplicate; a repeat with different value retains the first value and reports a conflict. This is a defensible immutable-observation policy only if:
- timestamps are canonical and stable;
- the source cannot legitimately revise a sample after first publication;
- operators can inspect the conflict and know which value was retained.

The collector retries duplicate or stale points. It does not replace a previously stored value. This is important for revised Grafana samples: the system currently chooses first-write-wins, not latest-source-value-wins.

### A3. Queue and consumer transaction boundary

PointBus writes each point in its own SQLite transaction. Core BusConsumer fetches pending rows but does not lease them; it reads rows and later marks them processed in a separate transaction. A process-level writer lock prevents two Core workers from running concurrently, but it is not a transactional claim/lease in the queue.

Core writes alert/detection/state data into other SQLite databases, then marks Bus rows processed after the batch. There is no distributed transaction across Bus DB and Core DB. The implementation compensates with idempotency markers and retry ledgers, but a crash can still occur between any two store commits.

**Required invariant for the target Core:** a point is acknowledged only after all enabled required rules for that point have a durable terminal evaluation record, or it is durably quarantined with an explicit reason. An optional/disabled rule must be represented as intentionally skipped, not silently absent.

### A4. Retry/quarantine

Core catches outer processing exceptions, writes a durable failure ledger, retries up to configured max attempts, then quarantines the row so one poison row cannot block the queue. If writing the failure ledger fails, the row remains pending. This is a useful safety pattern.

However, the policy is not uniformly applied to all evaluation failures: some detector paths catch broad exceptions internally and continue; see section C. That can turn an unexpected error into a successful queue acknowledgement without a terminal result for that rule family.

## B. Time Grid correctness

### B1. Current code has three separate time concepts

- Scheduler: Iran wall-clock minute parity, typically odd minute, plus collection delay.
- Normalizer: Unix epoch modulo 120 seconds, default phase 70 seconds.
- Feature extraction: Iran local weekday + `(hour*60 + minute)//2`; seconds are ignored.

These can all be correct only if the source data is known to have the same fixed phase and the conversion between source time, scheduler time and epoch time is formally proven.

### B2. Slot key discards phase information

The Core slot calculation maps :01:00 and :01:10 to the same slot. It also maps :00:00 and :00:59 to the same two-minute slot. That is acceptable only after a strict Grid validator proves that every point is on the canonical phase. There is no such validation in `features_from_timestamp_ms`.

### B3. Historical preparation can discover a dominant phase

`HistoricalDataPreparer._discover_grid_phase` detects a dominant phase and `fix_time_anomalies` rebuilds timestamps/time columns. This per-panel discovery can produce a phase different from Collector's hard-coded/default 70 seconds. The resulting historical Baseline can therefore use a different timestamp phase than live normalization even if both later collapse to the same slot index.

### B4. No decision yet on actual phase

Repository comments and config describe :01:10/:03:10. The project conversation/history also contains an operational expectation of :01/:03 with seconds zero. Do not resolve this conflict by choosing either prose statement. Required evidence is a raw export of source timestamps, before any snap/transform, with timezone and precision retained.

**Update:** The owner has since confirmed the production labels are `:01:00, :03:00, :05:00, ...` (see `PHASE_0_FINDINGS_AND_GAPS.md` §6 and F-025). The raw export remains the operational verification step for the final contract, but the 70-second assumption is no longer an open question.

**Proposed TimeGrid contract fields:** `timezone`, `interval_ms`, `anchor_kind`, `phase_ms`, `snap_tolerance_ms`, `off_grid_policy`, `weekday_origin`, `slot_index_formula_version`, `tzdata_version`. The Core must either reject/offline-mark points outside tolerance or preserve them without assigning them to a Baseline slot.

## C. Core evaluation and acknowledgement

### C1. Rule families currently have different failure behavior

Core Worker processes operational monitoring, HARD rules, DRIFT and optional Baseline detection. In the inspected code:
- Operational monitor / action persistence failures can escape to the outer retry handler.
- HARD detector exceptions are caught, logged and counted, then processing continues.
- DRIFT evaluation exceptions are caught, state is rolled back, logged and counted, then processing continues.
- BaselinePersistenceError and BaselineDecisionError are re-raised to the outer retry handler.
- Other generic exceptions from Baseline `process_point` are caught, counted as `baseline_errors`, and the point continues toward state checkpoint and queue acknowledgement.

This is a deliberate distinction for optional legacy detector families, but the current catch is broad. A programming error, unexpected schema error, or bug in a required Baseline Rule can be treated the same as an intentionally unavailable detector.

**Target requirement:** every Rule evaluation returns a typed terminal outcome: MATCH, NO_MATCH, SKIPPED, or ERROR. ERROR must include retryability and stage. Queue acknowledgement must depend on the required-rule policy, not on whether an exception happened to be caught by a broad `except Exception`.

### C2. No unified Evaluation Record

The existing DetectionStore is specifically Baseline detector history. Operational alerts are stored in AlertStore and its transition history. HARD/DRIFT and Baseline use different pipelines and payload shapes. The dedicated dashboard separately synthesizes per-point decisions.

There is no single normalized evaluation table that records, for every enabled rule and every point:
- rule identity and version;
- family (LIVE/BASELINE);
- terminal result;
- exact effective parameters;
- Baseline version/key used;
- reason code;
- evaluation time/duration;
- config revision.

This makes it hard to prove that all active rules evaluated the same point under the same config snapshot.

### C3. Cross-database atomicity is not guaranteed

AlertStore, DetectionStore and Bus queue are separate SQLite databases. Alert state may commit before the queue acknowledgement. Existing duplicate/completion markers and retry recovery reduce risk, but do not create an atomic transaction across stores.

For the simplified target, use one durable evaluation ledger with unique key `(point_id, rule_id, rule_version)`, and a deterministic idempotency key. Alert state should be derived/updated from completed evaluations or committed with the evaluation in the same database transaction.

### C4. Baseline detection completion is not equivalent to all rules completed

The current DetectionStore completion marker protects the Baseline detector's state snapshot. It is not a proof that all operational, HARD, DRIFT and future configurable Rules completed. The target must not reuse this marker as a global point-completion contract without expanding its semantics.

## D. Baseline builder and publication

### D1. Adaptive minimum samples conflicts with Core readiness

`src.baseline_creator._run_automatic_baseline_creator_locked` first builds with configured minimum samples. If no slot becomes READY, it may lower `builder.min_samples` based on distinct history days (minimum can be 1 for short history). It records `min_samples_used` in the creator run report and Baseline report metadata.

But `core.baseline_store` validates every READY row against module-level `MIN_BASELINE_READY_SAMPLES`, loaded from `config/baseline.json` at import time (normally 7). A Baseline row marked READY with count 1–6 is downgraded to INSUFFICIENT in Core. The builder's effective per-build threshold is not read from a version Manifest because no such manifest is published/consumed.

**Impact:** Creator can report successful READY slots that Core refuses to use. This is a direct mismatch between build-time and runtime semantics.

**Decision needed:** either remove adaptive lowering (keep one global readiness threshold) or explicitly version and persist the effective threshold, then make Core validate against that exact Baseline version's threshold. For reliable alerting, do not silently lower readiness to manufacture READY rows.

### D2. Multi-file publication is not atomic as a set

`BaselineBuilder.save` writes temporary Parquet, CSV and JSON report, then replaces the current CSV, Parquet and report sequentially. Each file replacement is atomic individually, but the three-file set is not atomic. A crash between replacements can leave CSV and Parquet from different builds.

Core prefers Parquet; Dashboard loads CSV. Therefore this publication sequence can make Core and Dashboard read different Baseline generations even if the independent Dashboard detector were otherwise identical.

**Required target:** immutable version directory containing all artifacts + manifest/checksums; validate full version; atomically switch one active pointer only after every artifact is durable. Never use independently updated `baseline_current.csv` and `baseline_current.parquet` as separate sources of truth.

### D3. Builder configuration is partly decorative

The inspected `_group_stats` hardcodes integer rounding and NumPy percentile method `linear`; loaded config values `ROUND_STATS_TO_INT` and `PERCENTILE_METHOD` are not passed into this calculation path. Effective config must be visible and every setting must either affect behavior or be rejected/removed.

### D4. Baseline statistics do not encode data provenance adequately

The Builder excludes `point_source=interpolated`, but keeps `unknown` and `repaired`. That is a conscious compatibility policy. Yet legacy files missing provenance become `unknown`, which may include interpolated/repaired data from earlier pipelines. The Baseline report includes counts, but Core BaselineStore does not require a provenance quality gate.

Required Manifest metadata: raw input hash, source query hash, source coverage, observed/interpolated/repaired/unknown counts, grid contract version, window bounds, timezone, builder version, effective min samples, stats algorithm/version, row count, file hashes and validation result.

## E. Dashboard truth and data integrity

### E1. Dashboard independently computes decisions

`dashboard_api.shad_rubika._read_shad_rubika_dashboard_impl` reads raw Bus rows, loads CSV Baseline, independently derives weekday/slot and invokes `_live_detection`. Core separately runs detector registry + policy + stateful confirmation.

### E2. Dashboard mirror is not semantically equivalent to Core

The Dashboard mirror:
- calculates only L1/L2/L3; Core registry includes L4 IQR;
- computes agreement by counting flagged detectors without using the complete Core policy semantics;
- does not reproduce Core's same-direction consensus, all-agree handling, critical eligibility and full skipped-detector denominator;
- does not include stateful consecutive-hit, recovery and multi-window gates from Core.

Therefore its labels cannot be considered a mirror of Core even though comments claim it mirrors thresholds and 2-of-N policy.

### E3. Dashboard can attach another series' data to SHAD

`_fetch_shad_point_rows` tries exact series ID, then a LIKE pattern, then falls back to newest rows in the selected table (`table_latest`). In a shared multi-series table, absence of SHAD rows can cause another series' points to be returned and then labelled with SHAD identity in response preparation.

**Required target:** never use table-wide fallback for a series-specific page. Missing exact series must return an explicit NO_DATA / SERIES_NOT_FOUND state.

### E4. Dashboard coerces invalid point values to zero

In the live page, if numeric conversion fails, value is set to 0.0 and later rounded to int. This transforms invalid/malformed input into a plausible metric and can produce false low/spike classifications. Invalid values must remain invalid and be shown as data-quality errors, never silently replaced with zero.

### E5. Dashboard mixes calculated point alarms and persisted Core alerts

Response includes locally computed `recent_alarms` and separately persisted Core alerts. This creates two alarm counts/representations with different state semantics. Target UI should show only Core evaluation/alert records; raw data quality/freshness indicators are separate.

### E6. Historical Dashboard lookup is independent of Creator storage layout

Historical helper searches flat filenames under root directories; Creator uses per-panel folders. It can therefore find an old legacy file or miss the current per-panel file.

## F. Test and CI evidence

- Python workflow runs `python -m pytest -q` on pushes to all branches.
- Dashboard workflow runs `npm ci`, `npm run lint`, `npm run build` on main pushes.
- Latest audited run IDs on HEAD `bdfb770...`: Python 41245400716; Dashboard 41245400690. Both concluded failure.
- Job metadata endpoint returned job IDs but no step detail. Downloaded logs returned GitHub BlobNotFound/404. Root cause is therefore not established.
- The CI workflows are triggered by documentation-only commits; there are no path filters. This explains why documentation commits produce runs, but does not explain why the jobs fail.
- Test source files cover many isolated behaviors, including processing-failure quarantine, bus fairness, Baseline file integrity, gap filling, dashboard mirror behavior and historical comparisons. These are source-level test inventory observations, not test pass results.
- No test command was executed in this mission.

## G. Revised priority order

1. P0: Stop Dashboard from being a second decision engine; do not trust its point-level anomaly labels.
2. P0: Freeze and validate TimeGrid against raw Grafana timestamps before any Baseline rebuild.
3. P0: Resolve adaptive min-samples vs Core readiness mismatch.
4. P0: Replace multi-file current-file publication with versioned atomic Baseline publication.
5. P0: Define required-rule completion and typed ERROR/SKIPPED semantics before queue acknowledgement.
6. P1: Remove series-wide Dashboard fallback and invalid-value-to-zero conversion.
7. P1: Introduce one Evaluation Record contract and idempotency key.
8. P1: Preserve timestamp provenance at the Bus boundary.
9. P1: Unify Registry, storage path and HistoricalStore.
10. P2: Replace globals-based dependency injection and reconcile table-name validation.

## H. Phase 0 close decision

The architecture review is **closed** (see `PHASE_0_ARCHITECTURE_CONTRACTS_TO_FREEZE.md` §10). The following runtime evidence items remain **open** and gate any change to time phase, readiness, Baseline files or queue retention:
- raw Grafana timestamp export with seconds and timezone;
- read-only inventory of actual Baseline files and their report metadata;
- read-only DB schema/count/lag inspection on the operational copy;
- CI job logs or a reproducible local CI run;
- explicit approval of the six contracts.

No implementation should change the time phase, readiness threshold, Baseline files or queue retention until these evidence gaps are closed.
