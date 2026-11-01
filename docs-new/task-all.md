# task-all.md — برنامه اجرایی نهایی و محدود به هدف محصول

**مخزن:** `hamedalinejad/Shad_Rubika_Traffic_Anomaly`  
**شاخه اجرا:** `main`  
**مرجع تصمیم:** اسناد تأییدشده `docs-new/PHASE_0_*`، `PHASE_1_SCOPE_CLEANUP.md` و `PHASE_2_BUGS_AND_FINAL_REQUIREMENTS.md`  
**هدف سند:** دستورالعملی روشن برای اصلاح کد موجود؛ نه بازنویسی از صفر و نه توسعه قابلیت‌های تازه.

> این سند بر هدف محصول اولویت دارد، نه بر تعداد تسک‌ها یا کامل‌کردن یک معماری انتزاعی. اگر یک کار مستقیماً برای هدف لازم نیست، انجام نشود.

---

## 1. هدف قطعی محصول

فقط این هفت قابلیت باید در مسیر اصلی محصول وجود داشته باشند:

1. دریافت زنده داده از Grafana و حفظ دقیق مقدار و زمان واقعی نمونه.
2. دریافت و نگهداری تاریخچه خام.
3. آماده‌سازی تاریخچه و ساخت Baseline به دو روش دستی و خودکار.
4. تعریف و اجرای Ruleهای خانواده LIVE، مستقل از Baseline.
5. تعریف و اجرای Ruleهای خانواده BASELINE، وابسته به Baseline معتبر.
6. ثبت Evaluation قابل توضیح و ماندگار در Core.
7. Dashboard برای مشاهده داده، مدیریت Baseline و Rule و نمایش Evaluation و سلامت سرویس‌ها؛ بدون Detection مستقل.

مسیر نهایی داده:

```
Grafana Live -> Collector -> Point Bus -> Core -> Evaluation Store
                                           |
                                           v
                                      Dashboard API/UI

Grafana History -> Historical Collector -> Raw History
                                      -> Preparation
                                      -> Manual/Automatic Baseline Builder
                                      -> Versioned Baseline Store
                                      -> Core BASELINE Rules
```

Core تنها محل اجرای Rule است. Dashboard و Baseline Builder حق ندارند تصمیم anomaly مربوط به داده زنده را جداگانه محاسبه کنند.

## 2. قوانین غیرقابل مذاکره اجرا

### 2.1 محدوده و سادگی

- فقط قابلیت‌های لازم برای هفت هدف بالا پیاده‌سازی شوند.
- ML، Prediction، Feedback/TP-FP، ACK انسانی، Ticketing، Webhook، Replay، Regression/Shadow، Auto-tuning، Profile classification، Multi-window، consensus، confidence scoring و موتورهای مستقل Priority/Drift/Hard وارد مسیر اصلی نشوند.
- چند موتور تشخیص فعلی به یک Evaluator ساده با دو خانواده LIVE و BASELINE تبدیل شوند؛ منطق و آستانه‌های فعال موجود بی‌اجازه تغییر نکنند.
- برای abstraction، framework، service layer یا فایل جدیدی که مشکل واقعی را حل نمی‌کند کد ساخته نشود.
- کد و داده موجود صرفاً به دلیل نام یا قدیمی‌بودن حذف نشوند. حذف فقط پس از اثبات نبود وابستگی Runtime و حفاظت داده مجاز است.
- CI، workflowها و شکست‌های CI خارج از این کار هستند.

### 2.2 تست و کنترل کیفیت

- تست خودکار جدید نساز.
- تست‌های موجود را اجرا، بازنویسی، تکمیل یا پاک‌سازی نکن؛ فایل‌های تست فعلی در این مأموریت خارج از Scope هستند و دست‌نخورده می‌مانند.
- تست واحد، integration، fake-clock، regression suite، benchmark و CI به این برنامه اضافه نشود.
- برای اطمینان از رفتار محصول، فقط بازبینی کد و بررسی عملیاتی محدود با اجرای خود سرویس و داده واقعی انجام شود؛ این کار نباید به ساخت چارچوب تست تبدیل شود.
- در گزارش هر تسک فقط رفتار تغییرکرده، فایل‌های تغییرکرده، اثر داده‌ای و نتیجه بازبینی عملیاتی لازم ثبت شود.

### 2.3 حفاظت داده

