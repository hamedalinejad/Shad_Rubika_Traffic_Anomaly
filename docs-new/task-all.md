# task-all.md — برنامه اجرایی نهایی و محدود به هدف محصول

**مخزن:** `hamedalinejad/Shad_Rubika_Traffic_Anomaly`  
**شاخه اجرا:** `main`  
**مرجع تصمیم:** اسناد تأییدشده `docs-new/PHASE_0_*`، `PHASE_1_SCOPE_CLEANUP.md` و `PHASE_2_BUGS_AND_FINAL_REQUIREMENTS.md`  
**هدف سند:** دستورالعمل روشن برای اصلاح کد موجود؛ نه بازنویسی از صفر و نه توسعه قابلیت‌های تازه.
**مرجع اجرا:** این فایل در تعارض‌های اجرایی، مرجع نهایی ترتیب و Scope است؛ اما قراردادهای مالک‌تأییدشده Phase 0 و نیازمندی‌های Phase 2 باید حفظ شوند. هر عبارت قدیمی در اسناد Phase 0 درباره ساخت/اجرای تست یا تغییر CI، با دستور صریح مالک و بخش ۲.۲ این سند بی‌اثر است.
**مبنای بازبینی:** شاخه `main`؛ وضعیت کد باید پیش از هر تغییر دوباره از همان شاخه خوانده شود. مواردی که در کد از قبل اعمال شده‌اند، فقط بازبینی و تکمیل شوند و دوباره‌کاری یا بازنویسی نشوند.

> این سند بر هدف محصول اولویت دارد. اگر یک کار مستقیماً برای یکی از هفت هدف لازم نیست، انجام نشود.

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

فقط یک حالت برای هر تسک فعال باشد. پس از علامت «تکمیل شده»، فایل‌های تغییرکرده و نتیجه بازبینی عملیاتی کوتاه در گزارش تسک ثبت شود.

### PHASE A — تثبیت مسیر داده زنده

#### A1 — بازبینی read-only وضعیت واقعی

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

قبل از تغییر ساختار:
- مسیر و schema واقعی Bus را از کد و دیتابیس موجود بخوان.
- تنظیمات Collector و Core را مقایسه کن و مسیر مطلق DB و نام جدول مؤثر را مشخص کن.
- اگر داده عملیاتی و دسترسی Grafana موجود است، چند نمونه خام و زمان دریافت را فقط بخوان؛ هیچ UPDATE/DELETE انجام نده.
- اگر داده عملیاتی/اعتبار Grafana در محیط توسعه موجود نیست، این محدودیت را ثبت کن و داده یا نتیجه‌ای جعل نکن؛ قرارداد تأییدشده مالک مرجع زمان باقی می‌ماند.
- وضعیت فعلی جدول‌ها، ستون‌ها، تعداد/بازه رکوردهای Queue، فایل‌های خام تاریخی و تمام نسخه‌های Baseline را قبل از migration ثبت کن.
- اسناد Phase 0 هنوز سه مدرک عملیاتی را باز اعلام کرده‌اند: export خام Grafana با timestamp و timezone، inventory فقط‌خواندنی SQLite عملیاتی، و inventory فقط‌خواندنی Baselineها و گزارش‌هایشان. پیش از هر تغییر مخرب/مهاجرتی در Grid، schema داده، Baseline یا Queue، این شواهد باید ثبت شوند. نبود دسترسی مجوز حدس‌زدن یا جایگزین‌کردن داده نیست؛ کار وابسته متوقف و مانع دقیق گزارش شود.
- Grid و Poll در `collector/time_normalize.py`، `collector/schedule.py` و `config/collector.json` در وضعیت فعلی main قبلاً به phase=60 و availability روی دقیقه زوج تغییر کرده‌اند. این‌ها را از نو پیاده‌سازی نکن؛ فقط انطباقشان با قرارداد و نبود snap را بازبینی کن.

**خروجی:** گزارش کوتاه وضعیت واقعی، schema و مواردی که واقعاً مانع پیاده‌سازی هستند. این مرحله نباید به ممیزی مجدد همه مخزن تبدیل شود.

#### A2 — تثبیت و تکمیل Grid و زمان‌بندی Collector

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل‌های اصلی:
- `collector/time_normalize.py`
- `collector/schedule.py`
- `collector/runner.py`
- `config/collector.json`

