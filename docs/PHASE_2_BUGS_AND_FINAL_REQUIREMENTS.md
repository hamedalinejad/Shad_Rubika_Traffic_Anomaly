# فاز دو — باگ‌ها، اصلاحات و نیازمندی‌های معماری نهایی Core/Dashboard

**وضعیت سند:** قرارداد اجرایی هدف و Backlog اصلاحات  
**تاریخ:** 2026-10-31  
**مبنای ممیزی:** Commit اولیه main برابر 8a470c8ecda1dae7cdb78a38ac7593cb224798c8  
**اسناد وابسته:** PHASE_0_CURRENT_STATE_AUDIT.md و PHASE_1_SCOPE_CLEANUP.md

> هدف این سند اضافه کردن قابلیت‌های بیشتر نیست؛ هدف حذف ابهام، یکپارچه‌سازی مرجع داده و ساخت هسته‌ای است که دقیقاً مأموریت تعریف‌شده را اجرا کند.

---

# بخش اول — باگ‌ها و ریسک‌های قطعی

## 1. P0 — مرجع Baseline در Dashboard با Core یکسان نیست

**مسیرهای مرتبط**
- core/baseline_store.py
- config/core.json → baseline.panel_map
- src/baseline_creator.py
- src/baseline.py
- web-dashboard/dashboard_api/core_services.py:985-1030
- web-dashboard/dashboard_api/shad_rubika.py:237-294

**رفتار فعلی**
1. Baseline Creator برای هر سری در پوشه مستقل ذخیره می‌کند.
2. Core از BaselineStore استفاده می‌کند و panel_map را می‌شناسد.
3. صفحه SHAD/RUBIKA از csv_fallback ریشه استفاده می‌کند.
4. صفحه SHAD برای هر نقطه تابع _live_detection را اجرا می‌کند.

**اثر**
- Baseline جدید در Core بارگذاری می‌شود ولی Dashboard ممکن است CSV قدیمی را بخواند.
- نتیجه Dashboard ممکن است با نتیجه رسمی Core متفاوت باشد.
- کاربر نمی‌تواند تشخیص دهد کدام نتیجه معتبر است.

**اصلاح قطعی**
- فقط یک Baseline Repository/Store معتبر وجود داشته باشد.
- Core تنها مالک Load و Interpretation Baseline باشد.
- Dashboard فقط داده‌ای را بخواند که Core از همان BaselineStore بارگذاری کرده است.
- _load_baseline_csv از مسیر تصمیم‌گیری Dashboard حذف شود.
- _live_detection به‌طور کامل حذف شود.
- CSV در صورت نیاز فقط Export باشد، نه منبع دوم تصمیم.
- هر نتیجه ارزیابی باید baseline_version استفاده‌شده را مشخص کند.

**معیار پذیرش**
- برای یک series_id و timestamp، Core و Dashboard هیچ‌گاه دو نتیجه محاسباتی مستقل تولید نکنند.
- پس از ساخت Baseline جدید، Dashboard و Core بدون خواندن فایل قدیمی، همان نسخه را نمایش دهند.
- نبود Baseline باید با وضعیت صریح NO_BASELINE نمایش داده شود؛ نه با fallback پنهان به فایل قدیمی.

---

## 2. P0 — Min Samples در Baseline Creator و Core قرارداد واحد ندارد

**مسیرها**
- src/baseline_creator.py:508-562
- src/config.py
- core/baseline_store.py:53 و 103-106
- config/baseline.json

**رفتار فعلی**
Creator در صورت کمبود تاریخچه می‌تواند builder.min_samples را کاهش دهد؛ اما Core حداقل نمونه را از یک مقدار سراسری بارگذاری‌شده هنگام Import می‌خواند و READYهای کمتر از آن را به INSUFFICIENT تبدیل می‌کند.

**اثر**
گزارش Creator می‌تواند READY نشان دهد، اما Core همان Slot را INSUFFICIENT کند. این اختلاف مستقیماً بر Ruleهای Baseline اثر می‌گذارد.

نکته تکمیلی: مقدار MIN_BASELINE_READY_SAMPLES در زمان Import ماژول core.baseline_store.py محاسبه می‌شود. Hot-reload فعلی Core فقط core.json را Reload می‌کند؛ تغییر baseline.json در زمان اجرای Core الزاماً به BaselineStore جاری منتقل نمی‌شود. بنابراین حتی بدون Adaptive Min Samples نیز تغییر حداقل نمونه می‌تواند تا Restart در Core اعمال نشود. این وابستگی باید حذف و تنظیمات مؤثر هر نسخه Baseline از Manifest خوانده شود.