- داده خام Grafana، تاریخچه خام، Queue و Baselineهای موجود بدون برنامه مهاجرت و نسخه پشتیبان حذف یا بازنویسی نشوند.
- هیچ پاک‌سازی، retention یا purge جدیدی روی داده صف یا تصمیم‌ها فعال نشود.
- migration دیتابیس باید قابل برگشت یا دارای نسخه پشتیبان باشد؛ تغییر schema نباید باعث از دست رفتن داده قبلی شود.
- مقدار خام و timestamp منبع immutable هستند؛ هر مقدار مشتق‌شده باید جدا و قابل ردیابی باشد.

---

## 3. قرارداد قطعی زمان و داده

### 3.1 TimeGrid منبع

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
4. برای نمونه معتبر:
   `slot_index = (hour * 60 + minute - 1) // 2`
5. روز هفته مطابق قرارداد فعلی: شنبه=۰ تا جمعه=۶.
6. Grid در Collector، Historical Preparation، Baseline Builder و Core باید یکسان باشد. Dashboard زمان را دوباره تفسیر نمی‌کند.

### 3.2 زمان نمونه با زمان Poll یکی نیست

سه مقدار مستقل:
- `source_timestamp_ms`: زمان دقیق نمونه در Grafana؛ تغییرناپذیر.
- `collected_at_utc`: زمان دریافت موفق نمونه توسط Collector.
- `source_lag_seconds`: اختلاف این دو زمان؛ معمولاً حدود ۳۰۰ ثانیه به‌علاوه تأخیر دریافت.

Scheduler باید بر اساس زمان دسترس‌پذیرشدن نمونه کار کند:
- نمونه دقیقه فرد، حدود پنج دقیقه بعد در مرز دقیقه زوج قابل مشاهده می‌شود.
- Poll روی مرز دقیقه زوج به‌علاوه تأخیر قابل تنظیم انجام شود.
- Poll، زمان HTTP یا تأخیر دریافت نباید timestamp نمونه را تغییر دهد.
- تأخیر ۳۰۰ ثانیه‌ای منبع از تأخیر درخواست و Scheduler جدا گزارش شود.

### 3.3 Freshness

حداقل وضعیت‌های لازم:
- `new/fresh`: نمونه جدید و در محدوده lag مورد انتظار.
- `duplicate/no_new_sample`: هنوز نمونه جدیدی منتشر نشده و موعد بعدی نرسیده است.
- `stale`: از زمان دسترس‌پذیری مورد انتظار به‌علاوه tolerance عبور شده و نمونه جدید نرسیده است.
- `off_grid/invalid`: timestamp یا مقدار منبع نامعتبر است.
- `transport_failure`: ارتباط یا دریافت از Grafana شکست خورده است.

نبود نمونه جدید، مقدار صفر جدید نیست. نقطه قبلی حفظ می‌شود و freshness جداگانه نمایش داده می‌شود. duplicate پیش از موعد نمونه بعدی، قطع منبع محسوب نمی‌شود.

### 3.4 RawPoint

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

## 4. برنامه اجرایی به ترتیب وابستگی

### PHASE A — تثبیت مسیر داده زنده

#### A1 — بازبینی read-only وضعیت واقعی

قبل از تغییر ساختار:
- مسیر و schema واقعی Bus را از کد و دیتابیس موجود بخوان.
- تنظیمات Collector و Core را مقایسه کن و مسیر مطلق DB و نام جدول مؤثر را مشخص کن.
- اگر داده عملیاتی و دسترسی Grafana موجود است، چند نمونه خام و زمان دریافت را فقط بخوان؛ هیچ UPDATE/DELETE انجام نده.
- اگر داده عملیاتی/اعتبار Grafana در محیط توسعه موجود نیست، این محدودیت را ثبت کن و داده یا نتیجه‌ای جعل نکن؛ قرارداد تأییدشده مالک مرجع زمان باقی می‌ماند.
- وضعیت فعلی جدول‌ها، ستون‌ها و فایل‌های داده را قبل از migration ثبت کن.

**خروجی:** گزارش کوتاه وضعیت واقعی، schema و مواردی که واقعاً مانع پیاده‌سازی هستند. این مرحله نباید به ممیزی مجدد همه مخزن تبدیل شود.

#### A2 — اصلاح Grid و زمان‌بندی Collector

فایل‌های اصلی:
- `collector/time_normalize.py`
- `collector/schedule.py`
- `collector/runner.py`
- `config/collector.json`