اقدامات:
- phase نمونه را ۶۰ ثانیه modulo ۱۲۰ ثانیه نگه دار؛ این اصلاح در کد فعلی Collector اعمال شده و نباید دوباره‌کاری شود.
- phase زمان Poll را از phase نمونه جدا کن؛ Poll در دقیقه زوج و پس از تأخیر قابل تنظیم باشد؛ تنظیم فعلی سری SHAD برابر ۲۲ ثانیه است و بدون شواهد عملیاتی تغییر نکند.
- هر نوع snap یا تغییر timestamp خام حذف شود؛ timestamp خارج از Grid باید طبق رفتار فعلی صریحاً `off_grid` ثبت و از Bus رد شود، نه اینکه اصلاح یا جابه‌جا شود.
- lag فقط از timestamp خام منبع محاسبه شود.
- `collected_at_utc` و `source_lag_seconds` در زمان واقعی دریافت ثبت شوند.
- وضعیت duplicate، stale، off-grid و transport failure از هم تفکیک شود.

**پایان این مرحله:** Collector نقطه واقعی Grafana را با timestamp و مقدار خام اصلی وارد Bus کند و تأخیر پنج‌دقیقه‌ای را فقط در freshness منعکس کند.

#### A3 — یکسان‌سازی Grid در مسیر تاریخی و Core

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل‌های اصلی:
- `core/features.py`
- `src/prepare_historical.py`
- بخش‌های زمان در Baseline Builder
- هر helper تاریخی که odd/even یا slot را جداگانه محاسبه می‌کند

اقدامات:
- یک منطق مشترک موجود را استفاده کن؛ اگر واقعاً وجود ندارد، فقط یک helper کوچک و مشترک بساز.
- ثانیه و میلی‌ثانیه پیش از محاسبه slot اعتبارسنجی شوند؛ `core/features.py` فعلی صرفاً slot را محاسبه می‌کند و Grid را اعتبارسنجی نمی‌کند، بنابراین Core نباید timestamp زوج/خارج از Grid را بی‌صدا به slot معتبر تبدیل کند.
- `src/prepare_historical.py` نباید phase غالب داده را به‌عنوان Grid معتبر کشف و timestampها را بر اساس آن جابه‌جا کند. Grid تاریخی همان قرارداد ثابت مالک است؛ داده خارج از آن باید رد/علامت‌گذاری شود و خام تغییر نکند.
- دقیقه زوج یا timestamp خارج از Grid وارد slot معتبر نشود.
- weekday و slot در همه مسیرها یک نتیجه داشته باشند.
- fallbackهای قدیمی که timestamp را به slot مجاور می‌برند حذف شوند.

**پایان این مرحله:** یک timestamp معتبر در Collector، Historical و Core دقیقاً به یک weekday و slot نگاشت شود.

#### A4 — سلامت Bus و تحویل به Core

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل‌های اصلی:
- `collector/bus.py`
- `core/bus_consumer.py`
- `core/worker.py`
- تنظیمات Bus در Collector و Core

