# AURVANTA — برنامه اجرایی نهایی محصول

**نام محصول:** AURVANTA (آروانتا) — Intelligent Operations Platform.
**اصل نام‌گذاری:** برند مستقل است و به Grafana، مانیتورینگ ترافیک، Scope یا سرویس‌های فعلی محدود نیست.

**مخزن:** `hamedalinejad/Shad_Rubika_Traffic_Anomaly`  
**شاخه اجرا:** `main`  
**هدف محصول:** `docs-new/PURPOSE.md`  
**هدف این سند:** دستورالعمل روشن برای اصلاح کد موجود؛ نه بازنویسی از صفر و نه توسعه قابلیت‌های تازه.

**مرجع اجرا:** این فایل در تعارض‌های اجرایی، مرجع نهایی ترتیب کار، Scope عملیاتی، فرمول‌ها و Definition of Done است.  
**مبنای بازبینی:** شاخه `main`؛ وضعیت کد باید پیش از هر تغییر دوباره از همان شاخه خوانده شود. مواردی که در کد از قبل اعمال شده‌اند فقط بازبینی و تکمیل شوند؛ دوباره‌کاری نشوند.

> اول `PURPOSE.md` را بخوان. این سند بر هدف محصول اولویت دارد. اگر یک کار مستقیماً برای یکی از هفت هدف لازم نیست، انجام نشود.

---

## ۱. هدف قطعی محصول

فقط این هفت قابلیت باید در مسیر اصلی محصول وجود داشته باشند:

1. دریافت زنده داده از Grafana و حفظ دقیق مقدار و زمان واقعی نمونه.
2. دریافت و نگهداری تاریخچه خام.
3. آماده‌سازی تاریخچه و ساخت Baseline به دو روش دستی و خودکار.
4. تعریف و اجرای Ruleهای خانواده LIVE، مستقل از Baseline.
5. تعریف و اجرای Ruleهای خانواده BASELINE، وابسته به Baseline معتبر.
6. ثبت Evaluation قابل توضیح و ماندگار در Core.
7. Dashboard برای مشاهده داده، مدیریت Baseline و Rule و نمایش Evaluation و سلامت سرویس‌ها؛ بدون Detection مستقل.

```
Grafana Live → Collector → Point Bus → Core → Evaluation Store
                                              ↓
                                         Dashboard API/UI

Grafana History → Historical Collector → Raw History
                                      → Preparation
                                      → Manual/Automatic Baseline Builder
                                      → Versioned Baseline Store
                                      → Core BASELINE Rules
```

**قانون طلایی:** Core تنها محل اجرای Rule است. Dashboard و Baseline Builder حق محاسبه anomaly روی داده زنده را ندارند.

---

## ۲. قوانین غیرقابل مذاکره اجرا

### ۲.۱ محدوده و سادگی
- فقط قابلیت‌های لازم برای هفت هدف بالا پیاده‌سازی شوند.
- این موارد از مسیر اصلی حذف شوند و وارد نشوند:  
  ML، Prediction، Feedback/TP-FP، ACK انسانی، Ticketing، Webhook، Replay، Regression/Shadow، Auto-tuning، Profile classification، Multi-window، consensus، confidence scoring و موتورهای مستقل Priority/Drift/Hard.
- چند موتور تشخیص فعلی → یک Evaluator ساده با دو خانواده LIVE و BASELINE. منطق و آستانه‌های فعال فعلی بدون اجازه تغییر نکنند.
- منظور از آستانه فعال، آستانه‌های تشخیص high/low در دو Rule نهایی است؛ مقادیر per-series آن‌ها باید بدون تغییر منتقل شوند. severity، critical_pct، hit-streak، cooldown و consensus موتور تشخیص نیستند و مطابق Scope حذف می‌شوند؛ این تغییر در semantics تشخیص high/low ایجاد نمی‌کند.
- برای abstraction، framework، service layer یا فایل جدیدی که مشکل واقعی را حل نمی‌کند کد ساخته نشود.
- کد و داده موجود صرفاً به دلیل نام یا قدیمی‌بودن حذف نشوند. حذف فقط پس از اثبات نبود وابستگی Runtime و حفاظت داده مجاز است.
- CI و workflowها خارج از این کار هستند.

### ۲.۲ تست و کنترل کیفیت
- **تست خودکار جدید نساز.**
- تست‌های موجود را اجرا، بازنویسی، تکمیل یا پاک‌سازی نکن؛ فایل‌های تست فعلی در این مأموریت خارج از Scope هستند و دست‌نخورده می‌مانند.
- تست واحد، integration، fake-clock، regression suite، benchmark و CI به این برنامه اضافه نشود.
- برای اطمینان از رفتار محصول، فقط بازبینی کد و بررسی عملیاتی محدود با اجرای خود سرویس و داده واقعی انجام شود. این کار نباید به ساخت چارچوب تست تبدیل شود.
- در گزارش هر تسک فقط رفتار تغییرکرده، فایل‌های تغییرکرده، اثر داده‌ای و نتیجه بازبینی عملیاتی لازم ثبت شود.

### ۲.۳ حفاظت داده
- داده خام Grafana، تاریخچه خام، Queue و Baselineهای موجود بدون برنامه مهاجرت و نسخه پشتیبان حذف یا بازنویسی نشوند.
- هیچ پاک‌سازی، retention یا purge جدیدی روی داده صف یا تصمیم‌ها فعال نشود.
- migration دیتابیس باید قابل برگشت یا دارای نسخه پشتیبان باشد؛ تغییر schema نباید باعث از دست رفتن داده قبلی شود.
- مقدار خام و timestamp منبع immutable هستند؛ هر مقدار مشتق‌شده باید جدا و قابل ردیابی باشد.

### ۲.۴ هویت سری و محدوده پردازش
- مرجع Registry فقط `config/collector.json -> series[]` است؛ فقط ورودی‌های `enabled=true` پردازش می‌شوند. Core نباید با auto-discovery مستقل یا سری‌های اضافه‌شده فقط در `core.json` دامنه را گسترش دهد.
- تمام ۲۸ سری هدف فعلی باید از همین Registry قابل مدیریت و پردازش باشند. این عدد فقط اندازه دامنه فعلی است، نه سقف فنی یا محدودیت محصول.
- معماری باید از ابتدا افزودن بیش از ۱۰۰ سری را بدون تغییر ساختار Core، Rule Engine یا Dashboard پشتیبانی کند؛ هیچ شرط، آرایه، enum، سقف تعداد، صفحه ثابت یا mapping تکراری مبتنی بر تعداد/نام سری‌های فعلی مجاز نیست.
- Shad و Rubika در شاخص ترافیک یک جریان واحدند: فقط `SHAD_RUBIKA_TRAFFIC`. `SHAD_RUBIKA_SESSIONS` شاخص جداست و نباید با ترافیک ادغام شود.
- هر سری فعال باید دقیقاً یک `series_id` و یک `bus_table` معتبر داشته باشد. نام جدول نامعتبر، Registry ناقص یا تکرار `series_id` باید startup را fail کند؛ fallback به `points` و ادامه ظاهراً سالم ممنوع است.
- تعداد سری‌ها از طول Registry به دست می‌آید؛ `28` یا `100` نباید در منطق اجرایی به‌عنوان حد ثابت استفاده شود. اضافه‌کردن سری جدید باید فقط با تعریف کامل آن در Registry و تنظیمات صریح موردنیاز انجام شود.
- احراز هویت/Login/RBAC و CI در Scope فعلی نیستند. مسیر اصلی باید روی جریان داده، Rule و Evaluation متمرکز بماند.

---

## ۳. قرارداد قطعی زمان و داده

### ۳.۱ TimeGrid منبع

**تفسیر timestamp:** مقدار Grafana از نوع Unix epoch milliseconds است؛ timezone به خود timestamp تعلق ندارد. تبدیل به `Asia/Tehran` فقط برای اعتبارسنجی برچسب محلی، weekday، slot و نمایش انجام می‌شود. Grid epoch معادل `timestamp_ms % 120000 == 60000` است. مقایسه timestampها و محاسبه lag در UTC انجام می‌شود.

| ویژگی | مقدار قطعی |
|---|---|
| Timezone برچسب‌های محلی | `Asia/Tehran` |
| فاصله نمونه‌ها | دقیقاً ۱۲۰ ثانیه |
| فاز نمونه | دقیقه فرد، ثانیه صفر |
| نمونه معتبر | `:01:00`, `:03:00`, `:05:00`, `:07:00`, ... |
| فاز Epoch معادل | `timestamp_ms % 120000 == 60000` |
| تأخیر انتشار Grafana | حدود ۳۰۰ ثانیه |
| تأخیر دریافت اضافه | چند ثانیه مجاز |

نمونه‌های تأییدشده:
- ساعت دیواری `:10` → آخرین نمونه قابل مشاهده `:05:00`.
- ساعت دیواری `:12` → آخرین نمونه قابل مشاهده `:07:00`.

