# فاز صفر — ممیزی وضعیت موجود Core و Dashboard

**وضعیت سند:** ممیزی اولیه مبتنی بر سورس شاخه main  
**تاریخ ممیزی:** 2026-10-31  
**مخزن:** hamedalinejad/Shad_Rubika_Traffic_Anomaly  
**شاخه بررسی‌شده:** main  
**Commit مبنا:** 8a470c8ecda1dae7cdb78a38ac7593cb224798c8  
**دامنه:** Core، Dashboard، قراردادهای Collector و Historical/Baseline که مستقیماً به Core/Dashboard وابسته‌اند.

> این سند وضعیت واقعی کد موجود را توصیف می‌کند؛ وجود یک قابلیت در کد به معنی ضروری بودن آن در معماری هدف نیست. تصمیم حذف یا نگهداری در فاز یک و نیازمندی/اصلاح در فاز دو آمده است.

---

## 1. نتیجه مدیریتی

مخزن در وضعیت فعلی فقط یک دریافت‌کننده داده و یک موتور Baseline ساده نیست. طی توسعه، چندین لایه تصمیم‌گیری، تأیید، بازخورد، اولویت‌بندی، تحلیل روند، Replay، Regression، Shadow، گزارش‌گیری و Webhook به آن اضافه شده‌اند. این گسترش باعث شده مسئولیت‌های Core، API و Dashboard از مأموریت پایه فاصله بگیرند.

هسته‌ای که واقعاً برای هدف محصول لازم است:

1. دریافت نقطه‌های جدید و داده تاریخی از Grafana.
2. نگهداری داده خام و قابل ردیابی.
3. ساخت Baseline دستی یا خودکار با تنظیمات صریح.
4. ارزیابی داده زنده با قوانین لحظه‌ای قابل پیکربندی.
5. ارزیابی داده زنده در برابر Baselineهای انتخاب‌شده با قوانین قابل پیکربندی.
6. ثبت نتیجه قابل توضیح هر ارزیابی و نمایش آن در Dashboard.
7. نمایش سلامت دریافت/پردازش به‌صورت جدا از نتیجه تحلیلی.

مواردی مانند برچسب‌گذاری True/False Positive، Feedback، Auto-tuning از Feedback، تأیید اپراتور، Replay/Regression/Shadow، Ticketing و طبقه‌بندی‌های پیچیده آلارم در مأموریت پایه قرار نمی‌گیرند.

### 1.1 شاخص‌های مخزن در زمان ممیزی

| شاخص | مقدار مشاهده‌شده |
|---|---:|
| تعداد فایل‌های tracked در درخت Git | 242 |
| تعداد فایل‌های Core شامل سند معماری | 46 |
| فایل‌های Python در Core | 45 |
| فایل‌های Collector | 17 |
| فایل‌های Historical Collector | 13 |
| فایل‌های src | 12، شامل دو فایل pyc ناخواسته |
| فایل‌های Dashboard API | 10 |
| فایل‌های web-dashboard در مجموع | 42 |
| فایل‌های docs | 8 |
| فایل‌های تست Python | 22 |
| فایل‌های Query JSON | 43 |
| سری‌های Collector تعریف‌شده | 40 |
| سری‌های Collector فعال | 28 |
| سری‌های دارای تنظیمات Core | 28 |
| سری‌های دارای panel_map | 28 |
| پنل‌های انتخاب‌شده در Historical Collector | 28 |

تعداد ۲۷۸ که در خروجی درخت Git دیده می‌شود، تعداد کل entryها شامل directory و file است؛ تعداد فایل‌های واقعی ۲۴۲ است.

### 1.2 وضعیت Git و CI

- Commit فعلی main برابر 8a470c8ecda1dae7cdb78a38ac7593cb224798c8 است.
- PR شماره 8 مربوط به Baseline Creator قبلاً Merge شده است.
- PR شماره 6 با عنوان Hardening/Scalability باز و Draft است.
- شاخه PR شماره 6 برابر core/scalability-hardening است؛ در مقایسه با main، تعداد 92 commit جلو و 384 commit عقب است. این شاخه به‌شدت diverged است و Merge مستقیم آن بدون بازبینی انتخابی و حل اختلافات توصیه نمی‌شود.
- در آخرین وضعیت مشاهده‌شده روی main، Workflow مربوط به Python و Workflow مربوط به Dashboard هر دو Failure بوده‌اند.
- جزئیات Step/Log شکست از API قابل دریافت نبود؛ بنابراین علت دقیق Failure در این ممیزی قطعی اعلام نمی‌شود. صرفاً وضعیت Failure ثبت می‌شود.

---

## 2. مأموریت و مرزهای محصول

### 2.1 جریان اصلی داده

    Grafana / Data Source
            |
            v
    Live Collector
            |
            v
    Raw Point Bus (SQLite)
            |
            v
    Core Worker
       |          |
       |          +-------------------+
       v                              v
    Live Rules                  Baseline Rules
       |                              |
       +---------------+--------------+
                       |
                       v
              Evaluation Records
                       |
                       v
                Dashboard API
                       |
                       v
                  React UI

