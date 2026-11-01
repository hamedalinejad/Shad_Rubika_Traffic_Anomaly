# task-all.md — برنامه اجرایی نهایی و محدود به هدف محصول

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

---

## ۳. قرارداد قطعی زمان و داده

### ۳.۱ TimeGrid منبع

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
3. timestamp خارج از Grid را رد کن یا با وضعیت صریح `off_grid` نگه دار؛ هرگز snap، round یا shift نکن.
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

حداقل وضعیت‌های لازم:
- `new/fresh`: نمونه جدید و در محدوده lag مورد انتظار.
- `duplicate/no_new_sample`: هنوز نمونه جدیدی منتشر نشده و موعد بعدی نرسیده است.
- `stale`: از زمان دسترس‌پذیری مورد انتظار به‌علاوه tolerance عبور شده و نمونه جدید نرسیده است.
- `off_grid/invalid`: timestamp یا مقدار منبع نامعتبر است.
- `transport_failure`: ارتباط یا دریافت از Grafana شکست خورده است.

نبود نمونه جدید، مقدار صفر جدید نیست. نقطه قبلی حفظ می‌شود و freshness جداگانه نمایش داده می‌شود. duplicate پیش از موعد نمونه بعدی، قطع منبع محسوب نمی‌شود.

### ۳.۴ RawPoint

هر نقطه زنده حداقل این داده‌ها را با نام‌گذاری یکنواخت نگه دارد:
- `point_id` پایدار یا قابل بازسازی؛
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
| ☐ انجام نشده | هنوز شروع نشده یا در صف است |
| ☐ تکمیل شده | طبق این سند انجام و در runtime واقعی تأیید شده |
| ☐ نیازمند تکمیل و بررسی مجدد | بخشی انجام شده ولی ناقص است یا نیاز به بازبینی دارد |

فقط یک حالت برای هر تسک فعال باشد. پس از علامت «تکمیل شده»، فایل‌های تغییرکرده و نتیجه بازبینی عملیاتی کوتاه ثبت شود.

هر تسک باید کوچک و قابل اتمام در یک نوبت کار باشد. تسک بعدی را با پیش‌نیاز ناتمام شروع نکن.

---

### PHASE A — تثبیت مسیر داده زنده

#### A1.1 — ثبت schema و مسیر واقعی Bus

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- مسیر و schema واقعی Bus را از کد و دیتابیس موجود فقط بخوان.
- ستون‌ها، primary key، و نام جدول مؤثر را ثبت کن.
- هیچ UPDATE/DELETE انجام نده.

#### A1.2 — مقایسه تنظیمات Collector و Core

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- `config/collector.json` و `config/core.json` را از نظر مسیر DB و نام جدول مقایسه کن.
- مسیر مطلق مؤثر هر سرویس را ثبت کن.
- هر mismatch را به‌عنوان مانع بنویس.

#### A1.3 — inventory فقط‌خواندنی Queue و Baseline

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- تعداد/بازه رکوردهای Queue را در صورت دسترسی ثبت کن.
- فهرست نسخه‌های Baseline و گزارش‌های موجود را فقط بخوان.
- اگر دسترسی عملیاتی نیست، محدودیت را دقیق ثبت کن؛ داده جعل نکن.

#### A1.4 — گزارش کوتاه موانع A1

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- خروجی: گزارش کوتاه schema، مسیرها و موانع واقعی پیاده‌سازی.
- این مرحله نباید به ممیزی مجدد کل مخزن تبدیل شود.

---

#### A2.1 — بازبینی phase=60 و نبود snap در Collector

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل‌ها: `collector/time_normalize.py`, `config/collector.json`

- phase نمونه ۶۰ ثانیه modulo ۱۲۰ ثانیه باشد (در کد فعلی اعمال شده؛ دوباره‌کاری نکن).
- هر snap یا جابه‌جایی timestamp خام حذف/غایب باشد.
- timestamp خارج از Grid صریحاً `off_grid` شود و وارد Bus نشود.

