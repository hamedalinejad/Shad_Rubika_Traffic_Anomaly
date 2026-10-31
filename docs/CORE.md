# Core — primary all-series operational monitoring

> **Local NOC:** This document describes the running Core on a single internal host. Official alerts are Core-persisted alerts only. Full enterprise audit matrices are out of scope.


Core is a separate process from Collector and the web dashboard. Its **primary operational monitor is independent of the SHAD baseline** and automatically discovers every enabled series in `config/collector.json`. It uses the series' configured `bus_table`, interval, panel/axis metadata and schedule publication lag. Baseline detectors are optional supplementary analysis for the explicitly listed series in `config/core.json`.

## Run

From the repository root:

```powershell
python run_core.py status
python run_core.py once
python run_core.py loop
python run_core.py alerts
```

The long-running Core loop continues after an unexpected cycle exception and prints one concise summary per cycle. Run Collector and Core in separate terminals/processes. The web dashboard only reads Core stores; it does not run detection on its own.

## Primary rules and defaults

Edit `config/core.json` → `ops_monitor`:

| Rule | Defaults | Behavior |
| --- | --- | --- |
| `point_change` | +20% / -20%; warn on 1st hit; critical on 2 consecutive hits | Compare to the immediately previous valid adjacent sample of the same series. A gap larger than 1.5 configured slots breaks the streak; old/out-of-order timestamps cannot move state backward. |
| `missing_data` | warning after 1 missed slot; critical after 2 | Subtract that Collector series' `schedule.expected_lag_seconds` before counting missed slots. The global `expected_lag_seconds` defaults to 300 s if a series has no override. |
| never received a point | warning after 420 s; critical after 540 s | Gives a new series time to publish its first point, then makes never-seen series visible instead of leaving them unmonitored forever. |
| `flatline` | disabled | Optional rule for repeated identical values. Enable only for metrics where a stable value is actually abnormal. |

With a 120-second interval and 300-second expected source lag, the first stale warning is normally around 420 seconds after the latest timestamp; critical begins around 540 seconds. This is a configured missed-slot policy, not a promise about the real publication SLA. Per-series `schedule.expected_lag_seconds` in Collector configuration takes precedence over the Core default.

Percentage change is calculated as `(current - previous) / abs(previous) * 100`. Transitions from a near-zero previous value are reported separately as zero-to-nonzero changes instead of pretending a percentage is mathematically meaningful. Alerts preserve previous/current values, timestamps, percent change, consecutive-hit count, active thresholds, and available panel/axis/item/query/dashboard metadata.

### Per-series overrides

Global rule settings above apply unless a series has a targeted override in `config/core.json`. Only specified keys override the defaults; other keys fall back to the global values. For example:

```json
"series_overrides": {
  "MY_SERIES_ID": {
    "point_change": {
      "high_pct": 30,
      "low_pct": -25,
      "critical_after_hits": 3
    },
    "missing_data": {
      "warn_after_missed_slots": 2,
      "critical_after_missed_slots": 4
    },
    "interval_seconds": 120,
    "expected_lag_seconds": 300
  }
}
```

The series ID must exactly match `series_id` in `config/collector.json`. Supported rule objects are `point_change`, `missing_data`, and `flatline`; cadence and expected source lag can also be overridden per series. The Core monitor API and dashboard expose the effective threshold values used for each series.

Operational, Baseline, HARD, DRIFT and Multi-window threshold edits are hot-reloaded by the running Core on the next poll cycle. Dashboard writes are revision-checked, validate the complete merged document, create a backup, and atomically replace the config. The Core Config page distinguishes values saved on disk from values reported as loaded by the live Core process.

Changes to construction-time resources require a Core restart: bus.sqlite_path, bus.table, stores.detections_sqlite, and stores.alerts_sqlite. The current Baseline time contract is fixed to two-minute slots, Asia/Tehran and Saturday-first weekdays; changing these independently would desynchronize live points from their historical weekday/slot Baseline.

## Persistence, idempotency and recovery

Core persists per-series monitor state in `data/core/alerts.sqlite` table `ops_series_state`. Alert updates and the corresponding state snapshot are committed together so a crash does not leave a severity transition without the matching saved streak state.

