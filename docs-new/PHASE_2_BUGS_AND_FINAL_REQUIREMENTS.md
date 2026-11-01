# فاز دو — باگ‌ها، اصلاحات و نیازمندی‌های نهایی Core/Dashboard

**وضعیت:** سند نیازمندی و قرارداد اجرایی هدف؛ آماده استفاده به‌عنوان مرجع پیاده‌سازی.  
**مبنای وضعیت موجود:** ممیزی نهایی Phase 0 و Scope مصوب Phase 1.  
**اصل:** اصلاح رفتار موجود و بازگرداندن پروژه به هدف اصلی؛ نه افزودن قابلیت‌های جدید و پیچیده.  
**برنامه اجرایی:** `task-all.md`

> **قانون تعارض:** در صورت تعارض جزئیات اجرایی (فرمول Rule، مرز MATCH، فرمان launcher، ترتیب تسک‌ها، schema و …) بین این سند و `task-all.md`، **`task-all.md` مرجع نهایی است.**

## بخش اول — باگ‌ها و ریسک‌های اولویت‌دار

### P0-01 — قرارداد زمان نمونه با کد موجود ناسازگار است

**شواهد کد فعلی (در زمان ممیزی)**
- `collector/time_normalize.py`: `DEFAULT_PHASE_SEC = 70` (بعداً به ۶۰ اصلاح شد).
- `config/collector.json`: `time_grid.phase_sec = 70` (بعداً اصلاح شد).
- تست/مستندات قدیمی Grid را :01:10، :03:10 فرض کرده‌اند.
- Core و Historical در ساخت Slot ثانیه و فاز را به‌طور کامل اعتبارسنجی نمی‌کنند.

**قرارداد صحیح**
- نمونه‌ها هر ۱۲۰ ثانیه یک‌بار در دقیقه فرد و ثانیه صفر هستند.
- برچسب‌های واقعی: :01:00، :03:00، :05:00، :07:00 و ...
- فاز Epoch معادل ۶۰ ثانیه modulo ۱۲۰ ثانیه است (با تبدیل timezone-aware).
- timestamp خام منبع نباید Snap یا shift شود.
- نمونه خارج از Grid باید صریحاً نامعتبر/خارج از Grid شناخته شود؛ نه اینکه بی‌صدا به Slot مجاور منتقل شود.

**اثر**
Snap به نزدیک‌ترین نقطه فاز ۷۰ثانیه‌ای می‌تواند تا ۶۰ ثانیه زمان هویت نقطه را جابه‌جا کند و در نتیجه freshness و Slot تاریخی را تغییر دهد. نادیده گرفتن ثانیه نیز داده خارج از Grid را به یک Slot معتبر منتسب می‌کند.

**نیازمندی**
یک GridContract واحد شامل timezone، interval، phase، precision و policy نقاط خارج از Grid تعریف شود. Collector، Historical Preparation، Baseline Builder، Core و Dashboard باید از همان قرارداد پیروی کنند. اصلاح Grid/Poll در Collector روی main اعمال شده؛ دوباره‌کاری نشود.

### P0-02 — زمان Poll با زمان نمونه اشتباه گرفته شده است

نمونه :07:00 حدود ساعت :12 قابل مشاهده می‌شود. بنابراین:
- sample phase روی دقیقه فرد است؛
- availability boundary روی دقیقه زوج است؛
- Poll باید پس از مرز دسترسی دقیقه زوج و با تأخیر قابل تنظیم اجرا شود؛
- تأخیر چندثانیه‌ای دریافت مجاز است؛
- Poll یا HTTP delay نباید timestamp نمونه را تغییر دهد.

Scheduler باید از source cadence و publication lag زمان مورد انتظار دسترسی را محاسبه کند.

### P0-03 — زمان منبع، زمان دریافت و freshness در یک مقدار ادغام شده‌اند

Point contract باید این موارد را مستقل نگه دارد:
- `source_timestamp_ms`: timestamp دقیق Grafana؛
- `collected_at_utc`: زمان واقعی دریافت؛
- `source_lag_seconds`: اختلاف این دو؛
- `request_duration_ms`: زمان درخواست/استخراج، در صورت نیاز عملیاتی.