#### A2.2 — جداسازی Poll از فاز نمونه

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل‌ها: `collector/schedule.py`, `config/collector.json`

- Poll روی دقیقه زوج + تأخیر قابل تنظیم باشد (سری SHAD فعلاً ۲۲ ثانیه؛ بدون شاهد تغییر نده).
- Poll یا HTTP delay نباید timestamp نمونه را عوض کند.

#### A2.3 — ثبت collected_at و source_lag

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- `collected_at_utc` در زمان دریافت واقعی ثبت شود.
- `source_lag_seconds` فقط از timestamp خام منبع محاسبه شود.
- سه زمان نمونه / دریافت / lag از هم جدا و قابل مشاهده باشند.

#### A2.4 — تفکیک وضعیت‌های freshness

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- وضعیت‌های `new/fresh`، `duplicate/no_new_sample`، `stale`، `off_grid/invalid`، `transport_failure` از هم تفکیک شوند.
- نبود نمونه جدید را مقدار صفر جدید فرض نکن.

**پایان PHASE A2:** Collector نقطه واقعی Grafana را با timestamp و value خام وارد Bus کند.

---

#### A3.1 — اعتبارسنجی Grid در Core قبل از slot

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل: `core/features.py` و helperهای مرتبط

- ثانیه و میلی‌ثانیه پیش از محاسبه slot اعتبارسنجی شوند.
- timestamp زوج/خارج از Grid بی‌صدا به slot معتبر تبدیل نشود.

#### A3.2 — حذف snap در آماده‌سازی تاریخی

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل: `src/prepare_historical.py`

- phase discovery حق ندارد Grid ثابت مالک را عوض کند یا timestamp را snap کند.
- داده خارج از Grid رد/علامت شود؛ خام تغییر نکند.

#### A3.3 — یکسان‌سازی weekday و slot در همه مسیرها

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- یک منطق مشترک موجود را استفاده کن؛ فقط در صورت نبود، یک helper کوچک بساز.
- یک timestamp معتبر در Collector، Historical و Core به یک weekday و slot برسد.
- fallback انتقال به slot مجاور حذف شود.

---

#### A4.1 — یک مسیر Bus برای Collector و Core

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- مسیر SQLite از `config/collector.json -> bus.sqlite_path` مرجع واحد باشد.
- Core با مسیر مستقل به DB دیگر وصل نشود.
- mismatch در startup ناموفق/ناآماده باشد، نه سرویس ظاهراً سالم.

#### A4.2 — Series Registry واحد

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- canonical: `series[]` در `config/collector.json` (`series_id`, `bus_table`, endpoint/query).
- `config/core.json` فقط Rule و نگاشت Baseline.
- تاریخچه/Dashboard تعریف متناقض نسازند.

#### A4.3 — هویت نقطه و سیاست conflict

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- هویت منطقی: `(series_id, source_timestamp_ms)` نه فقط autoincrement.
- همان مقدار دوباره → duplicate بی‌اثر.
- مقدار متفاوت برای همان timestamp → conflict ثبت شود؛ overwrite خاموش ممنوع.

#### A4.4 — ACK بعد از ذخیره durable

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- ACK صف فقط پس از ذخیره ماندگار نتایج الزامی و state لازم.
- خطای موقت → retry؛ خطای دائمی پس از سقف تلاش → quarantine با دلیل.
- retry نباید Evaluation موفق قبلی را دوباره بسازد.

#### A4.5 — مهاجرت سازگار schema نقطه (RawPoint)

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- قرارداد هدف: `source_timestamp_ms`, `value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity`/`query_hash`, `grid_status`, `schema_version`.
- `int()` که اعشار را می‌بُرد برای مقدار اعشاری ممنوع است.
- ستون/داده قبلی با mapping صریح حفظ شود؛ حذف/بازنویسی خام ممنوع.
- هیچ purge یا retention جدید اضافه نشود.