- Duplicate/out-of-order observations do not escalate or rewind the monitor.
- Each open alert is deduplicated by series, direction and rule fingerprint; different rules on the same series/direction keep separate lifecycles. A guarded migration adopts legacy fingerprints only when the stored alert rule matches.
- Actual state transitions are kept in `alert_history`: `OPENED`, `ESCALATED`, `DEESCALATED`, and `RESOLVED`. Repeated samples at the same severity do not flood the history.
- When source data recovers or a point-to-point signal returns inside the configured band, the corresponding alert is resolved.
- Baseline detectors run only as a supplemental path. A missing/unreadable baseline is counted as a baseline error and must not block primary operational checks for that point. An operator should inspect baseline error counts before relying on baseline detections.
- A point that raises an unhandled processing error is retried without acknowledging its Collector bus row. The durable `core_processing_failures` ledger counts attempts by `(bus_table, bus_id)`; after `worker.max_processing_attempts` (default 5), the row is quarantined and acknowledged so it cannot block the head of its source table. If writing the failure ledger itself fails, the source row remains pending rather than being silently lost.
- Inspect these records with `python run_core.py failures`, or filter with `python run_core.py failures --status QUARANTINED`. Fix the cause and review the source row before any manual requeue; quarantine is deliberately not auto-replayed.

## Web API and dashboard

The dashboard server exposes read-only monitoring endpoints and authenticated write endpoints for configuration, alert resolution, feedback, feedback tuning, webhook tests and maintenance. When bound beyond loopback, configure a Bearer API token and trusted Origin allow-list before exposing it. Config writes use a revision check and return HTTP 409 when another operator has changed the file since it was loaded. Read endpoints include:

- `GET /api/core/monitor-status` — current status for every enabled Collector series, latest values/timestamps, effective/raw lag, expected lag, missed slots, active alert evidence and source DB health.
- `GET /api/core/alerts?limit=80` — active/recent alerts including parsed evidence in `detail`.
- `GET /api/core/alerts?open=1` — active alerts only.
- `GET /api/core/alert-history?limit=100` — durable lifecycle transitions with structured detail.
- `GET /api/core/detections?limit=80` — supplemental baseline detector output.

The Core Monitoring page groups monitored axes by health and shows the precise reason, last source point, thresholds, current active alerts and the alert lifecycle history. The source panel link is supplied only when the Collector configuration has a `dashboard_url`.

## Tests and rollout

Run the full regression suite:

```powershell
python -m pytest -v
```

Recommended rollout:
1. Review `config/core.json` and each series' `schedule.expected_lag_seconds` in `config/collector.json`.
2. Run `python run_core.py once` and review the monitored-series and alert counts.
3. Run `python run_core.py loop` alongside the Collector; leave both running through several 2-minute source slots.
4. In the Core Monitoring page, confirm expected-lag series remain healthy, deliberate missing slots progress from warning to critical, and recovery resolves the alert.
5. Test deliberate datasource outage and restoration in a non-production environment before treating thresholds as production-validated.

CI validates deterministic logic, persistence, API payloads, TypeScript and the production web build. It cannot by itself prove actual Grafana/Zabbix publication lag or alert-noise level in the live NOC environment.

## Rule routing and extension boundaries

- HARD zero-transition and configured absolute clip rules are immediate safety conditions and intentionally bypass Multi-window gating. Delaying these conditions would defeat their purpose.
- DRIFT and baseline statistical anomalies pass through the Multi-window gate when it is enabled. Their sustained-signal behavior is therefore different from HARD rules.
- `core/processors/base.py` currently defines extension contracts only. The production worker has an explicit pipeline; it does not dynamically discover or execute arbitrary processors.
- Core is designed as one active worker per shared SQLite state database. Fair per-table fetching prevents starvation when there are many source tables, but it does not make concurrent Core workers safe.

## Replay and regression snapshots

A regression snapshot stores the ordered source points and the Ops state immediately before the first replayed point. Regressions replay those exact inputs and seed state, so a later live bus advance or state change does not silently alter the comparison. The snapshot also stores SHA-256 fingerprints of redacted Core configuration and baseline artifacts; secrets are not included in the config fingerprint. By default an environment mismatch is reported but does not fail the comparison. Set `regression.fail_on_environment_change=true` to make it a hard failure. This is not a fully hermetic replay: Python/runtime versions and external service responses are not embedded.