تأخیر ساختاری ۳۰۰ ثانیه از زمان نمونه کم نمی‌شود. تأخیر اضافه چندثانیه‌ای Collector جداگانه قابل مشاهده است. مقدار خام و timestamp خام منبع باید قابل ردیابی باقی بمانند.

### P0-04 — Dashboard مرجع مستقل Detection دارد

`web-dashboard/dashboard_api/shad_rubika.py` تابع `_live_detection` دارد و مسیر CSV fallback جداگانه‌ای برای Baseline استفاده می‌کند.

**نیازمندی**
- تمام تصمیم‌های Rule فقط در Core اجرا شوند.
- Dashboard فقط Evaluationهای ذخیره‌شده را بخواند.
- CSV صرفاً خروجی/آرشیو باشد، نه منبع دوم تصمیم.
- اگر Evaluation وجود ندارد، Dashboard باید نبود Evaluation را نشان دهد؛ نه اینکه محاسبه جایگزین انجام دهد.

### P0-05 — Baseline دو منبع حقیقت دارد

Core از BaselineStore و Dashboard از مسیر CSV/fallback استفاده می‌کند. این موضوع امکان اختلاف نسخه را ایجاد می‌کند.

**نیازمندی**
یک Baseline Repository/Store با نسخه فعال مشخص وجود داشته باشد. Core و Dashboard فقط metadata/داده همان نسخه را بخوانند. نسخه Baseline در هر Evaluation ثبت شود.

### P0-06 — READY و min_samples در Creator و Core اختلاف دارند

Creator می‌تواند min_samples مؤثر را تغییر دهد، اما Core ممکن است حداقل سراسری دیگری اعمال کند.

**نیازمندی**
- min_samples مؤثر در Manifest همان Baseline ثبت شود.
- Core همان مقدار را بخواند.
- READY با count ناکافی پذیرفته نشود.
- کاهش آستانه فقط وقتی مجاز است که صریحاً در تنظیمات ساخت و Manifest منعکس شده باشد.
- هیچ fallback پنهان به Global Constant وجود نداشته باشد.
- مسیر adaptive min_samples در Creator باید حذف شود.

### P0-07 — انتشار چندفایلی Baseline مجموعه‌ای اتمیک نیست

CSV، Parquet و Report جداگانه جایگزین می‌شوند.

**نیازمندی**
- ساخت در مسیر موقت/نسخه جدید؛
- تولید Manifest و checksum برای تمام Artifactها؛
- بررسی کامل سازگاری نسخه؛
- تغییر active pointer فقط پس از آماده بودن همه Artifactها؛
- حفظ نسخه قبلی در صورت شکست؛
- امکان بازگشت به نسخه قبلی.

### P0-08 — خطای Rule ممکن است با نتیجه موفق پردازش اشتباه شود

قرارداد هر Rule باید دقیقاً یکی از این وضعیت‌ها را برگرداند:
- MATCH
- NO_MATCH
- SKIPPED
- ERROR

SKIPPED به معنی NO_MATCH نیست. ERROR نیز نباید بی‌صدا موفقیت محسوب شود. خطای Rule ضروری باید وضعیت پردازش مشخص و قابل بازیابی داشته باشد.

## بخش دوم — باگ‌ها و اصلاحات اولویت P1/P2

### P1-01 — Registry سری‌ها چندمرجعی است

اطلاعات سری در collector.json، core.json، history config، panel_map و Query JSON تکرار می‌شود.

**نیازمندی:** Canonical Series Registry با شناسه پایدار؛ مرجع canonical فهرست `series[]` در `config/collector.json` است. `config/core.json` فقط تنظیمات Rule و نگاشت Baseline را نگه دارد.

### P1-02 — Bus path دو بار تعریف شده است

مسیر SQLite در Collector و Core جداگانه تنظیم می‌شود. اختلاف مسیر می‌تواند باعث شود Collector بنویسد و Core از DB دیگری بخواند.