**پایان PHASE A:** نقطه از Collector به Core برسد و خطای Core نقطه را خاموش گم نکند.

---

### PHASE B — تاریخچه و Baseline

#### B1.1 — حفظ تاریخچه خام immutable

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- دریافت تاریخی بر اساس series/panel و بازه حفظ شود.
- فایل خام Grafana تغییر نکند.
- query identity/hash و بازه درخواست در metadata ثبت شود.

#### B1.2 — آماده‌سازی بدون دستکاری خام

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- خروجی آماده‌سازی از خام جدا باشد.
- duplicate با مقدار یکسان قابل collapse در مشتق است؛ مقدار متفاوت → conflict.
- gap fill فقط طبق سیاست محدود؛ interpolated جایگزین خام نشود و بدون سیاست صریح وارد آمار Baseline نشود.

#### B1.3 — عدم ساخت لایه تاریخی جدید بدون نیاز

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- مسیر و Collector تاریخی فعلی حفظ شوند.
- HistoricalStore/abstraction جدید فقط با نیاز اثبات‌شده Dashboard/Core.

---

#### B2.1 — pipeline مشترک Manual و Automatic

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

ترتیب مشترک:
انتخاب سری/بازه → تاریخچه → آماده‌سازی و Grid → کیفیت → آمار → Manifest → انتشار

- Manual و Automatic فقط دو ورودی به همین pipeline باشند.
- منو/ابزار آزمایشگاهی غیرضروری از مسیر اصلی Creator خارج شود (حذف فیزیکی بعد از بررسی وابستگی).

#### B2.2 — حذف adaptive min_samples

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- مسیر adaptive در `src/baseline_creator.py` حذف شود.
- تاریخچه کوتاه → READY کمتر/INSUFFICIENT و گزارش؛ نه کاهش پنهان حداقل.
- پیش‌فرض `min_samples_ready=7` حفظ شود مگر تنظیم صریح + ثبت در Manifest.

#### B2.3 — آمار فقط فیلدهای مصرف‌شده

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- حداقل: `count`, `median`, `status`.
- آمار اضافه فقط اگر Rule فعال واقعاً مصرف می‌کند.
- تنظیم بی‌اثر از Config/UI حذف شود.

---

#### B3.1 — Manifest حداقلی نسخه Baseline

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

حداقل فیلدها:
`baseline_id`, `series_id`, builder/schema version, `created_at_utc`, query identity/hash, بازه ورودی, timezone و Grid contract version, effective min_samples, سیاست gap/interpolation, روش آمار/`percentile_method`/`value_policy`, hash ورودی, تعداد READY/INSUFFICIENT, نام artifact + SHA-256

#### B3.2 — انتشار اتمیک و rollback

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

1. ساخت در پوشه موقت/نسخه مستقل  
2. کامل شدن Artifact + Manifest  
3. بررسی checksum  
4. تغییر اتمیک active pointer  
5. شکست ساخت نسخه فعال قبلی را خراب نکند  
6. نسخه قبلی برای rollback بماند  

CSV منبع تصمیم Core نیست؛ فقط export/report در صورت نیاز.

---

#### B4.1 — Core فقط از BaselineStore فعال

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- active pointer یک مرجع صریح per-series.
- بدون scan مبهم پوشه‌ها یا auto-discovery برای حدس نسخه فعال.
- `min_samples_ready` از Manifest همان نسخه؛ نه constant سراسری پنهان.

#### B4.2 — حذف CSV/legacy از مسیر تصمیم

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- Dashboard metadata همان نسخه فعال را از API/Core بخواند.
- CSV fallback و مسیر legacy برای Rule استفاده نشود.
- Evaluation خانواده BASELINE حتماً `baseline_id` نسخه مصرف‌شده را ثبت کند.
- Manifest/Artifact ناسازگار → `SKIPPED` با reason نه `NO_MATCH`.