اقدامات:
- Collector و Core باید قطعاً از یک DB و جدول واحد برای هر سری استفاده کنند؛ مسیر و table واقعی باید برای هر `series_id` یکسان باشد.
- مرجع canonical سری‌ها، فهرست `series[]` در `config/collector.json` باشد: `series_id`، `bus_table`، endpoint و شناسه/مسیر Query از همان‌جا خوانده شوند. `config/core.json` فقط تنظیمات Rule و نگاشت لازم Baseline را نگه دارد؛ تاریخچه و Dashboard نباید تعریف مستقل و متناقضی از همان سری بسازند.
- مسیر مؤثر به‌صورت absolute در startup گزارش شود.
- مسیر SQLite از `config/collector.json -> bus.sqlite_path` مرجع واحد باشد؛ Core نباید با مسیر مستقل در `config/core.json` به DB دیگری متصل شود. هر mismatch باید startup را ناموفق/نا‌آماده کند، نه اینکه سرویس ظاهراً سالم ادامه دهد.
- اعتبارسنجی نام جدول SQLite در Collector و Core باید دقیقاً یکسان باشد؛ از helper موجود استفاده کن یا کوچک‌ترین helper مشترک بساز.
- تحویل صف at-least-once باشد؛ پردازش تکراری با کلید پایدار Evaluation بی‌اثر شود.
- هویت نقطه را فقط `id` افزایشی SQLite ندان؛ چون ID در جدول‌های جداگانه می‌تواند تکراری باشد. هویت منطقی نقطه باید از زوج `(series_id, source_timestamp_ms)` ساخته شود و در تمام Storeها یکسان بماند. اگر `point_id` نگهداری می‌شود، باید همین زوج را به‌شکل deterministic و بدون وابستگی به ترتیب درج نمایندگی کند.
- کلید فعلی Bus یعنی `(series_id, timestamp_ms)` حفظ معنای source timestamp را داشته باشد. اگر همان سری و timestamp دوباره با همان مقدار رسید، duplicate بی‌اثر است؛ اگر مقدار متفاوت رسید، first-write-wins فعلی را بی‌صدا overwrite نکن، conflict را با مقدار قبلی/جدید و query identity ثبت کن و آن را برای تصمیم‌گیری پنهان نکن. سیاست اصلاح رسمی نمونه فقط با شواهد منبع و تصمیم صریح قابل تغییر است.
- ACK صف فقط پس از ذخیره ماندگار تمام خروجی‌های الزامی Ruleهای آن نقطه، state لازم و completion marker انجام شود؛ این ACK فنی صف است و هیچ ارتباطی با تأیید انسانی ندارد.
- خطای موقت باعث باقی‌ماندن کار برای retry شود؛ خطای دائمی پس از سقف تلاش صریح و موجود باید در ledger پایدار quarantine شود و دلیل/تعداد تلاش/شناسه نقطه را نگه دارد.
- اگر چند Rule برای یک نقطه وجود دارد، نتیجه‌های durable و موفق قبلی در retry دوباره ساخته نشوند؛ فقط Ruleهای فاقد نتیجه نهایی یا نتیجه‌های retryable دوباره پردازش شوند. یک ERROR موقت نباید با موفقیت Ruleهای دیگر پنهان شود.
- retry، timeout محدود، کنترل out-of-order، جلوگیری از درج تکراری، جداسازی خطای یک سری و single-writer حفظ شوند.
- هیچ purge یا retention جدیدی به Bus اضافه نشود.

**قرارداد RawPoint و مهاجرت schema:** جدول فعلی Bus فقط `timestamp_ms`, `value`, `source`, `collected_at_utc` را نگه می‌دارد و `TrafficPoint` فعلی `value` را با `int()` تبدیل می‌کند. قرارداد نهایی باید `source_timestamp_ms` دقیق، `value_raw` بدون truncation/rounding، `collected_at_utc` به‌صورت UTC timezone-aware، `source_lag_seconds`، `query_identity`/`query_hash`، `grid_status` و `schema_version` را حفظ کند. اگر منبع مقدار صحیح می‌دهد، همان integer ذخیره شود؛ اگر مقدار اعشاری می‌دهد، تبدیل `int()` که بخش اعشاری را حذف می‌کند ممنوع است. migration باید ستون‌های قدیمی را با mapping صریح نگه دارد و رکوردهای قبلی را حذف یا بازنویسی نکند.

**پایان این مرحله:** نقطه از Collector به Core برسد و خطای Core باعث گم‌شدن خاموش نقطه نشود.

---

### PHASE B — تاریخچه و Baseline

#### B1 — نگهداری تاریخچه خام

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فایل‌های اصلی:
- `history_collector/`
- `src/prepare_historical.py`
- `src/panel_context.py`
- مسیرهای فعلی `data/raw` و `data/historical`