اقدامات:
- phase نمونه را ۶۰ ثانیه modulo ۱۲۰ ثانیه نگه دار.
- phase زمان Poll را از phase نمونه جدا کن؛ Poll در دقیقه زوج و پس از تأخیر قابل تنظیم باشد.
- هر نوع snap یا تغییر timestamp خام حذف شود.
- lag فقط از timestamp خام منبع محاسبه شود.
- `collected_at_utc` و `source_lag_seconds` در زمان واقعی دریافت ثبت شوند.
- وضعیت duplicate، stale، off-grid و transport failure از هم تفکیک شود.

**پایان این مرحله:** Collector نقطه واقعی Grafana را با timestamp و مقدار خام اصلی وارد Bus کند و تأخیر پنج‌دقیقه‌ای را فقط در freshness منعکس کند.

#### A3 — یکسان‌سازی Grid در مسیر تاریخی و Core

فایل‌های اصلی:
- `core/features.py`
- `src/prepare_historical.py`
- بخش‌های زمان در Baseline Builder
- هر helper تاریخی که odd/even یا slot را جداگانه محاسبه می‌کند

اقدامات:
- یک منطق مشترک موجود را استفاده کن؛ اگر واقعاً وجود ندارد، فقط یک helper کوچک و مشترک بساز.
- ثانیه و میلی‌ثانیه پیش از محاسبه slot اعتبارسنجی شوند.
- دقیقه زوج یا timestamp خارج از Grid وارد slot معتبر نشود.
- weekday و slot در همه مسیرها یک نتیجه داشته باشند.
- fallbackهای قدیمی که timestamp را به slot مجاور می‌برند حذف شوند.

**پایان این مرحله:** یک timestamp معتبر در Collector، Historical و Core دقیقاً به یک weekday و slot نگاشت شود.

#### A4 — سلامت Bus و تحویل به Core

فایل‌های اصلی:
- `collector/bus.py`
- `core/bus_consumer.py`
- `core/worker.py`
- تنظیمات Bus در Collector و Core

اقدامات:
- Collector و Core باید قطعاً از یک DB و جدول واحد استفاده کنند.
- مسیر مؤثر به‌صورت absolute در startup گزارش شود.
- منبع تنظیم مسیر واحد باشد؛ تنظیم تکراری و قابل‌اختلاف حذف یا صرفاً از مرجع اصلی مشتق شود.
- تحویل صف at-least-once باشد؛ پردازش تکراری با کلید پایدار Evaluation بی‌اثر شود.
- ACK صف فقط پس از ذخیره ماندگار نتیجه لازم انجام شود؛ این ACK فنی صف است و هیچ ارتباطی با تأیید انسانی ندارد.
- خطای موقت باعث باقی‌ماندن کار برای retry شود؛ خطای دائمی باید با دلیل قابل مشاهده بماند.
- retry، timeout محدود، کنترل out-of-order، جلوگیری از درج تکراری، جداسازی خطای یک سری و single-writer حفظ شوند.
- هیچ purge یا retention جدیدی به Bus اضافه نشود.

**پایان این مرحله:** نقطه از Collector به Core برسد و خطای Core باعث گم‌شدن خاموش نقطه نشود.

---

### PHASE B — تاریخچه و Baseline

#### B1 — نگهداری تاریخچه خام

فایل‌های اصلی:
- `history_collector/`
- `src/prepare_historical.py`
- `src/panel_context.py`
- مسیرهای فعلی `data/raw` و `data/historical`

اقدامات:
- دریافت تاریخی بر اساس series/panel و بازه زمانی فعلی حفظ شود.
- فایل خام Grafana immutable بماند.
- query identity/hash، بازه درخواست و زمان دریافت در metadata یا گزارش موجود ثبت شود.
- داده آماده‌سازی‌شده از خام جدا باشد.
- gap fill فقط طبق سیاست فعلی و محدود انجام شود؛ مقدار interpolated جایگزین داده خام نشود و وارد آمار Baseline نشود، مگر سیاست صریح و ثبت‌شده اجازه دهد.
- Historical Collector و مسیر فعلی فایل‌ها حفظ شوند؛ ساخت HistoricalStore یا لایه انتزاعی جدید فقط در صورت اثبات نیاز واقعی Dashboard/Core مجاز است.

**پایان این مرحله:** داده خام قابل ردیابی است و آماده‌سازی آن، منبع اصلی را تغییر نمی‌دهد.

