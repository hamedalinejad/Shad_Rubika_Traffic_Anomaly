# Phase 0 — Test Coverage and CI Audit

## Snapshot

- Audited HEAD: `a6f38f935b4f65d3a4fdc3658cea85a70e1fca00` (docs-only changes since deep review)
- Python workflow: `.github/workflows/python-tests.yml`
- Dashboard workflow: `.github/workflows/web-dashboard.yml`
- This is a source-level test inventory. Tests were not executed in this mission.

## 1. Existing test suites by concern

| Test file | Existing test intent | Gaps identified by static review |
|---|---|---|
| `tests/test_core_alert_quality.py` | Policy consensus, direction, multi-window, detector behavior, baseline retry and recovery | No complete table-driven contract for every rule x every terminal result; no single end-to-end point proving all enabled rules have durable evaluation records |
| `tests/test_core_baseline_store_integrity.py` | Invalid numeric rows, quantile ordering, READY inference/downgrade, shared configured minimum | Does not test adaptive creator minimum 1–6 against Core's fixed 7 threshold; no immutable manifest or active-pointer tests |
| `tests/test_core_processing_failures.py` | Failure ledger, retries, quarantine, writer lock | Does not assert broad Baseline exception behavior cannot silently acknowledge a required Rule failure |
| `tests/test_core_action_routing_and_bus_fairness.py` | Alert routing, notification ordering, fairness, rule-aware fingerprints | No crash-injection tests across Bus/Alert/Detection database commit boundaries |
| `tests/test_core_bus_batch_efficiency.py` | Fair queue batches, latest points, approximate counts | No concurrency/lease semantics or exactly-once-vs-at-least-once contract tests |
| `tests/test_baseline_creator.py` | Panel mapping, gap fill, date window, Core loading creator output | No test that adaptive min_samples is honoured by Core; no atomic multi-artifact publication crash test; no input hash/provenance validation |
| `tests/test_shad_rubika_dashboard.py` | Dashboard's local L1-L3 mirror | Tests the duplicate implementation itself; no parity test against Core policy, L4, stateful gates or persisted Evaluation records |
| `tests/test_dashboard_history_collector.py` | Historical comparison and collector status | No test proving per-panel Creator output is selected instead of stale root-level legacy files |
| `tests/test_core_config_validation.py` | Config types, ranges, inherited detector and multi-window settings | Does not validate Collector schedule phase against normalizer phase and observed source phase |
| `tests/test_collector_freshness.py` | Collector freshness and normalization with the 70-second phase | Asserts the incorrect `:01:10` sample contract (see the final TimeGrid correction below); replace in Phase 1 with the `:01:00` contract tests T-001 |
| `tests/test_parallel_collector.py` | Parallel collector job execution and failure isolation | Uses `phase_sec: 70` fixtures; must follow the corrected grid contract when Phase 1 is implemented |
| `history_collector/tests/test_unit.py` | Historical query/config unit behavior | Must be reviewed and run with full project test suite |

## 2. Critical missing tests before implementation

### T-001 — TimeGrid property tests
Generate timestamps around every boundary:
- exact grid point;
- 1 ms, 1 s and tolerance-minus-one before/after;
- exactly tolerance;
- tolerance-plus-one;
- midpoint between two slots;
- local midnight and weekday transition;
- timezone conversion around date boundary.

Assert one deterministic result: accepted unchanged, snapped with explicit offset, or rejected. Verify schedule, historical preparation, Core slot calculation and Dashboard all agree on the same expected slot.

### T-002 — Baseline adaptive readiness contract
Build historical data where the Creator uses 1, 2, 6 and 7 minimum samples. Load each artifact through Core. The accepted readiness must equal the policy embedded in the artifact version; no hidden global threshold may reinterpret it.

### T-003 — Atomic Baseline publication crash injection
Simulate failure after each write/rename/pointer operation. Readers must always see either the complete previous version or the complete new version, never mixed CSV/Parquet/Manifest generations.

### T-004 — Dashboard/Core parity removal
Do not preserve a second detector implementation to test parity. Test that the dashboard endpoint returns Core evaluation IDs and that no local threshold calculation occurs. Missing series must return no-data; invalid values must remain invalid.

### T-005 — Queue acknowledgement state machine
Inject crashes after:
1. fetch;
2. each Rule evaluation;
3. evaluation persistence;
4. alert transition;
5. rule-state checkpoint;
6. Bus acknowledgement.

On restart, every point/rule key must be idempotent and recover to one durable terminal result or an explicit retry/quarantine state.