**نیازمندی:** مسیر SQLite از `config/collector.json -> bus.sqlite_path` مرجع واحد باشد. هر mismatch باید startup را ناموفق/ناآماده کند.

### P1-03 — Historical Dashboard ساختار پوشه پنل را کامل دنبال نمی‌کند

Creator داده را در پوشه‌های per-panel می‌نویسد اما مسیر خواندن Dashboard ممکن است به فایل‌های سطح بالا یا legacy fallback برسد.

**نیازمندی:** دسترسی با series_id و Registry/Store؛ حذف fallback مبهم.

### P1-04 — تنظیمات آماری Baseline ممکن است بی‌اثر باشند

برخی گزینه‌ها خوانده می‌شوند اما محاسبه با مقدار ثابت انجام می‌شود.

**نیازمندی:** هر گزینه قابل تنظیم باید واقعاً اعمال شود؛ در غیر این صورت از Config و UI حذف شود. مقدار مؤثر در Manifest قابل مشاهده باشد. آمار فقط فیلدهای مصرف‌شده در Rule پایه (حداقل count، median، status).

### P1-05 — Service binding مبتنی بر globals

استفاده از `globals().update` مرز وابستگی روشن ایجاد نمی‌کند.

**نیازمندی:** فقط اگر مانع مستقیم اصلاح API شود، کوچک‌ترین اصلاح لازم انجام شود. ساخت Service Context جدید بدون نیاز اثبات‌شده ممنوع است.

### P1-06 — تبدیل داده نامعتبر به صفر

هر تبدیل ناموفق نباید به 0.0 تبدیل شود. صفر واقعی، مقدار نامعتبر و مقدار غایب سه وضعیت متفاوت‌اند.

**نیازمندی:** حفظ وضعیت invalid/missing؛ مقدار صفر تنها وقتی نمایش داده شود که واقعاً از منبع آمده باشد.

### P1-07 — قرارداد revision برای timestamp تکراری روشن نیست

Unique key فعلی `(series_id, timestamp_ms)` است و درج مجدد با مقدار متفاوت first-write-wins می‌شود.

**نیازمندی:** اگر همان سری و timestamp دوباره با همان مقدار رسید، duplicate بی‌اثر است؛ اگر مقدار متفاوت رسید، conflict را با مقدار قبلی/جدید ثبت کن و بی‌صدا overwrite نکن. هویت منطقی نقطه: `(series_id, source_timestamp_ms)`.

### P1-08 — Queue و History نقش هم‌پوشان دارند

Bus هم صف و هم نگهداری نقطه‌های زنده را انجام می‌دهد.

**نیازمندی:** retention یا purge بدون Archive قابل بازیابی ممنوع؛ Queue و History باید قرارداد روشن داشته باشند.

### P1-09 — Launcher Core اشتباه است

`scripts/run_core.bat` در وضعیت ممیزی‌شده `main.py` را اجرا می‌کند، در حالی که `main.py` ابزار Baseline Creator است.

**نیازمندی:** launcher Core باید `run_core.py loop` را اجرا کند (بدون آرگومان، `run_core.py` فقط status است). سه سرویس اصلی فرمان روشن و مستقل داشته باشند:
- Collector: `run_collector.py`
- Core: `run_core.py loop`
- Dashboard: `run_dashboard.py`
- Baseline Creator: `main.py`

### P2-01 — اعتبارسنجی نام جدول SQLite دو قرارداد دارد

Collector و Core الگوهای متفاوتی برای identifier دارند.

**نیازمندی:** اعتبارسنجی مشترک و یکسان (بدون ساخت لایه جدید غیرضروری).

## بخش سوم — قرارداد معماری نهایی

### ۱. معماری هدف

```
Grafana Live
   -> Live Collector
   -> Raw Point Bus
   -> Core Worker
      -> LIVE Rules
      -> BASELINE Rules + Active Baseline
      -> Evaluation Store
   -> Dashboard API
   -> Dashboard UI

Grafana Historical
   -> Historical Collector
   -> Raw Historical Store
   -> Preparation
   -> Manual / Automatic Baseline Builder
   -> Versioned Baseline Store
   -> Core
```

