# task-all.md — برنامه کامل پیاده‌سازی بازطراحی Core و Dashboard

**پروژه:** Shad_Rubika_Traffic_Anomaly  
**کد پایه:** commit `70a47541fa6e2384483f6fc4caaeda3f92ea24d3` (`main`)  
**مرجع اسناد:** `docs-new/` (این فایل در commit `docs-new` آخر قرار دارد)  
**هدف:** هر برنامه‌نویس بتواند از صفر (یا از وضعیت فعلی کد) تا پایان، پروژه را به‌صورت آماده اجرا و استفاده پیاده‌سازی کند.  
**اصل کلی:** اصلاح رفتار موجود و بازگرداندن محصول به مأموریت اصلی؛ نه افزودن قابلیت جدید پیچیده.  
**زمان آماده شدن مهم نیست** — فقط دقت و ریزبه‌ریز بودن مهم است.

---

## اصول حاکم بر تمام تسک‌ها

1. **Core تنها مرجع تصمیم‌گیری است.** Dashboard هیچ‌وقت Detection مستقل انجام نمی‌دهد.
2. **timestamp خام منبع (Grafana) هرگز تغییر نمی‌کند.** lag ساختاری ۳۰۰ ثانیه‌ای فقط در freshness منعکس می‌شود.
3. **سه زمان مستقل:** `source_timestamp_ms`، `collected_at_utc`، `source_lag_seconds`.
4. **Grid قطعی:** نمونه‌ها دقیقاً هر ۱۲۰ ثانیه، روی دقیقه فرد و ثانیه صفر (`:01:00, :03:00, :05:00, ...`) در Asia/Tehran.
5. **LIVE و BASELINE دو خانواده مستقل Rule هستند.**
6. **Baseline نسخه immutable با Manifest و checksum دارد.** انتشار اتمیک است.
7. **داده خام، صف و Baselineهای موجود بدون تصمیم مهاجرت و حفاظت حذف نمی‌شوند.**
8. **قابلیت‌های خارج از Scope پایه حذف یا از مسیر اصلی خارج می‌شوند** (بعد از بررسی وابستگی).
9. هر تغییر با بررسی دستی مطابق بخش ۱۱ (زمان و منطقه زمانی Asia/Tehran) همراه باشد.
10. CI خارج از گیت این بازطراحی است (طبق درخواست مالک).
11. **هیچ تست خودکاری ساخته یا نگه‌داشته نمی‌شود.** هر جا در این فایل «تست» آمده، منظور بررسی دستی روی سیستم خود طبق بخش ۱۱ است.
12. **بسته شدن خودکار Alert** وقتی Rule دیگر MATCH نیست حفظ می‌شود؛ این با تأیید انسانی (ACK) فرق دارد و حذف نمی‌شود.
13. **قابلیت‌های پایداری زیرساخت** (فهرست در بخش «حفظ‌شونده‌ها») جزو Scope اضافه نیستند و نباید حذف شوند.

### مأموریت نهایی محصول (Scope پایه)

- دریافت زنده از Grafana
- دریافت و نگهداری تاریخچه خام
- آماده‌سازی داده تاریخی و ساخت Baseline دستی/خودکار
- تعریف و اجرای شروط LIVE (مستقل از Baseline)
- تعریف و اجرای شروط BASELINE (متکی به نسخه مشخص Baseline)
- ثبت Evaluation قابل توضیح برای هر Rule در Core
- نمایش داده، Baseline، Rule، Evaluation و سلامت سیستم در Dashboard

### خارج از Scope پایه (نباید به هسته بازگردند)

ML/Prediction، Feedback/TP-FP، ACK انسانی، Ticketing، Replay/Regression/Shadow، Auto-tuning، Webhook، موتورهای پیچیده موازی، Profile classification، Multi-window مستقل، Priority/Drift/Hard engineهای مستقل، صفحات و گزارش‌های تکراری.

---

## فیلتر هدف و اولویت‌بندی (قبل از شروع هر تسک بخوان)

**هدف فقط این هفت مورد است:** (۱) دریافت زنده از Grafana، (۲) تاریخچه خام، (۳) ساخت Baseline دستی و خودکار، (۴) Rule از نوع LIVE، (۵) Rule از نوع BASELINE، (۶) Evaluation قابل توضیح در Core، (۷) Dashboard برای نمایش و مدیریت بدون تشخیص مستقل.

**آزمون هر تسک:** اگر مستقیماً یکی از این هفت مورد یا اجرای درست سه سرویس را ممکن نمی‌کند، جزو هدف نیست و به لایه B یا C می‌رود.

| لایه | معنی | تسک‌ها |
|---|---|---|
| **A — هسته** | مسیر مستقیم هدف؛ ترتیب ۱۲ مرحله PHASE_2 بخش چهارم | 0.1، 0.2، 0.3 (حداقلی)، 0.5؛ 1.1 تا 1.4.1؛ 1.5 (فقط حالت‌های تازه/stale)؛ 2.1 تا 2.3؛ 3.1 تا 3.3؛ 4.1 تا 4.5 و 4.7؛ 5.1 تا 5.6؛ 6.1 تا 6.3 و 6.5؛ 7.1 تا 7.7؛ 8.x؛ 9.x؛ 10.x؛ 11.x |
| **B — سخت‌سازی** | فقط بعد از تحقق DoD لایه A، یا اگر مانع مستقیم هدف شد | 1.5 (حالت‌های تفکیکی بیشتر)، 2.4، 2.5، 3.4، 4.6، 6.4 |
| **C — کمکی** | خارج از مأموریت؛ اختیاری | 0.4 |

قواعد:
- تسک جدید که به یکی از هفت مورد وصل نشود، اضافه نمی‌شود.
- TASK-0.3 فقط ثابت‌ها و اعتبارسنجی Grid و Manifest باشد؛ چارچوب جدید ساخته نشود.
- TASK-3.3 در لایه A فقط یعنی تأیید رفتار فعلی: تعارض ثبت شود و مقدار اول بی‌صدا بازنویسی نشود.
- لایه B هیچ‌وقت جلوی اجرای لایه A را نمی‌گیرد.

---

## حفظ‌شونده‌ها (قبل از هر حذف یا بازنویسی بخوان)

### اجزایی که باید بمانند (مصوب Phase 1)

| جزء | مسیر | تصمیم |
|---|---|---|
| Live Collector، Grafana Client، Extractor | `collector/` | حفظ؛ فقط قرارداد زمان و Poll اصلاح شد |
| Scheduler | `collector/schedule.py` | حفظ؛ sample phase جدا از availability phase |
| Point Bus | `collector/bus.py` | حفظ؛ بدون Purge ناایمن |
| Events و Resilience | `collector/events.py`, `resilience.py` | حفظ در حد سلامت و پایداری |
| Historical Collector | `history_collector/` | حفظ |
| Historical Preparation | `src/prepare_historical.py` | حفظ و همسان‌سازی Grid |
| Baseline Builder و Automatic Creator | `src/baseline.py`, `src/baseline_creator.py` | حفظ؛ اصلاح انتشار نسخه |
| Baseline Store | `core/baseline_store.py` | حفظ؛ تنها مرجع Core |
| Core Worker و Consumer | `core/worker.py`, `core/bus_consumer.py` | حفظ و ساده‌سازی |
| Evaluation/Alert persistence | `core/stores.py` یا Store مستقل | حفظ مفهوم؛ ساده‌سازی schema |
| Dashboard API و React UI | `web-dashboard/dashboard_api/`, `web-dashboard/src/` | حفظ، ساده‌سازی، بازطراحی |
| Launcherهای اصلی | `run_collector.py`, `run_core.py`, `run_dashboard.py` | حفظ و اصلاح |
| گزارش کیفیت داده و گزارش ساخت Baseline | خروجی Baseline Builder | حفظ |

### قابلیت‌های پایداری که حذف نمی‌شوند