### 2.2 جریان ساخت Baseline

    Grafana Historical Query
              |
              v
      Historical Collector
              |
              v
        Raw CSV + Metadata
              |
              v
     Historical Preparation
       - clean
       - timestamp normalization
       - 2-minute grid
       - bounded gap handling
       - quality validation
              |
              v
        Baseline Builder
              |
              v
       Baseline Artifact
       - Parquet
       - CSV
       - Report
              |
              v
          Core BaselineStore

### 2.3 دو نوع ارزیابی که نباید با هم اشتباه شوند

**الف) Live Rules:** شروطی که صرفاً بر اساس نقطه جدید، نقطه قبلی، فاصله زمانی، مقدار مطلق یا رفتار کوتاه‌مدت داده اجرا می‌شوند.

**ب) Baseline Rules:** شروطی که مقدار جدید را با Baseline انتخاب‌شده برای سری، روز هفته و Slot زمانی متناظر مقایسه می‌کنند.

سلامت Collector، تأخیر منبع، نبود داده و خطای ذخیره‌سازی باید در بخش سلامت زیرساخت دیده شوند؛ این موارد نباید به‌عنوان نتیجه عادی یا غیرعادی ترافیک نمایش داده شوند.

---

## 3. معماری اجرایی موجود

### 3.1 Collector زنده

مسیر اصلی اجرا:
- run_collector.py
- collector/__main__.py
- collector/runner.py

مسئولیت‌های مشاهده‌شده:
- خواندن config/collector.json
- انتخاب سری‌های فعال
- انتخاب endpoint و query
- درخواست Grafana از طریق HTTP
- استخراج جدیدترین timestamp/value
- نرمال‌سازی timestamp
- مدیریت Retry و Freshness Retry
- کنترل هم‌زمانی درخواست‌ها
- ثبت Eventهای عملیاتی
- انتشار نقطه در SQLite Bus
- Heartbeat و گزارش وضعیت

ماژول‌های مهم:
- collector/grafana_client.py: HTTP و احراز هویت Grafana
- collector/extract.py: استخراج نقطه جدید از Frameهای Grafana
- collector/time_normalize.py: Snap کردن timestamp به Grid
- collector/schedule.py: زمان‌بندی ۲ دقیقه‌ای و Lag
- collector/bus.py: ذخیره نقطه و صف پردازش
- collector/events.py: رخدادهای عملیاتی
- collector/resilience.py: Circuit Breaker
- collector/runner.py: orchestration اصلی

Collector در حال حاضر 40 سری تعریف‌شده دارد که 28 مورد فعال‌اند. برای هر سری می‌توان bus_table جداگانه داشت، اما فایل SQLite مشترک است.

### 3.2 قرارداد نقطه زنده

ساختار TrafficPoint شامل این فیلدهاست:
- series_id
- timestamp_ms
- value
- source
- collected_at_utc
- original_timestamp_ms
- snapped

نقطه‌ها در SQLite Bus ذخیره می‌شوند و ستون processed برای صف Core استفاده می‌شود. Bus علاوه بر Queue، عملاً تاریخچه نقطه‌های جمع‌آوری‌شده را نیز نگه می‌دارد؛ در کد فعلی سیاست آرشیو/حذف قطعی برای رکوردهای processed مشاهده نشد.

### 3.3 Core

ورودی اصلی:
- run_core.py
- core/runner.py
- core/worker.py

چرخه کلی:
1. خواندن و اعتبارسنجی core.json
2. ساخت Catalog سری‌ها با استفاده از collector.json و core.json
3. اتصال به Bus
4. خواندن رکوردهای پردازش‌نشده از جدول‌های سری‌ها
5. بررسی ترتیب timestamp و جلوگیری از پردازش تکراری
6. اجرای OpsMonitor
7. اجرای HardRulesEngine
8. اجرای DriftEngine
9. اجرای Baseline Pipeline
10. اجرای MultiWindowGate
11. ثبت Detection و Alert و State
12. علامت‌گذاری نقطه به‌عنوان processed
13. ذخیره وضعیت Runtime و Baseline

مسئولیت‌های اصلی در این فایل‌ها توزیع شده‌اند:
- core/worker.py: حلقه و orchestration
- core/bus_consumer.py: مصرف صف SQLite
- core/catalog.py: Catalog سری‌ها
- core/ops_monitor.py: شروط عملیاتی SPIKE/MISSING/FLATLINE
- core/pipeline.py: ارزیابی Baseline و ثبت Detection
- core/baseline_store.py: خواندن و اعتبارسنجی Baseline
- core/detectors/: روش‌های L1 تا L4
- core/policy.py: توافق چند Detector و تصمیم
- core/stores.py: Detection، Alert، History و State

### 3.4 موتورهای موجود

