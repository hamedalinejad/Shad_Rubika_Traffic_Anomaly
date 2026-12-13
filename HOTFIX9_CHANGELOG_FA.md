# HOTFIX9 CHANGELOG — Waiting State Auto Resume

## Fixed
- Baseline Studio no longer exits after its first failed Initial Backfill readiness check. The same worker remains active, cancellable, and rechecks both rolling source windows every 30 seconds.
- Rolling window bounds are recalculated at each check, so a multi-day wait cannot use stale window timestamps.
- Worker wait manifests expose per-graph coverage, missing slots, retry/backoff, blocked chunks, Collector activity, next action, and next check time.
- Waiting workers are rediscovered after Dashboard API restart; dead waiting workers are closed as failed rather than shown forever.
- Formula V4 Shadow waiting responses now receive a stable calculation ID and are retained as lightweight waiting jobs.
- Formula V4 status polling rechecks source readiness and starts the saved model request automatically when both graphs are ready.
- Frontend polls waiting jobs, shows WAITING vs CALCULATING distinctly, restores a batch after API restart, and displays the gate reason.
- Baseline Studio shows source readiness diagnostics and an explicit waiting status.

## Unchanged
- Formula V4 model/calibration formulas and parameters.
- 98% source coverage requirement and rolling history span requirements.
- Collector retry/backoff policy from V8.
- Grafana queries, Item IDs, two-minute cadence, SQLite schema, raw telemetry, checkpoints, and Core Active state.
- No forced data deletion or re-download.

## Verification
- 78 targeted Collector/Baseline Source/Background API/Worker readiness tests passed.
- Python compile passed.
- TypeScript syntax transpilation passed for the two changed TSX files.
- Full `npm run build` and production Grafana/SQLite replay remain to be run in the target environment.