retry و timeout محدود؛ جلوگیری از درج تکراری و پردازش دوباره منطقی؛ کنترل Out-of-order؛ جداسازی خطای یک سری از سری‌های دیگر؛ کنترل هم‌زمانی Collector؛ قفل single-writer در Core؛ اعتبارسنجی تنظیمات و فایل Baseline؛ ذخیره اتمیک Config؛ ثبت رخدادهای عملیاتی ضروری؛ نگهداری داده خام و provenance؛ recovery و عدم ACK زودهنگام.

---

## پیش‌نیاز و راه‌اندازی محلی (قبل از همه تسک‌ها)

۱. **Python:** نسخه ۳.۱۲ یا جدیدتر (حداقل ۳.۹ به‌خاطر `zoneinfo`). روی ویندوز برای `history_collector` (دریافت تاریخچه) این بسته هم لازم است: `python -m pip install tzdata`. نصب وابستگی‌ها از ریشه پروژه:
   `python -m pip install -r requirements.txt`
   (روی نسخه portable ویندوز: `bin\python\python.exe -m pip install -r requirements.txt`)
۲. **Node.js:** نسخه LTS جدید (پیشنهاد: ۲۲ یا بالاتر؛ نسخه دقیق را Vite تعیین می‌کند و اگر `npm ci` درباره engine هشدار داد، Node را ارتقا بده). فقط برای ساخت داشبورد لازم است. از پوشه `web-dashboard`:
   `npm ci` سپس `npm run build`. خروجی در `web-dashboard/dist` ساخته می‌شود. بدون این پوشه، `run_dashboard.py` اجرا نمی‌شود.
۳. **اعتبار Grafana:** فایل `config/secrets.example.json` را به `config/secrets.json` کپی کن و مقدار `grafana_user` و `grafana_password` را پر کن. یا متغیرهای محیطی `GRAFANA_USER` و `GRAFANA_PASSWORD` را تنظیم کن. فایل `secrets.json` نباید وارد Git شود (TASK-0.4).
۴. **پوشه‌های داده:** در ریپو فقط `data/bus`، `data/core`، `data/events`، `data/inbox` و `logs` هستند. پوشه‌های `data/baseline`، `data/reports`، `data/historical` و `data/raw` در ریپو **نیستند** و برنامه‌ها هنگام اولین استفاده آن‌ها را می‌سازند. اگر خطای نبودن مسیر دیدی، پوشه را دستی بساز.

### ترتیب اجرای محلی (سه پنجره جدا)

| پنجره | دستور | توضیح |
|---|---|---|
| ۰ (یک‌بار) | `python run_collector.py init` | ساخت جدول‌های صف و پایگاه رویدادها |
| ۰ | `python run_collector.py ping` | بررسی اتصال و ورود به Grafana (دستور `status` فقط آمار صف و رویدادها را نشان می‌دهد) |
| ۱ | `python run_collector.py loop` | دریافت زنده و نوشتن در صف |
| ۲ | `python run_core.py loop` | اجرای Worker (دقت: بدون `loop` فقط یک Snapshot گرفته می‌شود و Worker اجرا نمی‌شود) |
| ۳ | `python run_dashboard.py` | داشبورد روی `http://127.0.0.1:8765` (پورت با `DASHBOARD_PORT` تغییر می‌کند) |
| جدا | `python main.py` | Baseline Creator؛ گزینه ۱۱ = ساخت خودکار |

ترتیب پیشنهادی: Collector، سپس Core، سپس Dashboard.

---


## بخش ۰ — آماده‌سازی و تثبیت قراردادها (قبل از هر تغییر کد)

### TASK-0.1 — خواندن و درک کامل اسناد مرجع
**شرح:** تمام فایل‌های `docs-new/` را بخوان و خلاصه قراردادهای قطعی را در ذهن نگه دار.  
**فایل‌ها:**  
- `PHASE_0_CURRENT_STATE_AUDIT.md`  
- `PHASE_0_ARCHITECTURE_CONTRACTS_TO_FREEZE.md`  
- `PHASE_0_FINDINGS_AND_GAPS.md`  
- `PHASE_0_DATA_FLOW.md`  
- `PHASE_0_CONFIG_AND_DATABASE_MAP.md`  
- `PHASE_0_SIGN_OFF.md`  
- `PHASE_1_SCOPE_CLEANUP.md`  
- `PHASE_2_BUGS_AND_FINAL_REQUIREMENTS.md`  
- `README.md`  
**معیار پذیرش:** بتوانی شش قرارداد اصلی (TimeGrid، RawPoint، Series Registry، Storage، Baseline، Rule/Evaluation) را بدون نگاه کردن به سند بازگو کنی.

### TASK-0.2 — بازرسی read-only وضعیت فعلی تولید (اولین گام عملیاتی Phase 1)
**شرح:** بدون هیچ UPDATE/DELETE، وضعیت واقعی را ثبت کن.  
**اقدامات:**
1. خروجی خام Grafana برای سری `SHAD_RUBIKA_TRAFFIC` (حداقل ۲–۳ روز): تأیید کن که همه نمونه‌ها دقیقه فرد + ثانیه صفر دارند و فاصله متوالی دقیقاً ۱۲۰٬۰۰۰ میلی‌ثانیه است. در ساعت `:10` آخرین نمونه `:05` و در `:12` آخرین نمونه `:07` باشد.
2. کوئری‌های read-only روی `data/bus/points.sqlite`:
   > روی ویندوز اگر `sqlite3` نصب نیست، از پایتون استفاده کن: `python -c "import sqlite3; c=sqlite3.connect('file:data/bus/points.sqlite?mode=ro', uri=True); print(c.execute('<SQL>').fetchall())"`. حالت `mode=ro` تضمین می‌کند فقط خواندن انجام شود.
   ```sql
   -- تعداد نمونه‌های خارج از grid (باید صفر باشد)
   SELECT COUNT(*) FROM points
   WHERE series_id = 'SHAD_RUBIKA_TRAFFIC' AND timestamp_ms % 120000 != 60000;

   -- تعداد فاصله‌های غیر ۱۲۰ ثانیه‌ای
   WITH o AS (
     SELECT timestamp_ms AS t,
            LAG(timestamp_ms) OVER (ORDER BY timestamp_ms) AS p
     FROM points WHERE series_id = 'SHAD_RUBIKA_TRAFFIC'
   )
   SELECT COUNT(*) FROM o WHERE p IS NOT NULL AND t - p != 120000;

   -- بازه، تعداد کل و وضعیت پردازش
   SELECT MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*), SUM(processed = 0)
   FROM points WHERE series_id = 'SHAD_RUBIKA_TRAFFIC';
   ```
3. فهرست `data/baseline/*/` و `data/reports/*/` با اندازه و تاریخ اصلاح. از گزارش هر Baseline: `min_samples_used`، تعداد READY و INSUFFICIENT، بازه تاریخی. مقایسه تعداد ردیف CSV و Parquet. بررسی `data/reports/core/baseline_runtime_status.json`.
4. تأیید اینکه `collector/bus` و `core/bus_consumer` از همان فایل و جدول می‌خوانند/می‌نویسند.

**معیار پذیرش:** نتایج ثبت شده و اگر با قرارداد نمی‌خوانند، قرارداد قبل از کد بازنگری شود. مالک شش قرارداد را تأیید کرده باشد.

### TASK-0.3 — تعریف قراردادهای قطعی در کد (بدون تغییر رفتار هنوز)
**لایه A (حداقلی):** فقط ثابت‌ها و اعتبارسنجی؛ بدون ساخت چارچوب جدید.
**شرح:** یک ماژول مشترک برای قراردادها ایجاد کن که همه بخش‌ها از آن استفاده کنند.  
**فایل پیشنهادی:** `src/contracts/` یا `core/contracts/`  
**محتوا:**
- `TimeGridContract`: timezone=`Asia/Tehran`, interval_ms=120000, phase_sec=60 (modulo 120), labels = odd-minute + second=0, off_grid_policy = reject یا quality-flag (بدون snap).
- `RawPointContract`: فیلدهای اجباری `series_id`, `source_timestamp_ms`, `value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity`, `grid_status`, `schema_version`.
- `SeriesRegistryContract`: شناسه پایدار، enabled، query identity/hash.
- `BaselineManifestContract`: تمام فیلدهای الزامی Manifest.
- `RuleContract` و `EvaluationContract`: MATCH / NO_MATCH / SKIPPED / ERROR.

