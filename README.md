# SHAD + RUBIKA Traffic Anomaly Platform

A Python-based platform for collecting SHAD/RUBIKA traffic measurements, preparing historical data, building statistical baselines and progressively adding live detection, alert management and an offline-capable operations dashboard.

**Current-state note:** Collector ingestion and the live Core consumer are implemented. Core owns point-to-point monitoring, supplemental baseline/Hard/Drift/Multi-window detection, persisted alert lifecycle, operator feedback, webhook notifications and scheduled retention maintenance. A full external ticketing workflow is not implied by the presence of these alert features.

## Architecture and delivery plan

- [Master architecture](docs/MASTER_ARCHITECTURE.md) — system boundaries, contracts, storage, API, alert lifecycle, detection strategy, security and operational requirements.
- [Implementation roadmap](docs/IMPLEMENTATION_ROADMAP.md) — phased task list with dependencies, tests and acceptance criteria.
- [Web dashboard deployment guide](web-dashboard/README.md) — build on a development machine and run the Python server on the offline Windows host.

### Key architectural decision

Python owns collection, processing, anomaly detection, alert state and ticket lifecycle. React is the operator-facing UI. The target server does not need Node.js: build the React app on a connected development workstation, transfer `web-dashboard/dist`, and serve it with `web-dashboard/server.py` and Python.

## Current components

| Component | Current role | Important boundary |
|---|---|---|
| `collector/` | Grafana query, timestamp/value extraction, normalization, point persistence and operational events | Does not own managed anomaly alerts or tickets |
| `data/bus/points.sqlite` | SQLite point store and at-least-once processing queue | Core is a single active consumer/writer; do not run competing worker instances against the same state DB |
| `data/events/collector_events.sqlite` | Collector operational events | Not the same as managed alerts or audit history |
| `src/prepare_historical.py` | Historical CSV cleaning, time features, gap analysis/filling | Historical preparation workflow |
| `src/baseline.py` | Statistical baseline generation | Baseline grouping/window policy must stay aligned with config and tests |
| `src/detect.py` | Quick comparison of historical points against a saved baseline | Not yet the live bus consumer |
| `web-dashboard/server.py` + `web-dashboard/dashboard_api/` | Standard-library HTTP entry point, route dispatch, API security and static files | Domain/data service functions remain in the compatibility entry point; see the modularization boundary below |
| `web-dashboard/src/` | React + TypeScript dashboard | Build-time Node.js/npm only |

## Requirements

- Python 3.10 or newer.
- Install Python packages from `requirements.txt` on the development/build machine or prepare an offline wheelhouse for a target environment that needs additional Python packages.
- Node.js/npm only on the workstation used to build the React dashboard.
- Windows or Linux for the Python components; production deployment currently targets Windows.

Install Python dependencies where internet/package access is available:

```powershell
python -m pip install -r requirements.txt
```

## Project layout

```text
Shad_Rubika_Traffic_Anomaly/
├── collector/                  # Grafana collector, schedule, SQLite bus and events
├── config/                     # collector, baseline, detection and query config
├── data/
│   ├── raw/                    # input CSV files
│   ├── historical/              # prepared history (Parquet/CSV)
│   ├── baseline/                # baseline artifacts
│   ├── bus/                     # runtime points SQLite (not committed)
│   ├── events/                  # runtime events SQLite (not committed)
│   └── reports/                 # generated reports (runtime)
├── docs/
│   ├── MASTER_ARCHITECTURE.md
│   └── IMPLEMENTATION_ROADMAP.md
├── src/                         # historical preparation, baseline and quick tests
├── tests/                       # Python regression tests
├── web-dashboard/                # React UI + standard-library Python server
├── main.py                       # historical/baseline interactive CLI
└── run_collector.py              # Collector CLI
```

## Data conventions

| Item | Rule |
|---|---|
| Raw CSV | The first two columns are interpreted as `timestamp_ms` and `value` |
| Timezone | `Asia/Tehran` (UTC+03:30) for displayed historical features |
| Expected sample interval | 120 seconds |
| Weekday index | Saturday = 0 through Friday = 6 |
| Slot index | `(hour * 60 + minute) // 2` |
| Large values | Use numeric types that safely represent traffic magnitudes; avoid string comparisons |

The source's observed timestamp phase is configured separately in `config/collector.json`. SHAD currently uses epoch phase 70 seconds modulo 120 seconds (labels such as `:01:10`, `:03:10` in Iran time). Confirm changes against raw Grafana timestamps before changing production phase.