**پایان PHASE B:** یک نسخه فعال واحد برای Core و Dashboard؛ انتشار ناقص نسخه قبلی را خراب نکند.

---

### PHASE C — Rule و Evaluation در Core

#### C1.1 — Rule LIVE: value_threshold

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- مستقل از Baseline.
- comparatorهای مجاز: `gt`, `gte`, `lt`, `lte`, `between` (between inclusive).
- پارامتر، scope و enablement در Config صریح باشند.

#### C1.2 — Rule LIVE: change_pct_from_previous

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- فرمول: `((current - previous) / abs(previous)) * 100`
- previous از همان series و آخرین نقطه معتبر قدیمی‌تر؛ فاصله مجاز از تنظیم موجود.
- نبود previous / خارج فاصله / previous صفر → مطابق zero-transition موجود یا `SKIPPED`؛ عدد ساختگی نساز.

#### C1.3 — Rule BASELINE: median و مرز inclusive

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- فقط با Baseline فعال، معتبر و READY.
- کلید: `(series_id, weekday_index, slot_index)` — شنبه=۰ تا جمعه=۶.
- فرمول: `deviation_pct = (actual_value - median) / abs(median) * 100`
- مرز inclusive: `>= high_pct` و `<= low_pct`
- median صفر/غیرعددی → `SKIPPED`؛ بدون epsilon.
- آستانه‌های مؤثر فعلی `l1_pct` حفظ شوند.

#### C1.4 — حذف مسیر چند detector از محصول پایه

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- L2/L3/L4، رأی‌گیری، min_methods_agree، confidence، consensus از مسیر اصلی خارج شوند.
- آمار/Config آن‌ها فقط پس از بررسی وابستگی Runtime کنار گذاشته شود.
- هر Rule: `rule_id`, `name`, `family`, `type`, `enabled`, `series_ids`, `parameters`, `rule_version`.
- تغییر semantics/parameters → افزایش `rule_version`.

---

#### C2.1 — چهار وضعیت نتیجه

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- `MATCH` / `NO_MATCH` / `SKIPPED` / `ERROR` — دقیقاً یکی.
- `SKIPPED` هرگز `NO_MATCH` نیست؛ reason اجباری.
- `ERROR` با error code و retryability.

#### C2.2 — فیلدها و کلید یکتای Evaluation

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

حداقل فیلدها: evaluation_id, point_id, series_id, source_timestamp_ms, collected_at_utc, rule_id/family/version, result, actual_value, previous (LIVE), baseline_id (BASELINE), threshold/effective params, reason_code/text, config revision, evaluated_at_utc

کلید منطقی: `(point_id, rule_id, rule_version)`

#### C2.3 — قواعد SKIPPED و دامنه اجرا

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- نبود Baseline/slot، READY نبودن، off-grid/invalid، نبود previous، median صفر → reason صریح.
- فقط Ruleهای enabled و داخل scope اجرا شوند.
- Dashboard فقط همین رکوردها را نشان دهد؛ بازتولید نکند.

---

#### C3.1 — ذخیره durable قبل از ACK

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- Evaluation پیش از ACK فنی Bus durable شود.
- درج با کلید یکتا idempotent باشد.
- ترتیب commit بین Storeهای جدا صریح باشد؛ crash میانی duplicate/از‌دست‌رفتن نسازد.

#### C3.2 — چرخه عمر وضعیت فعال از Evaluation

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- Alert/وضعیت UI از Evaluation ماندگار مشتق شود؛ موتور severity/consensus جدید نساز.
- `NO_MATCH` فقط وقتی همان Rule/Series با ورودی معتبر ارزیابی شده می‌تواند وضعیت قبلی را ببندد.
- `SKIPPED`/`ERROR` به‌تنهایی رفع anomaly نیستند.