قواعد پیاده‌سازی:
1. زمان منبع را با timezone-aware conversion به `Asia/Tehran` تبدیل و اعتبارسنجی کن.
2. دقیقه باید فرد و ثانیه و میلی‌ثانیه باید صفر باشند.
3. timestamp خارج از Grid را از Bus پردازش رد کن و فقط در Event Store تشخیصی با value خام، query identity و reason ثبت کن؛ هرگز snap، round یا shift نکن.
4. برای نمونه معتبر: `slot_index = (hour * 60 + minute - 1) // 2`
5. روز هفته مطابق قرارداد فعلی: شنبه=۰ تا جمعه=۶.
6. Grid در Collector، Historical Preparation، Baseline Builder و Core باید یکسان باشد. Dashboard زمان را دوباره تفسیر نمی‌کند.

### ۳.۲ زمان نمونه با زمان Poll یکی نیست

سه مقدار مستقل:
- `source_timestamp_ms`: زمان دقیق نمونه در Grafana؛ تغییرناپذیر.
- `collected_at_utc`: زمان دریافت موفق نمونه توسط Collector.
- `source_lag_seconds`: اختلاف این دو زمان؛ معمولاً حدود ۳۰۰ ثانیه به‌علاوه تأخیر دریافت.

Scheduler باید بر اساس زمان دسترس‌پذیرشدن نمونه کار کند:
- نمونه دقیقه فرد، حدود پنج دقیقه بعد در مرز دقیقه زوج قابل مشاهده می‌شود.
- Poll روی مرز دقیقه زوج به‌علاوه تأخیر قابل تنظیم انجام شود.
- Poll، زمان HTTP یا تأخیر دریافت نباید timestamp نمونه را تغییر دهد.
- تأخیر ۳۰۰ ثانیه‌ای منبع از تأخیر درخواست و Scheduler جدا گزارش شود.

### ۳.۳ Freshness

تعریف محاسباتی:
- `source_age_seconds = now_utc - source_timestamp_utc`؛ مقدار منفی نباید با `max(0, ...)` به صفر تبدیل شود و باید به‌عنوان clock-skew/future-source-time ثبت شود.
- `source_lag_seconds = collected_at_utc - source_timestamp_utc`؛ این مقدار در لحظه دریافت ثبت می‌شود و از ساعت دریافت بعدی دوباره محاسبه/بازنویسی نمی‌شود.
- آستانه‌ها از تنظیم سری در Collector خوانده شوند؛ برای تنظیم فعلی SHAD مقدار expected lag برابر ۳۰۰ ثانیه و retry tolerance برابر ۶۰ ثانیه است. stale warning/error از slackهای تنظیم‌شده همان سری به دست می‌آیند؛ عدد مستقل در Core یا Dashboard نساز.
- `duplicate/no_new_sample` نتیجه یک چرخه Poll است، نه وضعیت نهایی سلامت. تا قبل از deadline انتشار بعدی، duplicate به‌تنهایی stale نیست.
- `transport_failure` خطای درخواست است و از stale بودن داده جدا ثبت می‌شود؛ ممکن است هر دو هم‌زمان برقرار باشند.
- Freshness نهایی هر سری: تا `expected_lag_seconds + stale_slack_seconds` وضعیت fresh؛ پس از آن stale-warning؛ پس از `expected_lag_seconds + stale_error_slack_seconds` stale-error. مقادیر slack از config سری می‌آیند. برای SHAD فعلی expected=300s، warning slack=120s و error slack=300s؛ در نتیجه مرزها 420s و 600s هستند.

حداقل وضعیت‌های لازم:
- `new/fresh`: نمونه جدید و در محدوده lag مورد انتظار.
- `duplicate/no_new_sample`: هنوز نمونه جدیدی منتشر نشده و موعد بعدی نرسیده است.
- `stale_warning`: از `expected_lag + stale_slack` عبور شده؛ `stale_error`: از `expected_lag + stale_error_slack` عبور شده است.
- `off_grid/invalid`: timestamp یا مقدار منبع نامعتبر است؛ فقط Event Store تشخیصی، نه Point Bus.
- `transport_failure`: ارتباط یا دریافت از Grafana شکست خورده است.

نبود نمونه جدید، مقدار صفر جدید نیست. نقطه قبلی حفظ می‌شود و freshness جداگانه نمایش داده می‌شود. duplicate پیش از موعد نمونه بعدی، قطع منبع محسوب نمی‌شود.

### ۳.۴ RawPoint

**مرز اعتبار و نگهداری:** فقط نقطه on-grid و دارای value معتبر وارد Point Bus قابل پردازش می‌شود. نقطه off-grid نباید به Core یا Baseline برسد؛ اما Collector باید در Event Store موجود، timestamp خام، value خام، series_id، query identity و offset/reason را ثبت کند تا رد شدن آن قابل ممیزی باشد. برای این کار جدول/صف جدید نساز.

هر نقطه زنده حداقل این داده‌ها را با نام‌گذاری یکنواخت نگه دارد:
- هویت منطقی پایدار بر پایه `(series_id, source_timestamp_ms)`؛ `point_id` فیزیکی جدول فقط داخلی است و نباید در کلید Evaluation استفاده شود؛
- `series_id`؛
- `source_timestamp_ms` دقیق؛
- `value_raw` دقیق، بدون تبدیل واحد یا rounding خاموش؛
- `collected_at_utc`؛
- `source_lag_seconds`؛
- `query_identity` و در صورت وجود `query_hash`؛
- `grid_status` و وضعیت کیفیت؛
- `schema_version`.

اگر schema فعلی از `timestamp_ms` استفاده می‌کند، مهاجرت به `source_timestamp_ms` باید سازگار با داده موجود باشد. دو نام نباید در بخش‌های مختلف معنای متفاوت داشته باشند. تا پایان مهاجرت، mapping قدیمی/جدید صریح باشد.

مقدار نامعتبر، مقدار غایب و صفر واقعی سه حالت متفاوت‌اند. هیچ تبدیل خطایی به `0.0` مجاز نیست. هیچ تبدیل واحدی بدون تأیید واحد واقعی منبع انجام نشود.

---

## ۴. برنامه اجرایی به ترتیب وابستگی

### راهنمای وضعیت تسک‌ها

قبل از هر تسک یکی از سه حالت زیر را علامت بزنید و هنگام اجرا به‌روز نگه دارید:

| علامت | معنی |
|---|---|
| `TODO` | هنوز شروع نشده یا در صف است |
| `DONE` | طبق این سند انجام و در runtime واقعی تأیید شده |
| `REVIEW` | بخشی انجام شده ولی ناقص است یا نیاز به بازبینی دارد |

برای هر تسک دقیقاً یکی از این سه مقدار را در ستون Status ثبت کن. پس از `DONE`، فایل‌های تغییرکرده و نتیجه بازبینی عملیاتی کوتاه ثبت شود.

هر تسک باید کوچک و قابل اتمام در یک نوبت کار باشد. تسک بعدی را با پیش‌نیاز ناتمام شروع نکن.

---

### PHASE A — تثبیت مسیر داده زنده

#### A1.1 — ثبت schema و مسیر واقعی Bus

**Status:** `TODO`

- مسیر و schema واقعی Bus را از کد و دیتابیس موجود فقط بخوان.
- ستون‌ها، primary key، و نام جدول مؤثر را ثبت کن.
- هیچ UPDATE/DELETE انجام نده.

#### A1.2 — مقایسه تنظیمات Collector و Core

**Status:** `TODO`

- `config/collector.json` و `config/core.json` را از نظر مسیر DB و نام جدول مقایسه کن.
- مسیر مطلق مؤثر هر سرویس را ثبت کن.
- هر mismatch را به‌عنوان مانع بنویس.

#### A1.3 — inventory فقط‌خواندنی Queue و Baseline

**Status:** `TODO`

- تعداد/بازه رکوردهای Queue را در صورت دسترسی ثبت کن.
- فهرست نسخه‌های Baseline و گزارش‌های موجود را فقط بخوان.
- اگر دسترسی عملیاتی نیست، محدودیت را دقیق ثبت کن؛ داده جعل نکن.

#### A1.4 — گزارش کوتاه موانع A1

**Status:** `TODO`

- خروجی: گزارش کوتاه schema، مسیرها و موانع واقعی پیاده‌سازی.
- این مرحله نباید به ممیزی مجدد کل مخزن تبدیل شود.

---

#### A2.1 — بازبینی phase=60 و نبود snap در Collector

**Status:** `TODO`

فایل‌ها: `collector/time_normalize.py`, `config/collector.json`

- phase نمونه ۶۰ ثانیه modulo ۱۲۰ ثانیه باشد (در کد فعلی اعمال شده؛ دوباره‌کاری نکن).
- هر snap یا جابه‌جایی timestamp خام حذف/غایب باشد.
- timestamp خارج از Grid صریحاً `off_grid` شود و وارد Bus نشود؛ Event Store باید value خام و query identity را هم کنار timestamp و علت رد نگه دارد. وضعیت off-grid در Bus ثبت نمی‌شود، چون نقطه نامعتبر اصلاً وارد صف پردازش نیست.

#### A2.2 — جداسازی Poll از فاز نمونه

