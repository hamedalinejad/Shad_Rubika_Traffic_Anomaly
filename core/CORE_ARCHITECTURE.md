# Core architecture (v1.2)

Core is **independent** of Collector UI. It only reads the points bus and writes detections/alerts/reports.

## Runtime flow

```
run_core.py loop
  └─ CoreWorker.run_once()
       ├─ build_series_catalog()          # collector.json + core.json
       ├─ BusConsumer.fetch_pending()     # multi-table SQLite bus
       ├─ OpsMonitor.on_point()           # primary: SPIKE / MISSING / …
       ├─ process_point() [optional]      # baseline L1/L2/L3 if series enabled
       ├─ OpsMonitor.evaluate_silence()   # gap detection with lag budget
       └─ write_core_cycle_report()       # CSV ledger + SQLite history
```

## Extension points

| Extension | How |
|-----------|-----|
| New baseline detector | `core/detectors/my.py` + `register_detector("id", detect)` in registry |
| New series | enable in `config/collector.json` (auto-discover) or `config/core.json` |
| Thresholds | `config/core.json` → `ops_monitor` / `defaults.detectors` |
| Future processors | implement `PointProcessor` under `core/processors/` and wire in worker |

## Key modules

- `catalog.py` — monitored series map (excludes WAF_POLICY)
- `ops_monitor.py` — point-change + missing-data state machine
- `pipeline.py` — baseline multi-detector + policy
- `stores.py` — detections / alerts / alert_history / ops_series_state
- `baseline_store.py` — O(1) indexed lookup
- `reports.py` — durable CSV ledger + snapshots
- `runner.py` — CLI (single-line status + alert panel)

## Guarantees

- Ops monitor runs even if baseline file is missing
- Corrupt ops state does not block startup
- One series failure does not abort the cycle