اقدامات:
- دریافت تاریخی بر اساس series/panel و بازه زمانی فعلی حفظ شود.
- فایل خام Grafana immutable بماند.
- query identity/hash، بازه درخواست و زمان دریافت در metadata یا گزارش موجود ثبت شود.
- آماده‌سازی تاریخی حق ندارد timestamp یا value خام را اصلاح کند. duplicate با مقدار یکسان قابل collapse در خروجی مشتق‌شده است؛ duplicate timestamp با مقدار متفاوت باید conflict گزارش شود، نه اینکه با `keep=last` بی‌صدا یکی انتخاب شود.
- phase discovery و `fix_time_anomalies` فقط می‌توانند برای گزارش تشخیصی استفاده شوند؛ حق ندارند Grid ثابت مالک را با phase غالب فایل جایگزین کنند یا timestampها را snap کنند.
- داده آماده‌سازی‌شده از خام جدا باشد.
- gap fill فقط طبق سیاست فعلی و محدود انجام شود؛ مقدار interpolated جایگزین داده خام نشود و وارد آمار Baseline نشود، مگر سیاست صریح و ثبت‌شده اجازه دهد.
- Historical Collector و مسیر فعلی فایل‌ها حفظ شوند؛ ساخت HistoricalStore یا لایه انتزاعی جدید فقط در صورت اثبات نیاز واقعی Dashboard/Core مجاز است.

**پایان این مرحله:** داده خام قابل ردیابی است و آماده‌سازی آن، منبع اصلی را تغییر نمی‌دهد.

#### B2 — یک مسیر مشترک برای Baseline دستی و خودکار

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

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
- min_samples به‌صورت پنهان یا تطبیقی کاهش پیدا نکند. در `src/baseline_creator.py` فعلی مسیر adaptive min_samples وجود دارد و باید حذف شود؛ تاریخچه کوتاه باید به READY کمتر/INSUFFICIENT و گزارش دقیق منجر شود، نه کاهش خودکار حداقل.
- مقدار پیش‌فرض فعلی `min_samples_ready=7` حفظ شود. تغییر آن فقط با تنظیم صریح و ثبت مقدار مؤثر در Manifest همان نسخه مجاز است.
- READY فقط وقتی مجاز است که count به min_samples مؤثر برسد.
- آمار فقط شامل فیلدهای مصرف‌شده در Rule پایه باشد: حداقل `count`، `median` و `status`. آمار اضافه فقط اگر Rule فعال واقعاً مصرفش می‌کند نگه داشته شود.
- تنظیمی که اثر واقعی ندارد از Config/UI حذف شود؛ تنظیم نمایشی و بی‌اثر باقی نماند.

#### B3 — نسخه‌بندی و انتشار امن Baseline

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

هر Baseline منتشرشده باید immutable باشد و Manifest حداقلی زیر را داشته باشد:
- `baseline_id`، `series_id`؛
- builder/schema version؛
- `created_at_utc`؛
- query identity/hash؛
- بازه ورودی؛
- timezone و Grid contract version؛
- effective min_samples؛
- سیاست gap/interpolation و provenance؛
- روش محاسبه آمار و `percentile_method`؛ سیاست `round_to_integer` و سایر تنظیمات مؤثر `value_policy`؛
- hash ورودی خام/آماده‌سازی‌شده و نسخه Grid contract؛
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

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- Core فقط از BaselineStore و active version معتبر استفاده کند.
- `min_samples_ready` باید از Manifest همان Baseline فعال خوانده شود؛ global/import-time constant یا fallback مستقل در Core نباید نسخه‌ای را READY اعلام کند برخلاف مقدار مؤثر ثبت‌شده در همان Baseline.
- active pointer فقط یک مرجع کوچک و صریح برای هر سری باشد؛ Core نباید با scan همه پوشه‌ها یا auto-discovery مبهم نسخه فعال را حدس بزند.
- Dashboard metadata همان نسخه فعال را از API/Core بخواند.
- CSV fallback، auto-discovery مبهم و مسیرهای legacy نباید برای تصمیم Rule استفاده شوند.
- هر Evaluation از خانواده BASELINE باید `baseline_id` همان نسخه مصرف‌شده را ثبت کند.
- اگر Manifest یا Artifact ناسازگار/غایب است، Rule نتیجه `SKIPPED` با دلیل بدهد؛ آن را `NO_MATCH` تلقی نکند.

**پایان این مرحله:** Core و Dashboard یک نسخه فعال واحد را می‌بینند و انتشار ناقص Baseline نسخه قبلی را خراب نمی‌کند.

---

### PHASE C — Rule و Evaluation در Core

#### C1 — مدل ساده Rule

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فقط دو خانواده وجود دارد:

