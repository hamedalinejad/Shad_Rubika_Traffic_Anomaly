# Shad / Rubika Traffic Anomaly (NOC)

Local NOC toolkit: **Collector → Core evaluations → Dashboard**.

## Run (project root)

```bat
REM portable python if present
bin\python\python.exe run_collector.py loop
bin\python\python.exe run_core.py loop
bin\python\python.exe run_dashboard.py --host 0.0.0.0 --port 8765
```

Or `launch_all.bat` (opens the three services).

Historical / baseline preparation:

```bat
bin\python\python.exe main.py
```

## Config

- `config/collector.json` — series registry & Grafana queries
- `config/core.json` — rules (`live.value_threshold`, `live.change_pct_from_previous`, `baseline.median_deviation`)

## Dashboard API (formal)

- `GET /api/series`
- `GET /api/points?series_id=...`
- `GET /api/core/evaluations`
- `GET /api/core/baselines`
- `GET/POST /api/core/rules-config`
- `GET /api/core/monitor-status`

UI destinations: Series · Baseline · Rules · Evaluations · System Status.

## Docs

- `docs-new/PURPOSE.md`
- `docs-new/task-all.md`
- `docs-new/README.md`
