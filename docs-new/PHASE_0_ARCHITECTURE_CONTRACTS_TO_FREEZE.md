# Phase 0 — Architecture Contracts (Final Owner-Confirmed Revision)

**Status:** Phase 0 architecture and scope review complete. Implementation remains frozen until Phase 1 is explicitly started.

## 1. Product boundary

The target system is deliberately small:
- Live data display and configurable LIVE rules that do not depend on Baseline.
- Historical data and Baseline creation, validation, selection and publication.
- Configurable BASELINE rules bound to one exact active Baseline version.
- Durable evaluation results and system health.
- Dashboard as the operator interface and reader of Core results, not a second evaluator.

Out of scope for the target: ML/prediction, feedback learning, TP/FP classification, ACK workflows, ticketing, replay, shadow decisions, regression framework, webhooks, automatic feedback tuning and unnecessary severity taxonomies. Existing code is not deleted in Phase 0.

## 2. Authoritative TimeGrid contract — C-01

The project owner has explicitly confirmed the production behavior as tested and operationally relied upon:

| Property | Frozen contract |
|---|---|
| Source timezone for displayed labels | Asia/Tehran |
| Sample interval | Exactly 120 seconds |
| Sample phase | Odd minute, second zero |
| Valid labels | `:01:00, :03:00, :05:00, :07:00, ...` |
| Grafana publication lag | Structural 300 seconds (5 minutes) |
| Additional acquisition delay | May be a few seconds due to polling, HTTP and extraction |
| Example A | Wall clock `00:10` → latest visible source sample `00:05:00` |
| Example B | Wall clock `00:12` → latest visible source sample `00:07:00` |

### Critical separation: sample time vs availability time

1. `source_timestamp_ms` is the timestamp attached to the actual Grafana/Zabbix sample. It must remain unchanged.
2. `collected_at_utc` records when this application successfully obtained that sample.
3. `source_lag_seconds = collected_at_utc - source_timestamp` is an operational freshness metric. It is expected to be approximately 300 seconds plus a small acquisition/polling delay.
4. The five-minute Grafana lag is **not** a correction to apply to the sample timestamp. Never add/subtract 300 seconds to align a point.
5. A few seconds of acquisition delay must not cause the sample to be shifted to another grid slot.
6. A missing new sample is not a new zero-valued point. Keep the previous point and report freshness/collection status separately.

### Exact grid calculation

For a timestamp converted to Asia/Tehran local time:
- minute must be odd;
- second and millisecond must be zero for a canonical sample;
- adjacent canonical samples differ by exactly 120,000 ms;
- slot index is `(hour * 60 + minute - 1) // 2` for validated odd-minute samples. Equivalently, existing `(hour * 60 + minute) // 2` yields the same index for odd minutes, but validation must reject even-minute timestamps rather than silently placing them in a slot.

At the Unix epoch level for the current Asia/Tehran offset, the equivalent two-minute phase is 60 seconds modulo 120 seconds. The implementation must derive/validate this using timezone-aware conversion and tests, not rely on a prose comment.

### Scheduler contract is distinct

The source sample phase is odd-minute. The point becomes available about five minutes later, on the corresponding even-minute wall-clock boundary (e.g. source :07 appears at wall time :12). Therefore the collector's *poll schedule* must target the availability cadence, not blindly reuse the odd-minute sample phase. Poll a small configurable number of seconds after the expected even-minute availability boundary; tolerate several seconds of retrieval delay. A scheduler firing at odd-minute + delay is inconsistent with the confirmed examples and must be corrected in a later implementation phase with deterministic fake-clock tests.

### Existing contradiction found in source

The current repository still contains:
- `collector/time_normalize.py`: `DEFAULT_PHASE_SEC = 70`, documenting `:01:10, :03:10, ...`.
- `config/collector.json`: `time_grid.phase_sec = 70` and SHAD per-series `phase_minute_mod = 1`, `collect_delay_seconds = 22`.
- `tests/test_collector_freshness.py`: tests explicitly assert the :01:10 / phase-70 assumption.
- `collector/schedule.py`: schedules collection on the configured minute parity, currently odd-minute for SHAD.
- `collector.runner`: normalizes the source timestamp before calculating lag and persisting the point.

These are code facts, not the new contract. They must not override the owner's confirmed production behavior. No code/config/test has been changed in Phase 0.

## 3. RawPoint contract — C-02

Persist and retain at minimum:
- `series_id`;
- exact `source_timestamp_ms` from Grafana;
- exact `value_raw` (no unit conversion or silent rounding);
- `collected_at_utc`;
- source/query identity and query hash;
- `grid_status` / data-quality status;
- schema version.

If a normalized/grid timestamp is retained for indexing, it is a separate field and must equal the source timestamp for canonical samples. Off-grid timestamps must be rejected or explicitly marked; never silently snapped into a different sample time. Keep source timestamp precision; do not truncate seconds/milliseconds before validation.

## 4. Source lag and freshness — C-03

- Compute lag from the **raw source timestamp**, not a snapped timestamp.
- Expected structural lag is 300 seconds.
- Retrieval delay is a separate measured quantity and is allowed to vary by a few seconds.
- Distinguish at least: fresh/new sample, duplicate/no new sample, delayed/stale source, malformed/off-grid sample, transport failure.
- A duplicate timestamp is not automatically a source outage if the next scheduled sample is not yet due.
- Do not conflate source lag with collector request duration or scheduler delay.
- Staleness thresholds must be based on the 300-second contract plus an explicit tolerance, and should be evaluated relative to the expected availability boundary.