| موتور | فایل | نقش فعلی |
|---|---|---|
| Ops Monitor | core/ops_monitor.py | تغییر نقطه‌ای، نبود داده، Flatline |
| L1 Percentage | core/detectors/l1_pct.py | درصد انحراف از Median |
| L2 Robust Z | core/detectors/l2_robust_z.py | انحراف مقاوم مبتنی بر MAD |
| L3 Quantile | core/detectors/l3_quantile.py | عبور از بازه صدکی |
| L4 IQR | core/detectors/l4_iqr.py | Fence مبتنی بر IQR |
| Hard | core/rules/hard.py | صفر غیرعادی و Clip |
| Drift | core/rules/drift.py | EWMA/CUSUM |
| Multi-window | core/rules/multi_window.py | تأیید بر اساس پنجره و تعداد رخداد |
| Priority | core/rules/priority.py | مرتب‌سازی و اولویت‌بندی Alert |
| Policy | core/policy.py | توافق جهت و تعداد Detectorها |

این تعداد موتور در وضعیت فعلی از نیاز پایه بیشتر است. در معماری هدف، نوع شرط می‌تواند متنوع باشد، اما نباید برای هر نوع شرط یک چرخه State، Alert و Policy جداگانه ساخته شود.

### 3.5 ذخیره‌سازی Core

در core/stores.py این جدول‌ها دیده می‌شوند:
- detections
- alerts
- alert_history
- core_processing_failures
- ops_series_state
- core_engine_state

ذخیره Feedback در core/feedback.py و ذخیره Shadow در core/shadow.py جداگانه انجام می‌شود.

Detection و Alert دو مفهوم فعلی‌اند. در معماری ساده‌شده، یک نتیجه ارزیابی باید بتواند وضعیت شرط را توضیح دهد؛ وضعیت فعال/غیرفعال شرط یا رخداد می‌تواند حفظ شود، اما نیازی به چرخه پیچیده تأیید اپراتور یا برچسب‌گذاری TP/FP نیست.

### 3.6 Baseline Store

BaselineStore:
- فایل‌های Parquet و CSV را می‌خواند.
- panel_map را می‌شناسد.
- مسیرهای چندپنلی را پشتیبانی می‌کند.
- داده عددی و وضعیت READY/INSUFFICIENT را اعتبارسنجی می‌کند.
- با تغییر امضای فایل‌ها Reload می‌شود.
- حداقل نمونه READY را از config/baseline.json می‌خواند.

این بخش از اجزای ضروری Core است و نباید با حذف قابلیت‌های جانبی تضعیف شود.

---

## 4. Historical و Baseline Builder موجود

### 4.1 Historical Collector

مسیر:
- history_collector/runner.py
- history_collector/grafana_client.py
- history_collector/query_loader.py
- history_collector/extract.py
- history_collector/storage.py

ویژگی‌ها:
- درخواست تاریخی جدا از Collector زنده
- Queryهای JSON مستقل
- بازه تاریخ قابل تنظیم
- استخراج چند نقطه در هر Query
- نگهداری مقدار خام در خروجی CSV
- فایل Metadata برای هر خروجی
- نوشتن مقاوم در برابر قطع عملیات
- انتخاب پنل‌ها با panel_files

Historical Collector عمداً از Collector زنده جداست، اما تنظیمات سری‌ها و Queryها در چند فایل مستقل تکرار شده‌اند.

### 4.2 آماده‌سازی تاریخچه

src/prepare_historical.py مسئول:
- خواندن CSV
- پاک‌سازی
- تبدیل زمان
- تولید ویژگی‌های زمانی
- محدود کردن بازه
- بررسی کیفیت
- اصلاح Grid
- پر کردن شکاف‌های کوتاه
- اعتبارسنجی قبل از Baseline

Gap Filling فقط شکاف‌های bounded و حداکثر تعداد نقطه تعریف‌شده را پر می‌کند. شکاف‌های بزرگ و مرزی دست‌نخورده باقی می‌مانند. نقاط Interpolated با point_source ثبت می‌شوند و BaselineBuilder آن‌ها را از آمار Baseline کنار می‌گذارد.

### 4.3 Baseline Builder

src/baseline.py:
- گروه‌بندی با series_id + weekday_index + slot_index
- پنجره زمانی قابل تنظیم
- تولید count، median، mad، mean، std، p10، p25، p75، p90، iqr، min، max
- تعیین READY/INSUFFICIENT
- خروجی Parquet و CSV و Report

src/baseline_creator.py:
- ساخت خودکار برای پنل‌های فعال تعریف‌شده
- دریافت تاریخچه از Grafana
- آماده‌سازی مستقل هر پنل
- اعتبارسنجی
- ساخت Baseline
- ثبت گزارش اجرای نسخه‌دار
- قفل اجرای هم‌زمان Creator

### 4.4 اختلاف تنظیمات Baseline

- config/baseline.json پنجره پیش‌فرض 60 روز دارد.
- config/baseline_creator.json پنجره خودکار 120 روز دارد.
- حداقل نمونه READY در baseline.json برابر 7 است.
- Creator در تاریخچه کوتاه می‌تواند min_samples را موقتاً کاهش دهد.
- Core در BaselineStore حداقل نمونه را از config/baseline.json و در سطح ماژول می‌خواند.

