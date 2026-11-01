# سیستم مانیتورینگ هوشمند Grafana — برنامه اجرایی نهایی

**عنوان پروژه:** سیستم مانیتورینگ هوشمند Grafana.
**قاعده نام‌گذاری:** نام توصیفی و فنی است؛ برند یا نام تجاری مستقل تعریف نمی‌شود.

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
- برای اطمینان از رفتار محصول، فقط بازبینی کد و بررسی عملیاتی محدود با اجرای خود سرویس و داده واقعی انجام شود. این بررسی فقط رفتار مسیر اصلی را با داده واقعی مشاهده می‌کند؛ اسکریپت، fixture، mock، harness یا چارچوب تست جدید نساز.
- در گزارش هر تسک فقط رفتار تغییرکرده، فایل‌های تغییرکرده، اثر داده‌ای و نتیجه بازبینی عملیاتی لازم ثبت شود.
- اگر بررسی عملیاتی بدون تغییر داده یا اجرای سرویس ممکن نیست، محدودیت را ثبت کن؛ برای اثبات کار، تست مصنوعی نساز.

### ۲.۳ حفاظت داده
- داده خام Grafana، تاریخچه خام، Queue و Baselineهای موجود بدون برنامه مهاجرت و نسخه پشتیبان حذف یا بازنویسی نشوند.
- هیچ پاک‌سازی، retention یا purge جدیدی روی داده صف یا تصمیم‌ها فعال نشود.
- migration دیتابیس باید قابل برگشت یا دارای نسخه پشتیبان باشد؛ تغییر schema نباید باعث از دست رفتن داده قبلی شود.
- مقدار خام و timestamp منبع immutable هستند؛ هر مقدار مشتق‌شده باید جدا و قابل ردیابی باشد.

### ۲.۵ اندازه و قالب اجباری هر تسک
- هر تسک باید فقط یک خروجی قابل تحویل داشته باشد و در یک نوبت کاری مستقل تمام شود.
- هر تسک باید دقیقاً این چهار مورد را مشخص کند: **پیش‌نیاز، فایل/بخش هدف، اقدام محدود، معیار پایان**. اگر هر مورد از متن تسک قابل استخراج نیست، برنامه‌نویس باید قبل از تغییر کد همان مورد را در توضیح تسک تکمیل کند؛ اگر دو خروجی مستقل دارد، به دو تسک جدا تقسیم شود.
- قالب تکمیل تسک: `پیش‌نیاز: ...` / `فایل هدف: ...` / `اقدام: ...` / `معیار پایان: ...`. عبارت‌هایی مثل «در صورت نیاز» فقط وقتی مجازند که شرط تصمیم‌گیری‌شان مشخص باشد.
- قبل از تغییر، فقط فایل‌ها و callerهای مستقیم همان قابلیت را بخوان؛ بازبینی کل مخزن را تکرار نکن.
- در هر تسک فقط همان محدوده را تغییر بده؛ refactor سلیقه‌ای، تغییر نام گسترده، فرمت‌کردن کل فایل‌ها و تغییر رفتار نامرتبط ممنوع است.
- تسکی که فقط «بررسی»، «بهبود»، «ساده‌سازی» یا «پاک‌سازی» می‌گوید بدون خروجی و معیار قابل مشاهده کافی نیست؛ آن را به اقدام مشخص تبدیل کن.
- پس از هر تسک، مسیرهای تغییرکرده و وابستگی مستقیم را دوباره مرور کن. اگر تسک بعدی به آن وابسته است، قبل از ادامه وضعیت را ثبت کن.
- وضعیت DONE فقط وقتی مجاز است که معیار همان تسک برقرار باشد؛ انجام تغییر کد به‌تنهایی معادل DONE نیست.
- تسک‌های صرفاً inventory فقط‌خواندنی‌اند و نباید با تسک پیاده‌سازی یا حذف فایل ترکیب شوند.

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

#### A4.5.1 — تطبیق schema فعلی با قرارداد RawPoint

**Status:** `TODO`

- schema واقعی Bus را با فیلدهای قرارداد هدف تطبیق بده.
- mapping صریح نام‌های قدیمی مانند `timestamp_ms` به `source_timestamp_ms` ثبت شود؛ دو نام با معنای متفاوت باقی نمانند.

#### A4.5.2 — مهاجرت بدون اتلاف مقدار خام

**Status:** `TODO`

- مقدار اعشاری بدون `int()`، rounding یا تبدیل واحد حفظ شود.
- migration فقط با backup و سازگاری داده موجود اجرا شود؛ raw value و source timestamp تغییر نکنند.

