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

- `collected_at_utc` در زمان دریافت واقعی ثبت شود.
- `source_lag_seconds` فقط از timestamp خام منبع محاسبه شود.
- سه زمان نمونه / دریافت / lag از هم جدا و قابل مشاهده باشند.

#### A2.4 — تفکیک وضعیت‌های freshness

**Status:** `TODO`

- وضعیت‌های `new/fresh`، `duplicate/no_new_sample`، `stale_warning`، `stale_error`، `off_grid/invalid`، `transport_failure` از هم تفکیک شوند.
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

- phase discovery حق ندارد Grid ثابت مالک را عوض کند یا timestamp را snap کند.
- داده خارج از Grid رد/علامت شود؛ خام تغییر نکند.

#### A3.3 — یکسان‌سازی weekday و slot در همه مسیرها

**Status:** `TODO`

- یک منطق مشترک موجود را استفاده کن؛ فقط در صورت نبود، یک helper کوچک بساز.
- یک timestamp معتبر در Collector، Historical و Core به یک weekday و slot برسد.
- fallback انتقال به slot مجاور حذف شود.

---

#### A4.1 — یک مسیر Bus برای Collector و Core

**Status:** `TODO`

- مسیر SQLite از `config/collector.json -> bus.sqlite_path` مرجع واحد باشد.
- Core با مسیر مستقل به DB دیگر وصل نشود.
- mismatch در startup ناموفق/ناآماده باشد، نه سرویس ظاهراً سالم.

#### A4.2.1 — تثبیت Registry واحد در collector.json

**Status:** `TODO`

فایل‌ها: `config/collector.json`

- مرجع یگانه سری‌ها فقط `series[]` در `config/collector.json` باشد.
- هر ورودی حداقل: `series_id` یکتا، `enabled`، `bus_table` معتبر، مشخصات query/source، metadata نمایشی لازم.
- مسیر/قرارداد پوشه Baseline باید از همین Registry یا یک قاعده قطعی یکتا مشتق شود؛ mapping موازی ممنوع.
- عدد ۲۸/۴۰/۱۰۰ را hardcode نکن؛ فقط وضعیت فعلی را در گزارش مهاجرت ذکر کن.

#### A4.2.2 — حذف catalog موازی از Core و History

**Status:** `TODO`

فایل‌ها: `config/core.json`, `core/catalog.py`, `history_collector/config.json`, `history_collector/config.py`, `history_collector/runner.py`

- Core در startup همان Registry را بخواند؛ `build_series_catalog` سری مستقل از Registry نسازد.
- `source.panel_files` و `source.series_catalog` تاریخی در Runtime از Registry مشتق شوند؛ کپی تکراری `series_id`/`query_file`/`panel_title` در config تاریخی نگه ندار.
- `config/core.json` فقط Rule و override پارامتر per-series؛ Registry موازی نسازد.
- `query_file` مسیر repository-relative باشد و با resolve امن داخل `config/queries/` باز شود.

#### A4.2.3 — اعمال Registry روی همه سری‌های enabled

**Status:** `TODO`

- همه سری‌های `enabled=true` از همان Registry برای Bus/Baseline/Evaluation پردازش شوند.
- سری ناشناخته یا خارج Registry وارد پردازش نشود.
- startup برای `series_id` تکراری، `bus_table` نامعتبر یا Registry ناقص fail کند؛ fallback به جدول `points` ممنوع است.

#### A4.3 — هویت نقطه و سیاست conflict

**Status:** `TODO`

- هویت منطقی: `(series_id, source_timestamp_ms)` نه فقط autoincrement.
- همان مقدار دوباره → duplicate بی‌اثر.
- مقدار متفاوت برای همان timestamp → conflict ثبت شود؛ overwrite خاموش ممنوع.

#### A4.4 — ACK بعد از ذخیره durable

**Status:** `TODO`

- ACK صف فقط پس از ذخیره ماندگار نتایج الزامی و state لازم.
- خطای موقت → retry؛ خطای دائمی پس از سقف تلاش → quarantine با دلیل.
- retry نباید Evaluation موفق قبلی را دوباره بسازد.

#### A4.5 — مهاجرت سازگار schema نقطه (RawPoint)

**Status:** `TODO`

- قرارداد هدف: `source_timestamp_ms`, `value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity`/`query_hash`, `grid_status`, `schema_version`.
- `int()` که اعشار را می‌بُرد برای مقدار اعشاری ممنوع است.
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

