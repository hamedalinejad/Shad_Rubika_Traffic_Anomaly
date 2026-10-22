# Core — primary all-series operational monitoring

Core is a separate process from Collector and the web dashboard. A per-alert-database cycle lock enforces a single active Core writer and prevents accidental parallel `run_once`/loop processes from racing on the same state. Its **primary operational monitor is independent of the SHAD baseline** and automatically discovers every enabled series in `config/collector.json`. It uses the series' configured `bus_table`, interval, panel/axis metadata and schedule publication lag. Baseline detectors are optional supplementary analysis for the explicitly listed series in `config/core.json`.

## Run

From the repository root:

```powershell
python run_core.py status
python run_core.py once
python run_core.py loop
python run_core.py alerts
python run_core.py failures
```

The long-running Core loop continues after an unexpected cycle exception and prints one concise summary per cycle. Run Collector and Core in separate terminals/processes. The web dashboard only reads Core stores; it does not run detection on its own.

## Primary rules and defaults

Edit `config/core.json` → `ops_monitor`:

| Rule | Defaults | Behavior |
| --- | --- | --- |
| `point_change` | +20% / -20%; warn on 1st hit; critical on 2 consecutive hits | Compare to the immediately previous valid adjacent sample of the same series. A gap larger than 1.5 configured slots breaks the streak; old/out-of-order timestamps cannot move state backward. |
| `missing_data` | warning after 2 missed slots; critical after 3 | Count missed slots only after subtracting the series' source lag and configured lag slack. Global source lag is 360 s and slack is 120 s unless the collector series or Core override supplies other values. |
| never received a point | warning after 600 s; critical after 900 s | Gives a new series time to publish its first point, then makes never-seen series visible instead of leaving them unmonitored forever. |
| `flatline` | disabled | Optional rule for repeated identical values. Enable only for metrics where a stable value is actually abnormal. |

With the default 120-second interval, 360-second source lag and 120-second slack, the two-slot warning normally begins around 720 seconds after the latest source timestamp; the three-slot critical threshold begins around 840 seconds. Actual times vary with each series' configured interval and lag. These are guardrails, not a promise about the real publication SLA. Per-series `schedule.expected_lag_seconds` in Collector configuration takes precedence over the Core default.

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

Threshold edits take effect when a new Core process loads `config/core.json`. The dashboard currently provides read-only visibility; its presence does not change config values.

## Persistence, idempotency and recovery

Core persists per-series monitor state in `data/core/alerts.sqlite` table `ops_series_state`. Alert updates and the corresponding state snapshot are committed together so a crash does not leave a severity transition without the matching saved streak state.

- Duplicate/out-of-order observations do not escalate or rewind the monitor.
- Each open alert is deduplicated by series plus direction; repeated observations update the active evidence rather than creating a new alert row each cycle.
- Actual state transitions are kept in `alert_history`: `OPENED`, `ESCALATED`, `DEESCALATED`, and `RESOLVED`. Repeated samples at the same severity do not flood the history.
- When source data recovers or a point-to-point signal returns inside the configured band, the corresponding alert is resolved.
- Baseline detectors run only as a supplemental path. A missing/unreadable baseline is counted as a baseline error and must not block primary operational checks for that point. An operator should inspect baseline error counts before relying on baseline detections.
- Core retries point-processing failures up to `worker.max_processing_attempts` (default 5). After that, the source row is acknowledged only after its error and attempt history is persisted in `core_processing_failures`; this prevents a poison row from blocking the queue indefinitely. Review these records using `python run_core.py failures`. Successful retries are marked `RECOVERED`; quarantined records remain available for investigation.



## Scale, performance and recovery boundaries

Core validates high-impact configuration structure, numeric bounds and escalation consistency before startup. Invalid settings fail fast with field-level errors instead of failing later inside the worker cycle.

The baseline lookup is indexed by the `(series_id, weekday_index, slot_index)` key in memory, rather than rescanning the full Pandas table for every point. The three built-in detectors reject non-finite or malformed baseline values as `SKIP`; if all detectors skip, policy reports `INSUFFICIENT` rather than `NORMAL`, and an existing alert is not cleared from missing evidence. Duplicate or older baseline samples are ignored so replayed history cannot resolve an alert created from a newer sample.

SQLite remains the embedded persistence layer. Core enables WAL and a busy timeout, and changes WAL mode only during store initialization rather than on every hot-path connection. Detection writes use `synchronous=NORMAL` for derived telemetry throughput; the operational AlertStore uses `synchronous=FULL` to prioritize durability of alert transitions and monitor state. This is a deliberate durability/performance split, but it does **not** make SQLite a horizontally scalable multi-writer database.

Operational failure controls:
- `core_processing_failures` preserves retry, recovery and quarantine evidence by bus table + row ID.
- The worker evaluates each fetched batch in memory and commits the operational alert transitions plus final per-series states in one transaction per cycle, rather than one transaction per point. Latest-point reads and status summaries are also grouped by bus table.
- Background-cycle bus totals use the append-only table's SQLite AUTOINCREMENT high-water mark to avoid scanning all historical rows. This is fast while Collector tables remain append-only; `python run_core.py status` intentionally uses exact table counts and can take longer as history grows.
- Alert reports use indexed aggregate counts without loading every alert's JSON. Complete CSV alert snapshots stream through a cursor in bounded batches; only dashboard JSON arrays are capped to the 500 newest entries. Latest JSON and CSV snapshots are replaced atomically so readers cannot see a partially written report.
- Each worker cycle publishes processing time, point throughput, batch utilization and whether the batch limit was reached, giving load tests and operators evidence of saturation rather than just a raw pending count.
- Alert state and alert transition history stay in SQLite as the source of truth.
- The CSV alert ledger is exported in bounded pages (default 5,000 history rows per cycle), so a growing audit table cannot be loaded all at once.
- Latest report files are rewritten every cycle; timestamped JSON snapshots are hourly and old snapshots are pruned after `stores.snapshot_retention_days` (default 7 days).
- `python run_core.py failures` is the operator view for rows that are retrying, recovered or quarantined.

### What is required for a much larger deployment

This hardening makes the existing single-Core-process, SQLite-backed design more predictable; the per-database cycle lock intentionally prevents concurrent Core writers from using the same state database. It is not a claim that one process can efficiently serve an arbitrary number of series. Current bus reads visit the configured per-series tables, Core walks the monitoring catalog each cycle, and the report/detection stores are embedded SQLite databases. For hundreds to thousands of high-frequency metrics, plan the next phase before the workload reaches the limits:

1. Replace per-series table polling with a partitioned/shared queue (or a broker) with stable event IDs, consumer groups, explicit retry and dead-letter topics.
2. Move coordination and durable shared state to a server database designed for concurrent writers; keep raw telemetry separated from alert transitions and derived detections.
3. Add bounded worker pools with per-series ordering, idempotency keys, backpressure, and explicit max-in-flight limits. Do not parallelize `OpsMonitor` mutations for the same series without keyed serialization.
4. Load-test with realistic series counts, point rates, history retention, failure injection and collector publication lag. Measure p50/p95 cycle latency, queue age, rows/sec, SQLite lock time, memory per baseline row and alert false-positive rate before selecting infrastructure.

The migration to a broker or server database is a separate architectural step; the current code intentionally preserves the deployed SQLite data model and its existing dashboard interfaces.

## Web API and dashboard

The dashboard server exposes read-only Core endpoints:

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

CI validates deterministic logic, persistence, API payloads, TypeScript, and the production web build. It cannot by itself prove the actual Grafana/Zabbix publication lag or alert-noise level in the live NOC environment.