**اصلاح قطعی**
حداقل نمونه مؤثر باید در Manifest همان Baseline ذخیره شود. Core باید همان مقدار را برای همان نسخه Baseline استفاده کند.

Manifest حداقل باید شامل این موارد باشد:
- baseline_id
- series_id
- window_start و window_end
- built_at_utc
- timezone
- slot_seconds
- phase
- weekday_mapping
- min_samples_ready
- total_slots
- ready_slots
- insufficient_slots
- rows_excluded_interpolated
- point_source_counts
- builder_version
- artifact checksum

**قاعده**
- کاهش خودکار min_samples فقط در صورت ثبت صریح در Manifest مجاز است.
- Core حق ندارد حداقل نمونه یک Baseline را از یک Global Constant نامرتبط حدس بزند.
- Dashboard نیز باید وضعیت READY را از همان Metadata بخواند.

---

## 3. P0 — منطق Detection در Dashboard تکراری است

**مسیر:** web-dashboard/dashboard_api/shad_rubika.py

تابع _live_detection در کنار Core تصمیم‌گیری می‌کند. در این پیاده‌سازی، منطق Detectorها و سیاست توافق دوباره نوشته شده است.

**ریسک‌ها**
- با تغییر L4 یا Detector جدید، Mirror لزوماً به‌روزرسانی نمی‌شود.
- min_methods_agree و منطق Enabled ممکن است در UI با Core اختلاف داشته باشد.
- Detectorهای SKIP، opposing vote و policy ممکن است متفاوت تفسیر شوند.
- صفحه SHAD می‌تواند آلارم نمایشی بسازد که در Core وجود ندارد.

**اصلاح**
Dashboard حق محاسبه Detection ندارد. Core باید Evaluation Record قابل نمایش تولید کند و Dashboard همان Record را بخواند.

---

## 4. P0 — Grid زمانی چند تعریف دارد

**مسیرها**
- config/collector.json → time_grid.phase_sec
- collector/time_normalize.py
- collector/schedule.py
- core/features.py
- core/features.py
- src/prepare_historical.py
- docs/collector-engineering.md
- web-dashboard/dashboard_api/historical.py

**رفتار موجود**
- time_normalize.py مقدار phase پیش‌فرض 70 ثانیه را مستند کرده است.
- config/collector.json نیز phase_sec=70 دارد.
- schedule.py از phase_minute_mod=1 استفاده می‌کند.
- مستندات Schedule یک جا :01/:03 و مستندات Collector جای دیگر :01:10/:03:10 را ذکر می‌کنند.
- Baseline slot_index از ساعت و دقیقه ساخته می‌شود و ثانیه را در کلید Slot وارد نمی‌کند.

**نیاز به تصمیم**
مالک پروژه قبلاً قرارداد زمانی داده تاریخی را به‌صورت :01، :03، :05 و ثانیه صفر توصیف کرده است؛ کد فعلی Repository در چند محل :01:10، :03:10 را فرض کرده است. این اختلاف باید با یک نمونه واقعی از Grafana و raw timestampهای موجود حل شود. هیچ‌کدام صرفاً با حدس انتخاب نشود.

**اصلاح قطعی**
- یک GridContract واحد تعریف شود.
- timezone، slot_seconds، phase_seconds و tolerance فقط یک‌بار تعریف شوند.
- Collector و Historical Collector از همان قرارداد استفاده کنند.
- Baseline Builder و Core Features از همان قرارداد استفاده کنند.
- Dashboard فقط همان slot key را نمایش دهد.
- timestamp خام و timestamp نرمال‌شده هر دو قابل ردیابی باشند.
- تغییر phase باید نیازمند اعتبارسنجی و بازسازی Baseline باشد.

**معیار پذیرش**
برای یک timestamp واقعی، Collector، Historical، Baseline، Core و Dashboard دقیقاً weekday_index و slot_index یکسان تولید کنند.

---

## 5. P1 — تنظیمات آماری Baseline بعضاً بی‌اثر هستند

**مسیرها**
- src/config.py:52-58
- config/baseline.json → value_policy
- src/baseline.py:67-87 و 334

تنظیمات round_to_integer و percentile_method خوانده می‌شوند، اما محاسبات Builder از round و method="linear" ثابت استفاده می‌کنند.

**اصلاح**
- یا گزینه‌های تنظیمات واقعاً اعمال شوند؛
- یا اگر مقدار ثابت جزو قرارداد داده است، گزینه‌های بلااستفاده از Config حذف شوند.
- هیچ گزینه‌ای نباید در UI یا JSON نمایش داده شود اگر رفتار کد را تغییر نمی‌دهد.

