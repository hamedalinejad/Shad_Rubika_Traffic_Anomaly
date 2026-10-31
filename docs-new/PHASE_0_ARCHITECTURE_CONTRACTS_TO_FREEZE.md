# Phase 0 — Architecture Contracts to Freeze

This is a decision worksheet, not an implementation spec. Values marked OPEN must be proven or explicitly approved before Phase 1. No production behavior is changed by this document.

## 1. Design constraints

The target system is deliberately small:
- Live data display.
- Configurable LIVE rules that do not depend on Baseline.
- Configurable BASELINE rules that require a valid active Baseline.
- Baseline creation/selection/publication.
- Evaluation history and system health.
- Dashboard as a control/read interface, not a second evaluator.

Explicitly out of scope: ML, prediction, feedback learning, TP/FP classification, ACK workflows, ticketing, replay, shadow decisions, regression framework, webhook automation and complex severity taxonomies.

## 2. Contract register

| ID | Contract | Candidate direction | Status |
|---|---|---|---|
| C-01 | TimeGrid | One timezone/interval/phase/anchor/tolerance/formula shared by live and historical paths | OPEN — source evidence required |
| C-02 | RawPoint | Preserve raw source timestamp/value and provenance; normalized grid timestamp is a separate field | PROPOSED |
| C-03 | Series Registry | One canonical series_id registry; query definition referenced by stable query identity/hash | PROPOSED |
| C-04 | Queue | At-least-once delivery with durable idempotent per-rule evaluation; no destructive purge before archive proof | PROPOSED |
| C-05 | Historical Store | Immutable source extracts keyed by series and collection range; provenance and query hash required | PROPOSED |
| C-06 | Baseline | Immutable version directory + manifest + checksums + atomic active pointer | PROPOSED |
| C-07 | Baseline readiness | Effective min_samples and quality gates are part of each Baseline version; no silent threshold lowering | OPEN — policy approval |
| C-08 | Rule model | Separate LIVE and BASELINE families; deterministic parameters and explicit enablement | PROPOSED |
| C-09 | Rule result | MATCH / NO_MATCH / SKIPPED / ERROR, with reason code and retryability | PROPOSED |
| C-10 | Evaluation record | Unique point/rule/version key; stores exact effective config and Baseline version used | PROPOSED |
| C-11 | Alert state | Derived/updated from durable completed evaluations; no independent dashboard inference | PROPOSED |
| C-12 | Dashboard | Read-only result view plus validated configuration and Baseline management commands | PROPOSED |
| C-13 | Config precedence | system defaults → global rule config → series override; effective config is inspectable | PROPOSED |
| C-14 | Units | No normalization/conversion until source metric unit is confirmed and versioned | PROPOSED |

## 3. C-01 TimeGrid — required evidence

The current repository contains:
- 120-second interval;
- normalizer epoch phase 70 seconds;
- odd-minute scheduler with collection delay;
- Core slot calculation based on local hour/minute;
- historical preparer that discovers a dominant per-panel phase and snaps to it.

Before approving a phase, obtain a raw Grafana export with:
- original timestamp field and exact precision;
- exact query/panel identity;
- timezone interpretation;
- at least one full weekday boundary;
- duplicate/revision examples if they occur.

Required test: every source point must map to exactly one documented slot or be explicitly rejected/flagged. No silent large snap.

## 4. C-02 RawPoint — proposed shape

```json
{
  "schema_version": 1,
  "point_id": "stable-source-observation-key",
  "series_id": "SHAD_RUBIKA_TRAFFIC",
  "source_timestamp_ms": 0,
  "grid_timestamp_ms": null,
  "value_raw": 0,
  "unit": null,
  "source": "grafana",
  "query_id": "stable-query-id",
  "query_hash": "sha256",
  "collected_at_utc": "ISO-8601",
  "grid_status": "UNVERIFIED"
}
```

The example values are placeholders. No numeric conversion or unit assignment is implied. Keep the source value exact enough for the metric's actual type; do not force integer if source data may be fractional.