این تفاوت باید به قرارداد نسخه Baseline تبدیل شود؛ در وضعیت فعلی گزارش Builder و تفسیر Core می‌توانند با هم اختلاف داشته باشند.

---

## 5. Dashboard موجود

### 5.1 ساختار اجرایی

- web-dashboard/server.py: HTTP server و Router
- web-dashboard/dashboard_api/: API و Serviceهای داده
- web-dashboard/src/: React + TypeScript
- web-dashboard/dist/: خروجی build شده برای اجرای بدون Node روی سرور

API از SQLite با حالت read-only برای مسیرهای خواندن استفاده می‌کند. مسیرهای نوشتن تنظیمات Core با اعتبارسنجی، قفل و بررسی Revision پیاده‌سازی شده‌اند.

### 5.2 صفحات اصلی

| شناسه | صفحه | وضعیت فعلی |
|---|---|---|
| overview | Overview | خلاصه وضعیت و KPI |
| shad-rubika | SHAD + RUBIKA | نمودار، Baseline، ارزیابی نمایشی و رخداد |
| collector | Collector live | سلامت جمع‌آوری و وضعیت سری‌ها |
| logs | Event log | رخدادهای Collector |
| core | Core monitoring | Detection، Alert و شواهد |
| core-config | Core config | تنظیمات موتورهای متعدد |
| reports | Reports & exports | گزارش و خروجی |
| settings | System health | سلامت و Diagnostics |

### 5.3 تب‌های تنظیمات Core

CoreConfigPage دارای این تب‌هاست:
- Ops live
- Baseline defaults
- Series · Baseline + Ops
- Advanced
- System
- Feedback
- Webhook

تب Advanced تنظیم Hard/Drift/Multi-window را نمایش می‌دهد. تب Feedback امکان مشاهده و ثبت TP/FP/Expected و Auto-tune دارد. تب Webhook نیز تنظیمات ارسال بیرونی را ارائه می‌کند.

تنظیمات ساخت Baseline مانند window، min_samples، start date و gap-fill policy در این صفحه به‌صورت یک Baseline Builder کامل ارائه نشده‌اند؛ بخشی از آن‌ها فقط در فایل JSON یا منوی CLI هستند.

### 5.4 دو مسیر مستقل ارزیابی در Dashboard

صفحه SHAD/RUBIKA تابع _live_detection را اجرا می‌کند و از CSV مشخص‌شده در csv_fallback استفاده می‌کند. این صفحه از BaselineStore واقعی Core برای هر نقطه استفاده نمی‌کند.

در نتیجه، Dashboard می‌تواند بر اساس CSV ریشه، تصمیم نمایشی خودش را تولید کند، در حالی که Core بر اساس Parquet پنل و Policy واقعی تصمیم دیگری گرفته باشد.

این رفتار با اصل «Core تنها مرجع تصمیم» سازگار نیست و باید حذف شود.

### 5.5 Service Binding

برخی فایل‌های API برای حفظ سازگاری، با invoke و globals().update سرویس‌ها را به namespace ماژول تزریق می‌کنند. این راه‌حل مرز وابستگی صریح ایجاد نمی‌کند و برای معماری ساده‌شده باید با dependencyهای روشن جایگزین شود؛ اما در فاز پاک‌سازی نباید بدون جایگزین، routeهای فعلی قطع شوند.

---

## 6. قراردادهای زمانی و داده

### 6.1 قرارداد موجود

- فاصله هدف: 120 ثانیه
- slot_index: 0 تا 719
- timezone محاسبات Baseline: Asia/Tehran
- weekday_index: شنبه=0 تا جمعه=6
- expected_lag پیش‌فرض سری SHAD/RUBIKA: 300 ثانیه
- timestamp اصلی: epoch milliseconds
- value در Collector زنده به SQLite INTEGER تبدیل می‌شود.
- original_timestamp_ms و snapped برای ردیابی Snap موجودند.

### 6.2 اختلاف مستندات Grid

در این فایل‌ها فاز زمانی یکسان توصیف نشده است:
- config/collector.json: time_grid.phase_sec = 70
- collector/time_normalize.py: DEFAULT_PHASE_SEC = 70 و توضیح :01:10، :03:10، ...
- docs/collector-engineering.md: :01:10، :03:10، ...
- collector/schedule.py: توضیح :01، :03، :05 و phase_minute_mod=1

این اختلاف باید با timestamp واقعی خروجی Grafana و تاریخچه خام تأیید شود. تا قبل از تأیید، تغییر phase یا Snap کردن داده ممنوع است. Grid باید یک قرارداد واحد داشته باشد و تمام Collector، Historical، Baseline و Dashboard از آن استفاده کنند.

---

## 7. تنظیمات موجود و محل حقیقت هر تنظیم