**معیار پذیرش**
تغییر هر تنظیم قابل نمایش باید اثر قابل پیش‌بینی داشته باشد؛ در غیر این صورت آن تنظیم حذف شود.

---

## 6. P1 — Historical Dashboard پوشه‌های پنل را پیدا نمی‌کند

**مسیر:** web-dashboard/dashboard_api/historical.py:31-45

Historical Creator داده را در پوشه هر پنل می‌نویسد؛ جست‌وجوی Dashboard در مسیرهای سطح بالا انجام می‌شود و ساختار panel_folder را کامل دنبال نمی‌کند.

**اصلاح**
- Historical Store باید با series_id و panel_map کار کند.
- مسیر فایل نباید با نام ثابت یک سری خاص ساخته شود.
- Dashboard باید از API مشترک HistoricalStore استفاده کند.
- فایل ریشه قدیمی نباید به‌عنوان fallback خاموش استفاده شود.

---

## 7. P1 — Bus Path در دو Config تعریف شده است

**مسیرها**
- config/collector.json → bus.sqlite_path
- config/core.json → bus.sqlite_path
- core/catalog.py:92-101
- core/worker.py:73-77

Catalog از Collector Config سری‌ها و bus_table را می‌گیرد، اما Core BusConsumer مسیر DB را از Core Config می‌خواند.

**اثر**
ممکن است Collector روی یک SQLite بنویسد و Core از SQLite دیگری بخواند.

**اصلاح**
- مسیر Bus یک مرجع واحد داشته باشد.
- Core در Startup مسیر واقعی Collector را اعتبارسنجی کند.
- mismatch باید خطای صریح Startup/Health باشد، نه ادامه اجرای ظاهراً سالم.
- Dashboard نیز باید همان مسیر را نمایش دهد.

---

## 8. P1 — Series Registry چند بار تکرار شده است