**معیار پذیرش:** بررسی واحد برای هر قرارداد (محاسبه slot، اعتبارسنجی timestamp، ساخت Manifest نمونه).

---

### TASK-0.4 — جلوگیری از commit شدن اسرار
**لایه C (کمکی):** خارج از مأموریت؛ اختیاری.
**شرح:** به `.gitignore` اضافه شود: `config/secrets.json` و `config/secrets.local.json`. اگر قبلاً commit شده، از ریپو حذف و رمز تغییر داده شود.
**معیار بررسی دستی:** `git check-ignore -v config/secrets.json` مسیر را نشان دهد.

---


### TASK-0.5 — جدول تصمیم تنظیمات و ذخیره‌سازی (مرجع کار)

| مورد | وضعیت فعلی | تصمیم هدف |
|---|---|---|
| `config/collector.json` | ۴۰ سری (۲۸ فعال)، مسیر Bus، time_grid، Poll | منبع واحد Registry (TASK-2.1) |
| `config/core.json` | Bus، baseline.panel_map، time، ۲۸ سری، و بخش‌های detectors | Bus path و panel_map از Registry؛ بخش‌های خارج از Scope کنار بروند (TASK-10.4) |
| `config/baseline.json` | `min_samples_ready=7`، کلید گروه، `value_policy` | min_samples مؤثر داخل Manifest؛ گزینه‌های بی‌اثر یا اعمال شوند یا حذف (TASK-4.5) |
| `config/baseline_creator.json` | بازه ۱۲۰ روز، حداکثر ۲ نقطه gap fill | حفظ؛ مقدار مؤثر در Manifest ثبت شود |
| `config/detection.json` | تشخیص Legacy/مستقل | روشن شود در مسیر تولید استفاده می‌شود یا نه؛ اگر نه، کنار برود (TASK-10) |
| `history_collector/config.json` | بازه تاریخ، فهرست سری و پنل‌ها | از Registry مشتق یا اعتبارسنجی شود |
| `config/queries/*.json` | ۴۳ فایل Query | هر Query با query identity/hash به Registry وصل شود |
| `data/bus/points.sqlite` | صف + آخرین نقاط | صف تحویل کار؛ بدون Purge بدون Archive (TASK-2.4) |
| `data/events/collector_events.sqlite` | رخدادهای Collector | حفظ |
| `data/core/detections.sqlite` و `alerts.sqlite` | تاریخچه تصمیم و وضعیت Alert | به دفتر Evaluation واحد تبدیل شوند (TASK-5.6) |
| `data/core/alert_feedback.sqlite`، `shadow_decisions.sqlite`، `notify_log.sqlite` | Feedback، Shadow، Notification | خارج از Scope؛ داده نگه داشته شود، کد کنار برود (TASK-10) |
| `data/baseline/<panel>/`، `data/reports/<panel>/` | Baseline و گزارش هر پنل | نسخه‌دار و immutable (TASK-4.3) |
| `data/reports/core/baseline_runtime_status.json` | وضعیت Baseline در Core | از Manifest/active pointer بیاید |

**معیار بررسی دستی:** هیچ ردیفی از این جدول بدون تصمیم مشخص نماند.

---

## بخش ۱ — اصلاح قرارداد زمان و زمان‌بندی Poll (P0-01 و P0-02)

### TASK-1.1 — اصلاح `collector/time_normalize.py`
**وضعیت:** ✅ انجام شد در commit `70a4754`: snap حذف شد، فاز ۶۰ ثانیه‌ای فعال است، و نمونه‌های خارج از grid گزارش می‌شوند.
**شرح:**  
- `DEFAULT_PHASE_SEC` را از ۷۰ به ۶۰ تغییر بده.  
- تابع `check_grid_timestamp_ms` (یا معادل) را طوری بنویس که نمونه‌های روی grid را بدون تغییر بپذیرد و نمونه خارج از grid را گزارش کند (بدون انتقال به slot دیگر).  
- snap خاموش حذف شود.  
- فرض قدیمی `:01:10` از کد و کامنت‌ها حذف شود (انجام شد در کد).

**معیار پذیرش:**  
- timestamp روی `:01:00, :03:00, ...` بدون تغییر پذیرفته شود.  
- timestamp با ثانیه غیرصفر یا دقیقه زوج رد یا با `grid_status=off_grid` علامت‌گذاری شود.  
- بررسی دستی: نمونه `:01:00` پذیرفته و `:01:10` رد شود (بخش ۱۱، TASK-11.1).

### TASK-1.2 — اصلاح زمان‌بندی Poll در `collector/schedule.py` و `config/collector.json`
**وضعیت:** ✅ انجام شد در commit `70a4754`: `phase_minute_mod = 0` و Poll روی دقیقه زوج.
**شرح:**  
- `phase_minute_mod` از ۱ (دقیقه فرد) به ۰ (دقیقه زوج) تغییر کند.  
- Poll روی مرز دقیقه زوج + `collect_delay_seconds` (مثلاً ۲۲ ثانیه) اجرا شود.  
- دلیل: نمونه `:07:00` حدود ساعت `:12` قابل مشاهده می‌شود؛ بنابراین availability boundary روی دقیقه زوج است.  
- زمان Poll نباید timestamp نمونه را تغییر دهد.

**معیار پذیرش:**  
- با fake-clock، Poll بعد از مرز دسترسی مورد انتظار اجرا شود.  
- بررسی‌های deterministic برای مرز ساعت، روز و هفته + Asia/Tehran تأیید شوند.

### TASK-1.3 — جداسازی سه زمان در Collector و Bus
**شرح:**  
- در مدل `TrafficPoint` و جدول Bus، فیلدهای `source_timestamp_ms`, `collected_at_utc`, `source_lag_seconds` به‌صورت مستقل نگه داشته شوند.  
- lag از timestamp خام محاسبه شود (نه از snapped).  
- مقدار خام و timestamp خام منبع قابل ردیابی باقی بمانند.  
- `original_timestamp_ms` و `snapped` اگر وجود دارند، در Bus هم persist شوند یا جایگزین شوند با فیلدهای جدید.

**معیار پذیرش:**  
- بعد از درج یک نقطه، هر سه مقدار در SQLite قابل خواندن باشند.  
- lag تقریبی ۳۰۰ ثانیه + چند ثانیه تأخیر دریافت باشد.

### TASK-1.4 — همسان‌سازی Grid در Core و Historical
**شرح:**  
- `core/features.py` و `src/prepare_historical.py` باید از همان `TimeGridContract` استفاده کنند.  
- slot_index فقط برای timestampهای معتبر grid محاسبه شود.  
- ثانیه و میلی‌ثانیه اعتبارسنجی شوند.  
- weekday mapping: شنبه=0 تا جمعه=6 (مطابق قرارداد فعلی پروژه).

**معیار پذیرش:**  
- یک timestamp معتبر grid در Collector، Historical و Core به همان slot و weekday نگاشت شود.  
- بررسی مشترک برای این قرارداد وجود داشته باشد.

### TASK-1.4.1 — تکمیل TASK-1.4: فرمول Slot و حذف fallbackهای قدیمی
- برای timestamp معتبر grid: `slot_index = (hour*60 + minute - 1) // 2` (برای دقیقه فرد، معادل `(hour*60 + minute)//2`). دقیقه زوج **باید رد شود** و نباید بی‌صدا در Slot قرار بگیرد.
- منطق fallback فرد/زوج در `web-dashboard/dashboard_api/historical*` و نادیده‌گرفتن ثانیه در `core/features.py` حذف یا با `TimeGridContract` جایگزین شود.
- `history_collector/config.json` فاصله بازه را با ثانیه صفر تعریف می‌کند؛ بازه‌ها باید با grid سازگار بمانند.