| فایل | مسئولیت فعلی | نکته |
|---|---|---|
| config/collector.json | سری‌ها، endpoint، query، bus، schedule و retry | منبع اصلی سری‌های زنده |
| config/core.json | Core، مسیر Bus، Baseline map، Ops و Ruleها | بخش زیادی از تنظیمات جانبی نیز در آن است |
| config/baseline.json | پنجره و حداقل نمونه و Schema Baseline | Core و Builder از آن استفاده می‌کنند |
| config/baseline_creator.json | تاریخ شروع، پنجره خودکار، gap-fill | تنظیمات خودکار |
| history_collector/config.json | Queryها، panel_files، series_catalog، تاریخچه | بخشی از سری‌ها را دوباره تعریف می‌کند |
| config/queries/*.json | Query هر پنل | 43 فایل، 28 پنل انتخاب‌شده |
| config/detection.json | تنظیمات Detector قدیمی src/detect.py | مسیر مستقل از Core فعلی |

### 7.1 تعارض‌های مهم تنظیمات

1. مسیر SQLite Bus در collector.json و core.json هر دو وجود دارد.
2. Catalog زنده از collector.json ساخته می‌شود، اما Core BusConsumer مسیر فایل را از core.json می‌گیرد.
3. سری‌ها در collector.json، core.json، history_collector/config.json و baseline.panel_map تکرار می‌شوند.
4. پنل‌های Historical Collector مستقل از enabled سری‌های Collector انتخاب می‌شوند.
5. تنظیمات قدیمی detection.json با تنظیمات فعلی Core هم‌مسیر نیست.
6. تنظیمات min_samples و پنجره Baseline بین Builder و Core یک قرارداد واحد نسخه‌دار ندارند.

---

## 8. ذخیره‌سازی و چرخه عمر داده

| مسیر | نقش |
|---|---|
| data/bus/points.sqlite | نقطه‌های زنده و صف پردازش |
| data/events/collector_events.sqlite | رخدادهای Collector |
| data/core/detections.sqlite | نتایج Baseline Detection |
| data/core/alerts.sqlite | وضعیت Alert، History و State |
| data/raw/{panel}/ | CSV خام تاریخچه |
| data/historical/{panel}/ | داده آماده‌شده |
| data/baseline/{panel}/ | Parquet/CSV Baseline |
| data/reports/{panel}/ | گزارش آماده‌سازی و Baseline |
| data/reports/core/ | وضعیت Runtime Baseline |
| data/runtime/ | قفل و وضعیت Runtime |

در وضعیت فعلی، نقطه‌های زنده در Bus باقی می‌مانند و سیاست آرشیو/Retention مشخصی برای رکوردهای processed در Bus مشاهده نشد. همچنین Baseline Creator تاریخچه را از Grafana مجدداً می‌گیرد؛ اتصال دائمی و مشخصی برای Append کردن نقطه‌های زنده به فایل Historical آماده‌شده مشاهده نشد.

قبل از هرگونه پاک‌سازی Bus، باید تکلیف نگهداری تاریخچه زنده روشن شود؛ حذف رکوردهای processed بدون Archive می‌تواند تاریخچه را از بین ببرد.

---

## 9. یافته‌های قطعی و مهم

### F0-01 — Baseline Dashboard از منبع متفاوت با Core استفاده می‌کند
- محل: web-dashboard/dashboard_api/core_services.py:985-1030
- محل فراخوانی: web-dashboard/dashboard_api/shad_rubika.py:237 و 294
- Core از BaselineStore و panel_map استفاده می‌کند.
- صفحه SHAD از csv_fallback ریشه استفاده می‌کند.
- خروجی Creator در مسیر پنل ذخیره می‌شود.
- نتیجه: احتمال نمایش Baseline قدیمی یا ناموجود و اختلاف با Core.

### F0-02 — Dashboard موتور Detection مستقل دارد
- محل: web-dashboard/dashboard_api/shad_rubika.py:26 و 294
- تابع _live_detection از تنظیمات و Detectorهای خودش تصمیم می‌سازد.
- این تابع منبع تصمیم رسمی Core نیست.
- نتیجه: احتمال دو نتیجه متفاوت برای یک نقطه.

### F0-03 — حداقل نمونه Baseline بین Creator و Core متناقض است
- محل: src/baseline_creator.py:508-562
- محل: core/baseline_store.py:53 و 103-106
- Creator ممکن است min_samples را کاهش دهد.
- Core همچنان حداقل نمونه سراسری فایل baseline.json را اعمال می‌کند.
- نتیجه: Baseline در گزارش Creator READY و در Core INSUFFICIENT می‌شود.

### F0-04 — تنظیمات آماری Builder کامل اعمال نمی‌شوند
- محل: src/config.py:52-58
- محل: src/baseline.py:67-87 و 334
- config گزینه‌های round_to_integer و percentile_method را می‌خواند.
- Builder در محاسبات از round و percentile method="linear" ثابت استفاده می‌کند.
- نتیجه: تغییر این گزینه‌ها لزوماً رفتار محاسبات را تغییر نمی‌دهد.

### F0-05 — مسیر Historical Dashboard با ساختار پنلی همگام نیست
- محل: web-dashboard/dashboard_api/historical.py:31-45
- جست‌وجو در ریشه data/historical و چند مسیر مشخص انجام می‌شود.
- خروجی Creator در data/historical/{panel_folder}/ ذخیره می‌شود.
- نتیجه: صفحه Historical ممکن است نسخه قدیمی ریشه را بخواند یا فایل پنلی جدید را پیدا نکند.

### F0-06 — دو مسیر Bus می‌توانند از هم جدا شوند
- محل: core/catalog.py:92-101
- محل: core/worker.py:73-77
- Catalog از collector.json برای سری و جدول استفاده می‌کند.
- BusConsumer مسیر SQLite را از core.json می‌گیرد.
- نتیجه: تغییر یک فایل بدون دیگری می‌تواند Collector و Core را به دو DB متفاوت متصل کند.

### F0-07 — Query/Series Registry تکراری است
- محل: config/collector.json
- محل: config/core.json
- محل: history_collector/config.json
- محل: config/core.json → baseline.panel_map
- نتیجه: تغییر سری فعال در یک فایل الزاماً به بقیه مسیرها منتقل نمی‌شود.

### F0-08 — Launcher اشتباه برای Core
- محل: scripts/run_core.bat:10
- این اسکریپت main.py را اجرا می‌کند که Baseline Creator است، نه run_core.py.
- نتیجه: نام Launcher با کاری که انجام می‌دهد یکی نیست.

### F0-09 — Launcher داشبورد با Security Policy پیش‌فرض متناقض است
- محل: run_dashboard.bat:10-15
- محل: run_dashboard.ps1:8
- این دو Launcher به‌صورت پیش‌فرض روی 0.0.0.0 Bind می‌شوند.
- Security برای Bind غیر Loopback به Token حداقل 32 کاراکتری و HTTPS Origin صریح نیاز دارد.
- نتیجه: اجرای پیش‌فرض ممکن است به‌علت نبود متغیرهای امنیتی متوقف شود. پیش‌فرض محلی باید loopback باشد.

### F0-10 — فایل‌های Runtime ناخواسته در Git
- logs/app.log با وجود ignore شدن در Git tracked است.
- دو فایل src/__pycache__/*.pyc نیز tracked هستند.
- نتیجه: Runtime artifact و bytecode وارد مخزن شده‌اند.

### F0-11 — تست‌ها و مستندات با هم تناقض دارند
- 21 فایل تست در tests و یک فایل تست در history_collector/tests وجود دارد.
- README و برخی مستندات ادعاهایی درباره حذف مستندات/تست‌ها دارند که با Tree واقعی همخوان نیست.
- Workflow Python همچنان pytest را اجرا می‌کند.

### F0-12 — Workflowهای main شکست‌خورده‌اند
- هر دو Workflow Python و Dashboard در آخرین وضعیت مشاهده‌شده Failure بوده‌اند.
- Log جزئیات Step از اتصال فعلی قابل بازیابی نبود.
- تا دریافت Log واقعی، علت نباید حدس زده شود.

### F0-13 — Grid زمانی نیاز به یک قرارداد واحد دارد
- config و time_normalize از phase=70 ثانیه استفاده می‌کنند.
- schedule توضیح ساده‌تر :01/:03 دارد.
- قبل از هر تغییر باید timestamp واقعی Grafana و داده تاریخی بررسی شود.

---

## 10. جمع‌بندی فاز صفر

اجزای ضروری که باید حفظ شوند:
- Collector HTTP و استخراج داده
- Bus و قرارداد نقطه
- تاریخچه‌گیری Grafana
- آماده‌سازی و اعتبارسنجی Historical
- Baseline Builder دستی و خودکار
- BaselineStore و Hot Reload
- Core Worker و پردازش idempotent
- شروط زنده و شروط Baseline
- ذخیره نتیجه ارزیابی
- Dashboard API و UI برای مشاهده/تنظیم
- سلامت Collector/Core و ثبت خطاهای واقعی

اجزایی که صرفاً به دلیل وجود فعلی نباید در معماری هدف حفظ شوند:
- Feedback و TP/FP
- Auto-tune بر اساس Feedback
- Replay/Regression/Shadow
- Profile classification و پیشنهاد خودکار Threshold
- Multi-window به‌عنوان موتور مستقل
- Drift و Hard به‌عنوان موتورهای مستقل در کنار موتورهای دیگر
- Webhook و Notificationهای جانبی
- اولویت‌بندی و Taxonomy پیچیده
- گزارش‌های تکراری
- UIهای تکراری و تشخیص مستقل Dashboard

این موارد در فاز یک با مسیر فایل، وابستگی، اثر حذف و تصمیم نهایی فهرست می‌شوند.

---

## پیوست A — Inventory کامل فایل‌های مخزن در Commit مبنا

این فهرست از Git Tree شاخه main استخراج شده است. فایل‌های ignored/runtime خارج از Tree در آن وجود ندارند.

### Core (46)
- core/CORE_ARCHITECTURE.md
- core/__init__.py
- core/__main__.py
- core/baseline_contract.py
- core/baseline_store.py
- core/bus_consumer.py
- core/catalog.py
- core/config.py
- core/constants.py
- core/detectors/__init__.py
- core/detectors/base.py
- core/detectors/l1_pct.py
- core/detectors/l2_robust_z.py
- core/detectors/l3_quantile.py
- core/detectors/l4_iqr.py
- core/detectors/registry.py
- core/features.py
- core/feedback.py
- core/feedback_tune.py
- core/health.py
- core/logging_util.py
- core/main.py
- core/maintenance.py
- core/notify.py
- core/ops_monitor.py
- core/pipeline.py
- core/policy.py
- core/processors/__init__.py
- core/processors/base.py
- core/profiles/__init__.py
- core/profiles/apply.py
- core/profiles/engine.py
- core/profiles/thresholds.py
- core/regression.py
- core/replay.py
- core/reports.py
- core/rules/__init__.py
- core/rules/drift.py
- core/rules/hard.py
- core/rules/multi_window.py
- core/rules/priority.py
- core/runner.py
- core/shadow.py
- core/stores.py
- core/taxonomy.py
- core/worker.py

### Collector (17)
- collector/__init__.py
- collector/__main__.py
- collector/bus.py
- collector/config_loader.py
- collector/events.py
- collector/extract.py
- collector/grafana_client.py
- collector/progress.py
- collector/resilience.py
- collector/runner.py
- collector/runtime.py
- collector/schedule.py
- collector/schema.py
- collector/sqlite_support.py
- collector/time_display.py
- collector/time_normalize.py
- collector/ui.py

### Historical Collector (13)
- history_collector/README.md
- history_collector/__init__.py
- history_collector/__main__.py
- history_collector/config.json
- history_collector/config.py
- history_collector/extract.py
- history_collector/grafana_client.py
- history_collector/query_loader.py
- history_collector/run.py
- history_collector/runner.py
- history_collector/storage.py
- history_collector/tests/__init__.py
- history_collector/tests/test_unit.py

### Historical and Baseline Builder (12)
- src/__pycache__/prepare_historical.cpython-314.pyc
- src/__pycache__/utils.cpython-314.pyc
- src/baseline.py
- src/baseline_creator.py
- src/baseline_smooth.py
- src/cli_ui.py
- src/colors.py
- src/config.py
- src/detect.py
- src/panel_context.py
- src/prepare_historical.py
- src/utils.py

### Dashboard API (10)
- web-dashboard/dashboard_api/__init__.py
- web-dashboard/dashboard_api/collector.py
- web-dashboard/dashboard_api/collector_services.py
- web-dashboard/dashboard_api/core.py
- web-dashboard/dashboard_api/core_services.py
- web-dashboard/dashboard_api/historical.py
- web-dashboard/dashboard_api/monitor.py
- web-dashboard/dashboard_api/security.py
- web-dashboard/dashboard_api/shad_rubika.py
- web-dashboard/dashboard_api/validation.py

### Dashboard UI and assets (32)
- web-dashboard/.gitignore
- web-dashboard/DEPLOY.txt
- web-dashboard/README.md
- web-dashboard/copy-server.cjs
- web-dashboard/eslint.config.js
- web-dashboard/index.html
- web-dashboard/package-lock.json
- web-dashboard/package.json
- web-dashboard/public/favicon.svg
- web-dashboard/public/fonts/InterVariable.woff2
- web-dashboard/public/fonts/README.md
- web-dashboard/public/icons.svg
- web-dashboard/server.py
- web-dashboard/src/App.css
- web-dashboard/src/App.tsx
- web-dashboard/src/CollectorStatusPage.css
- web-dashboard/src/CollectorStatusPage.tsx
- web-dashboard/src/CoreConfigPage.css
- web-dashboard/src/CoreConfigPage.tsx
- web-dashboard/src/ShadRubikaDashboard.css
- web-dashboard/src/ShadRubikaDashboard.tsx
- web-dashboard/src/api/client.ts
- web-dashboard/src/assets/hero.png
- web-dashboard/src/assets/react.svg
- web-dashboard/src/assets/vite.svg
- web-dashboard/src/components/SimpleLineChart.tsx
- web-dashboard/src/index.css
- web-dashboard/src/main.tsx
- web-dashboard/tsconfig.app.json
- web-dashboard/tsconfig.json
- web-dashboard/tsconfig.node.json
- web-dashboard/vite.config.ts

### Configuration (49)
- config/baseline.json
- config/baseline_creator.json
- config/collector.json
- config/core.json
- config/detection.json
- config/queries/mci_babai_fg_sessions_re228.json
- config/queries/mci_babai_fw_sessions_r129.json
- config/queries/mci_babai_fw_sessions_r228.json
- config/queries/mci_babai_re130_asr1013_rx_ig.json
- config/queries/mci_babai_re130_asr1013_rx_ip.json
- config/queries/mci_babai_re130_asr1013_tx_ig.json
- config/queries/mci_babai_re130_asr1013_tx_ip.json
- config/queries/mci_babai_re230_asr1013_rx_ig.json
- config/queries/mci_babai_re230_asr1013_rx_ip.json
- config/queries/mci_babai_re230_asr1013_tx_ig.json
- config/queries/mci_babai_re230_asr1013_tx_ip.json
- config/queries/mci_bdc_edge_sessions_gsm.json
- config/queries/mci_bdc_edge_sessions_int.json
- config/queries/mci_bdc_edge_sessions_wan.json
- config/queries/mci_bdc_waf_policy_gs40_prdapinewmy.json
- config/queries/mci_bdc_waf_policy_gs85_ebcom_02.json
- config/queries/mci_bdc_waf_policy_gs91_ztracker.json
- config/queries/mci_bdc_waf_policy_ns40_prdapinewmy.json
- config/queries/mci_bdc_waf_policy_ns65_newshop.json
- config/queries/mci_bdc_waf_policy_ns85_ebcom_02.json
- config/queries/mci_bdc_waf_policy_ns91_ztracker.json
- config/queries/mci_tdc_edge_sessions_gsm.json
- config/queries/mci_tdc_edge_sessions_int.json
- config/queries/mci_tdc_edge_sessions_wan.json
- config/queries/mci_tdc_waf_policy_gs1_mci.json
- config/queries/mci_tdc_waf_policy_gs252_myapp.json
- config/queries/mci_tdc_waf_policy_gs51_map.json
- config/queries/mci_tdc_waf_policy_ns76_nobat.json
- config/queries/mci_tdc_waf_policy_ns98_feedback.json
- config/queries/mci_tohid_e805_asr1013r_rx_ip.json
- config/queries/mci_tohid_e805_asr1013r_tx_ip.json
- config/queries/mci_tohid_e806_asr1013l_rx_ig.json
- config/queries/mci_tohid_e806_asr1013l_rx_ip.json
- config/queries/mci_tohid_e806_asr1013l_tx_ig.json
- config/queries/mci_tohid_e806_asr1013l_tx_ip.json
- config/queries/mci_tohid_fg_sessions_re607.json
- config/queries/mci_tohid_fg_sessions_re608.json
- config/queries/mci_tohid_fw_sessions_re506.json
- config/queries/shad_sessions_query.json
- config/queries/shad_traffic_in_query.json
- config/queries/shad_traffic_out_query.json
- config/queries/shad_traffic_query.json
- config/queries/shad_traffic_query_nomacro.json
- config/secrets.example.json

### Documentation (8)
- docs/ALERT_QUALITY_AND_CONFIG_PRECEDENCE.md
- docs/ALERT_THRESHOLDS_AND_RESOLUTION.md
- docs/BASELINE_MULTI_PANEL.md
- docs/CORE.md
- docs/IMPLEMENTATION_ROADMAP.md
- docs/MASTER_ARCHITECTURE.md
- docs/NOC_RUNBOOK.md
- docs/collector-engineering.md

### Tests (23)
- history_collector/tests/__init__.py
- history_collector/tests/test_unit.py
- tests/test_baseline_creator.py
- tests/test_collector_freshness.py
- tests/test_core_action_routing_and_bus_fairness.py
- tests/test_core_alert_quality.py
- tests/test_core_baseline_store_integrity.py
- tests/test_core_bus_batch_efficiency.py
- tests/test_core_bus_catalog_edge_cases.py
- tests/test_core_config_api_validation.py
- tests/test_core_config_validation.py
- tests/test_core_detectors.py
- tests/test_core_feedback_maintenance_edges.py
- tests/test_core_processing_failures.py
- tests/test_dashboard_core_config_route.py
- tests/test_dashboard_history_collector.py
- tests/test_dashboard_security.py
- tests/test_dashboard_server.py
- tests/test_detection.py
- tests/test_feedback_tune.py
- tests/test_ops_monitor.py
- tests/test_parallel_collector.py
- tests/test_shad_rubika_dashboard.py

### Other and launchers (34)
- .gitattributes
- .github/workflows/python-tests.yml
- .github/workflows/web-dashboard.yml
- .gitignore
- Other-Data/Fetch-Full.py
- Other-Data/dashboard-mci-wan.json
- Other-Data/dashboard_legacy.json
- Other-Data/dashboard_v2.json
- Other-Data/datasources.json
- README.md
- data/bus/.gitkeep
- data/core/.gitkeep
- data/events/.gitkeep
- data/inbox/failed/.gitkeep
- data/inbox/new/.gitkeep
- data/inbox/processed/.gitkeep
- launch_all.bat
- logs/app.log
- main.py
- raw_collector/.gitkeep
- requirements.txt
- run_collector.py
- run_core.cmd
- run_core.py
- run_dashboard.bat
- run_dashboard.ps1
- run_dashboard.py
- run_tt_monitor.bat
- run_tt_monitor.ps1
- scripts/run_collector_loop.bat
- scripts/run_collector_once.bat
- scripts/run_collector_status.bat
- scripts/run_core.bat
- scripts/start_core.ps1