## Historical workflow

Run from the project root:

```powershell
python main.py
```

The current CLI menu is:

1. Prepare Historical Data
2. Detect Time Issues & Gaps
3. Fix Time Anomalies (2-minute grid)
4. Fill Missing Gaps
5. Validate Historical (pre-baseline)
6. Build Baseline
7. Quick Test (point methods)
8. Quick Test (neighbors +/-3)
9. Lab: Build smooth-5 baseline
10. Lab: Quick Test smooth-5
0. Exit

The smooth-5 path is lab-only and must not silently replace the raw production baseline.

## Collector workflow

Run these commands from the repository root:

```powershell
python run_collector.py status
python run_collector.py ping
python run_collector.py once
python run_collector.py loop
python run_collector.py events
```

The continuous loop should be supervised by an appropriate Windows startup/restart mechanism for production. Do not start a second loop if one is already running.

## Web dashboard: build and run

On the development workstation:

```powershell
cd web-dashboard
npm ci
npm run lint
npm run build
```

Transfer the complete `web-dashboard/dist/` output from the same build (including `dist/server.py` and `dist/dashboard_api/`), plus the matching `config/collector.json`, `config/core.json` and preserved runtime SQLite/baseline data. Alternatively, deploy the source-layout pair `web-dashboard/server.py` + `web-dashboard/dashboard_api/`. Follow [DEPLOY.txt](web-dashboard/DEPLOY.txt); do not mix artifacts from different commits. From the project root on the server:

```powershell
python .\web-dashboard\server.py
```

Open `http://127.0.0.1:8765/` on that same server. The server defaults to loopback for safety. Core APIs require a Bearer token when configured or when the server binds beyond loopback; write APIs also validate Origin and JSON Content-Type. Set `DASHBOARD_API_TOKEN` and `DASHBOARD_ALLOWED_ORIGINS` before a NOC-network deployment, and put HTTPS in front of the service.

## Tests

Run the current Python regression suite:

```powershell
python -m pip install pytest
python -m pytest -q
```

The CI workflows run the Python suite and dashboard lint/TypeScript/production build on pushes and pull requests. The modular HTTP routing boundary is under `web-dashboard/dashboard_api/`; service functions and compatibility helpers are still in `server.py`, so full service-layer extraction remains a controlled follow-up. Live Grafana behavior, production webhook delivery, Windows service restart, offline artifact deployment and database restore still require environment-specific validation.

## Baseline and detection caveats

Baseline artifacts contain statistics such as count, median, MAD, mean, standard deviation, P10/P25/P75/P90, IQR, minimum and maximum. A saved baseline alone is not an alerting engine.

Before connecting detection to live points, align the baseline builder and detector on the exact grouping key, rolling window, minimum sample count, timezone/slot mapping, percentile method and baseline version. Explicitly test zero median, zero MAD, constant traffic, missing slots, spikes and insufficient sample sizes.

See the [master architecture](docs/MASTER_ARCHITECTURE.md) and [implementation roadmap](docs/IMPLEMENTATION_ROADMAP.md) before adding new source adapters, detectors, alerts, reports, ticketing or configuration writes.


## Standalone historical data collector

The independent `history_collector/` module lets you select one or more panel query JSON files from `config/queries/`, set an exact date/time range in its own config, approve each panel interactively, and save raw CSV plus metadata to the project-root `raw_collector/` directory. It does not import the application's `collector/` or `src/` modules.

```powershell
python -m history_collector --dry-run
python -m history_collector
python -m unittest discover -s history_collector\\tests -v
```

See [`history_collector/README.md`](history_collector/README.md) and edit [`history_collector/config.json`](history_collector/config.json) before collecting.


## Live collector heartbeat and operations monitor

The `collector loop` publishes a small atomic heartbeat to `data/runtime/collector_heartbeat.json` (configurable with `runtime.heartbeat_path` in `config/collector.json`). While the loop runs, the heartbeat reports PID, host, phase, cycle count, last cycle result, consecutive failures, and last heartbeat timestamp. The web dashboard reads this file through its read-only `/api/collector/status` endpoint and classifies an overdue heartbeat as stale. Source-data freshness and process liveness are displayed separately; recent SQLite writes alone are not treated as proof that the process is still running.

Start the long-running loop with:

```powershell
python run_collector.py loop
```

The dashboard polls the status endpoint while the Collector Live page is open. The heartbeat file is runtime telemetry and is ignored by Git.