### TASK-1.5 — حالت‌های freshness و staleness (C-03)
**لایه A/B:** حالت‌های «تازه» و «stale» لایه A است (لازم برای Live Data). تفکیک بقیه حالت‌ها لایه B است.
**شرح:** وضعیت هر دریافت یکی از این‌ها باشد و جدا ثبت و نمایش داده شود:
- نمونه جدید و تازه؛
- تکراری / نمونه جدیدی نیست؛
- منبع با تأخیر (stale)؛
- خراب یا خارج از grid؛
- خطای ارتباط (transport failure).

قواعد:
- timestamp تکراری وقتی نمونه بعدی هنوز موعدش نرسیده، قطعی منبع حساب نمی‌شود.
- lag ساختاری ۳۰۰ ثانیه با زمان درخواست HTTP و تأخیر Scheduler اشتباه گرفته نشود.
- آستانه stale = ۳۰۰ ثانیه + tolerance صریح، نسبت به مرز دسترسی مورد انتظار.
- نبود نمونه جدید، نقطه صفر جدید نیست؛ نقطه قبلی نگه داشته می‌شود و freshness جدا گزارش می‌شود.

**معیار بررسی دستی:** دو چرخه پشت‌سرهم بدون نمونه جدید → وضعیت «تکراری» نه «قطع منبع»؛ قطع شبکه → «transport failure».

---

## بخش ۲ — تثبیت Series Registry و Bus Path (P1-01 و P1-02)

### TASK-2.1 — ایجاد Canonical Series Registry
**شرح:**  
- یک منبع واحد برای شناسه سری‌ها تعریف کن (پیشنهاد: `config/collector.json` به‌عنوان منبع واحد یا یک فایل جدید `config/series_registry.json`).  
- بقیه فایل‌ها (`core.json`, `history_collector/config.json`, `panel_map`, query JSONها) از آن مشتق یا اعتبارسنجی شوند.  
- هر سری دارای: `series_id` پایدار، enabled، query identity/hash، bus_table (در صورت نیاز).

**معیار پذیرش:**  
- اضافه/حذف/تغییر نام یک سری فقط در یک جا انجام شود و بقیه با اسکریپت یا validation هماهنگ شوند.  
- بررسی دستی: Registry و Bus path در Collector و Core یکی باشند.

### TASK-2.2 — یکسان‌سازی مسیر Bus
**شرح:**  
- مسیر SQLite Bus فقط در یک جا تعریف شود.  
- Collector و Core هر دو از همان مرجع بخوانند.  
- در startup هر دو سرویس، مسیر مطلق resolved و table mapping لاگ شود.  
- اگر mismatch وجود داشته باشد، سرویس نباید به‌صورت ظاهراً سالم اجرا شود.

**معیار پذیرش:**  
- تغییر مسیر در یک کانفیگ، هر دو طرف را تحت تأثیر قرار دهد.  
- بررسی یا health-check mismatch را تشخیص دهد.

### TASK-2.3 — اعتبارسنجی یکسان نام جدول SQLite
**شرح:**  
- یک validator مشترک برای identifier جدول (حرف/underscore اول + alphanumeric/underscore).  
- هر دو طرف (Collector و Core) از همان validator استفاده کنند.

**معیار پذیرش:**  
- نام جدولی که یکی قبول می‌کند، دیگری هم قبول کند.

### TASK-2.4 — قرارداد Queue و History (P1-08، C-05)
**لایه B (سخت‌سازی).** تا آن زمان قاعده ساده: هیچ چیز در Bus حذف نشود.
**شرح:**
- Bus فقط صف تحویل کار است، نه تاریخچه بلندمدت. تحویل at-least-once و نوشتن Evaluation idempotent.
- هیچ retention یا purge قبل از اثبات Archive و Restore فعال نشود.
- در کد فعلی `core/maintenance.py` حذف روزانه دارد: `notify_log` و `shadow` پس از ۳۰ روز، و `detections` و `feedback` فقط اگر مدت نگهداری غیرصفر تنظیم شود. هر Purge روی داده تصمیم باید غیرفعال یا مشروط به Archive باشد.
- قرارداد Archive/Restore قبل از هر کاهش retention نوشته و روی سیستم خودت یک‌بار بررسی شود.

**معیار بررسی دستی:** retention تصمیم و Bus در حالت پیش‌فرض چیزی را حذف نکند؛ تعداد ردیف‌ها قبل و بعد یک چرخه maintenance برابر باشد.

### TASK-2.5 — HistoricalStore واحد (F-010، P1-03، C-06)
**لایه B (سخت‌سازی).**
**شرح:**
- یک API دسترسی به تاریخچه با کلید `series_id` (و Registry) تعریف شود؛ کشف مسیر فایل در سرویس‌های UI تکرار نشود.
- Creator داده را در پوشه هر پنل می‌نویسد (`data/raw|historical|baseline/<panel>/`)؛ Dashboard باید همان ساختار را بخواند، نه فایل‌های سطح بالا یا fallback قدیمی.
- استخراج‌های خام منبع immutable و با بازه و query hash ثبت شوند.

**معیار بررسی دستی:** بعد از ساخت Baseline یک پنل، Dashboard تاریخچه تازه همان پنل را نشان دهد، نه فایل قدیمی سطح بالا.

---

## بخش ۳ — قرارداد RawPoint و کیفیت داده (P0-03 و P1-06)

### TASK-3.1 — تعریف و پیاده‌سازی RawPoint کامل
**شرح:**  
هر نقطه در صف باید حداقل این فیلدها را داشته باشد:  
- `series_id`  
- `source_timestamp_ms` (دقیق از Grafana)  
- `value_raw` (بدون تبدیل واحد یا rounding خاموش)  
- `collected_at_utc`  
- `source_lag_seconds`  
- `source/query identity` و query hash  
- `grid_status` / data-quality status  
- `schema_version`  

**معیار پذیرش:**  
- بعد از ingestion، تمام فیلدها در Bus موجود باشند.  
- هیچ unit conversion بدون شناخت واحد منبع انجام نشود.

### TASK-3.2 — جلوگیری از تبدیل مقدار نامعتبر به صفر
**شرح:**  
- در Collector، Core و Dashboard: مقدار نامعتبر یا missing هرگز به `0.0` تبدیل نشود.  
- صفر واقعی، مقدار نامعتبر و مقدار غایب سه وضعیت متفاوت باشند.  
- در Evaluation و نمایش، وضعیت invalid/missing حفظ شود.

**معیار پذیرش:**  
- بررسی واحد: ورودی غیرعددی → invalid، نه صفر.  
- Dashboard و Core مقدار invalid را به‌عنوان ترافیک صفر نمایش ندهند.

### TASK-3.3 — سیاست revision برای timestamp تکراری
**لایه A (حداقلی):** فقط تأیید رفتار فعلی؛ سیاست revision کامل لایه B است.
**شرح:**  
- کلید یکتا فعلاً `(series_id, timestamp_ms)` است و first-write-wins.  
- سیاست منبع برای اصلاح نقطه مشخص شود (immutable یا revisioned).  
- تا تصمیم نهایی، conflict آشکار و قابل ردیابی باشد و مقدار قبلی بی‌صدا بازنویسی نشود.

**معیار پذیرش:**  
- درج مجدد با مقدار متفاوت → conflict log/event، بدون overwrite خاموش.

### TASK-3.4 — واحد مقدار و سیاست نبود داده (C-15)
**لایه B (سخت‌سازی).** قاعده «بدون تبدیل واحد» همچنان برای همه تسک‌ها برقرار است.
- هیچ تبدیل یا normalization واحد قبل از تأیید و نسخه‌دار شدن واحد معیار منبع انجام نشود.
- نبود نمونه جدید یا مقدار نامعتبر به صفر تبدیل نشود (ادامه TASK-3.2).
- مقدار و واحد در Evaluation هم ثبت شود.

**معیار بررسی دستی:** مقدار ذخیره‌شده در Bus با مقدار خام Grafana برابر باشد (بدون rounding).

---

## بخش ۴ — Baseline: Manifest، readiness و انتشار اتمیک (P0-05, P0-06, P0-07, P1-04)