**Status:** `TODO`

فایل‌ها: `collector/schedule.py`, `config/collector.json`

- Poll روی دقیقه زوج + تأخیر قابل تنظیم باشد (سری SHAD فعلاً ۲۲ ثانیه؛ بدون شاهد تغییر نده).
- Poll یا HTTP delay نباید timestamp نمونه را عوض کند.

#### A2.3 — ثبت collected_at و source_lag

**Status:** `TODO`

فایل‌ها: `collector/runner.py`, `collector/schema.py`, `collector/bus.py`.

- `collected_at_utc` در زمان دریافت واقعی ثبت شود.
- `source_lag_seconds = collected_at_utc - source_timestamp_utc` و می‌تواند منفی باشد؛ منفی بودن به‌عنوان clock skew ثبت شود، نه اینکه به صفر clamp شود.
- سه زمان نمونه / دریافت / lag از هم جدا و قابل مشاهده باشند.

#### A2.4 — تفکیک وضعیت‌های freshness

**Status:** `TODO`

فایل‌ها: `collector/runner.py`, `collector/schedule.py`, Event Store فعلی Collector.

- وضعیت‌های `new/fresh`، `duplicate/no_new_sample`، `stale`، `off_grid/invalid`، `transport_failure` از هم تفکیک شوند.
- نبود نمونه جدید را مقدار صفر جدید فرض نکن.

**پایان PHASE A2:** Collector نقطه واقعی Grafana را با timestamp و value خام وارد Bus کند.

---

#### A3.1 — اعتبارسنجی Grid در Core قبل از slot

**Status:** `TODO`

فایل: `core/features.py` و helperهای مرتبط

- ثانیه و میلی‌ثانیه پیش از محاسبه slot اعتبارسنجی شوند.
- timestamp زوج/خارج از Grid بی‌صدا به slot معتبر تبدیل نشود.

#### A3.2 — حذف snap در آماده‌سازی تاریخی

**Status:** `TODO`

فایل: `src/prepare_historical.py`

- `_discover_grid_phase` فقط گزارش تشخیصی تولید کند؛ phase غالب فایل هرگز جایگزین Grid ثابت نشود.
- `validate_for_baseline` و feature builder فقط `timestamp_ms % 120000 == 60000` را معتبر بدانند؛ محاسبه off-grid بر اساس phase کشف‌شده ممنوع.
- `fix_time_anomalies()` که timestampها را به dominant phase snap و duplicateها را `keep=last` می‌کند از مسیر تولید/منوی اصلی حذف شود؛ اگر نگه داشته شد فقط گزارش تشخیصی بدهد و هیچ فایل داده‌ای را ننویسد.
- داده خارج از Grid در خروجی مشتق‌شده برای Baseline نامعتبر و کنار گذاشته شود؛ فایل خام تغییر نکند.

#### A3.3 — یکسان‌سازی weekday و slot در همه مسیرها

**Status:** `TODO`

- یک منطق مشترک موجود را استفاده کن؛ فقط در صورت نبود، یک helper کوچک بساز.
- یک timestamp معتبر در Collector، Historical و Core به یک weekday و slot برسد.
- fallback انتقال به slot مجاور حذف شود.

---

#### A4.1 — یک مسیر Bus برای Collector و Core

**Status:** `TODO`

فایل‌ها: `config/collector.json`, `config/core.json`, `collector/bus.py`, `core/config.py`, `core/bus_consumer.py`.

- مسیر SQLite از `config/collector.json -> bus.sqlite_path` مرجع واحد باشد.
- Core با مسیر مستقل به DB دیگر وصل نشود.
- mismatch در startup ناموفق/ناآماده باشد، نه سرویس ظاهراً سالم.

#### A4.2 — Series Registry واحد

**Status:** `TODO`

فایل‌ها: `config/collector.json`, `config/core.json`, `history_collector/config.json`, `history_collector/config.py`, `history_collector/runner.py`, `core/catalog.py`, `src/baseline_creator.py`.

- مرجع یگانه: `series[]` در `config/collector.json`. هر ورودی باید حداقل هویت پایدار `series_id`، وضعیت `enabled`، `bus_table`، مشخصات query/source و metadata نمایشی لازم را داشته باشد. مسیر پوشه Baseline نیز باید در همین Registry یا از یک قرارداد قطعی و یکتا مشتق شود؛ نگاشت تکراری در Core ممنوع است.
- Core باید همین Registry را در زمان startup بخواند و برای هر سری فعال دقیقاً از Bus table ثبت‌شده استفاده کند؛ `core.catalog.build_series_catalog` نباید سری مستقل از Registry بسازد.
- `history_collector/config.json` اکنون فهرست تکراری `source.panel_files` و `source.series_catalog` دارد؛ هر دو باید در Runtime از Registry Collector مشتق شوند و مرجع مستقل نباشند. این فایل فقط تنظیمات اختصاصی تاریخچه مثل Grafana، بازه، query directory و output را نگه دارد.
- وضعیت فعلی مخزن در زمان ممیزی: `collector.json` دارای ۴۰ تعریف است که ۲۸ مورد enabled هستند؛ فایل تاریخی و Core نیز فهرست‌های تکراری ۲۸تایی دارند. این snapshot فقط برای مهاجرت فعلی است؛ عددها نباید در کد یا قراردادهای دائمی hardcode شوند.
- هدف مرحله فعلی پشتیبانی از همین ۲۸ سری است؛ معماری نهایی باید با افزودن سری‌های جدید، از جمله بیش از ۱۰۰ سری، بدون تغییر کد مصرف‌کننده کار کند. هیچ سقف ثابت، فهرست ثابت در UI، switch/case بر اساس نام سری، آرایه ثابت ۲۸تایی، جدول سری‌های دستی یا fallback به سری پیش‌فرض مجاز نیست.
- `query_file` در Registry مسیر repository-relative است؛ Historical Collector باید آن را با resolve امن به فایل داخل `config/queries/` تبدیل کند. `series_id`, `panel_title`, `axis_name` و `query_file` را دوباره در config تاریخی کپی نکن.
- metadata سری و نگاشت پوشه Baseline از Registry واحد خوانده شود. `config/core.json` فقط Ruleها و overrideهای پارامتر به تفکیک `series_id` را نگه دارد؛ Registry، metadata یا mapping موازی نسازد.
- Ruleهای جدید فقط برای سری‌هایی اجرا شوند که در `series_ids` به‌صراحت scope شده‌اند؛ افزودن سری جدید نباید آستانه ساختگی یا Rule فعال با پارامتر حدسی ایجاد کند. فعال‌سازی Rule برای سری جدید باید از طریق تنظیم صریح و معتبر انجام شود.
- دریافت تاریخی، Baseline Builder، Core و Dashboard باید همه از همان Registry استفاده کنند و در صورت نبود/تکرار metadata لازم، خطای روشن بدهند؛ حدس‌زدن یا انتخاب سری مشابه ممنوع است.

#### A4.3 — هویت نقطه و سیاست conflict

**Status:** `TODO`

فایل‌ها: `collector/bus.py`, `core/bus_consumer.py`, `core/worker.py`.

- هویت منطقی: `(series_id, source_timestamp_ms)` نه فقط autoincrement. شناسه ردیف SQLite فقط داخلی و table-local است؛ برای Evaluation و idempotency از کلید مرکب سری+timestamp استفاده کن. کلید Evaluation نباید به `id` جدول Bus وابسته باشد.
- همان مقدار دوباره → duplicate بی‌اثر.
- مقدار متفاوت برای همان timestamp → conflict ثبت شود؛ overwrite خاموش ممنوع.

#### A4.4 — ACK بعد از ذخیره durable

**Status:** `TODO`

فایل‌ها: `core/bus_consumer.py`, `core/worker.py`, `core/stores.py`.

- ACK صف فقط پس از ذخیره ماندگار تمام Evaluationهای الزامی همان نقطه. Evaluationها در یک تراکنش DB مقصد commit شوند؛ سپس `processed=1` در Bus. Crash پس از commit و قبل از ACK باید با unique key همان Evaluationها را بی‌اثر تکرار کند.
- خطای موقت → retry؛ خطای دائمی پس از سقف تلاش → quarantine با دلیل.
- retry نباید Evaluation موفق قبلی را دوباره بسازد.

#### A4.5 — مهاجرت سازگار schema نقطه (RawPoint)

**Status:** `TODO`

فایل‌ها: `collector/schema.py`, `collector/runner.py`, `collector/bus.py`, `core/bus_consumer.py`.

- قرارداد هدف: `source_timestamp_ms`, `value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity`/`query_hash`, `grid_status`, `schema_version`.
- Queryهای فعلی SHAD/RUBIKA از `zabbix.history_uint` مقدار صحیح unsigned می‌گیرند؛ برای این سری‌ها integer منبع بدون تغییر حفظ شود. برای هر سری دیگر، نوع داده واقعی Query تعیین‌کننده است: تبدیل مقدار اعشاری به int یا float با اتلاف دقت ممنوع است. اگر نوع منبع integer است، ذخیره integer دقیق مجاز است.
- ستون/داده قبلی با mapping صریح حفظ شود؛ حذف/بازنویسی خام ممنوع.
- هیچ purge یا retention جدید اضافه نشود.