#### A4.5 — مهاجرت سازگار schema نقطه (RawPoint)

**Status:** `TODO`

- قرارداد هدف: `source_timestamp_ms`, `value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity`/`query_hash`, `grid_status`, `schema_version`.
- `int()` که اعشار را می‌بُرد برای مقدار اعشاری ممنوع است.
- ستون/داده قبلی با mapping صریح حفظ شود؛ حذف/بازنویسی خام ممنوع.
- هیچ purge یا retention جدید اضافه نشود.

#### A4.6.1 — اعتبارسنجی کامل Registry

**Status:** `TODO`

- فقط schema ورودی‌های `series[]` را validate کن: یکتایی `series_id`، `enabled` boolean، `bus_table` امن و معتبر، query قابل resolve و metadata لازم.
- خطاها باید startup را با پیام شامل مسیر/شناسه سری متوقف کنند؛ مقدار پیش‌فرض حدسی نساز.

#### A4.6.2 — حذف وابستگی مصرف‌کنندگان به تعداد ثابت

**Status:** `TODO`

- Core، Historical Collector و Baseline Creator فقط روی Registry معتبر loop بزنند.
- هیچ slice، index ثابت، فهرست ۲۸تایی یا سقف ۱۰۰تایی باقی نماند.

#### A4.6.3 — ایزوله‌سازی داده هر سری

**Status:** `TODO`

- Bus table، Baseline path، Evaluation و API هر سری فقط از `series_id` همان ورودی resolve شوند.
- هیچ fallback یا ترکیب داده بین سری‌ها مجاز نیست.

#### A4.6.4 — افزودن سری بدون تغییر کد

**Status:** `TODO`

- مسیر افزودن سری را فقط با Registry و تنظیمات صریح Rule/Baseline کامل کن.
- افزودن سری نباید مستلزم تغییر کد Core، Rule Engine یا Frontend باشد؛ threshold یا واحد خودکار تولید نشود.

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

#### B1.2.1 — جداسازی خروجی مشتق‌شده از فایل خام

**Status:** `TODO`

- فایل خام Grafana فقط خوانده شود؛ تمام clean/transform در خروجی مشتق‌شده مستقل انجام شود.

#### B1.2.2 — تعیین تکلیف duplicate و conflict

**Status:** `TODO`

- duplicate با timestamp و value یکسان فقط در خروجی مشتق‌شده collapse شود.
- timestamp تکراری با value متفاوت conflict است؛ هیچ‌کدام بی‌صدا حذف یا overwrite نشوند و از آمار Baseline کنار گذاشته شوند.

#### B1.2.3 — سیاست gap و interpolation

**Status:** `TODO`

- gap و interpolated point فقط برای نمایش/گزارش علامت‌گذاری شوند.
- interpolated، repaired یا unknown وارد آمار Baseline نشود؛ Grid ثابت مرجع است و timestamp خام snap نشود.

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

- فقط `count`, `median`, `status` و metadata ضروری تولید شود.
- Baseline فقط از نقاط `is_valid=true`، روی Grid ثابت و با `point_source=observed` ساخته شود. `interpolated`, `repaired` و `unknown` وارد آمار نشوند؛ `unknown` فقط اگر با raw immutable به‌صورت دقیق تطبیق داده شد می‌تواند observed محسوب شود.
- `min_samples_ready=7` برای هر `(series_id, weekday_index, slot_index)` است؛ کمبود داده باید INSUFFICIENT بماند، نه اینکه حداقل تطبیقی کاهش یابد.
- `round_to_integer=false`؛ median نباید به عدد صحیح گرد شود.
- آمار اضافه فقط اگر Rule فعال واقعاً مصرف می‌کند.
- تنظیم بی‌اثر از Config/UI حذف شود.

---

#### B3.1.1 — تعریف فیلدهای هویتی و ورودی Manifest

**Status:** `TODO`

- `baseline_id`, `series_id`, builder/schema version, `created_at_utc`, query identity/hash، بازه ورودی، timezone و Grid contract version ثبت شوند.

#### B3.1.2 — تعریف کیفیت و اعتبار Artifact در Manifest

**Status:** `TODO`

- effective `min_samples`، سیاست gap/interpolation، روش آمار، value policy، input hash، تعداد READY/INSUFFICIENT، نام artifact و SHA-256 ثبت شوند.
- فقط فیلدهایی بمانند که Builder، Core یا Dashboard واقعاً مصرف می‌کنند؛ metadata آماری مربوط به الگوریتم‌های خارج Scope اضافه نشود.

#### B3.1 — Manifest حداقلی نسخه Baseline

**Status:** `TODO`

