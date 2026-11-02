# Shad / Rubika Traffic Anomaly (NOC)

Local NOC toolkit: **Collector → Core evaluations → Dashboard**.

## Run (Windows)

Start all three canonical services in separate terminal windows:

```bat
launch_all.bat
```

Start an individual service:

```bat
scripts\run_collector_loop.bat
scripts\run_core.bat
run_dashboard.bat
```

The launchers use `bin\python\python.exe` when available and otherwise use `python` from PATH. Direct Python entrypoints are also available from the repository root:

```bat
python run_collector.py loop
python run_core.py loop
python run_dashboard.py --host 0.0.0.0 --port 8765
```

Historical data preparation and Baseline creation are an on-demand tool, not a fourth always-running service:

```bat
python main.py
```

## Configuration

- `config/collector.json` — the single series Registry and Grafana query references.
- `config/core.json` — the canonical LIVE and BASELINE Rule configuration.

The product currently evaluates the enabled Registry entries. Shad and Rubika traffic share the canonical `SHAD_RUBIKA_TRAFFIC` series; Sessions remains independent.

## Dashboard

Build the frontend:

```bat
cd web-dashboard
npm ci
npm run build
cd ..
```

Run the dashboard/API from the repository root with `run_dashboard.bat` or `python run_dashboard.py --host 0.0.0.0 --port 8765`.

Formal API routes:

- `GET /api/series`
- `GET /api/points?series_id=...`
- `GET /api/core/evaluations`
- `GET /api/core/baselines`
- `GET/POST /api/core/rules-config`
- `GET /api/core/monitor-status`

UI destinations: Series · Baseline · Rules · Evaluations · System Status.

## Product documentation

- `docs-new/PURPOSE.md` — product goals and scope (authoritative).
- `docs-new/task-all.md` — implementation contracts, task history, and final migration inventory.
- `docs-new/README.md` — documentation index.
