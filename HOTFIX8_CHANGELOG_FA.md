# HOTFIX8 CHANGELOG — Collector Recovery & Baseline Readiness

## Fixed
- Automatic retry no longer permanently abandons `partial` or retryable `failed` chunks at 12 cumulative Grafana request attempts.
- Added bounded exponential retry backoff: 5 minutes for partially covered chunks, 30 minutes for near-empty chunks, capped at 6 hours.
- Permanent `blocked` configuration/auth failures remain excluded from automatic retry.
- Integrity reconciliation no longer rewrites an unchanged partial chunk or refreshes its retry timestamp on every collector cycle.
- Baseline readiness now evaluates the exact current rolling model window and keeps the existing 98% minimum coverage and source-span checks.
- Old incomplete initial-history chunks that have aged out of the current model window no longer block a valid current-window Baseline.
- Fixed the valid-Metadata path in `read_graph_points` so initial chunk-ledger health fields are always populated.
- Baseline Worker records `waiting_for_initial_backfill` as a terminal waiting state instead of reporting a fatal build failure or remaining in a running state when the current window is not ready.

## Unchanged
- Formula V4 calculations and calibration parameters.
- SQLite schema, raw telemetry, Hot/Cold stores, metadata and checkpoints.
- Grafana item IDs, query templates and two-minute cadence.
- 98% source-coverage acceptance threshold.
- Frontend source; no frontend rebuild is required.

## Verification
- 72 targeted Collector, Baseline Source and Background API tests passed.
- 2 environment-dependent lock fallback tests were excluded because the execution environment denied writes to its temporary lock directory.
- Python compile passed for all four changed runtime files.
- `run_collector_v4.py --check` passed for both Shad/Rubika graphs.