#### A4.6 — پشتیبانی پویا از تعداد سری‌ها

**Status:** `TODO`

فایل‌ها: `config/collector.json`, `core/catalog.py`, `core/config.py`, `core/bus_consumer.py`, `src/baseline_creator.py`, API و UI مربوط به انتخاب سری.

- تعداد سری‌ها فقط از Registry خوانده شود؛ هیچ سقف ثابت یا فرض ۲۸تایی/۱۰۰تایی در کد نباشد.
- startup باید Registry را validate کند: `series_id` یکتا، `bus_table` معتبر و امن، query/source قابل resolve، metadata لازم و baseline folder یکتا.
- Core، Historical Collector و Baseline Creator روی همه ورودی‌های enabled به‌صورت data-driven کار کنند؛ افزودن سری جدید نباید به تغییر کد یا ثبت دستی در چند فایل نیاز داشته باشد.
- هر سری در جدول Bus، Baseline، Evaluation و API با `series_id` دقیق ایزوله بماند؛ هیچ داده یا آمار بین سری‌ها ادغام نشود.
- این تسک مجوز ساخت microservice، database جدید، queue جدید یا framework مقیاس‌پذیری نیست؛ از ساختار موجود استفاده کن.
**پایان PHASE A:** نقطه از Collector به Core برسد و خطای Core نقطه را خاموش گم نکند.

---

### PHASE B — تاریخچه و Baseline

#### B1.1 — حفظ تاریخچه خام immutable

**Status:** `TODO`

فایل‌ها: `history_collector/config.json`, `history_collector/config.py`, `history_collector/runner.py`, `history_collector/query_loader.py`, `history_collector/storage.py`, `src/baseline_creator.py`.

- دریافت تاریخی بر اساس series/panel و بازه حفظ شود. پنل‌های دریافت تاریخی باید دقیقاً از سری‌های enabled در `config/collector.json` مشتق شوند؛ فهرست مستقل پنل‌ها در `history_collector/config.json` باقی نماند.
- فایل خام Grafana تغییر نکند.
- query identity/hash و بازه درخواست در metadata ثبت شود. اگر یک سری enabled در Registry فاقد query file یا baseline folder mapping است، خطای واضح بده؛ پنل ناشناخته را حدس نزن.

#### B1.2 — آماده‌سازی بدون دستکاری خام

**Status:** `TODO`

فایل‌ها: `src/prepare_historical.py`, `src/baseline.py`.

- خروجی آماده‌سازی از خام جدا باشد.
- ردیف‌های null/non-finite/غیرقابل‌تبدیل باید شمارش و در گزارش کیفیت ثبت شوند؛ تبدیل آن‌ها به صفر ممنوع است.
- `stage1_load_and_clean` نباید `drop_duplicates(..., keep="last")` انجام دهد. duplicate با timestamp و value یکسان در خروجی مشتق‌شده قابل collapse است؛ اگر value متفاوت باشد conflict ثبت و ساخت Baseline همان سری متوقف شود. هیچ‌کدام از مقادیر را با ترتیب فایل/آخرین ردیف انتخاب نکن.
- gap fill فقط برای نمایش/گزارش کیفیت و طبق سقف موجود `max_fill_missing_points=2`؛ مقادیر interpolated هرگز در count، median یا READY Baseline شمرده نشوند. نبود داده واقعی با صفر پر نشود. provenance ستون `point_source` در تمام مراحل حفظ شود؛ حذف آن ممنوع.

#### B1.3 — عدم ساخت لایه تاریخی جدید بدون نیاز

**Status:** `TODO`

- مسیر و Collector تاریخی فعلی حفظ شوند.
- HistoricalStore/abstraction جدید فقط با نیاز اثبات‌شده Dashboard/Core.

---

#### B2.1 — pipeline مشترک Manual و Automatic

**Status:** `TODO`

فایل‌ها: `main.py`, `src/prepare_historical.py`, `src/baseline.py`, `src/baseline_creator.py`.

ترتیب مشترک:
انتخاب سری/بازه → تاریخچه → آماده‌سازی و Grid → کیفیت → آمار → Manifest → انتشار

- Manual و Automatic فقط دو ورودی به همین pipeline باشند؛ مراحل load → validate → fixed Grid → quality/conflicts → window → group → median/status → manifest → publish مشترک باشد. Manual فعلی از منوی `main.py` و Automatic از `run_automatic_baseline_creator` استفاده می‌کند؛ منطق محاسبه جداگانه برای هیچ‌کدام مجاز نیست.
- فراخوانی `preparer.fix_time_anomalies()` از `src/baseline_creator.py` حذف شود؛ این تابع در وضعیت فعلی timestampها را به phase غالب snap و duplicateها را حذف می‌کند. هیچ Baseline خودکار نباید از timestamp اصلاح‌شده بر اساس phase کشف‌شده ساخته شود.
- `run_full_pipeline` باید داده را بر اساس Grid ثابت validate کند؛ `is_valid=false` و off-gridها وارد Baseline نشوند.
- پنجره‌های فعلی صریح‌اند: Manual از `config/baseline.json.window.default_days` (فعلاً ۶۰ روز) و Automatic از `config/baseline_creator.json.baseline_window_days` (فعلاً ۱۲۰ روز) استفاده می‌کند؛ تفاوت پنجره مجاز است، اما مقدار مؤثر هر ساخت باید در Manifest ثبت شود. هر دو باید Grid، کیفیت، min_samples و الگوریتم median یکسان داشته باشند.
- منو/ابزار آزمایشگاهی غیرضروری از مسیر اصلی Creator خارج شود (حذف فیزیکی بعد از بررسی وابستگی).

#### B2.2 — حذف adaptive min_samples

**Status:** `TODO`

- مسیر adaptive در `src/baseline_creator.py` حذف شود. متن گمراه‌کننده `note_short_history` در `config/baseline_creator.json` که وعده کاهش خودکار min_samples می‌دهد نیز حذف/اصلاح شود؛ مقدار مؤثر فقط از `config/baseline.json.min_samples_ready` می‌آید.
- تاریخچه کوتاه → READY کمتر/INSUFFICIENT و گزارش؛ نه کاهش پنهان حداقل.
- پیش‌فرض `min_samples_ready=7` حفظ شود مگر تنظیم صریح + ثبت در Manifest. این حداقل برای هر گروه `(series_id, weekday_index, slot_index)` است؛ یعنی هر slot برای READY شدن به ۷ مشاهده واقعی از همان weekday/time در هفته‌های مختلف نیاز دارد (تقریباً ۷ هفته تاریخچه کامل)، نه ۷ نقطه در کل سری.

#### B2.3 — آمار فقط فیلدهای مصرف‌شده

**Status:** `TODO`

فایل‌ها: `src/baseline.py`, `config/baseline.json`, مصرف‌کنندگان Baseline در Core و Dashboard.

- حداقل: `count`, `median`, `status`. median باید median ریاضی مقادیر خام معتبر باشد؛ `config/baseline.json.value_policy.round_to_integer` باید false باشد تا مقدار median در Rule گرد نشود. هیچ گردکردنی روی value خام مجاز نیست.
- `BaselineBuilder.load_historical` فقط ردیف‌های `is_valid=true` روی Grid ثابت و `point_source=observed` را وارد آمار کند. `interpolated` و `repaired` حذف شوند؛ `unknown` فقط اگر با فایل خام immutable بر اساس زوج timestamp/value دقیقاً تطبیق داده شد به observed ارتقا یابد، وگرنه حذف و در Manifest گزارش شود.
- آمار اضافه فقط اگر Rule فعال واقعاً مصرف می‌کند.
- تنظیم بی‌اثر از Config/UI حذف شود.

---

#### B3.1 — Manifest حداقلی نسخه Baseline

**Status:** `TODO`

حداقل فیلدها:
`baseline_id`, `series_id`, builder/schema version, `created_at_utc`, query identity/hash, بازه ورودی, timezone و Grid contract version, effective min_samples, سیاست gap/interpolation, روش median دقیق و سیاست rounding (باید بدون گردکردن median باشد), hash ورودی, تعداد READY/INSUFFICIENT، تعداد invalid/duplicate/conflict/interpolated-excluded، نام artifact + SHA-256

#### B3.2 — انتشار اتمیک و rollback

**Status:** `TODO`

1. ساخت در پوشه موقت/نسخه مستقل  
2. کامل شدن Artifact + Manifest  
3. بررسی checksum  
4. تغییر اتمیک active pointer  
5. شکست ساخت نسخه فعال قبلی را خراب نکند  
6. نسخه قبلی برای rollback بماند  
- layout نسخه‌دار برای هر سری: `data/baseline/{panel_folder}/versions/{baseline_id}/baseline.parquet` و `manifest.json`؛ pointer فعال: `data/baseline/{panel_folder}/active.json` که فقط `baseline_id` و مسیر artifact را مشخص کند. Core و Dashboard فقط همین pointer را می‌خوانند. فایل‌های Legacy مانند `baseline_current.csv/parquet` حذف نمی‌شوند، اما منبع تصمیم یا fallback نیستند.