### ۱.۱ مرز مسئولیت

- **Collector:** دریافت، استخراج، حفظ مقدار و timestamp خام، زمان دریافت، freshness و انتشار نقطه.
- **Historical Collector:** دریافت تاریخچه خام و Metadata.
- **Preparation:** Grid validation، پاک‌سازی محدود و provenance.
- **Baseline Builder:** ساخت نسخه Baseline، Manifest و گزارش کیفیت.
- **Core:** اجرای Ruleهای فعال و ثبت Evaluation.
- **Dashboard API/UI:** خواندن داده و نتیجه Core، مدیریت تنظیمات و Baseline؛ بدون Detection مستقل.

### ۲. قرارداد Rule

دو خانواده مجزا:

**LIVE**
- بر اساس نقطه جاری و در صورت نیاز نقطه قبلی همان سری؛
- مستقل از Baseline؛
- دو نوع شرط: `value_threshold` و `change_pct_from_previous`؛
- دارای type، پارامتر، scope و enablement صریح.

**BASELINE**
- متکی به Baseline فعال و معتبر؛
- مقایسه با weekday/slot متناظر در Asia/Tehran؛
- فقط در صورت READY بودن Slot قابل ارزیابی؛
- فقط از `median` همان slot استفاده می‌کند؛
- فرمول مطابق منطق فعلی L1:
  `deviation_pct = (actual_value - median) / abs(median) * 100`
- مرزها **inclusive** برای حفظ رفتار فعلی:
  - بالا: `deviation_pct >= high_pct`
  - پایین: `deviation_pct <= low_pct`
- اگر median صفر یا غیرعددی باشد → `SKIPPED` با reason (بدون epsilon).

هر Rule شامل:
- rule_id
- name
- family
- type
- enabled
- scope
- series_ids
- parameters
- config_version / rule_version

ترتیب تقدم تنظیمات:
1. System defaults
2. Global Rule config
3. Series-specific override

Effective Config باید قابل مشاهده باشد. لایه Legacy پنهان یا override نامشخص مجاز نیست.

### ۳. قرارداد Evaluation

هر ارزیابی برای Rule باید یک نتیجه روشن داشته باشد:
- MATCH: شرط برقرار است.
- NO_MATCH: شرط ارزیابی شده و برقرار نیست.
- SKIPPED: به علت مشخص، قابل ارزیابی نبوده یا عمداً اجرا نشده است.
- ERROR: اجرای Rule با خطا مواجه شده است.

فیلدهای اصلی:
- evaluation_id
- point_id
- series_id
- source_timestamp_ms
- collected_at_utc
- rule_id / rule_family / rule_version
- result
- actual_value
- previous_value در LIVE
- baseline_id و baseline reference در BASELINE
- threshold و effective parameters
- reason_code / reason_text
- config_revision
- evaluated_at_utc

هویت منطقی Evaluation بر اساس `(point_id, rule_id, rule_version)` است. Dashboard همین رکورد را نمایش می‌دهد و آن را بازتولید نمی‌کند.

### ۴. قرارداد Baseline

کلید گروه‌بندی:
- series_id
- weekday_index
- slot_index

زمان‌بندی:
- timezone: Asia/Tehran
- interval: 120 seconds
- source labels: odd minute, second zero
- phase: 60 seconds modulo 120 seconds در epoch جاری
- weekday mapping: شنبه=0 تا جمعه=6، مطابق قرارداد فعلی پروژه

آمار پایه فقط شامل موارد مصرف‌شده توسط Ruleها باشد: count، median و status. آمار اضافه فقط اگر Rule فعال واقعاً مصرفش می‌کند نگه داشته شود.

### ۴.۱ Manifest الزامی

- baseline_id و series_id
- builder/schema version
- created_at_utc
- source/query identity و hash
- بازه ورودی
- timezone و Grid contract version
- effective min_samples
- gap/interpolation/provenance policy
- آمار و تعداد READY/INSUFFICIENT
- artifact paths و SHA-256 checksums

