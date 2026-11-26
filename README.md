# Shad / Rubika Traffic Anomaly (NOC)

سامانه دریافت داده Grafana، ارزیابی Rule-based در Core و نمایش در Dashboard.

**مسیر محصول (canonical):** فقط سه Rule در Core اجرا می‌شوند:
- `live.value_threshold` (intentionally disabled until explicit per-series thresholds are configured)
- `live.change_pct_from_previous`
- `baseline.median_deviation`

L1–L4 detectors و Alert lifecycle قدیمی از مسیر محصول حذف شده‌اند (`config/core.json` نسخه 3.1).

## اجرای سرویس‌ها (Windows)

اجرای هر سه سرویس:

```bat
launch_all.bat
```

یا در سه پنجره جدا:

```bat
scripts\run_collector_loop.bat
scripts\run_core.bat
run_dashboard.bat
```

ورودی مستقیم:

```bat
python run_collector.py loop
python run_core.py loop
python run_dashboard.py --host 127.0.0.1 --port 8765
```

ساخت frontend:

```bat
cd web-dashboard
npm ci
npm run build
cd ..
```

دسترسی شبکه‌ای به Dashboard عمداً fail-closed است. برای اتصال از بیرون، فقط پشت HTTPS reverse proxy و با تنظیم هر دو مقدار زیر اجرا کنید:

```bat
set DASHBOARD_HOST=0.0.0.0
set DASHBOARD_API_TOKEN=<random-secret-at-least-32-characters>
set DASHBOARD_ALLOWED_ORIGINS=https://dashboard.example.com
python run_dashboard.py --host 0.0.0.0 --port 8765
```

برای دسترسی محلی روی همان سرور، مقدار پیش‌فرض `127.0.0.1` مناسب است. مقدار Token را در Git یا فایل عمومی قرار ندهید.

ساخت تاریخچه و Baseline ابزار درخواستی است، نه سرویس دائمی:

```bat
python main.py
```


## History Collector (interactive)

The standalone Python History Collector supports a duration-based run. With no `--days` argument, the CLI asks how many days to collect; the end timestamp is captured once at run start. By default, all valid configured queries are then collected automatically. Use `--confirm-panels` to opt into per-panel approval. The configured query registry is used, and each query is downloaded independently. Available data is saved even when the source does not contain the full requested window.

CLI examples:

```bat
python history_collector\run.py
python history_collector\run.py --days 90
python history_collector\run.py --confirm-panels
```

The web dashboard includes **History collector** in the left navigation. It can start a run, poll live progress, request a graceful stop between panels, show per-query coverage and errors, and browse earlier collection reports.

Each execution is stored in a unique dated folder to avoid overwriting another run on the same day:

```text
raw_collector/
  YYYY-MM-DD/
    HHMMSS_<run-id>/
      collection_manifest.json
      progress.json
      collector.log
      *.csv
      *.metadata.json
      DCN/                 (for query files mapped to the DCN subfolder)
```

`collection_manifest.json` records the requested interval, exact run timestamps, timezone, source/configuration details, every selected query and its hash, per-panel status, row count, actual first/last data timestamps, output paths, SHA-256 checksums, durations, and errors. It is updated atomically throughout the run. `progress.json` is a compact live status snapshot. For remote access, authentication is handled centrally by the Dashboard server; the History Collector page does not expose or store a separate API-token field. The server still validates the configured token and HTTPS Origin.


## Baseline Studio (web + CLI)

The Baseline readiness threshold is centralized in `config/baseline.json` as `min_samples_ready=3`. Baseline v2 builds a weighted seasonal reference from six weekly or fourteen daily recurrences, with a ±30-minute local window and recency weighting. A weekday + 2-minute slot is READY only when it has at least three independent recurrence cycles, each with at least five valid observations inside the local window; neighboring samples improve the estimate but do not count as separate cycles. Core reads the same threshold through the shared Baseline contract.

**First-run behavior:** Core can start before any Baseline has been published. Enabled LIVE rules continue to evaluate incoming fresh points; `baseline.median_deviation` is recorded as `SKIPPED` with `baseline_unavailable` until a valid Baseline version is built and activated. The `live.value_threshold` rule remains intentionally disabled until explicit, approved per-series thresholds are configured; no threshold is guessed.

The dashboard includes a **Baseline Studio** page with four workflows:

- **Manual:** build from one existing prepared Historical Parquet file.
- **Automatic · selected folder:** collect, prepare, validate and publish one chosen Registry folder.
- **Automatic · all enabled panels:** run the complete workflow for all query-configured enabled Registry panels.
- **Automatic · new DCN panels:** run only the DCN query files configured in History Collector.

Target folders and their exact `series_id` values come from `config/collector.json` (the Collector Registry). The published Baseline is stored under `data/baseline/{baseline_folder}/versions/{baseline_id}/` and becomes active only after artifact/manifest validation. Baseline v2 stores a weighted seasonal median, weighted MAD scale, short-term noise scale, independent cycle count, and a visual robust envelope. The existing Core percentage-deviation rule is unchanged; the robust envelope is initially visual-only and is not a calibrated alert boundary. Legacy schema-v1 Baselines remain readable. The dashboard runs the Python Baseline engine as a child worker, exposes progress, supports a graceful stop between panels, and stores dated run reports under `data/reports/baseline_builder/YYYY-MM-DD/{run-id}/`.

CLI options remain available: option 6 builds a manual Baseline; option 11 builds all configured Baselines; option 12 runs the new DCN group; option 13 runs an automatically collected, selected Registry folder.

## اسناد رسمی پروژه

- [مستند فنی و عملکرد پروژه](docs-new/PROJECT_DOCUMENTATION.md)
- [قوانین و اهداف قطعی پروژه](docs-new/PROJECT_RULES.md)
- [Baseline v2 — Robust Weighted Seasonal Model](docs-new/BASELINE_V2.md)

## پیکربندی

- `config/collector.json`: تنها Registry سری‌ها، endpointها، queryها، schedule و جدول‌های Bus.
- `config/core.json`: Ruleهای canonical، تنظیمات Core و System Status.
- `config/baseline.json`: سیاست ساخت Baseline (مرجع median برای Rule خانواده BASELINE).

Core تنها محل اجرای Rule است؛ Dashboard موتور تشخیص مستقل ندارد.


## آرشیو داده خام Collector

Collector هر ۱۲ ساعت داده‌های خام پردازش‌شده قدیمی‌تر از ۶ ساعت را به دیتابیس تجمیعی `data/history/collector/collector_history.sqlite` منتقل می‌کند. انتقال فقط پس از کپی و تأیید کامل انجام می‌شود؛ داده‌های Pending و تمام Evaluationها، رویدادها و وضعیت‌های Core در محل فعلی باقی می‌مانند. فایل آرشیو در صورت نبود به‌صورت خودکار ساخته می‌شود و در اجراهای بعدی به همان دیتابیس اضافه خواهد شد.