### TASK-4.1 — تعریف Manifest الزامی برای هر نسخه Baseline
**شرح:** هر نسخه Baseline باید Manifest شامل این موارد داشته باشد:  
- `baseline_id`, `series_id`  
- builder/schema version  
- `created_at_utc`  
- source/query identity و hash  
- بازه ورودی  
- timezone و Grid contract version  
- **effective min_samples**  
- gap/interpolation/provenance policy  
- آمار و تعداد READY/INSUFFICIENT  
- artifact paths و SHA-256 checksums  

**معیار پذیرش:**  
- هر build موفق Manifest معتبر تولید کند.  
- Core فقط از effective min_samples داخل Manifest استفاده کند (نه global constant پنهان).

### TASK-4.2 — یکسان‌سازی readiness بین Creator و Core
**شرح:**  
- Creator دیگر min_samples را به‌صورت پنهان کاهش ندهد مگر اینکه صریحاً در تنظیمات و Manifest منعکس شود.  
- Core مقدار effective را از Manifest نسخه فعال بخواند.  
- READY با count ناکافی پذیرفته نشود.  
- هیچ fallback پنهان به Global Constant وجود نداشته باشد.

**معیار پذیرش:**  
- اگر Creator با min_samples=2 build کند و در Manifest ثبت کند، Core همان ۲ را بپذیرد.  
- اگر Manifest نداشته باشد یا ناسازگار باشد، Baseline قابل استفاده نباشد.

### TASK-4.3 — انتشار immutable و اتمیک Baseline
**شرح:**  
1. ساخت در مسیر موقت / نسخه جدید.  
2. تولید تمام Artifactها (CSV, Parquet, Report) + Manifest + checksum.  
3. اعتبارسنجی کامل سازگاری نسخه.  
4. تغییر active pointer فقط پس از آماده بودن همه Artifactها.  
5. حفظ نسخه قبلی در صورت شکست.  
6. امکان rollback به نسخه قبلی.

**وضعیت انتشار:** BUILDING → VALIDATING → READY_TO_PUBLISH → PUBLISHED → RETIRED.

**معیار پذیرش:**  
- crash بین جایگزینی فایل‌ها باعث نشود Core و Dashboard نسخه‌های متفاوت ببینند.  
- rollback کار کند.  
- CSV و Parquet از همان نسخه باشند.

### TASK-4.4 — یک منبع حقیقت برای Baseline
**شرح:**  
- Core از `core/baseline_store.py` (BaselineStore) استفاده کند.  
- Dashboard فقط metadata و داده همان نسخه فعال را بخواند.  
- CSV صرفاً Export باشد، نه منبع دوم تصمیم.  
- نسخه Baseline در هر Evaluation ثبت شود.

**معیار پذیرش:**  
- هیچ مسیر CSV fallback برای تصمیم‌گیری در Dashboard باقی نماند.  
- بررسی parity: Core و Dashboard همان نسخه را می‌بینند.

### TASK-4.5 — اعمال واقعی تنظیمات آماری Baseline
**شرح:**  
- گزینه‌هایی مثل `ROUND_STATS_TO_INT` و `PERCENTILE_METHOD` یا واقعاً در محاسبه اعمال شوند یا از Config و UI حذف شوند.  
- مقدار مؤثر در Manifest قابل مشاهده باشد.

**معیار پذیرش:**  
- تغییر config واقعاً روی آمار تأثیر بگذارد یا گزینه حذف شود.

### TASK-4.6 — تکمیل Manifest و Provenance gate
**لایه B (سخت‌سازی).** فیلدهای Manifest خارج از PHASE_2 بخش ۴.۱ و gate کیفیت provenance.
فیلدهای زیر به Manifest (TASK-4.1) اضافه شوند:
- raw input hash و بازه درخواستی و بازه مؤثر؛
- الگوریتم آمار و روش percentile؛
- تعداد observed، interpolated، repaired و unknown؛
- خلاصه اعتبارسنجی (validation summary).

سیاست فعلی: Builder نمونه `interpolated` را حذف می‌کند ولی `unknown` و `repaired` را نگه می‌دارد؛ فایل‌های قدیمی بدون provenance `unknown` می‌شوند. باید یک gate کیفیت تعریف شود که Core فقط Baselineهای با provenance قابل‌قبول را بپذیرد، یا سیاست صریح در Manifest ثبت شود.

**معیار بررسی دستی:** Manifest یک Baseline جدید همه فیلدهای بالا را دارد و تعداد هر نوع provenance با گزارش کیفیت یکی است.

### TASK-4.7 — کلید گروه و مجموعه آمار
- کلید گروه‌بندی: `series_id`, `weekday_index`, `slot_index` (شنبه=۰ تا جمعه=۶).
- آمار فقط آنچه Ruleها مصرف می‌کنند: count، median، MAD، quantiles، IQR، min/max و status.
- هر آماری که Rule مصرف نمی‌کند حذف شود.

---

## بخش ۵ — قرارداد Rule و Evaluation واحد (P0-08 و بخش ۳ PHASE_2)

### TASK-5.1 — تعریف دو خانواده Rule: LIVE و BASELINE
**شرح:**  
**LIVE:**  
- بر اساس نقطه جاری و در صورت نیاز نقطه قبلی همان سری.  
- مستقل از Baseline.  
- type، پارامتر، scope و enablement صریح.

**BASELINE:**  
- متکی به Baseline فعال و معتبر.  
- مقایسه با weekday/slot متناظر در Asia/Tehran.  
- فقط در صورت READY بودن Slot قابل ارزیابی.

هر Rule شامل: `rule_id`, `name`, `family`, `type`, `enabled`, `scope`, `series_ids`, `parameters`, `config_version`.

**ترتیب تقدم تنظیمات:**  
1. System defaults  
2. Global Rule config  
3. Series-specific override  

Effective Config باید قابل مشاهده باشد.

**معیار پذیرش:**  
- یک Rule LIVE بدون Baseline قابل اجرا باشد.  
- یک Rule BASELINE بدون Baseline معتبر → SKIPPED با reason مشخص.

### TASK-5.2 — قرارداد نتیجه Evaluation
**شرح:** هر ارزیابی دقیقاً یکی از این وضعیت‌ها را برگرداند:  
- `MATCH`  
- `NO_MATCH`  
- `SKIPPED` (با reason اجباری)  
- `ERROR` (با error code و retryability)

**فیلدهای اصلی Evaluation:**  
- `evaluation_id`  
- `point_id`  
- `series_id`  
- `source_timestamp_ms`  
- `collected_at_utc`  
- `rule_id` / `rule_family` / `rule_version`  
- `result`  
- `actual_value`  
- `previous_value` (برای LIVE)  
- `baseline_id` و reference (برای BASELINE)  
- threshold و effective parameters  
- `reason_code` / `reason_text`  
- `config_revision`  
- `evaluated_at_utc`

**هویت منطقی:** `(point_id, rule_id, rule_version)`.

**معیار پذیرش:**  
- SKIPPED هرگز به NO_MATCH تبدیل نشود.  
- ERROR Rule ضروری مانع acknowledge شود یا به‌صورت durable quarantine ثبت شود.  
- Dashboard همین رکورد را نمایش دهد و بازتولید نکند.

### TASK-5.3 — ساده‌سازی Core به Evaluator واحد
**شرح:**  
- منطق مفید موتورهای جانبی (جهش نسبت به نقطه قبل، مقدار صفر، انحراف از Baseline و ...) در صورت نیاز به Rule ساده با پارامتر روشن تبدیل شود.  
- موتورهای موازی پیچیده (multi-window مستقل، priority، drift، hard، consensus، confidence) از مسیر پایه خارج شوند.  
- یک Evaluator واحد که خانواده‌های LIVE و BASELINE را اجرا کند.

**معیار پذیرش:**  
- مسیر اصلی `core/worker.py` و `core/pipeline.py` (تابع `process_point`) فقط از Evaluator واحد استفاده کند.  
- بررسی‌های واحد برای هر نوع Rule (LIVE و BASELINE) وجود داشته باشد.