### ۴.۲ انتشار نسخه

نسخه جدید ابتدا جداگانه ساخته می‌شود. فقط پس از کامل شدن Artifactها و Manifest، active pointer تغییر می‌کند. شکست ساخت نباید نسخه فعال قبلی را خراب کند.

### ۵. قرارداد داده زنده

برای هر نقطه:
- series_id
- source_timestamp_ms خام
- value_raw
- source/query identity
- collected_at_utc
- source_lag_seconds
- grid/data-quality status
- schema version

هویت منطقی نقطه: `(series_id, source_timestamp_ms)`.  
هیچ unit conversion یا normalization بدون شناخت واحد منبع مجاز نیست. timestamp خام با lag پنج‌دقیقه‌ای تغییر نمی‌کند. نقاط خارج از Grid نباید بی‌صدا Snap شوند.

### ۶. نیازمندی Dashboard

**Live Data**  
مقدار خام، زمان نمونه، زمان دریافت، source lag، freshness و آخرین چرخه Collector.

**Baseline**  
فهرست نسخه‌ها، بازه تاریخچه، کیفیت، min_samples مؤثر، ساخت Manual/Automatic، نسخه فعال و rollback.

**Rules**  
فهرست LIVE/BASELINE، enablement، scope، parameters و effective config.

**Evaluations**  
نتیجه MATCH/NO_MATCH/SKIPPED/ERROR، مقدار واقعی، مرجع، threshold، reason و نسخه Rule/Baseline.

**System Status**  
وضعیت Collector، Core، صف، Baseline Store، SQLite و Dashboard API.

## بخش چهارم — ترتیب اجرای اصلاحات

از ترتیب اجرایی `task-all.md` پیروی شود. خلاصه:

1. اصلاح قرارداد Grid و جداسازی sample phase از availability phase.
2. جداسازی timestamp منبع، زمان دریافت و source lag.
3. اصلاح Core و Historical Slot contract برای Grid یکسان.
4. تثبیت Series Registry و Bus path.
5. اصلاح Baseline readiness و Manifest.
6. انتشار immutable و اتمیک Baseline.
7. تعریف Rule/Evaluation schema واحد.
8. اصلاح semantics خطا و پردازش صف.
9. حذف Detection مستقل Dashboard و CSV decision fallback.
10. ساده‌سازی API و Dashboard به پنج صفحه هدف.
11. پاک‌سازی قابلیت‌های خارج از Scope پس از بررسی وابستگی.
12. اصلاح launcherها و اسناد عملیاتی.

## بخش پنجم — موارد خارج از Scope

- ML، Prediction و Confidence scoring؛
- TP/FP/Expected/Unknown و Feedback؛
- ACK و تأیید انسانی؛
- Ticketing و Webhook؛
- Replay، Regression و Shadow؛
- Profile classification و Auto-tuning؛
- Multi-window و Priority framework مستقل؛
- چند موتور موازی با consensus پیچیده؛
- صفحات و گزارش‌های تکراری؛
- **ساخت یا اجرای هرگونه تست خودکار و CI**.

## Definition of Done معماری هدف

- Collector زمان نمونه واقعی را بدون جابه‌جایی حفظ کند.
- تأخیر پنج‌دقیقه‌ای Grafana فقط در freshness منعکس شود.
- Poll در زمان دسترسی مورد انتظار انجام شود، نه بر اساس فاز نمونه.
- Core تنها مرجع اجرای Rule باشد.
- LIVE و BASELINE مستقل و قابل تنظیم باشند.
- هر Evaluation دلیل و نسخه تنظیمات/Baseline را ثبت کند.
- Baseline یک نسخه فعال و Manifest معتبر داشته باشد.
- Dashboard فقط داده و Evaluation واقعی Core را نمایش دهد.
- داده خام، Queue و Baseline بدون مهاجرت و حفاظت حذف نشوند.
- هیچ قابلیت خارج از Scope به هسته پایه بازنگردد.
- فرمان Core برای اجرای پیوسته: `run_core.py loop`.