### T-006 — Required vs optional Rule errors
For each family (LIVE and BASELINE), simulate:
- disabled rule;
- valid NO_MATCH;
- valid MATCH;
- intentional SKIPPED (e.g. missing baseline);
- retryable ERROR;
- permanent ERROR;
- persistence failure.

Assert SKIPPED is not counted as NO_MATCH and required ERROR cannot be silently acknowledged.

### T-007 — Series identity isolation
For every series endpoint, populate a shared Bus table with several series and remove the requested series. Assert no other series is returned or relabelled as the requested one.

### T-008 — Source revision policy
Publish same series/timestamp with same value, changed value, then a late corrected value after Core evaluation. Assert documented revision behavior and preserve audit history.

## 3. CI workflows

### Python
- Trigger: push to all branches; pull request targeting main.
- Runtime: Python 3.12.
- Install: `pip install -r requirements.txt pytest`.
- Test: `python -m pytest -q`.

### Dashboard
- Trigger: push to main/tags v*; pull request to main; manual dispatch.
- Runtime: Node 22.
- Steps: `npm ci`, `npm run lint`, `npm run build`.

### Observed runs
- On initial audited code commit `bc1bfb6...`: Python 41224232247 failed; Dashboard 41224232128 failed.
- On deep-review docs commit `bdfb770...`: Python 41245400716 failed; Dashboard 41245400690 failed.
- Documentation-only commits also triggered both workflows because path filters are absent.
- Job records were retrievable but step detail was null; log download returned BlobNotFound/404. Exact failing command and stack trace remain unknown.

**Important:** the fact that docs-only commits triggered workflows is explained by trigger configuration. It is not evidence that the documentation caused the failures. Root cause cannot be claimed without logs or a reproducible run.

## 4. Recommended CI improvements (later, not in Phase 0)

1. Preserve required full checks for every code/config change.
2. Add path filters only if repository policy permits and docs-only commits should skip code tests.
3. Keep a manual/full validation workflow that can run on demand.
4. Publish test reports and failure summaries as workflow artifacts.
5. Add a small deterministic test fixture set for queue, Baseline and time contracts.
6. Do not add `continue-on-error`, broad skips, weakened assertions or test deletion to force green.

## 5. Current confidence

- Test source inventory: high confidence for the named files and test functions inspected.
- Test pass/fail state: unknown at test-case granularity; no local execution occurred during this documentation-only phase.
- CI root cause: unknown; log retrieval failed. At the owner's explicit request, CI diagnosis is deferred and is not a Phase 0 closure gate.
- The prior CI-based statement that Phase 0 could not close is superseded by the owner's scope decision. See the final TimeGrid correction below.


---

## Final TimeGrid test-contract correction (owner-confirmed)

The earlier test inventory must be read with this correction: the existing tests do **not** validate the production time contract correctly. In particular, `tests/test_collector_freshness.py` currently:
- names a sample as `2026-07-05 00:01:10 Asia/Tehran`;
- asserts `normalize_timestamp_ms(..., phase_sec=70)` preserves it;
- asserts `DEFAULT_PHASE_SEC == 70`.

The owner has now confirmed the actual production sample labels are `:01:00, :03:00, :05:00, ...`, every 120 seconds. Grafana exposes the latest sample about 300 seconds later (e.g. wall `:10` → source `:05`; wall `:12` → source `:07`), with a few seconds of acquisition delay.

Therefore those current tests are regression tests for the wrong assumption and must be replaced in Phase 1. Required deterministic cases:
1. Accept exact :01:00, :03:00 and :05:00 samples without changing their timestamp.
2. Reject or explicitly quality-mark :01:10, even-minute samples, non-zero seconds and unsupported millisecond precision; never silently snap them.
3. At wall 00:10, expected latest source timestamp is 00:05:00.
4. At wall 00:12, expected latest source timestamp is 00:07:00.
5. A fetch at 00:12:03 may still contain source timestamp 00:07:00; collection time is 3 seconds after availability and source timestamp remains :07:00.
6. Source lag is computed from raw source timestamp to collection timestamp; it is not corrected by subtracting 300 seconds.
7. Poll scheduler targets the even-minute availability boundary plus configured small delay, independently from the odd-minute source sample phase.
8. Core and historical Baseline slot functions accept the same canonical sample and reject/flag off-grid samples consistently.
9. Fake-clock boundary tests cover hour/day/week rollover and Asia/Tehran timezone conversion.

Tests in this document were inspected statically only. They were not executed during Phase 0. CI failure diagnosis remains deferred at the owner's request and is not an exit criterion.