#### B2 — یک مسیر مشترک برای Baseline دستی و خودکار

فایل‌های اصلی:
- `src/baseline.py`
- `src/baseline_creator.py`
- `main.py`
- `config/baseline.json`
- `config/baseline_creator.json`

اقدامات:
- Manual و Automatic فقط دو ورودی به یک pipeline مشترک باشند.
- ترتیب مشترک: انتخاب سری/بازه → دریافت تاریخچه → آماده‌سازی و Grid validation → کنترل کیفیت → ساخت آمار → Manifest → انتشار.
- منوهای آزمایشگاهی و ابزارهای تشخیص سریع که جزو ساخت Baseline نیستند از مسیر اصلی Creator خارج شوند؛ حذف فایل فیزیکی آن‌ها فقط بعد از بررسی وابستگی.
- min_samples به‌صورت پنهان کاهش پیدا نکند. مقدار مؤثر از تنظیمات صریح بیاید و در Manifest ثبت شود.
- مقدار پیش‌فرض فعلی `min_samples_ready=7` حفظ شود، مگر مالک مقدار دیگری را صریحاً در تنظیمات ساخت انتخاب کند.
- READY فقط وقتی مجاز است که count به min_samples مؤثر برسد.
- آمار فقط شامل فیلدهای مصرف‌شده در Rule پایه باشد: حداقل `count`، `median` و `status`. آمار اضافه فقط اگر Rule فعال واقعاً مصرفش می‌کند نگه داشته شود.
- تنظیمی که اثر واقعی ندارد از Config/UI حذف شود؛ تنظیم نمایشی و بی‌اثر باقی نماند.

#### B3 — نسخه‌بندی و انتشار امن Baseline

هر Baseline منتشرشده باید immutable باشد و Manifest حداقلی زیر را داشته باشد:
- `baseline_id`، `series_id`؛
- builder/schema version؛
- `created_at_utc`؛
- query identity/hash؛
- بازه ورودی؛
- timezone و Grid contract version؛
- effective min_samples؛
- سیاست gap/interpolation و provenance؛
- تعداد slotهای READY و INSUFFICIENT؛
- نام artifactهای لازم و SHA-256 آن‌ها.

انتشار:
1. نسخه جدید در پوشه موقت/نسخه مستقل ساخته شود.
2. Artifactهای واقعاً موردنیاز و Manifest کامل شوند.
3. سازگاری و checksumها بررسی شوند.
4. فقط پس از کامل‌شدن نسخه، active pointer به‌صورت اتمیک تغییر کند.
5. شکست ساخت، نسخه فعال قبلی را دست‌نخورده بگذارد.
6. نسخه قبلی برای rollback حفظ شود.

Parquet/CSV/Report فقط به اندازه نیاز مصرف‌کننده فعلی تولید شوند. CSV منبع تصمیم Core نیست؛ اگر فقط برای export/report لازم است، اختیاری باقی بماند. ساخت pipeline جدا برای هر فرمت ممنوع است.

#### B4 — یک منبع حقیقت Baseline

- Core فقط از BaselineStore و active version معتبر استفاده کند.
- Dashboard metadata همان نسخه فعال را از API/Core بخواند.
- CSV fallback، auto-discovery مبهم و مسیرهای legacy نباید برای تصمیم Rule استفاده شوند.
- هر Evaluation از خانواده BASELINE باید `baseline_id` همان نسخه مصرف‌شده را ثبت کند.
- اگر Manifest یا Artifact ناسازگار/غایب است، Rule نتیجه `SKIPPED` با دلیل بدهد؛ آن را `NO_MATCH` تلقی نکند.

**پایان این مرحله:** Core و Dashboard یک نسخه فعال واحد را می‌بینند و انتشار ناقص Baseline نسخه قبلی را خراب نمی‌کند.

---

### PHASE C — Rule و Evaluation در Core

#### C1 — مدل ساده Rule

فقط دو خانواده وجود دارد:

**LIVE**
- بدون نیاز به Baseline اجرا می‌شود.
- ورودی آن نقطه جاری و در صورت نیاز نقطه قبلی معتبر همان سری است.
- فقط دو نوع شرط ساده مجاز است:
  1. `value_threshold`: مقایسه مقدار جاری با threshold مطلق تنظیم‌شده؛
  2. `change_pct_from_previous`: مقایسه درصد تغییر مقدار جاری نسبت به آخرین نقطه معتبر قبلی همان سری.