حداقل فیلدها:
`baseline_id`, `series_id`, builder/schema version, `created_at_utc`, query identity/hash, بازه ورودی, timezone و Grid contract version, effective min_samples, سیاست gap/interpolation, روش آمار/`value_policy`, hash ورودی, تعداد READY/INSUFFICIENT, نام artifact + SHA-256

#### B3.2.1 — ساخت نسخه در مسیر موقت

**Status:** `TODO`

- هر build در پوشه نسخه مستقل و موقت همان `series_id` نوشته شود؛ نسخه فعال فعلی دست‌نخورده بماند.

#### B3.2.2 — اعتبارسنجی Artifact و Manifest

**Status:** `TODO`

- وجود فایل، schema، تعداد ردیف، تطابق `series_id` و SHA-256 قبل از انتشار بررسی شود.
- نسخه ناقص یا ناسازگار هرگز قابل activate نباشد.

#### B3.2.3 — فعال‌سازی اتمیک و rollback

**Status:** `TODO`

- فقط پس از اعتبارسنجی، active pointer با atomic replace تغییر کند.
- نسخه قبلی برای rollback حفظ شود؛ شکست build/activate pointer قبلی را تغییر ندهد.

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
- تا وقتی threshold معتبر و صریح برای یک سری تعریف نشده، این Rule برای همان سری disabled بماند؛ threshold حدسی یا global ساختگی نساز.
- مقدار پیش‌فرض Rule در صورت نبود threshold صریح `enabled=false` است.

#### C1.2 — Rule LIVE: change_pct_from_previous

**Status:** `TODO`

- فرمول: `((current - previous) / abs(previous)) * 100`
- previous از همان series و آخرین نقطه معتبر قدیمی‌تر؛ فاصله مجاز از تنظیم موجود.
- فقط آخرین نقطه معتبرِ قدیمی‌تر از همان `series_id` مبناست؛ نقطه آینده، سری دیگر یا نقطه نامعتبر هرگز previous نیست.
- فرمول دقیق: `((current - previous) / abs(previous)) * 100`.
- اگر previous تقریباً صفر و current غیرصفر است، فقط در صورت `alert_zero_transition=true` نتیجه MATCH؛ در غیر این صورت NO_MATCH. اگر هر دو تقریباً صفرند NO_MATCH. آستانه تشخیص صفر باید همان مقدار موجود در Config/کد فعلی باشد؛ اگر چنین مقداری وجود ندارد، فقط صفر دقیق ملاک است و epsilon جدید نساز. اگر previous غیرصفر و current صفر است، مقدار تغییر `-100%` است.
- previous مفقود یا فاصله بیشتر از `max_comparison_gap_slots * interval_seconds` → SKIPPED با reason؛ عدد جایگزین نساز.
- مرزهای high/low inclusive هستند و آستانه‌های فعال per-series فعلی بدون تغییر منتقل شوند.

#### C1.3 — Rule BASELINE: median و مرز inclusive

**Status:** `TODO`

- فقط با Baseline فعال، معتبر و READY.
- کلید: `(series_id, weekday_index, slot_index)` — شنبه=۰ تا جمعه=۶.
- فرمول: `deviation_pct = (actual_value - median) / abs(median) * 100`
- مرز inclusive: `>= high_pct` و `<= low_pct`
- median صفر/غیرعددی → `SKIPPED`؛ بدون epsilon.
- آستانه‌های مؤثر فعلی `l1_pct` به‌صورت per-series حفظ شوند؛ median صفر یا slot غیر READY → SKIPPED با reason روشن.
- محاسبه median دقیق و بدون rounding به عدد صحیح انجام شود؛ epsilon یا threshold جایگزین نساز.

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

#### C1.4.4.1 — تثبیت schema و شناسه Ruleها

**Status:** `TODO`

- فقط سه شناسه canonical تعریف شوند: `live.value_threshold`، `live.change_pct_from_previous`، `baseline.median_deviation`.
- schema هر Rule شامل `rule_id,name,family,type,enabled,series_ids,parameters,rule_version` باشد.

#### C1.4.4.2 — ادغام پارامترهای عمومی و per-series

**Status:** `TODO`

- `parameters.default` و `parameters.by_series[series_id]` با merge فیلدبه‌فیلد پیاده شود.
- سری ناشناخته، wildcard و مقدار نامعتبر رد شود؛ تنظیم سری بر default اولویت دارد.

#### C1.4.4.3 — versioning و پیش‌فرض امن

**Status:** `TODO`

- تغییر semantics/parameters باعث افزایش `rule_version` شود.
- `live.value_threshold` بدون threshold صریح per-series غیرفعال بماند؛ نسخه یا threshold حدسی تولید نشود.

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