**LIVE**
- بدون نیاز به Baseline اجرا می‌شود.
- ورودی آن نقطه جاری و در صورت نیاز نقطه قبلی معتبر همان سری است.
- فقط دو نوع شرط ساده مجاز است:
  1. `value_threshold`: مقایسه مقدار جاری با threshold مطلق تنظیم‌شده؛
  2. `change_pct_from_previous`: مقایسه درصد تغییر مقدار جاری نسبت به آخرین نقطه معتبر قبلی همان سری.
- مقایسه‌گرهای مجاز برای `value_threshold`: `gt`، `gte`، `lt`، `lte` و `between`. برای تغییر نسبت به نقطه قبل، جهت و درصد حدی صریحاً در parameters ثبت شود.
- فرمول تغییر درصد `((current_value - previous_value) / abs(previous_value)) * 100` است؛ previous باید از همان `series_id` و از آخرین نقطه معتبر قدیمی‌تر باشد. فاصله مجاز مقایسه باید از تنظیم موجود سری خوانده شود.
- اگر previous وجود ندارد، خارج از فاصله مجاز است، یا مقدار قبلی صفر/نزدیک صفر است، رفتار باید مطابق تنظیم صریح zero-transition موجود باشد؛ در غیر این صورت `SKIPPED` ثبت شود، نه عدد ساختگی. `between` به‌صورت inclusive تعریف شود؛ `gt/gte/lt/lte` دقیقاً مطابق نام comparator عمل کنند.
- پارامتر، مقایسه‌گر، series scope و enablement در Config مشخص باشند.

**BASELINE**
- فقط با Baseline فعال، معتبر و READY اجرا می‌شود.
- کلید Baseline برابر `(series_id, weekday_index, slot_index)` است؛ weekday از شنبه=۰ تا جمعه=۶ و slot فقط از timestamp معتبر Grid ساخته می‌شود.
- Rule پایه فقط از median همان slot استفاده می‌کند. فرمول درصد انحراف مطابق منطق فعلی L1 باشد: `deviation_pct = (actual_value - median) / abs(median) * 100`. اگر median صفر یا ورودی غیرعددی/غیرمتناهی باشد، `SKIPPED` با reason مشخص ثبت شود.
- مرزها برای حفظ رفتار فعلی inclusive هستند: بالا با `deviation_pct >= high_pct` و پایین با `deviation_pct <= low_pct`، مگر تغییر رفتار به‌صورت مستقل و صریح تصویب شود. برای ترافیک نامنفی، این فرمول با مقایسه نسبت به median معادل است، اما مرز برابر نباید در مستندات خلاف کد تعریف شود.
- مقادیر مؤثر فعلی `l1_pct.high_pct/low_pct` برای هر سری حفظ شوند؛ اگر override سری وجود ندارد، default فعلی استفاده شود. آستانه جدید اختراع یا مقدار موجود بی‌اجازه تغییر نکند.
- اگر median صفر یا غیرعددی باشد و محاسبه درصد تعریف‌پذیر نباشد، نتیجه `SKIPPED` با reason مشخص است؛ از تقسیم بر صفر یا جایگزینی median با epsilon استفاده نکن.
- یک slot فقط وقتی READY است که count مشاهدات معتبر و غیر-interpolated به effective min_samples همان نسخه برسد.
- L2 robust-z، L3 quantile، L4 IQR، رأی‌گیری چند detector، min_methods_agree، confidence و consensus از مسیر اصلی حذف شوند؛ آمار و Config آن‌ها نیز فقط پس از بررسی وابستگی Runtime کنار گذاشته شوند.

قواعد مشترک:
- هر Rule دارای `rule_id`، `name`، `family`، `type`، `enabled`، `series_ids`، `parameters` و `rule_version/config_version` باشد.
- هر تغییر مؤثر در semantics یا parameters باید `rule_version` را افزایش دهد؛ صرف تغییر hash فایل config بدون تغییر version نباید باعث شود Evaluation قدیمی با تنظیم جدید هم‌هویت تلقی شود.
- تقدم تنظیمات: system defaults → global Rule config → series override.
- Effective Config دقیقاً همان چیزی باشد که Evaluator مصرف می‌کند و در Evaluation ثبت شود.
- Rule غیرفعال یا خارج از scope اجرا نشود و وضعیتش در صورت نیاز عملیاتی `SKIPPED` با reason باشد.
- هیچ Rule وابسته به Baseline نباید در خانواده LIVE پنهان شود.