- `active.json` فقط شامل `baseline_id`, `artifact_path`, `manifest_path`, `artifact_sha256` باشد؛ مسیرها relative به پوشه همان سری و پس از resolve باید داخل همان پوشه بمانند. Core پیش از load، Manifest و SHA-256 Artifact را تطبیق دهد.
- CSV منبع تصمیم Core نیست؛ فقط export/report در صورت نیاز.


#### B4.1 — Core فقط از BaselineStore فعال

**Status:** `TODO`

- active pointer یک مرجع صریح per-series. `core/baseline_store.py` نباید auto-discover یا global CSV/Parquet fallback را برای انتخاب نسخه فعال انجام دهد؛ pointer/Manifest/Artifact مفقود یا ناسازگار یعنی Baseline unavailable و Evaluation برابر `SKIPPED` با reason مشخص.
- Core در هر چرخه pointer را بررسی کند؛ اگر `baseline_id` تغییر کرد، Artifact جدید را کامل validate و سپس index همان سری را atomic swap کند. تا زمان load موفق، Baseline جدید قابل استفاده نیست و Evaluation باید `SKIPPED` با reason `baseline_version_unavailable` باشد؛ نسخه قبلی در حافظه خراب/نیمه‌بارگذاری نشود.
- بدون scan مبهم پوشه‌ها یا auto-discovery برای حدس نسخه فعال.
- `min_samples_ready` از Manifest همان نسخه؛ نه constant سراسری پنهان.

#### B4.2 — حذف CSV/legacy از مسیر تصمیم

**Status:** `TODO`

- Dashboard metadata همان نسخه فعال را از API/Core بخواند.
- CSV fallback و مسیر legacy برای Rule استفاده نشود.
- Evaluation خانواده BASELINE حتماً `baseline_id` نسخه مصرف‌شده را ثبت کند.
- Manifest/Artifact ناسازگار → `SKIPPED` با reason نه `NO_MATCH`.

**پایان PHASE B:** یک نسخه فعال واحد برای Core و Dashboard؛ انتشار ناقص نسخه قبلی را خراب نکند.

---

### PHASE C — Rule و Evaluation در Core

#### C1.1 — Rule LIVE: value_threshold

**Status:** `TODO`

فایل‌ها: `core/pipeline.py`, `core/worker.py`, Rule config در `config/core.json`.

- مستقل از Baseline.
- comparatorهای مجاز: `gt`, `gte`, `lt`, `lte`, `between` (between inclusive). در Config فعلی برای این Rule آستانه مطلق معتبر تعریف نشده؛ بنابراین تا وقتی کاربر مقدار threshold را صریحاً برای سری تعیین نکرده، Rule غیرفعال بماند. threshold پیش‌فرض یا نمونه‌ای اختراع نکن.
- پارامتر، scope و enablement در Config صریح باشند.

#### C1.2 — Rule LIVE: change_pct_from_previous

**Status:** `TODO`

فایل‌ها: `core/ops_monitor.py`, `core/worker.py`, `core/pipeline.py`, `config/core.json`.

- فرمول: `((current - previous) / abs(previous)) * 100`
- `MATCH` اگر `change_pct >= high_pct` یا `change_pct <= low_pct` باشد؛ در غیر این صورت `NO_MATCH`. مرزها inclusive هستند. `current` و `previous` همان value خام Bus در واحد اصلی سری‌اند؛ normalize یا تبدیل واحد انجام نشود.
- previous از همان series و آخرین نقطه معتبر قدیمی‌تر؛ فاصله مجاز از تنظیم موجود. اگر timestamp جاری از آخرین نقطه پذیرفته‌شده سری کوچک‌تر/برابر باشد، `SKIPPED(out_of_order)` و بدون تغییر state. برای هر timestamp فقط نقطه‌ای از همان `series_id` با `source_timestamp_ms` کوچک‌تر انتخاب شود؛ از سری دیگر یا timestamp برابر استفاده نکن. تنظیم از `ops_monitor.series_overrides.<series_id>.point_change` و در نبود override از `ops_monitor.point_change` منتقل شود؛ `high_pct`, `low_pct`, `zero_epsilon`, `alert_zero_transition`, `max_comparison_gap_slots` و `enabled` حفظ شوند. برای سری‌های فعلی مقدارها را تغییر نده.
- semantics صفر دقیقاً مطابق کد فعلی است: اگر `abs(previous) <= zero_epsilon` و `abs(current) > zero_epsilon` و `alert_zero_transition=true` باشد، نتیجه صفر-به-غیرصفر MATCH است و درصد محاسبه نمی‌شود؛ اگر هر دو نزدیک صفر باشند NO_MATCH. اگر previous غیرصفر و current صفر باشد، فرمول عادی درصد (معمولاً ‎-100%) اعمال می‌شود. فاصله بیش از `interval_seconds * max_comparison_gap_slots` یا نبود previous معتبر → SKIPPED؛ هیچ مقایسه‌ای از روی gap انجام نشود.

#### C1.3 — Rule BASELINE: median و مرز inclusive

**Status:** `TODO`

فایل‌ها: `core/pipeline.py`, `core/baseline_store.py`, `core/features.py`, `config/core.json`, `config/baseline.json`.

- فقط با Baseline فعال، معتبر و READY.
- کلید: `(series_id, weekday_index, slot_index)` — شنبه=۰ تا جمعه=۶.
- فرمول: `deviation_pct = (actual_value - median) / abs(median) * 100`
- `actual_value` همان value خام Bus در واحد اصلی سری است؛ median از همان سری و همان weekday/slot و فقط از نمونه‌های observed معتبر می‌آید. normalize یا تبدیل واحد انجام نشود.
- مرز inclusive: `>= high_pct` و `<= low_pct`
- median صفر/غیرعددی → `SKIPPED`؛ بدون epsilon.
- آستانه‌های مؤثر فعلی `l1_pct` حفظ شوند و دقیقاً از `config/core.json.series.<series_id>.detectors.l1_pct` (با defaultهای فعلی فقط در صورت نبود override) به Rule BASELINE منتقل شوند؛ high/low هر سری تغییر نکند.

#### C1.4.1 — ممیزی وابستگی detectorهای قدیمی

**Status:** `TODO`

- فایل‌های `core/pipeline.py`, `core/worker.py`, `core/runner.py`, `core/detectors/registry.py`, `core/policy.py` و `config/core.json` را از نظر import/caller بررسی کن.
- L2/L3/L4، رأی‌گیری، min_methods_agree، confidence، consensus، hard، drift و multi-window را فهرست کن؛ هیچ فایل یا config را قبل از مشخص‌شدن مصرف‌کننده حذف نکن.

#### C1.4.2 — ساده‌سازی Baseline به median

**Status:** `TODO`

- فقط median Rule نهایی در مسیر تصمیم باقی بماند؛ آمار MAD/percentile/IQR و ستون‌های صرفاً مصرف‌شده توسط L2/L3/L4 از مسیر تصمیم خارج شوند.
- خروجی Baseline فقط `count`, `median`, `status` و metadata لازم را نگه دارد؛ فایل‌های قدیمی تا پایان مهاجرت حفظ شوند.

#### C1.4.3 — حذف موتورهای موازی از مسیر Runtime

**Status:** `TODO`

- پس از انتقال رفتارهای مجاز در C1.1 تا C1.3 و نگاشت System Status در C3.3، مسیرهای L2/L3/L4، policy consensus، hard، drift، multi-window و priority از اجرای زنده Core خارج شوند.
- آمار/Config قدیمی فقط پس از بررسی وابستگی Runtime کنار گذاشته شود؛ داده‌های SQLite قدیمی حذف نشوند.

#### C1.4.4 — Registry نهایی Ruleها

**Status:** `TODO`

- سه Rule پایه با شناسه ثابت: `live.value_threshold`، `live.change_pct_from_previous` و `baseline.median_deviation`. برای هر Rule، `rule_id`, `name`, `family`, `type`, `enabled`, `series_ids`, `parameters`, `rule_version` ثبت شود.
- ساختار پارامتر: `parameters.default` برای مقدار عمومی و `parameters.by_series[series_id]` برای override سری؛ merge به‌صورت field-by-field و مقدار سری بر default اولویت دارد. `series_ids` فقط از Registry فعال می‌آید؛ wildcard یا سری ناشناخته ممنوع.
- تغییر semantics/parameters → افزایش `rule_version`؛ صرفاً تغییر timestamp یا داده، نسخه Rule را عوض نمی‌کند.

---

#### C2.1 — چهار وضعیت نتیجه

**Status:** `TODO`

- `MATCH` / `NO_MATCH` / `SKIPPED` / `ERROR` — دقیقاً یکی.
- `SKIPPED` هرگز `NO_MATCH` نیست؛ reason اجباری.
- `ERROR` با error code و retryability؛ ERROR موقت retry می‌شود و ERROR دائمی پس از سقف تلاش در Quarantine پایدار می‌ماند.