- مقایسه‌گرهای مجاز برای `value_threshold`: `gt`، `gte`، `lt`، `lte` و `between`. برای تغییر نسبت به نقطه قبل، جهت و درصد حدی صریحاً در parameters ثبت شود.
- اگر نقطه قبلی موجود/معتبر نیست، یا محاسبه درصد به علت مقدار قبلی صفر تعریف‌پذیر نیست، نتیجه `SKIPPED` با reason مشخص است؛ مقدار ساختگی یا تقسیم بر صفر مجاز نیست.
- هیچ LIVE Rule با threshold پیش‌فرض اختراعی فعال نشود. Rule فقط وقتی اجرا شود که در Config صریحاً تعریف و enable شده باشد.
- پارامتر، مقایسه‌گر، series scope و enablement در Config مشخص باشند.

**BASELINE**
- فقط با Baseline فعال، معتبر و READY اجرا می‌شود.
- کلید Baseline برابر `(series_id, weekday_index, slot_index)` است؛ weekday از شنبه=۰ تا جمعه=۶ و slot فقط از timestamp معتبر Grid ساخته می‌شود.
- Rule پایه فقط از median همان slot استفاده می‌کند. برای `high_pct > 0` شرط بالا دقیقاً `actual_value > median * (1 + high_pct / 100)` است. برای `low_pct < 0` شرط پایین دقیقاً `actual_value < median * (1 + low_pct / 100)` است. مرز برابر به‌تنهایی MATCH نیست.
- مقادیر مؤثر فعلی `l1_pct.high_pct/low_pct` برای هر سری حفظ شوند؛ اگر override سری وجود ندارد، default فعلی استفاده شود. آستانه جدید اختراع یا مقدار موجود بی‌اجازه تغییر نکند.
- اگر median صفر یا غیرعددی باشد و محاسبه درصد تعریف‌پذیر نباشد، نتیجه `SKIPPED` با reason مشخص است؛ از تقسیم بر صفر یا جایگزینی median با epsilon استفاده نکن.
- یک slot فقط وقتی READY است که count مشاهدات معتبر و غیر-interpolated به effective min_samples همان نسخه برسد.
- L2 robust-z، L3 quantile، L4 IQR، رأی‌گیری چند detector، min_methods_agree، confidence و consensus از مسیر اصلی حذف شوند؛ آمار و Config آن‌ها نیز فقط پس از بررسی وابستگی Runtime کنار گذاشته شوند.

قواعد مشترک:
- هر Rule دارای `rule_id`، `name`، `family`، `type`، `enabled`، `series_ids`، `parameters` و `rule_version/config_version` باشد.
- تقدم تنظیمات: system defaults → global Rule config → series override.
- Effective Config دقیقاً همان چیزی باشد که Evaluator مصرف می‌کند و در Evaluation ثبت شود.
- Rule غیرفعال یا خارج از scope اجرا نشود و وضعیتش در صورت نیاز عملیاتی `SKIPPED` با reason باشد.
- هیچ Rule وابسته به Baseline نباید در خانواده LIVE پنهان شود.

#### C2 — Evaluation واحد

هر اجرای Rule باید یک رکورد روشن با یکی از وضعیت‌های زیر داشته باشد:
- `MATCH`: شرط برقرار است.
- `NO_MATCH`: شرط با ورودی معتبر ارزیابی شده و برقرار نیست.
- `SKIPPED`: ورودی/پیش‌نیاز لازم موجود نیست یا Rule عمداً قابل اجرا نیست؛ reason اجباری.
- `ERROR`: اجرای Rule شکست خورده؛ error code و retryability ثبت شود.

حداقل فیلدها:
- `evaluation_id`؛
- `point_id` و `series_id`؛
- `source_timestamp_ms` و `collected_at_utc`؛
- `rule_id`، `rule_family` و `rule_version`؛
- `result`؛
- `actual_value`؛
- previous value برای Ruleهای LIVE در صورت استفاده؛
- `baseline_id` و reference برای Ruleهای BASELINE؛
- threshold و effective parameters؛
- `reason_code` و `reason_text`؛
- config revision/hash؛
- `evaluated_at_utc`.

هویت یکتای منطقی:
`(point_id, rule_id, rule_version)`