#### C2.2.1 — تعیین schema حداقلی Evaluation

**Status:** `TODO`

- فیلدهای لازم: `evaluation_id`, `series_id`, `source_timestamp_ms`, `collected_at_utc`, `rule_id`, `family`, `rule_version`, `result`, `actual_value`, `threshold/effective_params`, `reason_code/text`, `config_revision`, `evaluated_at_utc`.
- `previous_value` فقط برای LIVE و `baseline_id` فقط برای BASELINE ثبت شود.
- `point_id` در صورت نیاز صرفاً metadata ردیابی است؛ فیلد الزامی یا کلید یکتا نیست.

#### C2.2.2 — تثبیت کلید منطقی و idempotency

**Status:** `TODO`

- کلید یکتا دقیقاً `(series_id, source_timestamp_ms, rule_id, rule_version)` باشد.
- Evaluation به autoincrement ID جدول Bus وابسته نباشد؛ retry همان نتیجه را duplicate نکند.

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

#### C3.1.1 — تعیین Evaluation Store مقصد

**Status:** `TODO`

- جدول `evaluations` در Store موجود `data/core/detections.sqlite` ایجاد/استفاده شود.
- `data/core/alerts.sqlite` legacy حفظ شود و در مسیر write جدید استفاده نشود.

#### C3.1.2 — ذخیره اتمیک همه نتایج یک Point

**Status:** `TODO`

- همه Evaluationهای Ruleهای یک point در یک transaction durable ثبت شوند.
- unique key و retry از درج تکراری جلوگیری کنند.

#### C3.1.3 — ترتیب ACK، retry و quarantine

**Status:** `TODO`

- Bus فقط بعد از commit موفق Evaluationهای لازم ACK شود.
- خطای موقت retry شود؛ خطای دائمی با reason پایدار ثبت و سپس quarantine شود.
- crash بین commit و ACK نباید باعث گم‌شدن Evaluation یا تکرار اثر جانبی شود.

#### C3.1 — ذخیره durable قبل از ACK

**Status:** `TODO`

- Evaluation پیش از ACK فنی Bus durable شود.
- درج با کلید یکتا `(series_id, source_timestamp_ms, rule_id, rule_version)` idempotent باشد؛ `point_id` به‌تنهایی کلید نیست.
- تمام Evaluationهای یک point باید در یک transaction durable ثبت شوند؛ سپس Bus ACK شود.
- اگر Storeها جدا هستند، ترتیب commit و بازیابی crash باید دقیقاً مشخص باشد؛ تا وقتی امکان اثبات نبود lost evaluation وجود ندارد، ACK انجام نشود.
- retry همان Evaluation را تکرار نکند؛ خطای دائمی با reason پایدار ثبت و سپس quarantine شود.

#### C3.2 — حذف چرخه عمر Alert از محصول پایه

**Status:** `TODO`

- هیچ Alert entity، open/close state، ACK انسانی، severity lifecycle، cooldown یا hit-streak در مسیر نهایی باقی نماند.
- UI فقط Evaluationهای مستقل و ماندگار را به ترتیب زمان نمایش دهد؛ وضعیت Alert تجمیعی نسازد.
- `NO_MATCH` فقط نتیجه همان ارزیابی است و هیچ رکورد قبلی را نمی‌بندد یا تغییر نمی‌دهد.
- `SKIPPED` و `ERROR` نیز فقط نتیجه ارزیابی‌اند و هرگز به‌عنوان رفع یا تأیید anomaly تفسیر نمی‌شوند.
- اگر API یا UI فعلی برای نمایش از مدل Alert استفاده می‌کند، آن وابستگی در D0/D1/D4 حذف شود؛ Store قدیمی تا تصمیم مهاجرت داده دست‌نخورده بماند.

#### C3.3.1 — نگاشت point_change به Rule LIVE

**Status:** `TODO`

- رفتار و threshold فعال `point_change` را از Config فعلی استخراج کن.
- همان semantics به `live.change_pct_from_previous` منتقل شود؛ پس از تطبیق، detector قدیمی از مسیر اجرا خارج شود.

#### C3.3.2 — نگاشت missing_data به System Status

**Status:** `TODO`

- `missing_data` فقط سلامت/Freshness را تعیین کند، نه anomaly Evaluation.
- آستانه‌های فعلی `warn_after_missed_slots` و `critical_after_missed_slots` برای DEGRADED/UNAVAILABLE حفظ شوند؛ never-seen فعلی ۶۰۰/۹۰۰ ثانیه.
- وضعیت منبع، transport failure و stale از هم قابل تشخیص باشند.

