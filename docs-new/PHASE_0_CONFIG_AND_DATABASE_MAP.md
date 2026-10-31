# Phase 0 — Configuration and Database Map

## 1. Configuration inventory

| File | Current responsibility | Risk / note |
|---|---|---|
| `config/collector.json` | Live endpoints, 40 series definitions, bus path/table, time grid, polling | Main live collector registry and scheduling source |
| `config/core.json` | Core bus, baseline paths/map, time settings, detectors, ops monitor, rules and stores | 28 Core series + duplicated bus path and baseline mapping |
| `config/baseline.json` | Baseline window, group key, minimum READY samples, columns, output and value policy | Builder/Runtime readiness and statistics policy |
| `config/baseline_creator.json` | Automatic creator range/window/gap fill overrides | Separate creator-only controls |
| `config/detection.json` | Legacy/standalone detection thresholds | Must clarify whether still used in active production path |
| `history_collector/config.json` | History range, query file selection, series catalog, output directory | Duplicates series/query metadata |
| `config/queries/*.json` | Grafana datasource and SQL/query definitions | 43 query files; no canonical registry linkage enforced globally |
| `config/secrets.example.json` | Example credential structure | Do not store actual credentials in Git |

## 2. Registry reconciliation — verified snapshot

The three JSON files were parsed and compared programmatically.

| Registry | Count |
|---|---:|
| Collector series definitions | 40 |
| Collector enabled | 28 |
| Collector disabled | 12 |
| History Collector panel_files | 28 |
| History Collector series_catalog | 28 |
| Core series map | 28 |
| Core baseline.panel_map | 28 |

All 28 enabled Collector series IDs are present in History Collector catalog, Core series and baseline.panel_map in this snapshot. No missing or extra IDs were found in those four compared lists.

**Interpretation:** current lists are aligned by content at this snapshot. The architectural problem is duplication and absence of one enforced canonical source, not a present count mismatch.

## 3. Time configuration

- `config/collector.json:time_grid.slot_seconds=120`
- `config/collector.json:time_grid.phase_sec=70`
- Main series schedule uses `phase_minute_mod=1` and `collect_delay_seconds=22`.
- `collector.time_normalize` interprets phase 70 as 70 seconds modulo 120.
- `collector.schedule` interprets phase_minute_mod as odd-minute parity.
- `config/core.json:time` fixes `Asia/Tehran`, 2-minute slots and Saturday-first weekday.
- `config/baseline.json` describes 720 slots/day.
- `history_collector/config.json` defines a date range with timestamps at :01 and :59 (seconds zero in the sample values).
- `dashboard_api.historical` has odd/even minute fallback logic.
- `core.features` ignores seconds when calculating slot index.

The exact source timestamp phase must be verified against raw Grafana output and the existing historical archive before any change.

Note: `config/collector.json:time_grid.note` still documents the old `:01:10` grid. It must be corrected together with `phase_sec` (see Findings F-025).

## 4. Baseline settings and readiness

`config/baseline.json` sets:
- `min_samples_ready=7`
- group key: `series_id, weekday_index, slot_index`
- default window 60 days, minimum window 7 days, allow full history
- `value_policy.round_to_integer=true`
- `value_policy.percentile_method=linear`
- root-level output names for Parquet, CSV and report.

`config/baseline_creator.json` sets:
- start 2026-01-01
- automatic window 120 days
- maximum 2 missing points for bounded fill
- note says minimum sample count may be lowered for short history.

`src.config` loads baseline settings at module import and exports constants. `core.baseline_store` independently loads `config/baseline.json` at module import into `MIN_BASELINE_READY_SAMPLES`. Core Worker watches baseline data-file signatures and `core.json` mtime; it does not watch `baseline.json` as a live config file. A running Core may therefore retain a stale readiness threshold.

The Baseline Builder's `_group_stats` currently rounds statistics and calls NumPy percentile with method=`linear` directly. The configuration values are loaded in `src.config`, but this inspected calculation path does not consume `ROUND_STATS_TO_INT` or `PERCENTILE_METHOD`.

The creator note about lowering minimum samples must be reconciled with the actual per-build `min_samples` value and persisted artifact metadata. No immutable manifest containing the effective readiness policy was established in the inspected output contract.

## 5. SQLite storage map

| Logical store | Config path | Writer / reader | Purpose |
|---|---|---|---|
| Live Bus | `data/bus/points.sqlite` | Collector writes; Core BusConsumer reads; Dashboard reads SHAD table | Pending work queue and latest point history |
| Collector Events | `data/events/collector_events.sqlite` | Collector events path | Operational collection events |
| Core detections | `data/core/detections.sqlite` | Core DetectionStore; Dashboard Core APIs | Decision history |
| Core alerts | `data/core/alerts.sqlite` | Core AlertStore; Dashboard Core APIs | Open/closed alert state and transitions |
| Feedback | `data/core/alert_feedback.sqlite` | Core feedback features | Out-of-scope for target product unless retained by explicit decision |
| Shadow | `data/core/shadow_decisions.sqlite` | Shadow feature | Out of target scope |
| Notifications | `data/core/notify_log.sqlite` | Notification subsystem | Out of target scope |
| Runtime state | JSON/report paths | Core worker / maintenance | Heartbeat, Baseline runtime status, state and reports |

Collector and Core currently both specify `data/bus/points.sqlite` and default table `points`; this is consistent in the checked snapshot. But each process reads its own config, so future edits can silently split the queue. Per-series `bus_table` routing also exists.

## 6. File-based stores

- Raw historical download: `data/raw/<panel_folder>/` in automatic creator workflow; `raw_collector/` in standalone History Collector default.
- Prepared history: `data/historical/<panel_folder>/`.
- Baseline: `data/baseline/<panel_folder>/baseline_current.parquet|csv`.
- Baseline reports: `data/reports/<panel_folder>/` and creator run reports.
- Core runtime status: `data/reports/core/baseline_runtime_status.json`.
- Dashboard historical helper searches flat root-level files in addition to directories; that does not naturally match the per-panel layout.

## 7. Database safety observations

- SQLite WAL is enabled in PointBus.
- Bus unique key is `(series_id, timestamp_ms)`.
- Bus records have processed flag; no separate archival proof was found.
- Collector and Core use separate config readers for the same Bus DB.
- Regex constraints for SQLite table identifiers differ: Collector uses `[A-Za-z_][A-Za-z0-9_]*`; Core catalog accepts `[A-Za-z0-9_]+` (including leading digits). This can create a configuration accepted by one side and rejected by the other.
- No actual production DB file was read or mutated in this mission.
