# SHAD + RUBIKA — Traffic Anomaly (Local NOC)

سیستم محلی برای **جمع‌آوری داده از Grafana**، **ساخت Baseline دستی**، **تشخیص ناهنجاری (Core)** و **داشبورد عملیاتی**.

مناسب سرور/ایستگاه NOC داخلی — بدون نیاز به Node روی سرور نهایی، بدون تیکتینگ خارجی، بدون وابستگی ابری.

---

## اجزا

| بخش | اجرا | نقش |
|-----|------|-----|
| **Collector** | `run_collector.py loop` | هر ~۲ دقیقه از Grafana نقطه می‌گیرد → `data/bus/` |
| **Core** | `run_core.py loop` | Ops (spike/missing/flat) + Baseline + آلارم → `data/core/` |
| **Dashboard** | `run_dashboard.py` یا `web-dashboard/server.py` | UI عملیات (build شده در `dist`) |
| **Historical / Baseline** | `python main.py` | آماده‌سازی CSV و ساخت baseline دستی |

مرز مهم: **آلارم رسمی فقط از Core** است. صفحه SHAD ممکن است یک برآورد نمایشی هم نشان دهد؛ برای تصمیم عملیاتی به جدول Core Alerts اعتماد کنید.

---

## شروع سریع (ویندوز / Python portable)

```text
bin\python\python.exe run_collector.py loop
bin\python\python.exe run_core.py loop
bin\python\python.exe run_dashboard.py
```

ترتیب پیشنهادی: اول Collector، بعد Core، بعد Dashboard.

پورت پیش‌فرض داشبورد معمولاً loopback است (مثلاً `127.0.0.1:8765`). اگر پورت اشغال بود:

```text
bin\python\python.exe run_dashboard.py --port 8766
```

---

## کانفیگ

| فایل | محتوا |
|------|--------|
| `config/collector.json` | URLها، سری‌ها، schedule / lag |
| `config/core.json` | thresholdهای Ops/Baseline، سری‌ها، webhook، maintenance |
| `config/grafana_auth.json` (یا مسیر تعریف‌شده) | یوزر/پسورد Grafana — در Git نگذارید |

تغییر `core.json` معمولاً با **hot-reload** اعمال می‌شود؛ لازم نیست کل سرور را برای هر threshold ریست کنید.

جزئیات threshold و resolve: [docs/ALERT_THRESHOLDS_AND_RESOLUTION.md](docs/ALERT_THRESHOLDS_AND_RESOLUTION.md)  
راهنمای Core: [docs/CORE.md](docs/CORE.md)  
Runbook عملیاتی: [docs/NOC_RUNBOOK.md](docs/NOC_RUNBOOK.md)

---


## Automatic Baseline Creator

From the project root, run `python main.py` and select **11. Automatic Baseline Creator**. After one confirmation, the workflow:

1. Downloads all active History Collector panels from **2026-01-01** through the current local time, saving each panel under its matching Core folder in `data/raw/<panel_folder>/`.
2. Runs historical preparation non-interactively from 2026-01-01 through the latest timestamp actually returned for that panel.
3. Fixes that panel's 2-minute grid.
4. Fills only bounded gaps containing **1 or 2 missing samples**. Gaps of 3 or more samples and unbounded edge gaps remain untouched.
5. Validates the prepared history and builds the baseline from the **last 120 days ending at that panel's latest valid sample**.

Output uses the folder names from Core's `baseline.panel_map` and the filenames `baseline_current.parquet` / `baseline_current.csv`, so the existing Core BaselineStore can load the results without another path mapping. Progress and per-panel results are recorded in `data/reports/baseline_creator/latest.json` and a timestamped run report.

The automatic run uses a temporary History Collector configuration. It does not overwrite the saved manual download dates or panel selection. Manual options remain available in `main.py`: option 1 asks for dates, and option 6 lets the user choose the baseline window.

## Baseline inventory and Core synchronization

The Core page shows one baseline inventory row per monitored series, including missing, unreadable, no-READY, partially invalid, detection-disabled and active states. Inventory is parsed through the same `core.baseline_store.BaselineStore` used by CoreWorker. It reports actual indexed READY/INSUFFICIENT slots, expected weekly capacity (5,040 per series), missing slots, sample counts, per-slot statistic ranges, file size/format/mtime, and the corresponding `baseline_report.json` build window.