#### C3.3.3 — حفظ وضعیت flatline غیرفعال و حذف امن Monitor

**Status:** `TODO`

- `flatline` چون در Config فعلی disabled است، disabled بماند و Rule جدید نشود.
- فقط پس از انتقال point_change و missing_data، callerهای `ops_monitor` را حذف کن؛ تا آن زمان حذف ممنوع.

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

#### D0.1.1 — فهرست routeها و handlerها

**Status:** `TODO`

- تمام routeهای mount شده در server و فایل‌های dashboard_api را فهرست کن؛ routeهای غیر فعال را با فعال اشتباه نگیر.

#### D0.1.2 — ردیابی callerهای UI و طبقه‌بندی

**Status:** `TODO`

- برای هر route، callerهای Frontend را ثبت و آن را به Core/Bus، legacy detection، alert، feedback یا maintenance طبقه‌بندی کن.
- در این مرحله هیچ route یا فایل حذف/بازنویسی نشود.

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

#### D0.4.1 — API خواندن Baseline فعال

**Status:** `TODO`

- `GET /api/core/baselines?series_id=...` فقط Manifest و active pointer معتبر را برگرداند.
- artifact ناموجود/ناسازگار به‌عنوان unavailable گزارش شود؛ CSV fallback ممنوع.

#### D0.4.2 — API ساخت و فعال‌سازی Baseline

**Status:** `TODO`

- `POST /api/core/baselines/build` فقط Builder رسمی را فراخوانی کند.
- `POST /api/core/baselines/activate` فقط نسخه معتبر همان سری را فعال کند؛ درخواست هم‌زمان برای یک سری رد شود.

#### D0.4.3 — API خواندن/نوشتن Rule Config

**Status:** `TODO`

- `GET/POST /api/core/config` فقط Ruleهای نهایی را مدیریت کند.
- نوشتن با `expected_revision` انجام شود؛ mismatch پاسخ 409 بدهد و config قبلی حفظ شود.

#### D0.4 — API Baseline و Config Rule

**Status:** `TODO`

- `GET /api/core/baselines?series_id=...`: Manifest + active pointer؛ فیلدهای حداقلی Manifest.
- `POST /api/core/baselines/build` و `activate` فقط از Builder/Store رسمی؛ Manual/Automatic طبق قرارداد موجود؛ تعارض هم‌زمان برای یک سری رد شود.
- `GET/POST /api/core/config` برای Ruleهای نهایی با `config_revision` و پاسخ 409 در تعارض revision.

#### D0.5.1 — قطع mount و مصرف endpointهای قدیمی

**Status:** `TODO`

- پس از انتقال UI، endpointهای detections/alerts/alert-history/shad-rubika/feedback/notify/maintenance و engineهای قدیمی از mount فعال خارج شوند.
- ابتدا نبود caller در UI و ابزار عملیاتی تأیید شود.

#### D0.5.2 — حذف handlerهای بلااستفاده

**Status:** `TODO`

- پس از قطع mount و اثبات نبود import/caller، handler و ماژول legacy حذف شوند.
- فایل‌های `shad_rubika.py` و `historical.py` فقط اگر مصرف‌کننده واقعی ندارند حذف شوند؛ دریافت تاریخچه موردنیاز Baseline باید حفظ شود.

#### D0.5 — خروج endpointهای قدیمی از مسیر فعال

**Status:** `TODO`

- `/api/core/detections`, `/api/core/alerts`, `/api/core/alert-history`, `/api/shad-rubika/dashboard`, feedback، notify، maintenance و endpointهای engine قدیمی پس از انتقال UI از مسیر فعال خارج شوند.
- فایل‌های `shad_rubika.py` / `historical.py` اگر فقط legacy هستند از mount فعال جدا شوند؛ حذف فیزیکی فقط بعد از E2 و نبود caller.

#### D1.1.1 — اتصال صفحه به API نقاط خام

**Status:** `TODO`

- صفحه فقط از API رسمی، نقاط همان `series_id` را بخواند.
- value خام و `source_timestamp_ms` بدون محاسبه یا تغییر نمایش داده شوند.

#### D1.1.2 — نمایش زمان دریافت و سلامت Collector

**Status:** `TODO`

- `collected_at_utc`، source lag، freshness و آخرین چرخه Collector از داده سلامت/API نمایش داده شوند.
- نبود نمونه جدید به‌صورت صفر یا نقطه ساختگی نمایش داده نشود.

#### D1.1 — نمایش Live Data واقعی

**Status:** `TODO`

نمایش: value خام، زمان نمونه، زمان دریافت، source lag، freshness، آخرین چرخه Collector.