### TASK-5.4 — اصلاح semantics خطا و پردازش صف
**شرح:**  
- خطای Rule ضروری نباید به‌عنوان موفقیت پردازش تلقی شود.  
- ACK فقط پس از durable terminal outcome برای Ruleهای ضروری.  
- Retryable failures باقی بمانند؛ permanent failures به quarantine بروند.

**معیار پذیرش:**  
- بررسی crash بین evaluation و ACK: نقطه دوباره پردازش شود یا quarantine شود، نه اینکه گم شود.

### TASK-5.5 — وضعیت Alert (C-12)
- وضعیت Alert از Evaluationهای کامل و ماندگار Core مشتق شود؛ Dashboard وضعیت Alert را استنباط نمی‌کند.
- Alert وقتی Rule دیگر MATCH نیست به‌صورت خودکار بسته شود (این رفتار حفظ می‌شود؛ ACK انسانی حذف می‌شود).

### TASK-5.6 — دفتر Evaluation واحد و پایان اتمیک (F-023، C-11)
**مشکل فعلی:** Bus، DetectionStore و AlertStore سه فایل SQLite جدا هستند و Worker نتیجه را در تراکنش‌های جدا ثبت و بعد ACK می‌کند؛ crash بین این مراحل ممکن است.

**شرح:**
- یک دفتر Evaluation با کلید یکتای `(point_id, rule_id, rule_version)`.
- Evaluation و تغییر وضعیت Alert/Rule-state در یک تراکنش دیتابیس ثبت شود.
- هر رکورد: effective config snapshot و hash، نسخه Baseline، مقدار و واحد، زمان ارزیابی، مدت اجرا، و جزئیات خطا.
- ACK در Bus فقط بعد از ثبت ماندگار نتیجه نهایی.
- marker فعلی تکمیل `DetectionStore` فقط برای state آشکارساز Baseline است؛ به‌عنوان «کامل بودن همه Ruleهای نقطه» استفاده نشود مگر معنایش گسترش یابد.
- Rule غیرفعال یا اختیاری با وضعیت `SKIPPED` ثبت شود، نه «غایب».
- خطای retryable → pending بماند؛ خطای دائمی → quarantine ماندگار با دلیل.

**معیار بررسی دستی:** در یک نقطه، همه Ruleهای فعال رکورد دارند؛ قطع برنامه بین ثبت و ACK، نقطه را دوباره پردازش می‌کند و رکورد تکراری نمی‌سازد.

---

## بخش ۶ — حذف Detection مستقل از Dashboard (P0-04 و F-001, F-020)

### TASK-6.1 — حذف `_live_detection` و تمام منطق محاسبه anomaly در Dashboard
**شرح:**  
- در `web-dashboard/dashboard_api/shad_rubika.py` تابع `_live_detection` و تمام فراخوانی‌های آن حذف شود.  
- Dashboard فقط Evaluation/Alertهای ثبت‌شده توسط Core را بخواند.  
- اگر Evaluation وجود ندارد، «نبود Evaluation» نمایش داده شود، نه محاسبه جایگزین.

**معیار پذیرش:**  
- هیچ کد محاسبه MATCH/NO_MATCH در سمت Dashboard باقی نماند.  
- بررسی واحد Dashboard دیگر detection را صدا نزند.

### TASK-6.2 — حذف CSV decision fallback
**فایل‌ها:** تعریف `_load_baseline_csv` در `web-dashboard/dashboard_api/core_services.py` و مصرف آن برای تصمیم‌گیری در `web-dashboard/dashboard_api/shad_rubika.py`.
**شرح:**  
- `_load_baseline_csv()` و هر مسیر مشابه که برای تصمیم‌گیری استفاده می‌شود حذف یا فقط برای نمایش/Export نگه داشته شود.  
- Dashboard از BaselineStore یا metadata نسخه فعال Core استفاده کند.

**معیار پذیرش:**  
- تغییر نسخه فعال در Core بلافاصله در Dashboard منعکس شود (بدون مسیر موازی).

### TASK-6.3 — حذف table-wide fallback و coercion به صفر
**شرح:**  
- `_fetch_shad_point_rows` دیگر به `table_latest` یا LIKE مبهم fallback نکند.  
- اگر سری دقیق پیدا نشد → حالت explicit missing/no-data.  
- مقدار نامعتبر به ۰ تبدیل نشود.

**معیار پذیرش:**  
- بررسی دستی: جدول خالی یا سری اشتباه → پاسخ واضح missing، نه داده سری دیگر.

### TASK-6.4 — Service Context به‌جای globals (P1-05، F-013)
**لایه B (سخت‌سازی).** سند F-013 خودش می‌گوید این بازآرایی بعد از وجود بررسی‌های رفتاری انجام شود؛ تا آن زمان انجام نشود.
- `globals().update` در `dashboard_api/shad_rubika.py` و ماژول‌های تاریخچه حذف شود.
- وابستگی‌ها از طریق یک Service Context صریح به توابع داده شوند، بدون شکستن قرارداد API موجود.
- wrapperهای سازگاری `server.py` تا پایان مهاجرت بمانند.

**معیار بررسی دستی:** همه endpointهای داشبورد بعد از تغییر همان پاسخ‌ها را می‌دهند.

### TASK-6.5 — جداسازی Alert واقعی و Alert تخمینی
- Dashboard نباید Alert محاسبه‌ای را کنار Alert ذخیره‌شده Core نشان دهد؛ فقط Alert و Evaluation ثبت‌شده Core.
- هیچ سری دیگری نباید به‌جای سری SHAD نمایش داده شود (ادامه TASK-6.3).

---

## بخش ۷ — ساده‌سازی Dashboard به پنج صفحه هدف

### TASK-7.1 — صفحه Live Data
**محتوا:**  
- مقدار خام  
- زمان نمونه (`source_timestamp_ms`)  
- زمان دریافت (`collected_at_utc`)  
- source lag  
- freshness  
- آخرین چرخه Collector  
- وضعیت دریافت  

**معیار پذیرش:** سه زمان به‌صورت جداگانه نمایش داده شوند و lag ساختاری ۳۰۰ ثانیه به‌عنوان freshness نشان داده شود (نه جابه‌جایی زمان نمونه).

### TASK-7.2 — صفحه Baseline
**محتوا:**  
- فهرست نسخه‌ها  
- بازه تاریخچه  
- کیفیت (READY/INSUFFICIENT)  
- min_samples مؤثر  
- ساخت Manual و Automatic  
- نسخه فعال  
- rollback  

**معیار پذیرش:** امکان ساخت، انتشار و rollback از UI (با فراخوانی APIهای Core/Creator).

### TASK-7.3 — صفحه Rules
**محتوا:**  
- فهرست LIVE و BASELINE  
- enablement  
- scope  
- parameters  
- effective config  

**معیار پذیرش:** تغییر enable/parameter از UI در Evaluation بعدی منعکس شود.

### TASK-7.4 — صفحه Evaluations
**محتوا:**  
- نتیجه MATCH / NO_MATCH / SKIPPED / ERROR  
- مقدار واقعی  
- مرجع (previous یا baseline)  
- threshold  
- reason  
- نسخه Rule و Baseline  

**معیار پذیرش:** فقط رکوردهای واقعی Core نمایش داده شوند.

### TASK-7.5 — صفحه System Status
**محتوا:**  
- سلامت Collector  
- سلامت Core  
- وضعیت صف (Bus)  
- وضعیت Baseline Store  
- وضعیت SQLite و Dashboard API  

**معیار پذیرش:** سلامت زیرساخت از نتیجه Rule جدا باشد.

### TASK-7.6 — حذف صفحات و قابلیت‌های خارج از Scope از UI
**شرح:**  
- Feedback و TP/FP  
- ACK / تأیید انسانی  
- Webhook و Ticket  
- تشخیص مستقل داخل صفحه SHAD/RUBIKA  
- پنل‌های تکراری و KPIهای بدون تصمیم عملیاتی  
- گزارش‌هایی که Evaluationهای موجود را دوباره محاسبه می‌کنند  