#### C3.3 — نگاشت ops_monitor قبل از حذف

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- رفتار فعال SPIKE/FLAT/MISSING را از config و UI ثبت کن.
- point-change → LIVE با همان فرمول/پارامتر موجود.
- flatline/missing → LIVE یا System Status/Freshness.
- تا ثبت معادل، حذف/خاموش کردن ممنوع.
- ACK در این سند فقط فنی صف است؛ ACK انسانی خارج از Scope.

**پایان PHASE C:** Core Evaluation قابل توضیح و idempotent می‌سازد.

---

### PHASE D — Dashboard

Dashboard پنج بخش مفهومی دارد. لازم نیست برای هر بخش معماری صفحه جدید ساخته شود اگر tab/section فعلی کافی است.

#### D1.1 — نمایش Live Data واقعی

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

نمایش: value خام، زمان نمونه، زمان دریافت، source lag، freshness، آخرین چرخه Collector.

#### D1.2 — حذف Detection مستقل از مسیر Live

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- حذف `_live_detection` و هر محاسبه anomaly مستقل.
- Alert تخمینی کنار Evaluation واقعی نیاید.

---

#### D2.1 — صفحه/بخش Baseline

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

نمایش: سری، بازه، کیفیت READY/INSUFFICIENT، min_samples مؤثر، ساخت دستی/خودکار، نسخه فعال، rollback.

#### D2.2 — ساخت Baseline فقط از مسیر رسمی

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- از API/Creator موجود؛ Dashboard محاسبه‌گر جدا نشود.
- CSV فقط export؛ منبع تصمیم نباشد.

---

#### D3.1 — فهرست و تنظیم Rule

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- فهرست LIVE/BASELINE، enablement، scope، parameters، Effective Config.
- تغییر فقط از API/Core معتبر.

---

#### D4.1 — نمایش Evaluation

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- MATCH/NO_MATCH/SKIPPED/ERROR، actual، previous/baseline ref، threshold، reason، نسخه Rule/Baseline.
- فقط از Store واقعی Core.

---

#### D5.1 — System Status

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

وضعیت Collector، Core، Bus/backlog، Baseline Store/نسخه فعال، SQLite، Dashboard API.

#### D5.2 — پاک‌سازی UI/API خارج از Scope در Dashboard

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- حذف fallback LIKE/table_latest/سری دیگر؛ فقط exact `series_id`.
- حذف تبدیل مقدار نامعتبر به صفر.
- خارج کردن Feedback/TP-FP، ACK انسانی، Webhook، Ticket، Replay و پنل تکراری از مسیر اصلی.
- `globals().update` فقط اگر مانع مستقیم است با کوچک‌ترین اصلاح.

**پایان PHASE D:** Dashboard فقط داده و Evaluation واقعی را نشان می‌دهد.

---

### PHASE E — Launcher و پاک‌سازی محدود

#### E1.1 — اصلاح launcher Core

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- `scripts/run_core.bat` باید `run_core.py loop` را اجرا کند نه `main.py`.
- بدون آرگومان، `run_core.py` فقط status است.

#### E1.2 — سه فرمان مستقل سرویس

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- Collector: `run_collector.py`
- Core: `run_core.py loop`
- Dashboard: `run_dashboard.py`
- Baseline Creator: `main.py`
- منوهای خارج از Scope از CLI اصلی کنار بروند؛ حذف فایل بعد از بررسی وابستگی.

---

#### E2.1 — فهرست entry pointهای خارج از Scope

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

موارد در مسیر اجرا/UI/API: feedback/tuning، replay/regression/shadow، profiles، multi-window/priority/drift/hard/consensus، notification/webhook/ticketing، detector موازی، صفحات تکراری.

برای هر مورد: import، caller، route، CLI، Config را پیدا کن.

#### E2.2 — جداسازی از مسیر اصلی سپس حذف امن

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