- دریافت تاریخی بر اساس series/panel و بازه حفظ شود.
- فایل خام Grafana تغییر نکند.
- query identity/hash و بازه درخواست در metadata ثبت شود.

#### B1.2 — آماده‌سازی بدون دستکاری خام

**Status:** `TODO`

- خروجی آماده‌سازی از خام جدا باشد.
- duplicate با مقدار یکسان قابل collapse در مشتق است؛ مقدار متفاوت → conflict.
- gap fill فقط طبق سیاست محدود؛ interpolated جایگزین خام نشود و بدون سیاست صریح وارد آمار Baseline نشود.

#### B1.3 — عدم ساخت لایه تاریخی جدید بدون نیاز

**Status:** `TODO`

- مسیر و Collector تاریخی فعلی حفظ شوند.
- HistoricalStore/abstraction جدید فقط با نیاز اثبات‌شده Dashboard/Core.

---

#### B2.1 — pipeline مشترک Manual و Automatic

**Status:** `TODO`

ترتیب مشترک:
انتخاب سری/بازه → تاریخچه → آماده‌سازی و Grid → کیفیت → آمار → Manifest → انتشار

- Manual و Automatic فقط دو ورودی به همین pipeline باشند.
- منو/ابزار آزمایشگاهی غیرضروری از مسیر اصلی Creator خارج شود (حذف فیزیکی بعد از بررسی وابستگی).

#### B2.2 — حذف adaptive min_samples

**Status:** `TODO`

- مسیر adaptive در `src/baseline_creator.py` حذف شود.
- تاریخچه کوتاه → READY کمتر/INSUFFICIENT و گزارش؛ نه کاهش پنهان حداقل.
- پیش‌فرض `min_samples_ready=7` حفظ شود مگر تنظیم صریح + ثبت در Manifest.

#### B2.3 — آمار فقط فیلدهای مصرف‌شده

**Status:** `TODO`

- حداقل: `count`, `median`, `status`.
- آمار اضافه فقط اگر Rule فعال واقعاً مصرف می‌کند.
- تنظیم بی‌اثر از Config/UI حذف شود.

---

#### B3.1 — Manifest حداقلی نسخه Baseline

**Status:** `TODO`

حداقل فیلدها:
`baseline_id`, `series_id`, builder/schema version, `created_at_utc`, query identity/hash, بازه ورودی, timezone و Grid contract version, effective min_samples, سیاست gap/interpolation, روش آمار/`percentile_method`/`value_policy`, hash ورودی, تعداد READY/INSUFFICIENT, نام artifact + SHA-256

#### B3.2 — انتشار اتمیک و rollback

**Status:** `TODO`

1. ساخت در پوشه موقت/نسخه مستقل  
2. کامل شدن Artifact + Manifest  
3. بررسی checksum  
4. تغییر اتمیک active pointer  
5. شکست ساخت نسخه فعال قبلی را خراب نکند  
6. نسخه قبلی برای rollback بماند  

CSV منبع تصمیم Core نیست؛ فقط export/report در صورت نیاز.

---

#### B4.1 — Core فقط از BaselineStore فعال

**Status:** `TODO`

- active pointer یک مرجع صریح per-series.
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

- مستقل از Baseline.
- comparatorهای مجاز: `gt`, `gte`, `lt`, `lte`, `between` (between inclusive).
- پارامتر، scope و enablement در Config صریح باشند.

#### C1.2 — Rule LIVE: change_pct_from_previous

**Status:** `TODO`

- فرمول: `((current - previous) / abs(previous)) * 100`
- previous از همان series و آخرین نقطه معتبر قدیمی‌تر؛ فاصله مجاز از تنظیم موجود.
- نبود previous / خارج فاصله / previous صفر → مطابق zero-transition موجود یا `SKIPPED`؛ عدد ساختگی نساز.

#### C1.3 — Rule BASELINE: median و مرز inclusive

**Status:** `TODO`

- فقط با Baseline فعال، معتبر و READY.
- کلید: `(series_id, weekday_index, slot_index)` — شنبه=۰ تا جمعه=۶.
- فرمول: `deviation_pct = (actual_value - median) / abs(median) * 100`
- مرز inclusive: `>= high_pct` و `<= low_pct`
- median صفر/غیرعددی → `SKIPPED`؛ بدون epsilon.
- آستانه‌های مؤثر فعلی `l1_pct` حفظ شوند.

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
- `ERROR` با error code و retryability.