#### C2.2 — فیلدها و کلید یکتای Evaluation

**Status:** `TODO`

فایل‌ها: `core/stores.py`, `core/pipeline.py`, `core/worker.py`.

حداقل فیلدها: evaluation_id، series_id، source_timestamp_ms، collected_at_utc، value_raw، rule_id/family/type/version، result، actual_value، previous_value/previous_timestamp (LIVE)، baseline_id (BASELINE)، threshold/effective params، deviation_pct در صورت تعریف‌پذیری، reason_code/text، config_revision، evaluated_at_utc

کلید منطقی یکتا: `(series_id, source_timestamp_ms, rule_id, rule_version)`؛ از autoincrement Bus ID یا point_id وابسته به جدول استفاده نکن. هر سری+timestamp برای هر Rule version دقیقاً یک Evaluation دارد.

#### C2.3 — قواعد SKIPPED و دامنه اجرا

**Status:** `TODO`

- نبود Baseline/slot، READY نبودن، نبود previous معتبر یا median صفر → reason صریح. نقطه off-grid/invalid در Collector رد و در Event Store ثبت می‌شود و نباید به Core برسد؛ فقط رکورد legacy نامعتبر در Bus قدیمی با reason `invalid_legacy_point` به SKIPPED تبدیل شود.
- فقط Ruleهای enabled و داخل scope اجرا شوند. Rule غیرفعال یا بدون threshold صریح اصلاً Evaluation مصنوعی تولید نمی‌کند؛ Rule فعال برای هر نقطه معتبر دقیقاً یک نتیجه نهایی MATCH/NO_MATCH/SKIPPED می‌دهد؛ ERROR نیز باید با error code و retryability پیش از ACK یا Quarantine به‌صورت durable ثبت شود.
- Dashboard فقط همین رکوردها را نشان دهد؛ بازتولید نکند.

---

#### C3.1 — ذخیره durable قبل از ACK

**Status:** `TODO`

فایل‌ها: `core/stores.py`, `core/bus_consumer.py`, `core/worker.py`.

- Evaluation پیش از ACK فنی Bus durable شود. جدول مقصد در فایل موجود `data/core/detections.sqlite` به‌عنوان جدول جدید `evaluations` ایجاد/استفاده شود؛ جدول قدیمی `detections` و فایل `alerts.sqlite` حذف یا بازنویسی نشوند. Unique constraint جدول جدید همان کلید مرکب سری+timestamp+rule_id+rule_version است.

#### C3.2 — عدم ایجاد چرخه عمر Alert در محصول پایه

**Status:** `TODO`

- محصول پایه Alert lifecycle، severity ladder، cooldown، warning/critical hit-streak یا resolve-on-ok ندارد؛ این‌ها در Scope نیستند. Dashboard فقط Evaluationهای ماندگار را نمایش می‌دهد. `NO_MATCH` رکورد همان نقطه است و قرار نیست Alert مستقلی را ببندد؛ `SKIPPED`/`ERROR` نیز نتیجه anomaly نیستند.

#### C3.3 — نگاشت ops_monitor قبل از حذف

**Status:** `TODO`

فایل‌ها: `core/ops_monitor.py`, `core/worker.py`, `config/core.json`.

- رفتار فعال SPIKE/FLAT/MISSING را از config و UI ثبت کن. نگاشت قطعی: `point_change` به Rule LIVE `change_pct_from_previous`؛ `missing_data` به System Status/Freshness (نه Rule anomaly) با آستانه‌های missed-slot فعلی صرفاً برای نمایش سلامت؛ `flatline` در Config فعلی disabled است و باید disabled بماند، نه اینکه به‌عنوان Rule جدید فعال شود.
- برای `missing_data`: حفظ تنظیم فعلی per-series در System Status، نه تولید anomaly Evaluation؛ وضعیت DEGRADED پس از `warn_after_missed_slots` و UNAVAILABLE پس از `critical_after_missed_slots`، و برای سری never-seen از ۶۰۰/۹۰۰ ثانیه فعلی استفاده شود. با رسیدن نقطه معتبر جدید وضعیت به حالت عادی برگردد. این وضعیت باید از transport failure و source stale قابل تفکیک باشد.
- تا ثبت معادل، حذف/خاموش کردن ممنوع.
- ACK در این سند فقط فنی صف است؛ ACK انسانی خارج از Scope.

**پایان PHASE C:** Core Evaluation قابل توضیح و idempotent می‌سازد.

---

### PHASE D — Dashboard

Dashboard پنج بخش مفهومی دارد. لازم نیست برای هر بخش معماری صفحه جدید ساخته شود اگر tab/section فعلی کافی است.

#### D0.1 — قرارداد API واحد Dashboard

**Status:** `TODO`

فایل‌های تکمیلی: `web-dashboard/dashboard_api/shad_rubika.py`, `web-dashboard/dashboard_api/historical.py`.

فایل‌های Backend: `web-dashboard/server.py`, `web-dashboard/dashboard_api/core.py`, `web-dashboard/dashboard_api/core_services.py`, `web-dashboard/dashboard_api/collector.py`, `web-dashboard/dashboard_api/monitor.py`.

قرارداد routeها:
- `GET /api/series`: فهرست پویا و کامل سری‌ها از Registry واحد با حداقل `series_id`, `display_name`, `enabled`, `status` و metadata لازم برای انتخاب؛ هیچ فهرست hardcodeشده در Frontend مجاز نیست.
- `GET /api/points?series_id=...&limit=...`: فقط نقاط خام Bus برای exact `series_id`؛ بدون Baseline یا Detection محلی. صفحه Live باید همه سری‌های enabled را از `GET /api/series` دریافت کند و هر درخواست فقط یک `series_id` دقیق را بخواند.
- `GET /api/core/evaluations?series_id=...&from_ms=...&to_ms=...&rule_id=...&result=...&limit=...&cursor=...`: فقط Evaluationهای durable از Core Store؛ فیلتر و pagination واقعی؛ پاسخ `{items, next_cursor}`.
- `GET /api/core/baselines?series_id=...`: Manifest و active pointer معتبر هر سری؛ هر آیتم حداقل `{series_id, baseline_id, status, window_start, window_end, min_samples_ready, ready_slots, insufficient_slots, artifact_sha256}`.
- `POST /api/core/baselines/build`: ساخت از Builder مشترک؛ Manual body برابر `{mode:"manual", series_id, start_date, end_date}` و از فایل‌های خام موجود (با اجرای همان HistoricalDataPreparer)؛ Automatic body برابر `{mode:"automatic"}` برای تمام سری‌های enabled با پنجره تنظیم‌شده ۱۲۰روزه و دریافت تاریخی فعلی. تاریخ‌ها ISO `YYYY-MM-DD` باشند. درخواست هم‌زمان ساخت برای یک سری رد شود؛ پاسخ `{ok, mode, results[], errors[]}`.
- `POST /api/core/baselines/activate`: body برابر `{series_id, baseline_id}`؛ فعال‌سازی/rollback نسخه موجود فقط پس از اعتبارسنجی تطبیق series، Manifest و checksum.
- `GET /api/core/config`: پاسخ `{rules[], config_revision}`؛ هر Rule با `rule_id/family/type/enabled/series_ids/parameters.default/parameters.by_series/rule_version`. `POST /api/core/config`: body برابر `{expected_revision, rules[]}`؛ فقط Ruleهای نهایی ذخیره شوند و در تعارض revision پاسخ 409 برگردد.
- `GET /api/core/monitor-status`: فقط سلامت سرویس/سری و freshness؛ نه Alert history یا severity.
- `/api/core/detections`, `/api/core/alerts`, `/api/core/alert-history`, `/api/shad-rubika/dashboard`, feedback، notify، maintenance و endpointهای engine قدیمی پس از انتقال UI از مسیر فعال حذف شوند.
- routeها در allowlist و dispatch هر دو سمت `web-dashboard/server.py` و `dashboard_api/core.py` یکسان ثبت شوند.
- API و UI نباید به ۲۸ سری فعلی وابسته باشند؛ انتخاب سری باید از Registry پویا تغذیه شود و با افزودن بیش از ۱۰۰ سری، بدون تغییر کد صفحه/کامپوننت کار کند. صفحه‌بندی/جست‌وجوی سبک فقط در صورت نیاز واقعی برای نمایش فهرست بزرگ استفاده شود؛ سیستم پیچیده مدیریت کاتالوگ نساز.
- Baseline build در request handler موجود به‌صورت synchronous از Builder مشترک اجرا و نتیجه کامل همان درخواست برگردانده شود؛ Job Queue، worker یا سرویس پس‌زمینه جدید نساز. Manual بدون فایل خام/بازه معتبر باید با خطای روشن برگردد. Automatic هر سری را مستقل پردازش کند؛ شکست یک سری باید نسخه فعال همان سری را دست‌نخورده نگه دارد، بقیه سری‌های سالم را متوقف نکند و در پاسخ نهایی به‌صورت partial failure گزارش شود.

#### D1.1 — نمایش Live Data واقعی