1. وابستگی مفید را به Rule/Evaluation ساده منتقل کن (در صورت نیاز).  
2. از entry point خارج کن.  
3. داده SQLite/خام/Baseline را حذف نکن.  
4. حذف فیزیکی فقط بدون وابستگی اجرایی.  
5. هر دسته در commit جدا.  

`ops_monitor` تا تکمیل C3.3 از حذف فیزیکی خارج است.

---

#### E3.1 — به‌روزرسانی README و راهنمای اجرا

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- README ریشه و راهنمای Dashboard با فرمان‌ها و قرارداد واقعی.
- حذف فرض phase=70، `:01:10`، Poll روی دقیقه فرد.
- فقط رفتار پیاده‌سازی‌شده ادعا شود.
- `PURPOSE.md` = هدف؛ این فایل = اجرا.

---

## ترتیب پیشنهادی اجرا (خلاصه)

1. A1.1 → A1.4 (وضعیت واقعی)  
2. A2.1 → A2.4 (Collector)  
3. A3.1 → A3.3 (Grid مشترک)  
4. A4.1 → A4.5 (Bus و تحویل)  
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
- [ ] Dashboard هیچ Detection یا Baseline decision مستقلی اجرا نکند.
- [ ] Dashboard فقط Evaluation واقعی Core را نمایش دهد.
- [ ] Dashboard مدیریت Baseline و Rule را از API رسمی انجام دهد.
- [ ] سلامت سرویس از anomaly ترافیک تفکیک شده باشد.
- [ ] داده خام، Queue و Baseline قبلی بدون حفاظت حذف نشده باشند.
- [ ] سه سرویس اصلی و Baseline Creator از Launcher درست اجرا شوند؛ فرمان Core برای اجرای پیوسته صریحاً `run_core.py loop` باشد.
- [ ] هویت point مستقل از autoincrement ID جدول و بر پایه `(series_id, source_timestamp_ms)` باشد.
- [ ] conflict مقدار متفاوت برای timestamp تکراری آشکار و قابل پیگیری باشد؛ overwrite خاموش رخ ندهد.
- [ ] Bus contract زمان، مقدار خام، collected time، source lag، query identity و schema version را بدون از دست‌دادن داده قبلی حفظ کند.
- [ ] Series Registry و Bus path مرجع واحد داشته باشند و Core/Collector روی همان DB/table سری کار کنند.
- [ ] هیچ کاهش تطبیقی و پنهان `min_samples` در Manual یا Automatic Creator وجود نداشته باشد.
- [ ] رفتارهای فعال `ops_monitor` پیش از حذف، به LIVE Rules یا System Status/Freshness منتقل شده باشند.
- [ ] قابلیت‌های خارج از Scope در مسیر اصلی محصول حضور نداشته باشند.

---

## ۶. ترتیب اجرایی نهایی

ترتیب ریز تسک‌ها در انتهای بخش ۴ آمده است. خلاصه فازها:

1. A1.x — وضعیت واقعی (read-only)
2. A2.x — Collector (Grid، Poll، lag، freshness)
3. A3.x — Grid مشترک Historical/Core
4. A4.x — Bus، Registry، هویت نقطه، ACK
5. B1.x — تاریخچه خام
6. B2.x — pipeline مشترک Baseline
7. B3.x / B4.x — Manifest، انتشار، یک منبع حقیقت
8. C1.x → C2.x → C3.x — Rule، Evaluation، چرخه عمر
9. D1.x → D5.x — Dashboard
10. E1.x → E3.x — Launcher، پاک‌سازی، مستندات
11. بررسی Definition of Done با اجرای عملی سرویس‌ها

هر زیر‌تسک را با commit کوچک ببند. مرحله بعد را با پیش‌نیاز ناتمام شروع نکن. اگر دسترسی Grafana یا داده عملیاتی نیست، محدودیت را ثبت کن؛ تست/mock نساز.

---

## ۷. مواردی که صریحاً نباید به برنامه اضافه شوند

- ساخت یا اجرای تست خودکار و CI؛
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