#### C2 — Evaluation واحد

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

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
- هر Rule فعال برای هر نقطه دقیقاً یک نتیجه نهایی یا یک وضعیت retryable روشن دارد. ACK فقط وقتی مجاز است که همه Ruleهای الزامی به نتیجه durable رسیده باشند؛ نتیجه‌های اختیاری غیرفعال/خارج از scope در شمارش required قرار نمی‌گیرند.
- اگر Storeهای فعلی Evaluation/Detection، Alert و state در SQLiteهای جدا هستند، ترتیب commit و recovery باید صریح باشد: ابتدا رکوردهای idempotent و completion/state snapshot پایدار شوند، سپس ACK Bus؛ crash بین هر دو مرحله نباید باعث duplicate یا از دست‌رفتن transition شود. تراکنش اتمیک بین دو فایل SQLite فرض نشود.
- برای هر نقطه، فقط Ruleهای enabled و داخل scope ارزیابی شوند؛ هر Rule مستقل از بقیه نتیجه خود را دارد.
- خطای موقت به‌عنوان پردازش موفق ACK نشود.
- retry مجدد یک نقطه نباید Evaluation تکراری بسازد.
- از ساخت Event Bus یا workflow پیچیده جدید برای این کار خودداری شود.

#### C3 — ذخیره‌سازی و چرخه عمر نتیجه

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- Evaluation باید پیش از ACK فنی Bus به‌شکل durable ذخیره شود.
- درج Evaluation با کلید یکتا idempotent باشد تا اگر برنامه بعد از ذخیره و قبل از ACK متوقف شد، پردازش مجدد رکورد تکراری نسازد.
- اگر Alert/وضعیت فعال فعلی برای UI لازم است، آن را از Evaluationهای ماندگار Core مشتق کن؛ موتور severity، consensus، cooldown و taxonomy جدید نساز.
- `NO_MATCH` می‌تواند وضعیت فعال قبلی همان Rule/Series را ببندد؛ فقط اگر همان Rule/Series با ورودی معتبر ارزیابی شده باشد.
- `SKIPPED` و `ERROR` به‌تنهایی اثبات رفع anomaly نیستند و نباید Alert قبلی را ببندند.
- رفتار فعلی `core/ops_monitor.py` را کورکورانه حذف نکن. پیش از ساده‌سازی، `point_change`/SPIKE، `flatline`/FLAT و `missing_data`/MISSING را از نظر فعال‌بودن در config و مصرف UI/API ثبت کن. point-change باید در صورت انتقال، در خانواده LIVE با همان فرمول، حد مقایسه، zero-transition و پارامترهای موجود نمایندگی شود؛ flatline و missing-data باید به‌ترتیب به Rule LIVE یا System Status/Freshness نگاشت شوند. تا وقتی رفتار فعال معادل در مقصد ثبت نشده، حذف یا خاموش‌کردن آن مجاز نیست. این بند مجوز افزودن threshold، severity، cooldown یا موتور جدید نیست.
- ACK انسانی، دکمه تأیید و TP/FP حذف از Scope هستند. عبارت ACK در این سند فقط به معنی تأیید فنی پردازش صف است.

**پایان این مرحله:** Core برای Ruleهای فعال Evaluation قابل توضیح و idempotent تولید می‌کند و نتیجه با خطای داده/زیرساخت اشتباه نمی‌شود.

---

### PHASE D — Dashboard

فایل‌های اصلی:
- `web-dashboard/dashboard_api/`
- `web-dashboard/src/`

Dashboard فقط پنج بخش مفهومی لازم دارد؛ لازم نیست برای هر بخش route یا معماری صفحه جدید ساخته شود، اگر UI فعلی با tab/section همین نیاز را پوشش می‌دهد.

#### D1 — Live Data

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

نمایش:
- مقدار خام؛
- زمان نمونه؛
- زمان دریافت؛
- source lag؛
- freshness و وضعیت آخرین دریافت؛
- آخرین چرخه Collector.

#### D2 — Baseline

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

