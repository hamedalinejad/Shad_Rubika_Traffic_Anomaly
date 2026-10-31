# Phase 0 — File-by-File Audit

## 1. محدوده و روش

ممیزی مربوط به commit `bc1bfb6d4ae921e9fa4eb25c8dd6434813f1ccf0` روی `main` است. Tree شامل 245 فایل tracked است.

برای هر فایل، این سند مشخص می‌کند که آیا فایل:
- **Deep-read**: محتوای کامل یا بخش‌های مرتبط آن خوانده و از نظر نقش/جریان بررسی شده؛
- **Config-inspected**: ساختار و مقادیر آن parse و با Registryهای مرتبط مقایسه شده؛
- **Inventory-only**: وجود، مسیر، اندازه و جایگاه آن در Tree ثبت شده؛
- **Not runtime-verified**: برای تأیید رفتار به اجرای محلی/محیط واقعی نیاز دارد.

این یک ممیزی ایستا است؛ ادعای اجرای تست‌ها یا مشاهده داده زنده وجود ندارد.

## 2. خلاصه پوشش

| ناحیه | تعداد/دامنه | پوشش |
|---|---:|---|
| کل فایل‌های tracked | 245 | Inventory کامل Tree |
| Collector فعال | 28 سری از 40 تعریف | JSON parse و تطبیق Registry |
| Collector غیرفعال | 12 سری از 40 تعریف | JSON parse؛ خارج از مسیر فعال فعلی |
| History Collector | 28 فایل انتخابی + 28 catalog entry | JSON parse و تطبیق با سری‌های فعال |
| Core series | 28 سری | JSON parse و تطبیق شناسه‌ها |
| Baseline panel_map | 28 mapping | JSON parse و تطبیق شناسه‌ها |
| Core/Collector/History/Dashboard | مسیرهای کلیدی | Deep-read در فایل‌ها و توابع ذکرشده |
| تست‌ها | فایل‌های تست در Tree | Inventory؛ اجرا نشده |
| CI | دو Workflow و دو run آخر | تعریف و وضعیت run بررسی شد؛ log endpoint در دسترس نبود |

## 3. ممیزی مسیرهای اجرایی

### 3.1 Collector

| فایل | نقش مشاهده‌شده | وضعیت / نکته |
|---|---|---|
| `collector/__main__.py` | CLI ورود Collector | Deep-read؛ dispatch به runner |
| `collector/runner.py` | اجرای جمع‌آوری، زمان‌بندی، استخراج، نرمال‌سازی و publish | Deep-read در مسیرهای زمان/ذخیره؛ فایل بزرگ و بخش‌های غیرمرتبط نیازمند مرور تکمیلی |
| `collector/grafana_client.py` | ارتباط HTTP با Grafana | Inventory؛ بررسی جزئیات transport در مرحله بعد |
| `collector/extract.py` | استخراج timestamp/value از پاسخ | Inventory؛ باید در تست واقعی schema Grafana بررسی شود |
| `collector/bus.py` | صف SQLite بین Collector و Core | Deep-read |
| `collector/schema.py` | مدل TrafficPoint | Deep-read |
| `collector/config_loader.py` | بارگذاری collector.json و مسیر DB | Deep-read |
| `collector/schedule.py` | زمان‌بندی چرخه بر اساس دقیقه | Deep-read |
| `collector/time_normalize.py` | Snap timestamp به grid | Deep-read |
| `collector/events.py`, `progress.py`, `resilience.py`, `sqlite_support.py`, `time_display.py`, `runtime.py`, `ui.py` | عملیات جانبی Collector | Inventory؛ برای ممیزی کامل پیاده‌سازی هر ماژول باید جداگانه بازبینی شود |

### 3.2 Core

| فایل | نقش مشاهده‌شده | وضعیت / نکته |
|---|---|---|
| `core/worker.py` | حلقه اصلی مصرف Bus و اجرای مانیتورها | Deep-read در bootstrap، reload و dispatch |
| `core/bus_consumer.py` | خواندن و acknowledge صف | Inventory؛ نیازمند مرور تراکنش/خطا در مرحله Core |
| `core/pipeline.py` | تصمیم Baseline و ثبت Detection/Alert | Deep-read در مسیرهای تصمیم و persistence |
| `core/baseline_store.py` | بارگذاری و lookup Baseline | Deep-read |
| `core/baseline_contract.py` | قرارداد min samples | Deep-read |
| `core/features.py` | استخراج weekday/slot | Deep-read |
| `core/config.py` | اعتبارسنجی و hot config snapshot | Deep-read بخش‌های اصلی validation |
| `core/catalog.py` | ساخت فهرست سری‌ها از configها | Deep-read |
| `core/policy.py` و `core/detectors/*` | ترکیب شواهد detectorها | Policy deep-read؛ detectorها inventory و نیازمند بازبینی مستقل |
| `core/ops_monitor.py`, `rules/*`, `hard/drift/multi_window`, `stores.py`, `maintenance.py`, `health.py`, `reports.py`, `notify.py`, `feedback*.py`, `replay.py`, `regression.py`, `shadow.py`, `profiles/*`, `taxonomy.py`, `processors/*` | قابلیت‌های عملیاتی و جانبی Core | Inventory؛ بخشی از این قابلیت‌ها خارج از محدوده محصول هدف هستند و نباید بدون تصمیم صریح حذف شوند |
| `core/main.py`, `core/runner.py`, `run_core.py` | entrypoint و فرمان‌ها | run_core.py deep-read؛ سایر فایل‌ها inventory / بخش‌های منتخب |

### 3.3 Baseline و Historical