رفتار:
- Dashboard فقط همین رکوردها را نمایش می‌دهد.
- `SKIPPED` هرگز `NO_MATCH` نیست. نبودن Baseline/slot، READY نبودن slot، داده off-grid/invalid، نبود previous point برای Rule وابسته و median صفر برای Rule درصدی باید reason صریح داشته باشند.
- برای هر نقطه، فقط Ruleهای enabled و داخل scope ارزیابی شوند؛ هر Rule مستقل از بقیه نتیجه خود را دارد.
- خطای موقت به‌عنوان پردازش موفق ACK نشود.
- retry مجدد یک نقطه نباید Evaluation تکراری بسازد.
- از ساخت Event Bus یا workflow پیچیده جدید برای این کار خودداری شود.

#### C3 — ذخیره‌سازی و چرخه عمر نتیجه

- Evaluation باید پیش از ACK فنی Bus به‌شکل durable ذخیره شود.
- درج Evaluation با کلید یکتا idempotent باشد تا اگر برنامه بعد از ذخیره و قبل از ACK متوقف شد، پردازش مجدد رکورد تکراری نسازد.
- اگر Alert/وضعیت فعال فعلی برای UI لازم است، آن را از Evaluationهای ماندگار Core مشتق کن؛ موتور severity، consensus، cooldown و taxonomy جدید نساز.
- `NO_MATCH` می‌تواند وضعیت فعال قبلی همان Rule/Series را ببندد.
- `SKIPPED` و `ERROR` به‌تنهایی اثبات رفع anomaly نیستند و نباید Alert قبلی را ببندند.
- ACK انسانی، دکمه تأیید و TP/FP حذف از Scope هستند. عبارت ACK در این سند فقط به معنی تأیید فنی پردازش صف است.

**پایان این مرحله:** Core برای Ruleهای فعال Evaluation قابل توضیح و idempotent تولید می‌کند و نتیجه با خطای داده/زیرساخت اشتباه نمی‌شود.

---

### PHASE D — Dashboard

فایل‌های اصلی:
- `web-dashboard/dashboard_api/`
- `web-dashboard/src/`

Dashboard فقط پنج بخش مفهومی لازم دارد؛ لازم نیست برای هر بخش route یا معماری صفحه جدید ساخته شود، اگر UI فعلی با tab/section همین نیاز را پوشش می‌دهد.

#### D1 — Live Data
نمایش:
- مقدار خام؛
- زمان نمونه؛
- زمان دریافت؛
- source lag؛
- freshness و وضعیت آخرین دریافت؛
- آخرین چرخه Collector.

#### D2 — Baseline
نمایش و مدیریت:
- سری و بازه تاریخی؛
- کیفیت و READY/INSUFFICIENT؛
- min_samples مؤثر؛
- ساخت دستی و خودکار؛
- نسخه فعال و نسخه‌های قبلی؛
- rollback.

ساخت Baseline از طریق API/Creator موجود انجام شود؛ Dashboard محاسبه‌گر جداگانه Baseline نشود.

#### D3 — Rules
- فهرست Ruleهای LIVE و BASELINE؛
- enablement، scope و parameters؛
- نمایش Effective Config؛
- تغییر فقط از مسیر API/Core معتبر، نه تغییر محلی و پنهان در Dashboard.

#### D4 — Evaluations
- MATCH / NO_MATCH / SKIPPED / ERROR؛
- actual value؛
- previous یا baseline reference؛
- threshold و reason؛
- نسخه Rule و Baseline.

#### D5 — System Status
- وضعیت Collector و آخرین دریافت؛
- Core و آخرین پردازش؛
- Bus و backlog؛
- Baseline Store و نسخه فعال؛
- SQLite و Dashboard API.

اقدامات حذف/اصلاح:
- تابع `_live_detection` و هر منطق مستقل محاسبه anomaly در Dashboard حذف شود.
- CSV یا فایل محلی Baseline برای تصمیم‌گیری حذف شود؛ صرفاً export مجاز است.
- fallback به table_latest، LIKE مبهم یا سری دیگر حذف شود.
- تبدیل مقدار نامعتبر به صفر حذف شود.
- Alert تخمینی یا anomaly محاسبه‌شده در UI کنار Evaluation واقعی نمایش داده نشود.
- Feedback/TP-FP، ACK انسانی، Webhook، Ticket، Replay و پنل‌های تکراری از منو و مسیر اصلی خارج شوند.
- `globals().update` و Service Context جدید در این فاز موضوع مستقل نیستند؛ فقط اگر مانع مستقیم اصلاح API شوند، کوچک‌ترین اصلاح لازم انجام شود.