Core publishes `data/reports/core/baseline_runtime_status.json` at startup and after each processing cycle. The dashboard compares its in-memory index signature and per-series slot counts with the files currently on disk, distinguishing a valid file from a baseline actually loaded by the running worker. A stale or mismatched heartbeat is never labelled as synchronised.

The two-minute grid has 720 time-of-day slots per weekday, so one full week contains 7 × 720 = 5,040 keys per series. The loader rejects slot indexes outside 0–719. Detailed field aggregates describe validated baseline-slot rows, not the raw historical traffic samples.
## Baseline inventory and Core synchronization

The Core page shows one baseline inventory row per monitored series, including missing, unreadable, no-READY, partially invalid, detection-disabled and active states. Inventory is parsed through the same `core.baseline_store.BaselineStore` used by CoreWorker. It reports actual indexed READY/INSUFFICIENT slots, expected weekly capacity (5,040 per series), missing slots, sample counts, per-slot statistic ranges, file size/format/mtime, and the corresponding `baseline_report.json` build window.

Core publishes `data/reports/core/baseline_runtime_status.json` at startup and after each processing cycle. The dashboard compares its in-memory index signature and per-series slot counts with the files currently on disk, distinguishing a valid file from a baseline actually loaded by the running worker. A stale or mismatched heartbeat is never labelled as synchronised.

The two-minute grid has 720 time-of-day slots per weekday, so one full week contains 7 × 720 = 5,040 keys per series. The loader rejects slot indexes outside 0–719. Detailed field aggregates describe validated baseline-slot rows, not the raw historical traffic samples.
## Baseline Creator (دستی و نیمه‌خودکار)

1. CSV خام هر پنل در `data/raw/<panel_folder>/`
2. از منوی `main.py`: Prepare → (در صورت نیاز) Fix time / Fill gaps → Validate → Build Baseline
3. خروجی: `data/baseline/<panel_folder>/baseline_current.parquet`

**نکته:** اگر Gap را Fill کرده‌اید، برای baseline ترجیحاً از دادهٔ واقعی استفاده کنید یا قبل از build پر کردن gap را محدود کنید تا آمار مرجع آلوده نشود.

---

## داشبورد وب (build روی ماشین dev)

```text
cd web-dashboard
npm ci
npm run build
```

پوشه `web-dashboard/dist` (+ `server.py` / API) را روی سرور کپی کنید. روی سرور **Node لازم نیست**.

---

## داده و لاگ

```text
data/bus/          ← نقاط Collector
data/core/         ← alerts, detections, feedback, notify log
data/baseline/     ← baseline هر پنل
data/historical/   ← خروجی آماده‌سازی
data/events/       ← رویدادهای Collector
logs/              ← لاگ اجرا (در صورت فعال)
```

---

## مستندات

| فایل | کاربرد |
|------|--------|
| [docs/NOC_RUNBOOK.md](docs/NOC_RUNBOOK.md) | عملیات روزانه NOC |
| [docs/CORE.md](docs/CORE.md) | رفتار Core و آلارم |
| [docs/ALERT_THRESHOLDS_AND_RESOLUTION.md](docs/ALERT_THRESHOLDS_AND_RESOLUTION.md) | آستانه‌ها و resolve |
| [docs/BASELINE_MULTI_PANEL.md](docs/BASELINE_MULTI_PANEL.md) | چند پنل baseline |
| [docs/MASTER_ARCHITECTURE.md](docs/MASTER_ARCHITECTURE.md) | معماری (مرجع) |
| [docs/collector-engineering.md](docs/collector-engineering.md) | جزئیات Collector |

مستندات ممیزی/تست سازمانی حذف شده‌اند تا پروژه سبک و متمرکز بر استفادهٔ محلی بماند.

---

## محدوده عمدی (خارج از scope فعلی)

- تیکتینگ / سرویس‌دسک خارجی
- Login چندکاربره تحت وب
- Job خودکار rebuild هفتگی baseline (فعلاً دستی)
- خوشه‌بندی / HA چند worker روی یک DB