#### C2.2 — فیلدها و کلید یکتای Evaluation

**Status:** `TODO`

حداقل فیلدها: evaluation_id, point_id, series_id, source_timestamp_ms, collected_at_utc, rule_id/family/version, result, actual_value, previous (LIVE), baseline_id (BASELINE), threshold/effective params, reason_code/text, config revision, evaluated_at_utc

کلید منطقی: `(series_id, source_timestamp_ms, rule_id, rule_version)`

#### C2.3 — قواعد SKIPPED و دامنه اجرا

**Status:** `TODO`

- نبود Baseline/slot، READY نبودن، off-grid/invalid، نبود previous، median صفر → reason صریح.
- فقط Ruleهای enabled و داخل scope اجرا شوند.
- Dashboard فقط همین رکوردها را نشان دهد؛ بازتولید نکند.

---

#### C3.1 — ذخیره durable قبل از ACK

**Status:** `TODO`

- Evaluation پیش از ACK فنی Bus durable شود.
- درج با کلید یکتا idempotent باشد.
- ترتیب commit بین Storeهای جدا صریح باشد؛ crash میانی duplicate/از‌دست‌رفتن نسازد.

#### C3.2 — عدم ایجاد چرخه عمر Alert در محصول پایه

**Status:** `TODO`

- Alert/وضعیت UI از Evaluation ماندگار مشتق شود؛ موتور severity/consensus جدید نساز.
- `NO_MATCH` فقط وقتی همان Rule/Series با ورودی معتبر ارزیابی شده می‌تواند وضعیت قبلی را ببندد.
- `SKIPPED`/`ERROR` به‌تنهایی رفع anomaly نیستند.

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

#### D0.1 — ممیزی routeهای فعال Dashboard API

**Status:** `TODO`

فایل‌ها: `web-dashboard/server.py`, `web-dashboard/dashboard_api/*.py`

- فهرست routeهای فعلی و callerهای UI را ثبت کن.
- مشخص کن کدام endpoint داده واقعی Core/Bus می‌دهد و کدام Detection/legacy/feedback است.
- هنوز route حذف یا بازنویسی نکن؛ فقط نقشه وابستگی.

#### D0.2 — API سری و نقاط خام

**Status:** `TODO`

- `GET /api/series`: فهرست پویا از Registry با `series_id`, `display_name`, `enabled`, `status` و metadata لازم؛ بدون hardcode در Frontend.
- `GET /api/points?series_id=...&limit=...`: فقط نقاط خام Bus برای exact `series_id`؛ بدون Baseline/Detection محلی.
- نبود سری → empty/unavailable؛ نه fallback به سری دیگر.

#### D0.3 — API Evaluation و System Status

**Status:** `TODO`

- `GET /api/core/evaluations` با فیلتر `series_id/from_ms/to_ms/rule_id/result` و pagination واقعی `{items, next_cursor}`؛ فقط Store durable Core.
- `GET /api/core/monitor-status`: فقط سلامت سرویس/سری و freshness؛ نه Alert history/severity.

#### D0.4 — API Baseline و Config Rule

**Status:** `TODO`

- `GET /api/core/baselines?series_id=...`: Manifest + active pointer؛ فیلدهای حداقلی Manifest.
- `POST /api/core/baselines/build` و `activate` فقط از Builder/Store رسمی؛ Manual/Automatic طبق قرارداد موجود؛ تعارض هم‌زمان برای یک سری رد شود.
- `GET/POST /api/core/config` برای Ruleهای نهایی با `config_revision` و پاسخ 409 در تعارض revision.

#### D0.5 — خروج endpointهای قدیمی از مسیر فعال

**Status:** `TODO`

- `/api/core/detections`, `/api/core/alerts`, `/api/core/alert-history`, `/api/shad-rubika/dashboard`, feedback، notify، maintenance و endpointهای engine قدیمی پس از انتقال UI از مسیر فعال خارج شوند.
- فایل‌های `shad_rubika.py` / `historical.py` اگر فقط legacy هستند از mount فعال جدا شوند؛ حذف فیزیکی فقط بعد از E2 و نبود caller.

#### D1.1 — نمایش Live Data واقعی

**Status:** `TODO`

نمایش: value خام، زمان نمونه، زمان دریافت، source lag، freshness، آخرین چرخه Collector.

#### D1.2 — حذف Detection مستقل از مسیر Live