## 5. C-06 Baseline version

A Baseline version should be immutable after publication and contain:
- baseline_id and series_id;
- schema and builder version;
- created_at_utc;
- source query identity/hash and raw input hash;
- requested and effective date window;
- timezone and TimeGrid contract version;
- min_samples_ready effective value;
- gap/interpolation/provenance policy;
- statistics algorithm and percentile method;
- row/slot counts and READY/INSUFFICIENT counts;
- validation summary;
- artifact filenames and SHA-256 checksums.

Publication state machine:
1. BUILDING (temporary, not visible to Core);
2. VALIDATING;
3. READY_TO_PUBLISH;
4. PUBLISHED (active pointer changes atomically);
5. RETIRED (still retained for rollback/audit).

A failed build must leave the prior active version unchanged. CSV/Parquet are exports of the same version, not separate active sources.

## 6. C-08/C-09 Rule model

Proposed rule record:

```json
{
  "rule_id": "stable-id",
  "name": "Human-readable name",
  "family": "LIVE",
  "type": "explicit-rule-type",
  "enabled": true,
  "scope": "GLOBAL_OR_SERIES",
  "series_ids": [],
  "parameters": {},
  "config_version": 1
}
```

For BASELINE family, the evaluator must bind the exact active `baseline_id` used for each result. LIVE rules must not silently depend on Baseline fields.

Each rule evaluation returns exactly one terminal status:
- MATCH: condition evaluated and matched.
- NO_MATCH: condition evaluated and did not match.
- SKIPPED: evaluation was intentionally not applicable or required input was unavailable; reason is mandatory.
- ERROR: evaluation failed; error code and retryability are mandatory.

SKIPPED is never a normal vote. Missing/invalid Baseline must not be converted into NO_MATCH. Whether a SKIPPED evaluation allows the point to be acknowledged is determined by explicit required/optional rule policy.

## 7. C-10 Evaluation Record

Minimum fields:
- evaluation_id;
- point_id / series_id / source timestamp;
- rule_id / rule_version / family;
- result and reason_code;
- actual_value and unit;
- effective_parameters snapshot or immutable config hash;
- baseline_id and baseline slot key for BASELINE rules;
- evaluated_at_utc and duration_ms;
- error_code and retryable when ERROR.

Unique constraint: `(point_id, rule_id, rule_version)`. Retries update/recover the same logical evaluation, not create duplicate outcomes.

## 8. C-04 Queue and archive safety

- Queue is a work-delivery mechanism, not a long-term history archive.
- Delivery semantics should be described as at-least-once.
- Every evaluation write must be idempotent.
- Queue acknowledgement happens only after required rules have durable terminal outcomes.
- Retryable failures remain pending.
- Permanent failures become durable quarantine records with original payload and error history.
- Queue cleanup is prohibited until an independently verifiable historical archive and restore procedure exist.

## 9. C-12 Dashboard responsibilities

Five minimal pages are sufficient:
1. Live Data — latest values, timestamps, freshness, source/collector status.
2. Baseline — history range, preflight, build, version, active version, rollback.
3. Rules — LIVE/BASELINE rules, enablement, parameters, scope, effective config.
4. Evaluations — actual Core evaluation records and reasons.
5. System Status — collector, queue, Core, Baseline readiness and storage health.

The Dashboard must not independently compute MATCH/NO_MATCH or alarm severity. Charts may calculate display-only aggregations, but must not relabel raw points as anomalies.

## 10. Approval gates before Phase 1

- [ ] User/operations confirms exact source timestamp phase from raw Grafana export.
- [ ] User/operations confirms source units and whether Grafana revises recent points.
- [ ] Baseline readiness policy is chosen: fixed conservative threshold or version-specific threshold.
- [ ] Queue retention/archive requirement is confirmed.
- [ ] LIVE vs BASELINE Rule examples and expected outcomes are specified.
- [ ] Dashboard page scope and control permissions are approved.

Until these gates are resolved, keep all production code, existing Baseline artifacts and queue data unchanged.