## 5. Remaining architecture contracts

| ID | Contract | Frozen direction |
|---|---|---|
| C-04 | Series Registry | One canonical `series_id` registry; query definition referenced by stable query identity/hash |
| C-05 | Queue | At-least-once delivery with durable idempotent per-rule evaluation; no destructive purge before archive proof |
| C-06 | Historical Store | Immutable source extracts keyed by series and collection range; provenance and query hash required |
| C-07 | Baseline | Immutable version directory + manifest + checksums + atomic active pointer |
| C-08 | Baseline readiness | Effective `min_samples` and quality gates belong to each Baseline version; no silent threshold lowering |
| C-09 | Rule model | Separate LIVE and BASELINE families; deterministic parameters and explicit enablement |
| C-10 | Rule result | MATCH / NO_MATCH / SKIPPED / ERROR, with reason code and retryability |
| C-11 | Evaluation record | Unique point/rule/version key; stores exact effective config and Baseline version used |
| C-12 | Alert state | Derived from durable completed Core evaluations; no independent dashboard inference |
| C-13 | Dashboard | Read Core results; validated configuration and Baseline management only |
| C-14 | Config precedence | system defaults → global rule config → series override; effective config inspectable |
| C-15 | Units | No normalization/conversion until source metric unit is confirmed and versioned |

## 6. Baseline version contract

A Baseline version is immutable after publication and contains:
- baseline_id and series_id;
- schema and builder version;
- created_at_utc;
- source query identity/hash and raw input hash;
- requested/effective date window;
- timezone and TimeGrid contract version;
- effective min_samples_ready;
- gap/interpolation/provenance policy;
- statistics algorithm and percentile method;
- row/slot counts and READY/INSUFFICIENT counts;
- validation summary;
- artifact filenames and SHA-256 checksums.

Publication state machine:
1. BUILDING (temporary, not visible to Core);
2. VALIDATING;
3. READY_TO_PUBLISH;
4. PUBLISHED (one active pointer changes atomically);
5. RETIRED (retained for rollback/audit).

A failed build leaves the previous active version unchanged. CSV/Parquet are exports of the same version, not separate active sources.

## 7. Rule and Evaluation contract

A Rule has stable `rule_id`, name, family (`LIVE` or `BASELINE`), type, enabled flag, scope, series IDs, parameters and config version.

Each evaluation returns exactly one terminal status:
- MATCH: condition evaluated and matched.
- NO_MATCH: condition evaluated and did not match.
- SKIPPED: intentionally not applicable or required input unavailable; reason mandatory.
- ERROR: evaluation failed; error code and retryability mandatory.

SKIPPED is not a normal vote. Missing/invalid Baseline must not become NO_MATCH. Required-rule ERROR must not be silently acknowledged as success.

Evaluation identity: `(point_id, rule_id, rule_version)`. Store source timestamp, actual value/unit, effective config snapshot/hash, Baseline version (when relevant), evaluated_at_utc, duration and error details.

## 8. Queue and archive safety

- Queue is a work-delivery mechanism, not long-term history.
- Delivery is at-least-once; evaluation writes are idempotent.
- Acknowledge only after required rules have durable terminal outcomes.
- Retryable failures remain pending; permanent failures become durable quarantine records.
- No queue purge until archive and restore are independently verified.

## 9. Dashboard responsibilities

Five minimal pages:
1. Live Data — raw value, source sample time, collection time, source lag, freshness and collector status.
2. Baseline — history range, preflight, build, version, active version and rollback.
3. Rules — LIVE/BASELINE rules, enablement, parameters, scope and effective config.
4. Evaluations — actual Core evaluation records and reasons.
5. System Status — collector, queue, Core, Baseline readiness and storage health.

Dashboard must not independently compute MATCH/NO_MATCH or alarm severity. Display-only chart aggregation is allowed, but raw points must not be relabeled as anomalies.

## 10. Phase 0 exit and implementation gates

Phase 0 is closed for architecture discovery and target-contract definition. The following are frozen from owner confirmation or repository evidence:
- [x] Product scope and explicit exclusions.
- [x] Source sample cadence and phase: every 2 minutes at odd-minute :00.
- [x] Structural Grafana lag: 300 seconds, with a few seconds acquisition delay.
- [x] Separation of sample timestamp, collection timestamp and source lag.
- [x] Core/Dashboard duplicate evaluation issue and Baseline publication/readiness risks documented.
- [x] Existing CI failures explicitly deferred by owner; they are not a Phase 0 gate for this redesign.
- [x] Existing project had previously collected data and been tested operationally, as confirmed by owner; the current task is scope correction and architecture simplification, not a greenfield collector.
- [x] No production code, config, database, Baseline or test files changed in Phase 0.

Operational evidence items (raw Grafana export, read-only SQLite and Baseline inspection, and owner approval of the six architecture contracts) remain open and are listed in `PHASE_0_FINDINGS_AND_GAPS.md` §5. They gate implementation of time, readiness, Baseline and queue changes.

Before implementation begins, Phase 1 must translate this contract into a migration plan and deterministic tests. In particular, it must update the 70-second assumptions and the collector poll cadence together. Do not change production timestamps, queue data or existing Baseline artifacts in this documentation-only phase.
