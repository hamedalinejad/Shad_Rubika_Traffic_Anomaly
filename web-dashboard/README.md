# Web Dashboard — Offline Build and Windows Deployment

Node.js/npm are build-time tools only. The production Windows server needs Python and the built `dist/` assets, not Node.js.

## 1. Build on the development workstation

From the repository root:

```powershell
cd .\web-dashboard
npm ci
npm run lint
npm run build
Test-Path .\dist\index.html
```

The final command must return `True`. Transfer the contents of `web-dashboard/dist/` and `web-dashboard/server.py` through the approved file-transfer path. Do not copy `node_modules/`, production SQLite databases or secrets.

Optional ZIP:

```powershell
Compress-Archive -Path .\dist\* -DestinationPath .\dashboard-dist.zip -Force
```

## 2. Update the offline server

Current project root:

```powershell
$ProjectRoot = "C:\Users\ext.h.alinejad\H\Shad_Rubika_Traffic_Anomaly"
$WebDir = Join-Path $ProjectRoot "web-dashboard"
$ZipPath = "C:\Temp\dashboard-dist.zip"
Test-Path (Join-Path $ProjectRoot "config\collector.json")
Test-Path (Join-Path $WebDir "server.py")
Test-Path $ZipPath
```

All three checks must return `True`. Back up the current build and extract the new build:

```powershell
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
if (Test-Path (Join-Path $WebDir "dist")) {
    Rename-Item -Path (Join-Path $WebDir "dist") -NewName "dist_backup_$Stamp"
}
New-Item -ItemType Directory -Path (Join-Path $WebDir "dist") -Force
Expand-Archive -Path $ZipPath -DestinationPath (Join-Path $WebDir "dist") -Force
Test-Path (Join-Path $WebDir "dist\index.html")
```

Keep the last known-good backup until the new version passes smoke tests.

## 3. Manual smoke test

Stop any previous dashboard process using port 8765. From the project root on the server:

```powershell
cd C:\Users\ext.h.alinejad\H\Shad_Rubika_Traffic_Anomaly
python .\web-dashboard\server.py
```

Open `http://127.0.0.1:8765/` on the same server. In another PowerShell window:

```powershell
Invoke-RestMethod "http://127.0.0.1:8765/api/health" | ConvertTo-Json -Depth 6
Invoke-RestMethod "http://127.0.0.1:8765/api/events?limit=10" | ConvertTo-Json -Depth 6
Invoke-RestMethod "http://127.0.0.1:8765/api/points?limit=10" | ConvertTo-Json -Depth 6
Invoke-RestMethod "http://127.0.0.1:8765/api/collector/status" | ConvertTo-Json -Depth 8
```

The health response checks the events and points SQLite stores independently. Inspect `events.error` and `points.error` if a store is missing or unreadable. The **SHAD + RUBIKA** page reads `/api/shad-rubika/dashboard` and compares the live line to historical values from `data/historical/shad_rubika_traffic_historical.parquet` at the same Iran-local weekday and 2-minute slot. Every live point is aligned to the latest *earlier* historical value, so current-day history is never used as its own reference. The baseline median and detector assessment remain separate from that historical reference line. Make sure `data/baseline/baseline_current.csv` exists on the runtime host (or change `baseline.csv_fallback` in `config/core.json`).

The new **Collector live** navigation reads `/api/collector/status` every few seconds and shows the latest timestamps saved in the point store, per-series freshness, queue counts, data-store readability and recent collector events. For operational honesty, this is inferred from persisted telemetry: the current Collector does not expose an OS-process heartbeat, so the UI explicitly reports that process liveness is not instrumented. The UI does not control, restart or pause the Collector. All these APIs are read-only. Never delete SQLite `-wal`/`-shm` files while the Collector is running. After an update, use Ctrl+F5 in the browser.

## 4. Automatic startup

For a first implementation, use Windows Task Scheduler:

1. Create a task named `Traffic Monitor Dashboard`.
2. Trigger: **At startup**.
3. Run as an approved account with read access to the config and SQLite databases.
4. Action: **Start a program**.
   - Program/script: full path to the actual `python.exe` (find it using `where.exe python`).
   - Arguments: `"C:\Users\ext.h.alinejad\H\Shad_Rubika_Traffic_Anomaly\web-dashboard\server.py"`
   - Start in: `C:\Users\ext.h.alinejad\H\Shad_Rubika_Traffic_Anomaly`
5. Configure a bounded restart-on-failure policy, save, run the task manually and verify `/api/health`.

Stop any manually launched copy before testing the scheduled task; a second instance cannot bind to an occupied port. Check Task Scheduler's **Last Run Result** if startup fails. A Windows service wrapper is a later option for more formal process supervision and log rotation.

## 5. Security boundary

The server binds to `127.0.0.1` by default, so it is reachable only on the Windows server. This is intentional. Do not change it to `0.0.0.0` without an approved network/authentication design. The current dashboard is read-only; configuration editing and alert-management actions must wait for validated API contracts, authorization and audit logging.


## Typography (offline deployment)

The updated UI prefers the Inter Variable web font if `web-dashboard/public/fonts/InterVariable.woff2` is present during the build. The file is optional; when it is absent, a compatible local system font is used and no remote font is fetched. See [`public/fonts/README.md`](public/fonts/README.md) for the offline acquisition and build steps. Static assets in `public/` are copied to `dist/` by Vite, so a font placed there before `npm run build` is included in the deployment bundle.