**پایان این مرحله:** Dashboard صرفاً داده واقعی و Evaluationهای Core را نشان می‌دهد و مدیریت Baseline/Rule را از مسیر رسمی انجام می‌دهد.

---

### PHASE E — Launcher و پاک‌سازی محدود

#### E1 — سه اجرای مستقل و درست

فرمان‌های اصلی:
- Collector: `run_collector.py`
- Core: `run_core.py`
- Dashboard: `run_dashboard.py`
- Baseline Creator: `main.py`

Launcher با نام Core نباید `main.py` را اجرا کند. منو و دستورهای ابزارهای خارج از Scope از مسیر اصلی CLI کنار بروند، اما فایل فیزیکی فقط پس از بررسی وابستگی حذف شود.

#### E2 — پاک‌سازی قابلیت‌های خارج از Scope

ابتدا فقط مواردی را کنار بگذار که مستقیماً در مسیر اجرای محصول یا UI/API حضور دارند:
- feedback و tuning؛
- replay/regression/shadow؛
- profiles؛
- multi-window، priority، drift، hard و consensus؛
- notification/webhook/ticketing؛
- detectorهای موازی قدیمی و صفحات تکراری.

برای هر حذف:
1. import، caller، route، CLI، Config و ارتباط Runtime را پیدا کن.
2. اگر قابلیت به مسیر اصلی وابسته است، ابتدا وابستگی را به Rule/Evaluation ساده منتقل کن.
3. داده SQLite، فایل خام و Baseline موجود را حذف نکن.
4. کد غیرضروری را فقط وقتی هیچ وابستگی اجرایی ندارد حذف یا از entry point خارج کن.
5. هر دسته حذف در commit جدا و قابل برگشت باشد.

مواردی مثل `raw_collector/`، `Other-Data/`، اسکریپت‌های قدیمی یا ابزارهای جانبی صرفاً به‌خاطر نام/قدمت حذف نشوند؛ فقط اگر ثابت شد مسیر فعال محصول را مختل می‌کنند یا کاربر صریحاً خواست.

#### E3 — مستندات

- README ریشه و راهنمای اجرای Dashboard با فرمان‌ها و قراردادهای واقعی به‌روز شوند.
- فرض‌های phase=70، timestampهای :01:10 و Poll روی دقیقه فرد حذف شوند.
- مستندات فقط رفتار واقعاً پیاده‌سازی‌شده را ادعا کنند.
- این فایل مرجع ترتیب اجراست؛ مستندات فازها مرجع چرایی و قراردادهای معماری‌اند.

---

## 5. معیار پایان محصول (Definition of Done)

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
- [ ] سه سرویس اصلی و Baseline Creator از Launcher درست اجرا شوند.
- [ ] قابلیت‌های خارج از Scope در مسیر اصلی محصول حضور نداشته باشند.

---

## 6. ترتیب اجرایی نهایی

1. A1 — ثبت وضعیت read-only و schema واقعی.
2. A2 — Grid، Poll و سه زمان در Collector.
3. A3 — Grid مشترک در Historical و Core.
4. A4 — Bus، تحویل صف و اتصال Core.
5. B1 — حفظ تاریخچه خام و آماده‌سازی.
6. B2 — pipeline مشترک Manual/Automatic Baseline.
7. B3 و B4 — Manifest، انتشار امن و یک منبع حقیقت Baseline.
8. C1 تا C3 — Rule ساده و Evaluation ماندگار در Core.
9. D1 تا D5 — Dashboard فقط برای نمایش و مدیریت.
10. E1 تا E3 — Launcher، پاک‌سازی محدود و مستندات.
11. بررسی Definition of Done با اجرای عملی سرویس‌ها و مشاهده داده واقعی.

تسک‌های یک مرحله را با وابستگی روشن و commitهای کوچک انجام بده. مرحله بعد را با تغییرات نیمه‌کاره یا قرارداد نامشخص شروع نکن. اگر یک پیش‌نیاز بیرونی مثل دسترسی Grafana یا داده عملیاتی موجود نیست، محدودیت را دقیق ثبت کن؛ به‌جای آن تست، mock یا چارچوب جانبی نساز.

---

## 7. مواردی که صریحاً نباید به برنامه اضافه شوند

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