**Status:** `TODO`

- حذف `_live_detection` و هر محاسبه anomaly مستقل.
- Alert تخمینی کنار Evaluation واقعی نیاید.

#### D2.1 — صفحه/بخش Baseline

**Status:** `TODO`

نمایش: سری، بازه، کیفیت READY/INSUFFICIENT، min_samples مؤثر، ساخت دستی/خودکار، نسخه فعال، rollback.

#### D2.2 — ساخت Baseline فقط از مسیر رسمی

**Status:** `TODO`

- از API/Creator موجود؛ Dashboard محاسبه‌گر جدا نشود.
- CSV فقط export؛ منبع تصمیم نباشد.

#### D3.1 — فهرست و تنظیم Rule

**Status:** `TODO`

- فهرست LIVE/BASELINE، enablement، scope، parameters، Effective Config.
- تغییر فقط از API/Core معتبر.

#### D4.1 — نمایش Evaluation

**Status:** `TODO`

- MATCH/NO_MATCH/SKIPPED/ERROR، actual، previous/baseline ref، threshold، reason، نسخه Rule/Baseline.
- فقط از Store واقعی Core.

#### D5.1 — System Status

**Status:** `TODO`

وضعیت Collector، Core، Bus/backlog، Baseline Store/نسخه فعال، SQLite، Dashboard API.

#### D5.2.1 — یکپارچه‌سازی صفحه عمومی سری‌ها

**Status:** `TODO`

فایل‌ها: `web-dashboard/src/App.tsx`, `web-dashboard/src/SeriesDashboard.tsx`, `web-dashboard/src/api/client.ts`.

- منطق صفحه اختصاصی SHAD/RUBIKA به یک صفحه عمومی مبتنی بر `series_id` تبدیل شود؛ نام نمایشی از Registry بیاید.
- جزئیات حذف Detection محلی فقط در D1.2 انجام شود؛ این تسک آن منطق را دوباره پیاده‌سازی/حذف نکند.

#### D5.2.2 — ساده‌سازی Navigation و صفحات

**Status:** `TODO`

- منو و routeهای تکراری/legacy را به مسیر عمومی سری‌ها یا System Status منتقل/حذف کن.
- صفحه جدا برای هر سرویس به‌عنوان مسیر اصلی نماند.

#### D5.2.3 — یکپارچه‌سازی تنظیم Rule برای همه سری‌ها

**Status:** `TODO`

- UI تنظیم Rule از API رسمی Config برای همه سری‌های enabled کار کند؛ hardcode نام سری در UI نباشد.

#### D5.2.4 — حذف fallback و endpointهای قدیمی از UI

**Status:** `TODO`

- client دیگر endpointهای detections/alerts/feedback/shad-rubika اختصاصی را صدا نزند.
- fallback LIKE یا سری دیگر در client حذف شود.

#### D5.2.5 — نمایش وضعیت همه سری‌های فعال

**Status:** `TODO`

- System Status و فهرست سری‌ها همه `enabled=true` را از API نشان دهند؛ صفحه به تعداد ثابت ۲۸ محدود نباشد.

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
- Baseline Creator: `main.py`
- منوهای خارج از Scope از CLI اصلی کنار بروند؛ حذف فایل بعد از بررسی وابستگی.

---

#### E2.1 — فهرست entry pointهای خارج از Scope

**Status:** `TODO`

موارد در مسیر اجرا/UI/API: feedback/tuning، replay/regression/shadow، profiles، multi-window/priority/drift/hard/consensus، notification/webhook/ticketing، detector موازی، صفحات تکراری، maintenance/retention/purge خودکار.

منوی `main.py`: گزینه Fix Time Anomalies از مسیر تولید خارج و فقط diagnostic؛ Fill Gaps صرفاً آماده‌سازی نمایشی/گزارشی و بدون ورود interpolated به Baseline؛ Quick Test و Lab smooth از مسیر اصلی Creator خارج شوند.

برای هر مورد ثبت کن: مسیر فایل، import/caller، route، CLI، Config. در این تسک فایل را پاک نکن.

#### E2.2 — جداسازی از مسیر Runtime

**Status:** `TODO`

1. وابستگی مفید را فقط در صورت نیاز به Rule/Evaluation/System Status منتقل کن (طبق C1/C3).
2. از entry point اجرا، import اجباری، route و منوی اصلی خارج کن تا سرویس‌های سه‌گانه بدون آن ماژول‌ها بالا بیایند.
3. داده SQLite/خام/Baseline را حذف نکن.
4. `ops_monitor` تا تکمیل C3.3 از حذف/قطع کامل خارج است.