#### D1.2 — حذف Detection مستقل از مسیر Live

**Status:** `TODO`

- حذف `_live_detection` و هر محاسبه anomaly مستقل.
- Alert تخمینی کنار Evaluation واقعی نیاید.

#### D2.1.1 — نمایش نسخه و کیفیت Baseline

**Status:** `TODO`

- سری، بازه، READY/INSUFFICIENT، count و min_samples مؤثر، baseline_id و active version نمایش داده شوند.
- metadata از API رسمی باشد؛ محاسبه Frontend ممنوع.

#### D2.1.2 — کنترل ساخت و rollback Baseline

**Status:** `TODO`

- انتخاب Manual/Automatic و درخواست build/activate فقط به API رسمی وصل شود.
- نتیجه عملیات و خطای unavailable/conflict به کاربر نمایش داده شود.

#### D2.1 — صفحه/بخش Baseline

**Status:** `TODO`

نمایش: سری، بازه، کیفیت READY/INSUFFICIENT، min_samples مؤثر، ساخت دستی/خودکار، نسخه فعال، rollback.

#### D2.2 — ساخت Baseline فقط از مسیر رسمی

**Status:** `TODO`

- از API/Creator موجود؛ Dashboard محاسبه‌گر جدا نشود.
- CSV فقط export؛ منبع تصمیم نباشد.

#### D3.1.1 — نمایش Rule و Effective Config

**Status:** `TODO`

- فهرست LIVE/BASELINE، enablement، scope، parameters و Effective Config از API Core نمایش داده شود.

#### D3.1.2 — ویرایش امن Rule Config

**Status:** `TODO`

- تغییرات فقط با `expected_revision` به Core ارسال شوند.
- پاسخ 409 نباید config محلی را به‌عنوان ذخیره موفق نشان دهد؛ مقدار تازه از API دوباره خوانده شود.

#### D3.1 — فهرست و تنظیم Rule

**Status:** `TODO`

- فهرست LIVE/BASELINE، enablement، scope، parameters، Effective Config.
- تغییر فقط از API/Core معتبر.

#### D4.1.1 — فهرست Evaluationهای ذخیره‌شده

**Status:** `TODO`

- جدول نتایج فقط از Core Store و با فیلترهای API نمایش داده شود.
- pagination واقعی استفاده شود؛ همه نتایج در حافظه Frontend بارگذاری نشوند.

#### D4.1.2 — جزئیات و توضیح Evaluation

**Status:** `TODO`

- actual، previous یا baseline reference، threshold/effective params، reason، rule_version و baseline_id نمایش داده شوند.
- UI نباید نتیجه یا توضیح anomaly را خودش دوباره محاسبه کند.

#### D4.1 — نمایش Evaluation

**Status:** `TODO`

- MATCH/NO_MATCH/SKIPPED/ERROR، actual، previous/baseline ref، threshold، reason، نسخه Rule/Baseline.
- فقط از Store واقعی Core.

#### D5.1.1 — نمایش سلامت سرویس‌ها و Storeها

**Status:** `TODO`

- وضعیت Collector، Core، Dashboard API، Bus/backlog، SQLite و Baseline Store از منبع سلامت واقعی نمایش داده شود.

#### D5.1.2 — نمایش سلامت هر سری و freshness

**Status:** `TODO`

- همه سری‌های enabled با freshness و وضعیت مستقل نمایش داده شوند.
- anomaly ترافیک با سلامت سرویس یکی نشود؛ status از API بیاید، نه محاسبه UI.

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

#### E2.1.1 — inventory کد، import و CLI

**Status:** `TODO`

- detectorها، engineها، CLIها و launcherهای خارج Scope و caller/import مستقیم آن‌ها فهرست شوند.

#### E2.1.2 — inventory route، UI و Config

**Status:** `TODO`

- routeها، صفحه‌ها، componentها، feature configها و مستندات مربوط به قابلیت‌های خارج Scope فهرست شوند.
- این مرحله فقط‌خواندنی است؛ چیزی حذف نشود.

#### E2.1 — فهرست entry pointهای خارج از Scope

**Status:** `TODO`

موارد در مسیر اجرا/UI/API: feedback/tuning، replay/regression/shadow، profiles، multi-window/priority/drift/hard/consensus، notification/webhook/ticketing، detector موازی، صفحات تکراری، maintenance/retention/purge خودکار.

منوی `main.py`: گزینه Fix Time Anomalies از مسیر تولید خارج و فقط diagnostic؛ Fill Gaps صرفاً آماده‌سازی نمایشی/گزارشی و بدون ورود interpolated به Baseline؛ Quick Test و Lab smooth از مسیر اصلی Creator خارج شوند.

