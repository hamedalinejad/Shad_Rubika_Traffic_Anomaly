# Shad / Rubika Traffic Anomaly (NOC)

سامانه دریافت داده Grafana، ارزیابی Rule-based در Core و نمایش در Dashboard.

**مسیر محصول (canonical):** فقط سه Rule در Core اجرا می‌شوند:
- `live.value_threshold`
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

برای تست روی همان سرور، مقدار پیش‌فرض `127.0.0.1` مناسب است. مقدار Token را در Git یا فایل عمومی قرار ندهید.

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

`collection_manifest.json` records the requested interval, exact run timestamps, timezone, source/configuration details, every selected query and its hash, per-panel status, row count, actual first/last data timestamps, output paths, SHA-256 checksums, durations, and errors. It is updated atomically throughout the run. `progress.json` is a compact live status snapshot. For remote access, the History Collector page accepts `DASHBOARD_API_TOKEN` in the browser tab; the token stays in page memory and is not written to local storage or the repository. The server still validates the token and the configured HTTPS Origin.

## اسناد رسمی پروژه

- [مستند فنی و عملکرد پروژه](docs-new/PROJECT_DOCUMENTATION.md)
- [قوانین و اهداف قطعی پروژه](docs-new/PROJECT_RULES.md)

## پیکربندی

- `config/collector.json`: تنها Registry سری‌ها، endpointها، queryها، schedule و جدول‌های Bus.
- `config/core.json`: Ruleهای canonical، تنظیمات Core و System Status.
- `config/baseline.json`: سیاست ساخت Baseline (مرجع median برای Rule خانواده BASELINE).

Core تنها محل اجرای Rule است؛ Dashboard موتور تشخیص مستقل ندارد.