**معیار پذیرش:** منو و routeهای مربوطه حذف یا غیرفعال شده باشند.

### TASK-7.7 — اصول نمایش (همه صفحات)
- مقدار خام ذخیره‌شده بدون تبدیل واحد نمایش داده شود.
- زمان نمونه و زمان دریافت جدا باشند؛ lag ساختاری freshness است، نه جابه‌جایی زمان نمونه.
- «نبود Baseline» و `SKIPPED` از `NO_MATCH` جدا نمایش داده شوند.
- خطای داده یا زیرساخت به‌عنوان anomaly ترافیک نمایش داده نشود.
- تجمیع نمودار فقط برای نمایش مجاز است و نقطه خام نباید به‌عنوان anomaly برچسب بخورد.
- حالت‌های freshness (TASK-1.5) در Live Data و System Status دیده شوند.

---

## بخش ۸ — ساده‌سازی Baseline Manager و اتصال Manual/Automatic

### TASK-8.1 — مسیر مشترک Manual و Automatic
**شرح:** هر دو روش از این مراحل مشترک استفاده کنند:  
1. انتخاب سری یا پنل  
2. انتخاب بازه تاریخی  
3. دریافت داده خام و Metadata  
4. آماده‌سازی با Grid قطعی  
5. Gap handling محدود و ثبت provenance  
6. تنظیم window و min_samples  
7. ساخت Baseline  
8. تولید Manifest و گزارش کیفیت  
9. انتشار نسخه جدید به‌صورت اتمیک  
10. حفظ نسخه قبلی و امکان بازگشت  

**معیار پذیرش:**  
- `main.py` فقط عملیات مرتبط با Baseline را ارائه کند.  
- منوی ابزارهای آزمایشگاهی و تشخیص موازی خارج از Scope باشد.  
- Launcher مربوط به Core واقعاً Core را اجرا کند (نه Baseline Creator).

### TASK-8.2 — حفاظت از داده خام
**شرح:**  
- داده خام Grafana با مقدار interpolated، rounded یا normalized جایگزین نشود.  
- هر تغییر مشتق‌شده با provenance و سیاست ورود به Baseline مشخص باشد.

**معیار پذیرش:**  
- فایل خام اصلی دست‌نخورده بماند.  
- در Manifest سیاست gap/interpolation ثبت شود.

---

## بخش ۹ — اصلاح Launcherها و اسناد عملیاتی

### TASK-9.1 — اصلاح launcher Core
**وضعیت فعلی (تأییدشده):** `scripts/run_core.bat` هنوز `main.py` را اجرا می‌کند؛ باید `run_core.py` شود. `scripts/run_collector_*.bat`، `scripts/start_core.ps1` و `run_core.cmd` درست هستند.
**شرح:**  
- `scripts/run_core.bat` (و معادل‌های دیگر) باید `run_core.py` را اجرا کند، نه `main.py`.  
- سه سرویس اصلی فرمان روشن و مستقل داشته باشند:  
  - Collector → `run_collector.py`  
  - Core → `run_core.py`  
  - Dashboard → `run_dashboard.py`  

**معیار پذیرش:**  
- اجرای اسکریپت Core واقعاً Worker را بالا بیاورد.  
- بررسی دستی: هر سه launcher (Core، Collector، Dashboard) اجرا شوند و در خروجی نام سرویس درست نمایش داده شود.

### TASK-9.2 — به‌روزرسانی اسناد عملیاتی
**شرح:**  
- README اصلی و راهنماهای اجرا با قراردادهای جدید (Grid، Poll، Baseline Manifest، صفحات Dashboard) به‌روز شوند.  
- مسیرهای قدیمی و فرض‌های phase=70 حذف شوند.

**معیار پذیرش:**  
- یک برنامه‌نویس جدید بتواند با خواندن README پروژه را بالا بیاورد و داده زنده ببیند.

---

## بخش ۱۰ — پاک‌سازی قابلیت‌های خارج از Scope (پس از بررسی وابستگی)

**قانون طلایی:** هیچ فایلی صرفاً بر اساس نام حذف نشود. قبل از حذف:  
- تمام referenceها، importها، routeها، configها، CLIها و فایل‌های داده مرتبط شناسایی شوند.  
- داده خام و Baselineهای فعلی خارج از محدوده حذف هستند.

### TASK-10.1 — شناسایی وابستگی‌ها
برای هر مورد زیر، لیست کامل وابستگی‌ها را استخراج کن:  
- `core/feedback.py`, `feedback_tune.py` و تمام import/API/UI وابسته  
- `core/replay.py`, `regression.py`, `shadow.py`, `profiles/`  
- `core/rules/multi_window.py`, `priority.py`, `drift.py`, `hard.py`  
- `core/notify.py`, `reports.py`, `maintenance.py` (در حدی که خارج از Scope باشد)  
- `src/detect.py`, `baseline_smooth.py`  
- API routes و React components مربوط به قابلیت‌های خارج از Scope  
- launcherها و پوشه‌های archive/Other-Data  
- `launch_all.bat` (شامل مسیر ثابت `e:\SDM_TT_Monitor` و `run_tt_monitor.bat/.ps1`)، پوشه `raw_collector/`
- `data/core/shadow_decisions.sqlite` (داده Shadow؛ فقط نگه داشته شود تا تصمیم مهاجرت گرفته شود)
- queryهای غیرفعال یا بدون مرجع  

### TASK-10.2 — خارج کردن از مسیر اصلی (بدون حذف فوری داده)
- قابلیت‌ها را از منوی اصلی، API public و CLIهای اصلی خارج کن.  
- در صورت نیاز، feature flag یا مسیر archive ایجاد کن.  
- داده موجود (feedback sqlite و ...) را نگه دار تا تصمیم مهاجرت نهایی گرفته شود.

### TASK-10.3 — حذف نهایی فقط پس از تأیید
- پس از اینکه هیچ runtime dependency باقی نماند و بررسی‌های اصلی تأیید شوند، فایل‌ها را حذف یا به پوشه archive منتقل کن.  
- commit جداگانه با پیام واضح.

**معیار پذیرش:**  
- مسیر اصلی (Collector → Bus → Core → Evaluation → Dashboard) بدون هیچ وابستگی به قابلیت‌های خارج از Scope کار کند.  
- هیچ import شکسته‌ای وجود نداشته باشد.

### TASK-10.4 — فهرست مواردی که کنار می‌روند
**بخش‌های `config/core.json`:** `shadow_mode`، `series_profiles`، `hard_rules`، `drift`، `multi_window`، `feedback`، `replay`، `alert_taxonomy`، و بخش‌های مرتبط در `baseline_detect` و `ops_monitor` که فقط به این قابلیت‌ها خدمت می‌کنند.
**دستورهای `run_core.py`:** `profiles`، `feedback`، `snapshot`، `regress`، `apply-profiles`، `tune-feedback`، `replay`. دستورهای `loop`، `once`، `status`، `alerts`، `health` می‌مانند.
**ذخیره‌سازی:** `alert_feedback.sqlite`، `shadow_decisions.sqlite`، `notify_log.sqlite` فقط نگه داشته شوند و تا تصمیم مهاجرت حذف نشوند.
**قاعده:** قبل از هر حذف، importها، routeها، configها و CLIها بررسی شوند (TASK-10.1).

---

## بخش ۱۱ — بررسی دستی و معیارهای پایان (Definition of Done)

**قاعده:** هیچ بررسی خودکار ساخته یا نگه‌داشته نمی‌شود. هر بررسی زیر روی سیستم خودتان انجام می‌شود و نتیجه (تاریخ، خروجی کوئری یا اسکرین‌شات از داشبورد) ثبت می‌شود.

### TASK-11.1 — بررسی دستی قرارداد زمان
- در ساعت‌های `:01` تا `:12` اجرا کن و تأیید کن: با ساعت `:10` آخرین نمونه `:05` و با ساعت `:12` آخرین نمونه `:07` است.
- کوئری TASK-0.2 (خارج از grid = ۰) را بعد از یک ساعت اجرا کن.
- در داشبورد Live، سه زمان (`source_timestamp_ms`، `collected_at_utc`، `source_lag_seconds`) جدا و معقول دیده شوند.