| فایل | نقش مشاهده‌شده | وضعیت / نکته |
|---|---|---|
| `src/baseline.py` | محاسبه آمار Baseline | Deep-read بخش محاسبات |
| `src/baseline_creator.py` | گردش‌کار خودکار چندسری | Deep-read بخش انتخاب سری، مسیرها و orchestration |
| `src/config.py` | بارگذاری تنظیمات آماری | Deep-read |
| `src/prepare_historical.py` | آماده‌سازی تاریخچه و Grid | Inventory؛ نیازمند بازبینی کامل توابع transform |
| `src/baseline_smooth.py`, `src/detect.py`, `src/panel_context.py`, `src/cli_ui.py`, `src/utils.py` | ابزارهای Builder و آزمایش | Inventory |
| `history_collector/config.json` | انتخاب پنل، محدوده و خروجی تاریخچه | Config-inspected |
| `history_collector/config.py`, `query_loader.py`, `README.md` | اعتبارسنجی config، SQL read-only و قرارداد CLI | Deep-read |
| `history_collector/runner.py`, `storage.py`, `extract.py`, `grafana_client.py` | دریافت، تبدیل و ذخیره تاریخچه | بخش‌هایی deep-read؛ مرور تراکنش و edge caseها باز است |
| `history_collector/tests/test_unit.py` | تست‌های Historical Collector | Inventory؛ اجرا نشده |

### 3.4 Dashboard

| فایل | نقش مشاهده‌شده | وضعیت / نکته |
|---|---|---|
| `web-dashboard/dashboard_api/shad_rubika.py` | endpoint اختصاصی SHAD/RUBIKA | Deep-read؛ منطق تشخیص مستقل و خواندن CSV مشاهده شد |
| `web-dashboard/dashboard_api/historical.py` | خواندن داده تاریخی و مقایسه روز/slot | Deep-read در انتخاب مسیر و ساخت slot |
| `web-dashboard/dashboard_api/core_services.py` | API تنظیمات و سرویس Core | Inventory؛ بخش‌های اصلی نیازمند مرور endpoint-by-endpoint |
| `web-dashboard/dashboard_api/core.py` | routeهای Core | Inventory |
| `web-dashboard/dashboard_api/collector_services.py`, `collector.py`, `monitor.py`, `security.py`, `validation.py` | APIهای جانبی | Inventory |
| `web-dashboard/server.py` | HTTP server و تزریق service namespace | Deep-read در wrapper و dispatch |
| `web-dashboard/src/ShadRubikaDashboard.tsx` | صفحه Shad/Rubika | Inventory؛ نیازمند تطبیق دقیق هر فیلد UI با API |
| `web-dashboard/src/CoreConfigPage.tsx` | فرم تنظیمات گسترده Core | بخش Baseline و محدوده‌های جانبی مشاهده شد؛ مرور کامل UI باقی است |
| `web-dashboard/src/App.tsx`, CSSها، `api/client.ts`, components و build config | رابط و ابزار build | Inventory |
| `web-dashboard/package.json` | دستورات lint/build | Deep-read |

### 3.5 Config، queryها، تست‌ها و فایل‌های ریشه

| مسیر | وضعیت |
|---|---|
| `config/collector.json`, `config/core.json`, `config/baseline.json`, `config/baseline_creator.json`, `config/detection.json` | Config-inspected؛ مقایسه کلیدهای Registry و storage انجام شد |
| `config/queries/*.json` | Inventory؛ 40 فایل query در Tree ثبت شده‌اند؛ اجرای SQL یا اتصال به Grafana انجام نشده |
| `Other-Data/*` | Inventory-only؛ snapshotهای بزرگ Grafana و اسکریپت قدیمی خارج از مسیر اصلی بررسی شده‌اند |
| `tests/*.py` | Inventory-only؛ تست‌ها اجرا نشده‌اند |
| `launch_all.bat`, `run_*.py/cmd/bat/ps1`, `scripts/*` | launcherهای اصلی در حد dispatch بررسی؛ همه مسیرهای عملیاتی روی Windows اجرا نشده‌اند |
| `README.md`, `docs/*`, `web-dashboard/README.md`, `DEPLOY.txt` | اسناد موجود به عنوان مرجع تاریخی/عملیاتی ثبت شده‌اند؛ در این مأموریت بازنویسی نشده‌اند |
| `logs/app.log` | وجود فایل ثبت شد؛ log فعلی جایگزین مشاهده اجرای زنده نیست |
| `src/__pycache__/*.pyc` | فایل‌های bytecode tracked؛ آلودگی/نگهداری repository، نه منبع حقیقت |

## 4. مواردی که عمداً اجرا نشدند

- تست Python و Dashboard اجرا نشد؛ مأموریت فقط‌خواندنی بود.
- Grafana query اجرا نشد؛ credentials و دسترسی شبکه محیط عملیاتی در این مأموریت استفاده نشد.
- فایل‌های SQLite محیط واقعی بررسی نشدند؛ فقط مسیر و کد دسترسی بررسی شد.
- Baselineهای Parquet/CSV واقعی بررسی نشدند؛ داده runtime در Tree موجود نیست.
- هیچ تستی حذف، skip یا تغییر داده نشد.

## 5. محدودیت پوشش

به علت تعداد و اندازه فایل‌ها، این گزارش **فهرست 245 فایل را پوشش می‌دهد اما ادعا نمی‌کند تک‌تک 245 فایل از ابتدا تا انتها line-by-line بازبینی شده‌اند**. عمق بررسی در جدول‌ها صریح است. برای پایان قطعی Phase 0، مرور باقی‌مانده ماژول‌های کلیدی و اجرای read-only diagnostics روی محیط واقعی باید انجام شود.