**مسیرها**
- config/collector.json
- config/core.json
- history_collector/config.json
- config/core.json → baseline.panel_map
- config/queries/*.json

در حال حاضر 40 سری تعریف شده، 28 فعال، 28 سری Core، 28 panel_map و 28 پنل انتخاب‌شده Historical وجود دارد. تعدادها فعلاً هم‌خوان‌اند؛ اما مرجع‌ها مستقل‌اند.

**اثر**
فعال/غیرفعال شدن سری در یک فایل لزوماً Baseline Creator یا Core Config را همگام نمی‌کند.

**اصلاح**
- یک Canonical Series Registry داشته باشیم.
- اطلاعات اتصال و Query در Source/Collector Registry باشد.
- تنظیمات Rule در Rule Config باشد.
- مسیر Baseline بر اساس series_id در یک Map واحد باشد.
- Historical Creator فهرست پنل‌های فعال را از همان Registry دریافت کند.
- Queryهای بدون Reference یا سری غیرفعال در گزارش Inventory مشخص شوند.

---

## 9. P1 — تاریخچه زنده و Queue قرارداد ذخیره‌سازی واحد ندارند

**مسیرها**
- collector/bus.py
- core/bus_consumer.py
- src/prepare_historical.py
- src/baseline_creator.py
- core/maintenance.py

Bus نقطه‌های زنده و وضعیت processed را نگه می‌دارد. Historical Builder تاریخچه را جداگانه از Grafana می‌گیرد. مسیر دائمی و مشخصی برای Archive کردن live points به Historical Dataset و سیاست Retention برای Bus مشاهده نشد.

**ریسک**
- رشد نامحدود SQLite Bus
- مخلوط شدن Queue عملیاتی با تاریخچه بلندمدت
- حذف احتمالی داده هنگام افزودن Retention
- قدیمی شدن Historical آماده‌شده در مقایسه با نقاط زنده

**تصمیم موردنیاز**
یک قرارداد ذخیره‌سازی تعریف شود:
- Bus فقط Queue باشد و پس از Archive، رکورد processed قابل حذف شود؛ یا
- Bus خود مرجع تاریخچه زنده باشد و سیاست نگهداری/Index/Backup مشخص داشته باشد.

تا قبل از انتخاب و اجرای Archive، حذف یا Purge رکوردهای Bus ممنوع است.

---

## 10. P1 — انتشار چند فایل Baseline تراکنش واحد ندارد

**مسیر:** src/baseline.py، تابع save

CSV، Parquet و Report به‌صورت فایل‌های جداگانه جایگزین می‌شوند. هر فایل Atomic Replace دارد، اما انتشار سه فایل یک Transaction واحد نیست.

**ریسک**
در زمان قطع فرایند، CSV و Parquet می‌توانند از دو نسخه متفاوت باشند. این موضوع با وجود Dashboard CSV و Core Parquet اهمیت بیشتری دارد.

**اصلاح**
- Baseline در پوشه نسخه‌دار ساخته شود.
- تمام Artifactها و Manifest کامل نوشته و اعتبارسنجی شوند.
- فقط پس از تکمیل، یک Pointer/Manifest فعال به نسخه جدید تغییر کند.
- نسخه قبلی تا پایان انتشار حفظ شود.
- Core فقط نسخه‌ای را بارگذاری کند که Manifest کامل و checksum معتبر دارد.

---

## 11. P1 — تنظیمات ساخت Baseline در Dashboard کامل نیست

**وضعیت فعلی**
CoreConfigPage تب Baseline defaults دارد، اما این تب بیشتر Thresholdهای Detector را تنظیم می‌کند. تنظیمات Builder شامل تاریخ شروع، window، min_samples، Gap Fill و سیاست داده Interpolated در یک صفحه مدیریت کامل در دسترس نیستند.

**نیاز**
Baseline Manager باید بتواند:
- انتخاب سری یا مجموعه سری‌ها
- انتخاب Manual یا Automatic
- تعیین start/end
- تعیین Baseline window
- تعیین min_samples_ready
- تعیین Grid و timezone
- تعیین max gap fill
- انتخاب روش Fill مجاز
- مشخص کردن ورود/عدم ورود Interpolated
- مشاهده Preflight و کیفیت داده
- مشاهده گزارش ساخت
- انتشار نسخه جدید
- مشاهده نسخه فعال
- Rollback به نسخه قبلی

این بخش نباید به فرم بزرگ و مبهم تبدیل شود؛ تنظیمات باید به گروه‌های روشن تقسیم شوند.

---

## 12. P1 — Launcherهای ویندوز رفتار یکسان ندارند

### Core
scripts/run_core.bat در خط 10، main.py را اجرا می‌کند. main.py Baseline Creator است، نه Core. این فایل باید اصلاح یا حذف شود.

### Dashboard
run_dashboard.bat و run_dashboard.ps1 به‌صورت پیش‌فرض 0.0.0.0 را انتخاب می‌کنند، در حالی که Security برای Bind غیر Loopback به Token و Origin صریح نیاز دارد.

**اصلاح**
- پیش‌فرض همه Launcherها loopback باشد.
- Bind شبکه فقط با پارامتر صریح و تنظیمات امنیتی معتبر مجاز شود.
- Launcherهای تکراری ادغام شوند.
- سه فرمان رسمی و واضح برای Collector، Core و Dashboard در README معرفی شوند.

---

## 13. P1 — خطای CI فعلی هنوز Root Cause ندارد

در آخرین وضعیت مشاهده‌شده روی main، هر دو Workflow Python و Dashboard Failure بوده‌اند. Log Stepها از اتصال فعلی قابل بازیابی نبودند.

**اقدام**
- پیش از حذف Workflow یا فایل‌ها، Failureهای فعلی از GitHub Actions UI بازبینی شوند.
- پس از پاک‌سازی تست‌ها، Workflow Python به Static Validation تبدیل یا حذف شود.
- Workflow Dashboard باید lint و build را اجرا کند.
- Failure را با حذف Check یا غیرفعال کردن CI پنهان نکنید.

---

## 14. P2 — اختلاف Regex نام جدول بین Collector و Core

- collector/bus.py نام جدول را با الگوی شروع حرف/underscore اعتبارسنجی می‌کند.
- core/bus_consumer.py الگوی مجاز گسترده‌تری دارد و شروع با عدد را نیز می‌پذیرد.

**اصلاح**
هر دو باید از یک تابع/قرارداد مشترک برای identifierهای SQLite استفاده کنند.

---

## 15. P2 — Service Binding مبتنی بر globals

**مسیرها**
- web-dashboard/dashboard_api/core_services.py
- web-dashboard/dashboard_api/collector_services.py
- web-dashboard/dashboard_api/historical.py
- web-dashboard/dashboard_api/monitor.py
- web-dashboard/dashboard_api/shad_rubika.py

تابع invoke با globals().update سرویس‌ها را به Namespace ماژول تزریق می‌کند.

**اصلاح**
وابستگی‌ها باید از طریق پارامتر یا Service Context مشخص شوند. این کار در مرحله بازنویسی API انجام شود؛ نه به‌عنوان یک تغییر مستقل که رفتار Routeها را ناگهان عوض کند.

---

# بخش دوم — معماری هدف

## 16. معماری حداقلی نهایی

    Grafana
       |
       v
    Collector
       |
       +------> Raw Live Store / Queue
       |                    |
       |                    v
       |                 Core
       |                    |
       |           +--------+--------+
       |           |                 |
       |           v                 v
       |        Live Rules      Baseline Rules
       |           |                 |
       |           +--------+--------+
       |                    |
       |                    v
       |              Evaluation Store
       |                    |
       +--------------------+ 
                            |
                            v
                       Dashboard API
                            |
                            v
                       Dashboard UI

    Grafana Historical
            |
            v
    Historical Collector
            |
            v
    Historical Store
            |
            v
    Manual / Automatic Baseline Builder
            |
            v
    Versioned Baseline Store
            |
            +--------------------> Core Baseline Rules

### 16.1 مرز مسئولیت

**Collector**
- فقط دریافت، استخراج، نرمال‌سازی و ذخیره نقطه
- ثبت زمان منبع و زمان دریافت
- Retry و خطاهای ارتباط
- بدون منطق Anomaly

**Historical Collector**
- دریافت تاریخچه
- حفظ مقدار خام و Metadata
- بدون تصمیم Rule

**Historical Preparation**
- پاک‌سازی و کنترل Grid
- Gap Handling محدود و قابل تنظیم
- حفظ Provenance
- اعتبارسنجی

**Baseline Builder**
- ساخت Baseline نسخه‌دار
- محاسبه آماره‌های موردنیاز
- ثبت تنظیمات و کیفیت ورودی
- انتشار نسخه معتبر

**Core**
- دریافت نقطه جدید
- اجرای Live Rules
- اجرای Baseline Rules
- ثبت Evaluation
- مدیریت وضعیت فعال/غیرفعال شرط
- عدم اجرای Feedback، Replay، Profile یا ML

**Dashboard**
- مشاهده داده
- مدیریت Baseline
- مدیریت Rule
- نمایش Evaluation واقعی
- نمایش سلامت زیرساخت
- بدون اجرای الگوریتم Detection مستقل

---

## 17. قرارداد Rule Engine

### 17.1 دو خانواده Rule

**LIVE**
- وابسته به نقطه جدید و وضعیت جاری سری
- می‌تواند مقدار فعلی را با مقدار قبلی مقایسه کند
- می‌تواند شروط مطلق یا زمانی داشته باشد
- از Baseline برای تصمیم استفاده نمی‌کند، مگر Rule صریحاً از نوع Baseline باشد

**BASELINE**
- وابسته به Baseline فعال و معتبر
- Slot متناظر را بر اساس Grid Contract پیدا می‌کند
- مقدار فعلی را با آمار Baseline مقایسه می‌کند
- فقط در صورت READY بودن Baseline تصمیم معتبر می‌دهد

### 17.2 Schema مفهومی Rule

هر Rule حداقل این مشخصات را دارد:
- rule_id
- name
- family: LIVE یا BASELINE
- type
- enabled
- scope: global یا series-specific
- series_ids
- parameters
- comparison
- threshold
- optional consecutive_points
- optional cooldown، فقط اگر نیاز عملیاتی اثبات شود
- config_version

این Schema یک قرارداد مفهومی است؛ نام دقیق فیلدها هنگام پیاده‌سازی تثبیت می‌شود.

### 17.3 تنظیمات و Precedence

ترتیب تقدم باید فقط این باشد:

1. System defaults
2. Rule global configuration
3. Series-specific override

هیچ Legacy Layer پنهان یا مقدار قدیمی نباید در زمان Runtime بر تنظیم جدید غلبه کند.

Dashboard باید Effective Config را نمایش دهد و مشخص کند هر مقدار از کدام لایه آمده است.

### 17.4 رفتار Rule

برای هر نقطه و Rule یکی از این نتیجه‌ها ثبت شود:
- MATCH
- NO_MATCH
- SKIPPED
- ERROR

SKIPPED با NO_MATCH یکی نیست. نبود Baseline، داده نامعتبر، نبود تاریخچه کافی یا خاموش بودن Rule نباید به‌عنوان نتیجه عادی تفسیر شود.

### 17.5 ترکیب شروط

در فاز پایه، هر Rule مستقل است. اگر ترکیب AND/OR لازم باشد، فقط یک Group ساده و صریح با تعریف قابل مشاهده مجاز است. سیستم رأی‌گیری چند Detector، Confidence، Priority Engine و Severity Gate جداگانه اضافه نمی‌کند.

---

## 18. قرارداد Evaluation Record

برای اینکه Dashboard مجبور به محاسبه دوباره نشود، Core باید نتیجه قابل نمایش ذخیره کند.

فیلدهای پیشنهادی:
- evaluation_id
- point_id
- series_id
- timestamp_ms
- collected_at_utc
- rule_id
- rule_family
- rule_version
- result
- actual_value
- previous_value در Ruleهای Live
- baseline_id در Ruleهای Baseline
- baseline_value / baseline_median در صورت استفاده
- threshold / parameters_used
- measured_deviation در صورت استفاده
- reason_code
- reason_text
- config_revision
- evaluated_at_utc
- duration_ms

هیچ فیلدی برای TP/FP/Expected/Unknown یا اپراتور تأییدکننده لازم نیست.

### 18.1 وضعیت رخداد

اگر Rule از حالت NO_MATCH به MATCH رفت، رخداد فعال شود. با بازگشت شرط به NO_MATCH، رخداد خودکار بسته شود.

این State فقط برای نمایش «شرط اکنون برقرار است یا نه» است؛ نه چرخه ACK، Ticket یا بررسی انسانی.

---

## 19. قرارداد Baseline

### 19.1 کلید گروه‌بندی

برای ساختار فعلی:
- series_id
- weekday_index
- slot_index

قرارداد زمانی باید قبل از Build قطعی باشد.

### 19.2 آمار پایه

فقط آماره‌هایی ذخیره شوند که Ruleهای فعال به آن‌ها نیاز دارند. مجموعه اولیه پیشنهادی:
- count
- median
- mad
- p10
- p25
- p75
- p90
- min
- max
- iqr
- status

mean و std در صورت نیاز گزارش یا Rule حفظ شوند؛ اما آمار بدون مصرف عملیاتی نباید صرفاً برای بزرگ‌تر کردن Schema اضافه شود.

### 19.3 Manual/Automatic

هر دو مسیر باید از یک Baseline Builder و یک Manifest استفاده کنند. تفاوت فقط در منبع ورودی و نحوه انتخاب پنل‌هاست.

Manual:
- انتخاب سری
- انتخاب فایل/تاریخچه
- تنظیم window
- تنظیم min samples
- تنظیم Gap Policy
- Preflight
- Build
- Publish

Automatic:
- دریافت پنل‌های فعال از Canonical Registry
- دانلود تاریخچه
- اجرای همان Preparation
- اجرای همان Builder
- ثبت گزارش هر سری
- انتشار نسخه فقط برای پنل‌های معتبر

### 19.4 محافظت از نسخه فعال

- Baseline جدید ابتدا در مسیر نسخه موقت ساخته شود.
- Validation کامل انجام شود.
- Manifest و checksum تولید شود.
- نسخه فعال فقط پس از موفقیت کامل جایگزین شود.
- در Failure، نسخه قبلی دست‌نخورده باقی بماند.
- Rollback باید به نسخه قبلی معتبر ممکن باشد.

---

## 20. قرارداد داده زنده و تاریخچه

### 20.1 Point Contract

برای هر نقطه:
- series_id
- timestamp_ms خام
- normalized_timestamp_ms در صورت Snap
- value خام
- source
- collected_at_utc
- original_timestamp_ms
- snapped
- source/query identity

مقدار ترافیک نباید بدون دانستن واحد منبع نرمال‌سازی یا تبدیل شود.

### 20.2 تفکیک Queue و History

Queue برای پردازش است؛ History برای نگهداری بلندمدت.

قبل از افزودن Retention:
- Archive باید قابل بازیابی باشد.
- تعداد نقطه‌های منتقل‌شده ثبت شود.
- حذف فقط پس از تأیید موفقیت Archive مجاز باشد.
- داده‌های خام نباید به خاطر processed شدن از بین بروند.

### 20.3 Data Freshness

تأخیر ساختاری منبع باید در Config سری تعریف شود. آخرین نقطه Grafana لزوماً زمان همین لحظه نیست.

Dashboard باید این زمان‌ها را جدا نشان دهد:
- آخرین timestamp منبع
- زمان دریافت توسط Collector
- سن داده
- expected lag
- آخرین چرخه Collector
- آخرین چرخه Core

Freshness وضعیت زیرساخت است، نه Anomaly ترافیک.

---

## 21. نیازمندی‌های Dashboard نهایی

### صفحه Live Data
- انتخاب سری
- نمودار داده خام
- بازه زمانی
- نمایش نقطه آخر
- timestamp منبع و زمان دریافت
- وضعیت Fresh/Stale
- بدون Detection مستقل

### صفحه Baseline
- فهرست سری‌ها
- نسخه فعال Baseline
- تاریخچه بازه ساخت
- تعداد READY و INSUFFICIENT
- حداقل نمونه
- کیفیت داده
- دکمه/فرمان Build Manual و Automatic
- نمایش Progress و نتیجه هر پنل
- امکان بازگشت به نسخه قبلی

### صفحه Rules
- فهرست Live Rules
- فهرست Baseline Rules
- Enable/Disable
- تنظیم پارامترها
- تنظیم Global و Series Override
- نمایش Effective Config
- اعتبارسنجی قبل از ذخیره

### صفحه Evaluations
- سری
- زمان
- Rule
- نتیجه MATCH/NO_MATCH/SKIPPED/ERROR
- مقدار واقعی
- مقدار مرجع
- Threshold
- دلیل نتیجه
- نسخه Baseline و Config

### صفحه System Status
- Collector running/heartbeat
- آخرین دریافت
- Lag
- Core running/heartbeat
- صف Pending
- آخرین پردازش
- Baseline Store status
- SQLite health
- Dashboard API status

هیچ صفحه یا کارت TP/FP، Acknowledge، Feedback، Ticket، Confidence یا Auto-tune وجود ندارد.

---

# بخش سوم — Backlog اجرایی و ترتیب رفع

## 22. ترتیب کار اجباری

### مرحله A — تثبیت قراردادها
1. تأیید Grid واقعی از Grafana
2. تثبیت timezone و weekday mapping
3. تثبیت مسیر واحد Bus
4. تثبیت Canonical Series Registry
5. تعیین مرجع تاریخچه زنده و سیاست Archive

### مرحله B — Baseline
6. Manifest نسخه‌دار
7. یکسان‌سازی min_samples در Builder/Core/Dashboard
8. اعمال واقعی value_policy یا حذف تنظیمات بی‌اثر
9. Publish اتمیک نسخه
10. یک Baseline Store مشترک برای Core و Dashboard
11. اصلاح مسیر Historical per-panel

### مرحله C — Core
12. تعریف Rule Schema
13. تعریف Evaluation Record
14. ادغام Live Rules در یک Evaluator
15. ادغام Baseline Rules در یک Evaluator
16. حذف Feedback و TP/FP
17. حذف Replay/Regression/Shadow/Profile
18. حذف موتورهای مستقل غیرضروری
19. ساده‌سازی Store و State
20. ثبت Error/Skip به‌صورت قابل مشاهده و جلوگیری از گم شدن ارزیابی

### مرحله D — Dashboard
21. حذف _live_detection
22. حذف CSV Baseline Mirror
23. اتصال Live Data به Store واحد
24. اتصال Baseline Manager به Builder
25. ساخت Rule Manager
26. ساخت Evaluation Viewer
27. نگه‌داشتن System Status ضروری
28. حذف صفحات و تب‌های جانبی

### مرحله E — Cleanup
29. حذف تمام 22 فایل تست
30. حذف پوشه history_collector/tests
31. حذف Python Test Workflow یا تبدیل آن به Static Validation
32. حذف Feedback/Replay/Regression/Shadow/Profile و فایل‌های وابسته
33. حذف Quick Test و Smooth Lab
34. حذف فایل‌های pyc و logs/app.log
35. حذف Launcherهای TT Monitor و Archive کردن Other-Data
36. اصلاح Launcherهای Core و Dashboard
37. بازنویسی README و Runbook

### مرحله F — Live Verification
38. Backup از Config و SQLite
39. اجرای Collector روی داده واقعی
40. بررسی چند چرخه متوالی
41. اجرای Core و بررسی صف
42. ساخت Baseline واقعی
43. فعال کردن یک Rule روی یک سری
44. بررسی نتیجه با مقدار خام و مرجع
45. مقایسه نمایش Dashboard با Evaluation Record
46. Restart کنترل‌شده هر سرویس
47. بررسی بازیابی State و Baseline
48. بررسی عدم حذف یا تغییر داده تاریخی

---

## 23. پروتکل اعتبارسنجی زنده

چون تصمیم محصول حذف فایل‌های Test است، پذیرش باید با داده واقعی انجام شود؛ اما اجرای مستقیم روی Production بدون Backup و کنترل دامنه مجاز نیست.

### پیش‌شرط
- Backup از config/*.json
- Backup از SQLite Bus و Core
- ثبت نسخه Baseline فعال
- ثبت آخرین timestamp هر سری
- اطمینان از مسیر صحیح Grafana
- اطمینان از اینکه هیچ Query یا Rule آزمایشی به سری‌های دیگر سرایت نمی‌کند

### بررسی Collector
- سری‌های فعال دقیقاً همان تعداد مورد انتظار باشند.
- timestampهای منبع تکراری یا عقب‌رونده نباشند.
- value خام تغییر واحد یا Scale نداشته باشد.
- expected lag به‌درستی اعمال شود.
- خطای Query با نبود داده اشتباه نشود.

### بررسی Core
- هر نقطه معتبر فقط یک بار پردازش شود.
- Out-of-order به State آسیب نزند.
- هر Rule فعال دقیقاً یک Evaluation برای نقطه مربوطه داشته باشد.
- Rule غیرفعال هیچ نتیجه MATCH تولید نکند.
- نبود Baseline به‌صورت SKIPPED/NO_BASELINE مشخص باشد.
- خطای ذخیره‌سازی باعث از دست رفتن نقطه نشود.

### بررسی Baseline
- نسخه فعال و Manifest مشخص باشد.
- تعداد نمونه‌ها با Min Samples همان نسخه سازگار باشد.
- تاریخچه Interpolated به‌صورت شفاف تفکیک شده باشد.
- هر Slot بر اساس Grid واحد ساخته شده باشد.
- نسخه نامعتبر جایگزین نسخه فعال نشود.

### بررسی Dashboard
- نمودار دقیقاً همان مقدار خام Store را نشان دهد.
- timestamp و collected_at مخلوط نشوند.
- Baseline نمایش‌داده‌شده همان نسخه Core باشد.
- نتیجه Rule از Evaluation Record خوانده شود.
- هیچ محاسبه Detection در React/API انجام نشود.

### بررسی Restart
- Collector پس از Restart به دریافت ادامه دهد.
- Core نقطه‌های قبلاً پردازش‌شده را دوباره اجرا نکند.
- State Ruleها بازیابی شود.
- Baseline همان نسخه معتبر را بارگذاری کند.
- Dashboard بدون Cache قدیمی داده جدید را نمایش دهد.

---

## 24. موارد صریحاً خارج از Scope

این موارد نباید در فاز پایه توسعه داده شوند:

- Machine Learning
- مدل پیش‌بینی
- Confidence Score
- TP/FP/Expected/Unknown
- Acknowledge و تأیید انسانی
- Ticketing
- Auto-tuning بر اساس Feedback
- Shadow Mode
- Replay و Regression
- Profile Classification
- چندین موتور Severity و Priority
- Webhook و Integration خارجی
- Taxonomy پیچیده رخداد
- صفحات متعدد با نمایش یک داده تکراری

اگر در آینده نیاز واقعی به هرکدام اثبات شد، باید به‌عنوان پروژه یا فاز مستقل بررسی شود؛ نه اینکه به Core پایه اضافه شود.

---

## 25. Definition of Done نهایی

پروژه زمانی به معماری هدف رسیده است که:

1. Collector فقط داده را دریافت و ذخیره کند.
2. Historical Collector تاریخچه را دریافت کند.
3. Baseline Builder دستی و خودکار از یک قرارداد استفاده کنند.
4. هر Baseline نسخه و Manifest معتبر داشته باشد.
5. Core فقط یک مرجع Baseline داشته باشد.
6. Core فقط یک مسیر Rule Evaluation داشته باشد.
7. Live Rules و Baseline Rules مستقل از هم قابل تنظیم باشند.
8. هر Rule فعال/غیرفعال و دارای پارامتر مشخص باشد.
9. هر Evaluation قابل توضیح و قابل ردیابی باشد.
10. Dashboard هیچ Detection مستقل نداشته باشد.
11. Dashboard نتیجه واقعی Core را نمایش دهد.
12. وضعیت سلامت داده از نتیجه Rule جدا باشد.
13. هیچ TP/FP/ACK/Feedback/Ticket وجود نداشته باشد.
14. هیچ فایل Test در مخزن باقی نمانده باشد.
15. هیچ Runtime Log یا Bytecode ناخواسته tracked نباشد.
16. مسیرهای Bus، History و Baseline یک قرارداد روشن داشته باشند.
17. تغییر Config بدون Restart غیرمنتظره یا Override پنهان اعمال شود.
18. Restart هیچ نقطه پردازش‌شده‌ای را دوباره اجرا نکند.
19. Baseline نامعتبر نسخه فعال قبلی را خراب نکند.
20. اجرای زنده روی داده واقعی و Dashboard در یک مسیر واحد و قابل اعتماد کار کند.

**اصل نهایی:** Core باید فقط داده را دریافت کند، Ruleهای تعریف‌شده را اجرا کند، نتیجه واقعی را ثبت کند و همان نتیجه را به Dashboard بدهد. هر چیزی خارج از این چرخه باید دلیل روشن و تأییدشده برای ماندن داشته باشد.