### TASK-11.2 — بررسی دستی Baseline
- یک Baseline جدید از `main.py` بساز و فعال کن؛ Core و Dashboard باید همان نسخه (ID و checksum) را نشان دهند.
- نسخه قبلی را به‌صورت دستی برگردان (Rollback) و تأیید کن که Core و Dashboard نسخه قبلی را نشان می‌دهند.
- فایل‌های CSV و Parquet و Manifest همان نسخه باشند.

### TASK-11.3 — بررسی دستی Rule و Evaluation
- یک Rule از نوع LIVE بدون Baseline اجرا شود.
- یک Rule از نوع BASELINE بدون Baseline معتبر، وضعیت `SKIPPED` با دلیل نشان دهد (نه `NO_MATCH`).
- Dashboard فقط رکوردهای ذخیره‌شده Core را نشان دهد.

### TASK-11.4 — بررسی دستی End-to-End
1. Collector یک نمونه واقعی را در صف بنویسد.
2. Core آن را مصرف کند (`processed = 1`) و Evaluation ثبت کند.
3. Dashboard Evaluation و Live Data را درست نشان دهد.
4. یک Baseline جدید ساخته و فعال شود و Rule BASELINE از آن استفاده کند.

### TASK-11.5 — معیارهای نهایی معماری هدف (DoD)
- [ ] Collector زمان نمونه واقعی را بدون جابه‌جایی حفظ کند.  
- [ ] تأخیر پنج‌دقیقه‌ای Grafana فقط در freshness منعکس شود.  
- [ ] Poll در زمان دسترسی مورد انتظار انجام شود، نه بر اساس فاز نمونه.  
- [ ] Core تنها مرجع اجرای Rule باشد.  
- [ ] LIVE و BASELINE مستقل و قابل تنظیم باشند.  
- [ ] هر Evaluation دلیل و نسخه تنظیمات/Baseline را ثبت کند.  
- [ ] Baseline یک نسخه فعال و Manifest معتبر داشته باشد.  
- [ ] Dashboard فقط داده و Evaluation واقعی Core را نمایش دهد.  
- [ ] داده خام، Queue و Baseline بدون مهاجرت و حفاظت حذف نشوند.  
- [ ] هیچ قابلیت خارج از Scope به هسته پایه بازنگردد.  
- [ ] launcherهای سه سرویس اصلی صحیح کار کنند.  
- [ ] پروژه آماده اجرا و استفاده باشد (Collector + Core + Dashboard).
- [ ] دفتر Evaluation واحد با کلید `(point_id, rule_id, rule_version)` و ACK بعد از ثبت ماندگار وجود داشته باشد.
- [ ] هیچ retention یا purge روی Bus و داده تصمیم بدون اثبات Archive فعال نباشد.
- [ ] Dashboard تاریخچه را از ساختار پوشه هر پنل بخواند (HistoricalStore).
- [ ] حالت‌های freshness (جدید، تکراری، stale، off-grid، transport failure) جدا ثبت و نمایش داده شوند.
- [ ] قابلیت‌های پایداری زیرساخت (retry، قفل single-writer، کنترل out-of-order، ذخیره اتمیک Config و ...) دست‌نخورده مانده باشند.
- [ ] سلامت Collector و Core از نتیجه Rule جدا باشد.
- [ ] Manual و Automatic Baseline از یک مسیر مشترک ساخته شوند.
- [ ] هر حذف اجرایی با وابستگی‌هایش ثبت و قابل ردیابی باشد.

### TASK-11.6 — بررسی‌های دستی تسک‌های تکمیلی
- **freshness (1.5):** دو چرخه بدون نمونه جدید → «تکراری»؛ قطع شبکه → «transport failure».
- **Queue (2.4):** قبل و بعد از اجرای maintenance تعداد ردیف‌های Bus و detections برابر است.
- **HistoricalStore (2.5):** تاریخچه تازه پنل در Dashboard دیده می‌شود.
- **واحد/نبود داده (3.4):** مقدار Bus با Grafana یکی است و نبود نمونه صفر نمی‌شود.
- **Manifest (4.6/4.7):** همه فیلدها و شمارش provenance موجود است.
- **دفتر Evaluation (5.5/5.6):** قطع برنامه بین ثبت و ACK رکورد تکراری نمی‌سازد؛ Alert با پایان MATCH بسته می‌شود.
- **Service Context (6.4):** همه endpointها همان پاسخ‌ها را می‌دهند.
- **کنار رفتن قابلیت‌ها (10.4):** `python run_core.py help` فقط دستورهای مجاز را نشان می‌دهد.

---

## ترتیب پیشنهادی اجرای تسک‌ها (خلاصه)

1. TASK-0.* (آماده‌سازی، بازرسی، قراردادها، جدول تصمیم تنظیمات)
2. TASK-1.* (Grid، Poll، سه زمان، Slot، freshness)
3. TASK-2.* (Registry، Bus path، نام جدول، Queue/History، HistoricalStore)
4. TASK-3.* (RawPoint، مقدار نامعتبر، revision، واحد)
5. TASK-4.* (Baseline: Manifest، readiness، انتشار اتمیک، یک منبع حقیقت، آمار، provenance)
6. TASK-5.* (Rule، Evaluation، Evaluator واحد، semantics خطا، Alert، دفتر Evaluation)
7. TASK-6.* (حذف Detection مستقل Dashboard، Service Context)
8. TASK-7.* (پنج صفحه و اصول نمایش)
9. TASK-8.* (مسیر مشترک Baseline)
10. TASK-9.* (Launcherها)
11. TASK-10.* (پاک‌سازی خارج از Scope)
12. TASK-11.* (بررسی دستی و DoD)

هر تسک باید با commit کوچک و قابل برگشت انجام شود. قبل از شروع تسک بعدی، بررسی دستی مربوط به تسک فعلی انجام و نتیجه‌اش ثبت شده باشد.

---

## جدول ردیابی: هر یافته و باگ به کدام تسک می‌رسد

| مرجع | تسک |
|---|---|
| F-001، F-020، P0-04 | 6.1، 6.5 |
| F-002، F-021، F-025، P0-01، C-01 | 1.1، 1.4 |
| F-003، P0-05 | 4.4، 6.2 |
| F-004، F-005، F-016، P0-06، C-08 | 4.2 |
| F-006، F-027، P0-03، C-02 | 1.3، 3.1 |
| F-007، P1-02 | 2.2 |
| F-008، P1-01، C-04 | 2.1 |
| F-009، P1-04 | 4.5، 4.7 |
| F-010، P1-03، C-06 | 2.5 |
| F-011، P1-09 | 9.1 |
| F-012، P2-01 | 2.3 |
| F-013، P1-05 | 6.4 |
| F-014، F-024 | خارج از گیت (CI، تصمیم مالک) |
| F-015، P0-08، C-10 | 5.2، 5.4 |
| F-017، P0-07، C-07 | 4.3 |
| F-018، T-007 | 6.3 |
| F-019، P1-06 | 3.2 |
| F-022، P1-07، T-008 | 3.3 |
| F-023، C-05، C-11، T-005، T-006 | 5.4، 5.6 |
| F-026، P0-02 | 1.2 |
| P1-08 | 2.4 |
| C-03 | 1.5 |
| C-09، C-14 | 5.1 |
| C-12 | 5.5 |
| C-13 | بخش ۶ و ۷ |
| C-15 | 3.4 |
| T-001 | 11.1 |
| T-002، T-003 | 11.2 |
| T-004 | 11.3 |

---

**پایان فایل task-all.md**  
این فایل مرجع اجرایی کامل است. هر برنامه‌نویس با دنبال کردن دقیق این تسک‌ها می‌تواند پروژه را از وضعیت فعلی به محصول آماده اجرا و استفاده برساند.  
در صورت نیاز به جزئیات بیشتر هر تسک، به اسناد اصلی `docs-new/` مراجعه شود.