برای هر مورد ثبت کن: مسیر فایل، import/caller، route، CLI، Config. در این تسک فایل را پاک نکن.

#### E2.2.1 — انتقال وابستگی‌های لازم به مسیر نهایی

**Status:** `TODO`

- فقط رفتار موردنیاز محصول را به Rule/Evaluation/System Status منتقل کن؛ منطق خارج Scope را بازنویسی یا توسعه نده.

#### E2.2.2 — قطع import، route و launcherهای خارج Scope

**Status:** `TODO`

- import اجباری، route mount، منوی CLI و launcherهای قابلیت‌های خارج Scope را از مسیر Runtime حذف کن.
- سه سرویس اصلی باید بدون load کردن ماژول‌های حذف‌شونده قابل اجرا باشند؛ فایل‌ها تا پایان E2.3 باقی بمانند.

#### E2.2 — جداسازی از مسیر Runtime

**Status:** `TODO`

1. وابستگی مفید را فقط در صورت نیاز به Rule/Evaluation/System Status منتقل کن (طبق C1/C3).
2. از entry point اجرا، import اجباری، route و منوی اصلی خارج کن تا سرویس‌های سه‌گانه بدون آن ماژول‌ها بالا بیایند.
3. داده SQLite/خام/Baseline را حذف نکن.
4. `ops_monitor` تا تکمیل C3.3 از حذف/قطع کامل خارج است.

خروجی: فهرست «جدا شده از Runtime» با دلیل.

#### E2.3.1 — حذف فایل‌های غیرضروری Runtime

**Status:** `TODO`

- پس از اثبات نبود caller، فایل‌های کد و configهای خارج Scope را در گروه‌های کوچک حذف کن.
- پس از هر گروه، import و startup مسیر اصلی را بررسی کن.

#### E2.3.2 — حذف مستندات و دارایی‌های تکراری

**Status:** `TODO`

- سند، تصویر، خروجی build، نمونه config یا فایل راهنمای تکراری که هیچ ارجاع یا مصرف‌کننده‌ای ندارد حذف شود.
- اسناد رسمی فقط PURPOSE و task-all هستند؛ READMEها صرفاً راهنمای اجرا/معرفی کوتاه‌اند.
- داده خام، SQLite، Queue، Baseline، فایل‌های تست و secrets را در این تسک حذف نکن.

#### E2.3.3 — گزارش نهایی حذف‌ها

**Status:** `TODO`

- برای هر مسیر حذف‌شده، دلیل نبود وابستگی و commit حذف ثبت شود.
- فهرست فایل‌های نگه‌داشته‌شده فقط در صورت داشتن دلیل مشخص (داده، وابستگی Runtime یا سند تاریخی لازم) ثبت شود.

#### E2.3 — حذف امن فایل‌های بدون وابستگی

**Status:** `TODO`

- فقط فایل/ماژول‌هایی که در E2.1/E2.2 هیچ وابستگی اجرایی، import، route، CLI، config reference یا نیاز داده‌ای ندارند، حذف فیزیکی شوند.
- آرشیو کردن کد مرده در مخزن، پوشه legacy یا نام‌هایی مثل `old/`, `backup/`, `deprecated/` راه‌حل پیش‌فرض نیست؛ فقط اگر فایل حاوی داده/سند تاریخیِ لازم برای ممیزی باشد نگه‌داری شود.
- حذف هر گروه کوچک در commit مستقل انجام شود تا rollback دقیق باشد؛ فایل‌های لازم را فقط برای احتیاط نگه ندار.
- فایل تست موجود را در این مأموریت پاک یا بازنویسی نکن.
- پس از هر گروه حذف، فقط import مسیر اصلی و startup سه سرویس را به‌صورت عملیاتی بررسی کن؛ تست خودکار نساز یا اجرا نکن.
- لیست فایل‌های حذف‌شده را در گزارش تسک بنویس تا بعداً دوباره وارد مسیر اصلی نشوند.

#### E2.4 — قفل عدم بازگشت قابلیت خارج از Scope

**Status:** `TODO`