**Status:** `TODO`
فایل‌های اصلی: `web-dashboard/src/App.tsx`, `web-dashboard/src/SeriesDashboard.tsx`, `web-dashboard/src/CollectorStatusPage.tsx`, `web-dashboard/dashboard_api/collector.py`, `web-dashboard/dashboard_api/core.py`, `web-dashboard/src/api/client.ts`.


نمایش: value خام، زمان نمونه، زمان دریافت، source lag، freshness، آخرین چرخه Collector.

#### D1.2 — حذف Detection مستقل از مسیر Live

**Status:** `TODO`

- حذف `_live_detection` و هر محاسبه anomaly مستقل.
- کامپوننت صفحه عمومی سری‌ها فقط Live points و Evaluationهای ذخیره‌شده Core را مصرف کند؛ `_live_detection`، بازسازی L1/L2/L3، توافق detectorها، severity/alert محلی، و baseline CSV lookup حذف شوند.
- نمودار اصلی فقط مقدار واقعی و median Baseline همان slot را نمایش دهد؛ P10/P90، weekday-twin scoring و هر envelope/decision مستقل از Evaluation در مسیر تصمیم محصول پایه نیست.
- تمام داده‌های نمایش‌داده‌شده باید از یک API/Store معتبر و exact `series_id` بیایند؛ `/api/points` و endpoint اختصاصی نباید دو منبع متناقض برای یک نقطه بسازند.

---

#### D2.1 — صفحه/بخش Baseline

**Status:** `TODO`

نمایش: سری، بازه، کیفیت READY/INSUFFICIENT، min_samples مؤثر، ساخت دستی/خودکار، نسخه فعال، rollback.

#### D2.2 — ساخت Baseline فقط از مسیر رسمی

**Status:** `TODO`

- از API/Creator موجود؛ Dashboard محاسبه‌گر جدا نشود. فقط series، بازه تاریخچه، پنجره Baseline دستی (در صورت override مجاز) و حالت Manual/Automatic به Creator مشترک ارسال شوند؛ min_samples از Config/Manifest خوانده و در UI فقط نمایش داده شود. نتیجه ساخت synchronous و قابل مشاهده باشد؛ Job Queue یا پردازش Baseline در UI نساز.
- CSV فقط export؛ منبع تصمیم نباشد.

---

#### D3.1 — فهرست و تنظیم Rule

**Status:** `TODO`

فایل‌ها: `web-dashboard/src/CoreConfigPage.tsx`, `web-dashboard/dashboard_api/core_services.py`, `web-dashboard/dashboard_api/core.py`.

- فهرست LIVE/BASELINE، enablement، scope، parameters، Effective Config. نوشتن Config باید validate شود و با write-temp + atomic replace انجام شود؛ هر update باید config revision/hash قبلی را شرط کند تا دو ذخیره هم‌زمان تغییر یکدیگر را بی‌صدا overwrite نکنند. فقط Rule config قابل ویرایش باشد، نه کل config عملیاتی Collector/Core.
- فایل `web-dashboard/src/CoreConfigPage.tsx` از ویرایشگر تمام موتورهای قدیمی به تنظیم Ruleهای `value_threshold`, `change_pct_from_previous`, `baseline_median_deviation` محدود شود؛ تب‌های feedback، notify/webhook، profiles، hard/drift/multi-window و policyهای حذف‌شده از مسیر اصلی UI خارج شوند.
- تغییر فقط از API/Core معتبر.

---

#### D4.1 — نمایش Evaluation

**Status:** `TODO`

- MATCH/NO_MATCH/SKIPPED/ERROR، actual، previous/baseline ref، threshold، reason، نسخه Rule/Baseline.
- فقط از Store واقعی Core. API و TypeScript interfaceهای `App.tsx`/`SeriesDashboard.tsx` باید دقیقاً با schema Evaluation یکسان باشند؛ `label/severity/agree` قدیمی جایگزین چهار وضعیت نهایی نشود.

---

#### D5.1 — System Status

**Status:** `TODO`

فایل‌ها: `web-dashboard/src/CollectorStatusPage.tsx`, `web-dashboard/dashboard_api/monitor.py`, `web-dashboard/dashboard_api/collector.py`.

وضعیت Collector، Core، Bus/backlog، Baseline Store/نسخه فعال، SQLite، Dashboard API. سلامت هر سری شامل آخرین source timestamp، آخرین collected time، lag، زمان مورد انتظار نمونه بعدی و freshness status باشد؛ سلامت سرویس با anomaly ترافیک یکی نشود.
- `CollectorStatusPage.tsx` فقط heartbeat، دسترسی Store، backlog و freshness را نشان دهد؛ بازنمایی Core alert/severity/ops-actions قدیمی به‌عنوان سلامت سرویس حذف شود.

#### D5.2.1 — یکپارچه‌سازی صفحه عمومی سری‌ها

**Status:** `TODO`

فایل‌ها: `web-dashboard/src/App.tsx`, `web-dashboard/src/SeriesDashboard.tsx`, `web-dashboard/src/api/client.ts`.

- منطق صفحه اختصاصی SHAD/RUBIKA به یک صفحه عمومی مبتنی بر `series_id` تبدیل شود؛ نام نمایشی از Registry بیاید.
- جزئیات حذف Detection محلی فقط در D1.2 انجام شود؛ این تسک آن منطق را دوباره پیاده‌سازی/حذف نکند.
- صفحه عمومی باید برای هر سری enabled با همان کامپوننت و داده API کار کند؛ شرط‌های مخصوص ۲۸ سری فعلی حذف شوند.

#### D5.2.2 — ساده‌سازی Navigation و صفحات

**Status:** `TODO`

فایل: `web-dashboard/src/App.tsx`.

- فقط مسیرهای Live Data، Baseline، Rule، Evaluation و System Status در Navigation باقی بمانند.
- صفحات/کامپوننت‌های legacy مربوط به alert history، feedback، replay، regression، shadow، notification و engineهای حذف‌شده از مسیر اصلی خارج شوند.

#### D5.2.3 — یکپارچه‌سازی تنظیم Rule برای همه سری‌ها

**Status:** `TODO`

فایل‌ها: `web-dashboard/src/CoreConfigPage.tsx`, `web-dashboard/dashboard_api/core_services.py`.

- جزئیات محدودسازی UI به سه Rule پایه در D3.1 انجام شود؛ این تسک آن را تکرار نکند.
- انتخاب سری‌ها و نمایش Effective Config باید از Registry پویا تغذیه شود؛ برای سری‌های جدید فهرست دستی اضافه نشود.
- پارامترهای هر سری فقط با override صریح و معتبر قابل تنظیم باشند؛ مقدار حدسی یا auto-enable ایجاد نشود.

#### D5.2.4 — حذف fallback و endpointهای قدیمی

**Status:** `TODO`

فایل‌ها: `web-dashboard/server.py`, `web-dashboard/dashboard_api/core.py`, `web-dashboard/dashboard_api/collector.py`, `web-dashboard/dashboard_api/core_services.py`, `web-dashboard/dashboard_api/shad_rubika.py`, `web-dashboard/dashboard_api/historical.py`.

- fallback LIKE/table_latest/سری دیگر حذف؛ فقط exact `series_id`.
- تبدیل مقدار نامعتبر به صفر ممنوع؛ missing series باید empty/unavailable برگردد.
- routeهای detections/alerts/alert-history/`/api/shad-rubika/dashboard`/feedback/notify/maintenance و APIهای engine قدیمی پس از انتقال UI از مسیر فعال خارج شوند؛ Live raw فقط از `/api/points` و Evaluation فقط از `/api/core/evaluations` خوانده شود.

#### D5.2.5 — نمایش وضعیت همه سری‌های فعال

**Status:** `TODO`

فایل‌ها: `web-dashboard/src/CollectorStatusPage.tsx`, `web-dashboard/dashboard_api/monitor.py`.

- سلامت هر سری فعال از Registry و داده واقعی Collector/Core خوانده شود؛ هیچ فهرست ثابت از سری‌ها وجود نداشته باشد.
- جزئیات حذف Alert Engine و معیارهای سلامت فقط در D5.1 انجام شود؛ این تسک صرفاً پوشش پویا و کامل سری‌ها را تضمین کند.

**پایان PHASE D:** Dashboard فقط داده و Evaluation واقعی را نشان می‌دهد.

---

### PHASE E — Launcher و پاک‌سازی محدود

#### E1.1 — اصلاح launcher Core

**Status:** `TODO`

- `scripts/run_core.bat` باید `run_core.py loop` را اجرا کند نه `main.py`.
- بدون آرگومان، `run_core.py` فقط status است.

#### E1.2 — سه فرمان مستقل سرویس

**Status:** `TODO`

- Collector: `run_collector.py`
- Core: `run_core.py loop`
- Dashboard: `run_dashboard.py`
- Baseline Creator: `main.py`؛ گزینه ۱۱ (Automatic Baseline Creator) و گزینه‌های ۱ (Manual Prepare) / ۶ (Build Baseline) مسیرهای فعلی هستند. دریافت تاریخی از مسیر موجود انجام شود و سرویس چهارمِ دائمی ساخته نشود.
- منوهای خارج از Scope از CLI اصلی کنار بروند؛ حذف فایل بعد از بررسی وابستگی.

