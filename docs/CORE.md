# Core Worker

Separate process from Collector and Dashboard.

## Role

1. Read **pending** points from `data/bus/points.sqlite`
2. Lookup baseline (`weekday_index` + `slot_index`)
3. Run enabled detectors (L1 / L2 / L3)
4. Apply alert policy (min methods agree)
5. Persist detections + managed alerts
6. Mark bus points `processed=1`

## Run

```text
bin\python\python.exe run_core.py status
bin\python\python.exe run_core.py once
bin\python\python.exe run_core.py loop
bin\python\python.exe run_core.py alerts
```

## NOC config

Edit `config/core.json` only:

- per-series `enabled`
- detector thresholds / enable flags
- `alert_policy.min_methods_agree`
- worker `poll_seconds` / `batch_size`

## Extending

1. Add detector module under `core/detectors/`
2. Register in `core/pipeline.py` REGISTRY
3. Add toggle block under `defaults.detectors` and series overrides

No Collector or React changes required.