نمایش و مدیریت:
- سری و بازه تاریخی؛
- کیفیت و READY/INSUFFICIENT؛
- min_samples مؤثر؛
- ساخت دستی و خودکار؛
- نسخه فعال و نسخه‌های قبلی؛
- rollback.

ساخت Baseline از طریق API/Creator موجود انجام شود؛ Dashboard محاسبه‌گر جداگانه Baseline نشود.

#### D3 — Rules

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- فهرست Ruleهای LIVE و BASELINE؛
- enablement، scope و parameters؛
- نمایش Effective Config؛
- تغییر فقط از مسیر API/Core معتبر، نه تغییر محلی و پنهان در Dashboard.

#### D4 — Evaluations

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- MATCH / NO_MATCH / SKIPPED / ERROR؛
- actual value؛
- previous یا baseline reference؛
- threshold و reason؛
- نسخه Rule و Baseline.

#### D5 — System Status

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- وضعیت Collector و آخرین دریافت؛
- Core و آخرین پردازش؛
- Bus و backlog؛
- Baseline Store و نسخه فعال؛
- SQLite و Dashboard API.

اقدامات حذف/اصلاح:
- تابع `_live_detection` و هر منطق مستقل محاسبه anomaly در Dashboard حذف شود.
- CSV یا فایل محلی Baseline برای تصمیم‌گیری حذف شود؛ صرفاً export مجاز است.
- fallback به table_latest، LIKE مبهم یا سری دیگر حذف شود؛ فقط تطبیق exact با `series_id` معتبر باشد و نبود سری باید empty/unavailable برگردد، نه داده سری دیگر.
- تبدیل مقدار نامعتبر به صفر حذف شود.
- Alert تخمینی یا anomaly محاسبه‌شده در UI کنار Evaluation واقعی نمایش داده نشود.
- Feedback/TP-FP، ACK انسانی، Webhook، Ticket، Replay و پنل‌های تکراری از منو و مسیر اصلی خارج شوند.
- `globals().update` و Service Context جدید در این فاز موضوع مستقل نیستند؛ فقط اگر مانع مستقیم اصلاح API شوند، کوچک‌ترین اصلاح لازم انجام شود.

**پایان این مرحله:** Dashboard صرفاً داده واقعی و Evaluationهای Core را نشان می‌دهد و مدیریت Baseline/Rule را از مسیر رسمی انجام می‌دهد.

---

### PHASE E — Launcher و پاک‌سازی محدود

#### E1 — سه اجرای مستقل و درست

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

فرمان‌های اصلی:
- Collector: `run_collector.py`
- Core: `run_core.py loop` (بدون آرگومان، `run_core.py` فقط status اجرا می‌کند و سرویس پیوسته را راه نمی‌اندازد).
- Dashboard: `run_dashboard.py`
- Baseline Creator: `main.py`
- اصلاح launcher موجود `scripts/run_core.bat` الزامی است؛ در وضعیت فعلی این فایل `main.py` را اجرا می‌کند و باید به `run_core.py loop` متصل شود.

Launcher با نام Core نباید `main.py` را اجرا کند. منو و دستورهای ابزارهای خارج از Scope از مسیر اصلی CLI کنار بروند، اما فایل فیزیکی فقط پس از بررسی وابستگی حذف شود.

#### E2 — پاک‌سازی قابلیت‌های خارج از Scope

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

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

- `core/ops_monitor.py` و رفتارهای فعال SPIKE/FLAT/MISSING تا زمان انتقال و ثبت معادل رفتاری در Ruleهای LIVE یا System Status/Freshness، خارج از حذف فیزیکی هستند.

#### E3 — مستندات

**وضعیت:** ☐ انجام نشده ☐ تکمیل شده ☐ نیازمند تکمیل و بررسی مجدد

- README ریشه و راهنمای اجرای Dashboard با فرمان‌ها و قراردادهای واقعی به‌روز شوند.
- فرض‌های phase=70، timestampهای :01:10 و Poll روی دقیقه فرد حذف شوند.
- مستندات فقط رفتار واقعاً پیاده‌سازی‌شده را ادعا کنند.
- این فایل مرجع ترتیب اجراست؛ مستندات فازها مرجع چرایی و قراردادهای معماری‌اند.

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