- README/docs فقط PURPOSE و task-all را مرجع بدانند؛ لینک به قابلیت حذف‌شده نده.
- در Config/UI هیچ feature-flag برای بازگرداندن feedback/consensus/webhook/detection مستقل نگذار.
- کد مرده‌ای که دیگر هدف یا مصرف‌کننده ندارد نباید صرفاً برای احتمال استفاده آینده نگه داشته شود؛ اگر حذف آن به‌علت وابستگی اثبات‌شده فعلاً ممکن نیست، دقیقاً همان وابستگی و شرط حذف بعدی ثبت شود.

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
4. A4.1 → A4.2.1 → A4.2.2 → A4.2.3 → A4.3 → A4.4 → A4.5.1 → A4.5.2 → A4.6.1 → A4.6.4 — Bus و Registry
5. B1.1 → B1.3 — تاریخچه خام
6. B2.1 → B2.3 — pipeline Baseline
7. B3.1.1 → B3.1.2 → B3.2.1 → B3.2.3 و B4.1 → B4.2 — انتشار و منبع حقیقت
8. C1.1 → C1.3 → C1.4.1 → C1.4.3 → C1.4.4.1 → C1.4.4.3 — Ruleها
9. C2.1 → C2.3 — Evaluation
10. C3.1.1 → C3.1.3 → C3.2 → C3.3.1 → C3.3.3 — ذخیره و ops_monitor
11. D0.1.1 → D0.1.2 → D0.2 → D0.3 → D0.4.1 → D0.4.3 → D0.5.1 → D0.5.2 — قرارداد API
12. D1.1.1 → D1.1.2 → D1.2 → D2.1.1 → D2.1.2 → D3.1.1 → D3.1.2 → D4.1.1 → D4.1.2 → D5.1.1 → D5.1.2 → D5.2.5 — UI
13. E1.1 → E1.2 — launcher
14. E2.1.1 → E2.1.2 → E2.2.1 → E2.2.2 → E2.3.1 → E2.3.3 → E2.4 — جداسازی و حذف امن اضافی‌ها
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


---

## ۷. قفل نهایی پاک‌سازی مخزن

این بخش برای جلوگیری از باقی‌ماندن فایل‌ها و قابلیت‌های بی‌مصرف است و اجرای آن بخشی از مهاجرت است:

1. **کد خارج از Scope:** پس از حذف تمام callerها، routeها، importها، CLIها و config referenceها، فایل کد مرده فیزیکی حذف شود؛ پوشه legacy یا archive برای نگهداری کد بلااستفاده نساز.
2. **Config خارج از Scope:** کلیدهای مربوط به detectorها و قابلیت‌های حذف‌شده از config فعال حذف شوند؛ فایل config موازی/قدیمی فقط با دلیل Runtime یا مهاجرت داده باقی بماند.
3. **Frontend:** صفحه، route، component، hook، API client و asset بلااستفاده حذف شوند؛ صرفاً پنهان‌کردن منو کافی نیست.
4. **Backend/API:** route و handler خارج Scope از mount و سپس از کد حذف شوند؛ endpoint سازگاری قدیمی فقط اگر مصرف‌کننده واقعی و ضروری اثبات شد موقتاً نگه داشته شود و تاریخ حذف داشته باشد.
5. **مستندات:** اسناد Phase قدیمی، دستورهای منسوخ، نام برند و توضیحات قابلیت‌های حذف‌شده از اسناد جاری حذف شوند. فقط PURPOSE و task-all اسناد رسمی‌اند؛ READMEهای ریشه و Dashboard راهنمای مختصر اجرا باقی می‌مانند.
6. **فایل‌های تولیدی:** cache، log موقت و خروجی آزمایشیِ بدون مصرف‌کننده در Git نگه‌داری نشوند. `web-dashboard/dist` فقط وقتی حذف یا از Git خارج شود که build/deploy جایگزین آن قطعی و مستند باشد؛ فایل لازم برای اجرای فعلی را حذف نکن. داده عملیاتی یا baseline artifact حذف نشود.
7. **فایل‌های تست موجود:** طبق Scope این مأموریت دست‌نخورده بمانند؛ حذف یا بازنویسی آن‌ها جزو پاک‌سازی نیست.
8. **داده عملیاتی:** SQLite، WAL/SHM در حال استفاده، raw history، Point Bus، Event Store و Baselineهای قبلی فقط با migration و backup صریح قابل تغییرند؛ پاک‌سازی سلیقه‌ای ممنوع است.
9. **گزارش تحویل:** در انتها سه فهرست کوتاه بده: فایل‌های حذف‌شده + دلیل، فایل‌های نگه‌داشته‌شده با دلیل، و مواردی که به علت وابستگی اثبات‌شده هنوز قابل حذف نیستند.
10. **شرط پایان:** هیچ فایل/ماژول خارج Scope نباید از مسیر فعال اجرا شود و هیچ فایل مرده‌ای نباید صرفاً «شاید بعداً لازم شود» در مخزن باقی بماند.

**مرز مهم:** این قفل به معنی پاک‌سازی داده‌های عملیاتی، حذف فایل تست موجود یا بازنویسی پروژه از صفر نیست.