خروجی: فهرست «جدا شده از Runtime» با دلیل.

#### E2.3 — حذف امن فایل‌های بدون وابستگی

**Status:** `TODO`

- فقط فایل/ماژول‌هایی که در E2.1/E2.2 هیچ وابستگی اجرایی ندارند، در commitهای جدا حذف یا به مسیر غیر فعال آرشیو شوند.
- فایل تست موجود را در این مأموریت پاک یا بازنویسی نکن.
- پس از حذف، startup سه سرویس و import مسیر اصلی را عملیاتی چک کن.
- لیست فایل‌های حذف‌شده را در گزارش تسک بنویس تا بعداً دوباره وارد مسیر اصلی نشوند.

#### E2.4 — قفل عدم بازگشت قابلیت خارج از Scope

**Status:** `TODO`

- README/docs فقط PURPOSE و task-all را مرجع بدانند؛ لینک به قابلیت حذف‌شده نده.
- در Config/UI هیچ feature-flag برای بازگرداندن feedback/consensus/webhook/detection مستقل نگذار.
- اگر کد مرده به‌ناچار در مخزن ماند، نباید از launcher، server mount یا import اجباری فراخوانی شود.

#### E3.1 — به‌روزرسانی README و راهنمای اجرا

**Status:** `TODO`

- README ریشه و `web-dashboard/README.md` با فرمان‌های build/run و قرارداد API واقعی؛ lint/test جدید به‌عنوان شرط تحویل اضافه نشود.
- ارجاع‌های مانده به اسناد Phase حذف‌شده در commentها/READMEهای مخزن اصلاح شوند؛ دو سند `docs-new/PURPOSE.md` و `docs-new/task-all.md` تنها مرجع رسمی باقی بمانند.
- حذف فرض phase=70، `:01:10`، Poll روی دقیقه فرد.
- فقط رفتار پیاده‌سازی‌شده ادعا شود.
- `PURPOSE.md` = هدف؛ این فایل = اجرا.

---

## ترتیب پیشنهادی اجرا (خلاصه)

1. A1.1 → A1.4 — وضعیت واقعی (read-only)
2. A2.1 → A2.4 — Collector
3. A3.1 → A3.3 — Grid مشترک
4. A4.1 → A4.2.3 → A4.3 → A4.6 — Bus و Registry
5. B1.1 → B1.3 — تاریخچه خام
6. B2.1 → B2.3 — pipeline Baseline
7. B3.1 → B3.2 و B4.1 → B4.2 — انتشار و منبع حقیقت
8. C1.1 → C1.3 → C1.4.1 → C1.4.4 — Ruleها
9. C2.1 → C2.3 — Evaluation
10. C3.1 → C3.3 — ذخیره و ops_monitor
11. D0.1 → D0.5 — قرارداد API
12. D1.1 → D5.2.5 — UI
13. E1.1 → E1.2 — launcher
14. E2.1 → E2.4 — جداسازی و حذف امن اضافی‌ها
15. E3.1 — مستندات
16. بررسی Definition of Done با اجرای عملی سه سرویس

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
- [ ] ماژول‌های feedback/replay/shadow/consensus/webhook/detection مستقل از launcher و server mount فراخوانی نشوند.
- [ ] فهرست فایل‌های جداشده/حذف‌شده در گزارش E2 ثبت شده باشد و دوباره به مسیر اصلی برنگشته باشند.
- [ ] Frontend فهرست سری را فقط از API پویا می‌گیرد؛ صفحه اختصاصی hardcode برای یک سرویس به‌عنوان مسیر اصلی نمانده باشد.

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

**قاعده فایل و کد مرده:** جداسازی از Runtime بر حذف عجولانه اولویت دارد. حذف فیزیکی فقط پس از اثبات نبود caller. کد مرده نباید از launcher، import اجباری یا route فعال زنده بماند. قابلیت خارج از Scope را با flag برای آینده در مسیر اصلی نگه ندار.

**قاعده توسعه دامنه:** ۲۸ سری، دامنه فعلی محصول است؛ بیش از ۱۰۰ سری، دامنه رشد آینده است. این رشد باید با داده و Registry مدیریت شود، نه با تکثیر کد یا افزودن استثناهای نام‌محور.