---

#### E2.1 — فهرست entry pointهای خارج از Scope

**Status:** `TODO`

موارد در مسیر اجرا/UI/API: feedback/tuning، replay/regression/shadow، profiles، multi-window/priority/drift/hard/consensus، notification/webhook/ticketing، detector موازی، صفحات تکراری، maintenance/retention/purge خودکار. منوی `main.py` نیز گزینه Fix Time Anomalies (۳) را از مسیر تولید حذف و در صورت نیاز فقط diagnostic کند؛ Fill Gaps (۴) صرفاً ابزار آماده‌سازی نمایشی/گزارشی بماند و خروجی interpolated وارد Baseline نشود. Quick Test (۷ و ۸) و Lab smooth-5 (۹ و ۱۰) نیز از مسیر اصلی Creator خارج شوند؛ فایل‌های تست/ابزار قدیمی را در این مأموریت پاک نکن.

برای هر مورد: import، caller، route، CLI، Config را پیدا کن.

#### E2.2 — جداسازی از مسیر اصلی سپس حذف امن

**Status:** `TODO`

1. وابستگی مفید را به Rule/Evaluation ساده منتقل کن (در صورت نیاز).  
2. از entry point خارج کن.  
3. داده SQLite/خام/Baseline را حذف نکن.  
4. حذف فیزیکی فقط بدون وابستگی اجرایی.  
5. هر دسته در commit جدا.  

`ops_monitor` تا تکمیل C3.3 از حذف فیزیکی خارج است.

---

#### E3.1 — به‌روزرسانی README و راهنمای اجرا

**Status:** `TODO`

- README ریشه و `web-dashboard/README.md` با فرمان‌های build/run و قرارداد API واقعی؛ lint/test جدید به‌عنوان شرط تحویل اضافه نشود.
- ارجاع‌های مانده به اسناد Phase حذف‌شده در commentها/READMEهای مخزن اصلاح شوند؛ دو سند `docs-new/PURPOSE.md` و `docs-new/task-all.md` تنها مرجع رسمی باقی بمانند.
- حذف فرض phase=70، `:01:10`، Poll روی دقیقه فرد.
- فقط رفتار پیاده‌سازی‌شده ادعا شود.
- `PURPOSE.md` = هدف؛ این فایل = اجرا.

---

## ترتیب پیشنهادی اجرا (خلاصه)

1. A1.1 → A1.4 (وضعیت واقعی)  
2. A2.1 → A2.4 (Collector)  
3. A3.1 → A3.3 (Grid مشترک)  
4. A4.1 → A4.6 (Bus، Registry پویا و تحویل)  
5. B1.1 → B1.3  
6. B2.1 → B2.3  
7. B3.1 → B3.2 و B4.1 → B4.2  
8. C1.1 → C1.4 سپس C2.1 → C2.3 سپس C3.1 → C3.3  
9. D1.1 → D5.2  
10. E1.1 → E3.1  
11. بررسی Definition of Done با اجرای عملی سرویس‌ها  

---

## ۵. معیار پایان محصول (Definition of Done)

محصول زمانی آماده است که همه موارد زیر در Runtime واقعی برقرار باشند:

- [ ] Collector timestamp و value خام Grafana را بدون تغییر ذخیره کند.
- [ ] نمونه‌ها روی Grid دقیقه فرد/ثانیه صفر اعتبارسنجی شوند.
- [ ] Poll روی زمان دسترس‌پذیری دقیقه زوج انجام شود.
- [ ] زمان نمونه، زمان دریافت و source lag مستقل و قابل مشاهده باشند.
- [ ] duplicate، stale، off-grid و transport failure از هم تفکیک شوند.
- [ ] داده تاریخی خام حفظ و از داده آماده‌سازی‌شده جدا باشد.
- [ ] Manual و Automatic Baseline از یک pipeline مشترک استفاده کنند.
- [ ] Baseline Manifest و نسخه فعال معتبر داشته باشد؛ انتشار ناقص نسخه قبلی را خراب نکند.
- [ ] Core تنها محل اجرای Rule باشد.
- [ ] Ruleهای LIVE بدون Baseline قابل اجرا باشند.
- [ ] Ruleهای BASELINE فقط از نسخه فعال معتبر و slot متناظر استفاده کنند.
- [ ] Evaluation با وضعیت و دلیل مشخص و کلید idempotent ذخیره شود.
- [ ] ACK فنی صف بعد از ذخیره durable نتیجه لازم انجام شود؛ ACK انسانی وجود نداشته باشد.
- [ ] Dashboard هیچ Detection یا Baseline decision مستقلی اجرا نکند؛ کامپوننت صفحه عمومی سری‌ها فقط Evaluation ذخیره‌شده Core را نشان دهد.
- [ ] هر Evaluation با کلید مرکب `(series_id, source_timestamp_ms, rule_id, rule_version)` یکتا باشد و به ID داخلی جدول Bus وابسته نباشد.
- [ ] Median Baseline دقیق و بدون گردکردن محاسبه شود؛ interpolated و timestamp/value conflict وارد آمار نشوند.
- [ ] SHAD و RUBIKA در ترافیک فقط یک سری `SHAD_RUBIKA_TRAFFIC` باشند؛ Sessions و سایر سری‌ها با آن مخلوط نشوند.
- [ ] Dashboard فقط Evaluation واقعی Core را نمایش دهد.
- [ ] Dashboard مدیریت Baseline و Rule را از API رسمی انجام دهد.
- [ ] سلامت سرویس از anomaly ترافیک تفکیک شده باشد.
- [ ] داده خام، Queue و Baseline قبلی بدون حفاظت حذف نشده باشند.
- [ ] سه سرویس اصلی و Baseline Creator از Launcher درست اجرا شوند؛ فرمان Core برای اجرای پیوسته صریحاً `run_core.py loop` باشد.
- [ ] هویت point مستقل از autoincrement ID جدول و بر پایه `(series_id, source_timestamp_ms)` باشد.
- [ ] conflict مقدار متفاوت برای timestamp تکراری آشکار و قابل پیگیری باشد؛ overwrite خاموش رخ ندهد.
- [ ] Bus contract زمان، مقدار خام، collected time، source lag، query identity و schema version را بدون از دست‌دادن داده قبلی حفظ کند.
- [ ] Series Registry و Bus path مرجع واحد داشته باشند و Core/Collector روی همان DB/table سری کار کنند.
- [ ] هر ۲۸ سری هدف فعلی از Registry واحد قابل مدیریت باشند؛ تعداد سری‌ها در کد ثابت نشده باشد و افزودن بیش از ۱۰۰ سری جدید به تغییر کد Core/Rule/Dashboard نیاز نداشته باشد.
- [ ] Dashboard فهرست سری‌ها را پویا از API بگیرد؛ هیچ صفحه یا انتخاب‌گر محدود به نام/تعداد سری‌های فعلی نباشد.
- [ ] هیچ کاهش تطبیقی و پنهان `min_samples` در Manual یا Automatic Creator وجود نداشته باشد.
- [ ] رفتارهای فعال `ops_monitor` پیش از حذف، به LIVE Rules یا System Status/Freshness منتقل شده باشند.
- [ ] قابلیت‌های خارج از Scope در مسیر اصلی محصول حضور نداشته باشند.

---

## ۶. مواردی که صریحاً نباید به برنامه اضافه شوند

- ساخت یا اجرای تست خودکار و CI؛
- hardcode کردن تعداد ۲۸ یا سقف ۱۰۰ سری؛ ساخت فهرست‌های موازی یا ثبت دستی یک سری در چند Registry؛
- تست‌های fake-clock، unit، integration، regression و benchmark؛
- بازنویسی کامل Collector یا پروژه از صفر؛
- ML، پیش‌بینی، feedback learning و auto-tuning؛
- چند detector و رأی‌گیری برای یک تصمیم؛
- severity taxonomy، priority engine، confidence و consensus؛
- سیستم ACK انسانی، TP/FP، ticket و webhook؛
- Replay، Shadow و Regression framework؛
- HistoricalStore یا Service Context جدید بدون نیاز اثبات‌شده؛
- Archive/restore platform جدید؛ فقط حفاظت از داده و ممنوعیت purge کافی است؛
- abstraction، framework، لایه یا فایل جدید بدون مصرف مستقیم؛
- حذف فایل یا دیتابیس صرفاً به‌خاطر قدیمی‌بودن.

**قاعده نهایی:** هر تغییر باید یکی از هفت هدف محصول را محقق کند یا مانع مشخصی را از مسیر اجرای آن بردارد. در غیر این صورت انجام نشود.

**قاعده توسعه دامنه:** ۲۸ سری، دامنه فعلی محصول است؛ بیش از ۱۰۰ سری، دامنه رشد آینده است. این رشد باید با داده و Registry مدیریت شود، نه با تکثیر کد یا افزودن استثناهای نام‌محور.
