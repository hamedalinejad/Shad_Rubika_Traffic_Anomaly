# ممیزی عمیق Formula V3 — وضعیت کد، مغایرت‌ها و کارهای باقی‌مانده

> شاخه بررسی‌شده: `new-baseline-3`  
> سند مرجع: `docs-new/BASELINE_V3_STEPWISE_ROADMAP.md`  
> تاریخ ممیزی: 2026-11-28  
> نوع بررسی: Static Code Audit و تطبیق قراردادها؛ بدون اجرای تست، Build یا تغییر محیط عملیاتی.

---

## 1. خلاصه مدیریتی

هسته محاسباتی Formula V3 در شاخه وجود دارد و مسیر محاسبه Baseline قدیمی در `BaselineBuilder.compute_baseline()` فراخوانی نمی‌شود. محاسبات Base، Sigma، Residual، Level، Expected، Z و کوانتایل‌های کالیبراسیون در `src/baseline_v3_model.py` پیاده‌سازی شده‌اند. Artifact آفلاین مستقل تولید می‌شود و مسیر Shadow نیز از طریق API و داشبورد، بدون انتشار Active Baseline در Core، خروجی را نمایش می‌دهد.

با این حال، **وجود کد معادل پذیرش الگوریتم یا آمادگی عملیاتی نیست**. در وضعیت فعلی چند مانع مهم وجود دارد:

1. مسیر Live Shadow cadence سری را کنترل نمی‌کند و سه Series پنج‌دقیقه‌ای Registry را با Grid دو‌دقیقه‌ای وارد محاسبه می‌کند.
2. READY فقط وجود حداقل یک مرجع و یک نمونه Level را کافی می‌داند؛ حداقل تعداد مرجع فصلی و حداقل تعداد نمونه Level تعریف یا اعمال نشده است.
3. رفتار داده نامعتبر بین Offline و Live یکسان نیست؛ Live مقادیر `y <= -1` را بی‌صدا حذف می‌کند، در حالی که موتور اصلی آن‌ها را خطای ورودی می‌داند.
4. مسیر Shadow در هر refresh هزینه خواندن/هش‌کردن تاریخچه را دارد؛ Cache فعلی از خواندن کامل داده جلوگیری نمی‌کند و در ورود نمونه جدید، fingerprint به‌علت تغییر بازه درخواست عوض می‌شود.
5. اعتبارسنجی SHA-256 در مسیر Artifact اجباری نیست؛ نبود Hash باعث رد Artifact نمی‌شود.
6. پارامترهای اصلی فرمول به‌جز تعداد هفته و شعاع مرجع، دقیقاً به قرارداد Roadmap قفل نشده‌اند.
7. فایل تست موجود هم با قواعد صریح پروژه تعارض دارد و هم یک انتظار ناسازگار با سیاست «آخرین مشاهده معتبر در هر Slot» دارد.
8. مراحل Build، پذیرش روی سرور، بررسی داده واقعی، Benchmark و Go/No-Go هنوز شواهد اجرایی ندارند.

**نتیجه:** Formula V3 از نظر پیاده‌سازی محاسبات پایه پیشرفت قابل توجهی دارد؛ اما تا رفع موارد P1 و تکمیل پذیرش داده واقعی، نباید به‌عنوان Baseline عملیاتی یا مبنای Alert/تصمیم Core معرفی شود.

---

## 2. دامنه و روش ممیزی

فایل‌ها و مسیرهای اصلی بررسی‌شده:

- `docs-new/BASELINE_V3_STEPWISE_ROADMAP.md`
- `PROJECT_RULES.md`
- `config/baseline.json`
- `config/baseline_creator.json`
- `config/collector.json`
- `src/baseline_v3_model.py`
- `src/baseline.py`
- `src/baseline_worker.py`
- `src/prepare_historical.py`
- `web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py`
- `web-dashboard/dashboard_api/baseline_builder.py`
- `web-dashboard/server.py`
- `web-dashboard/src/api/client.ts`
- `web-dashboard/src/DCNDashboardPage.tsx`
- `web-dashboard/src/BaselineStudioPage.tsx`
- `tests/test_formula_v3_live_shadow.py`

### محدودیت شواهد

این ممیزی بر مبنای محتوای فعلی شاخه و بررسی ایستا انجام شده است. موارد زیر **اجرا یا تأیید نشده‌اند**:

- اجرای تست‌ها؛
- Build فرانت‌اند؛
- اجرای Import/Syntax در Python محیط سرور؛
- اجرای API روی Bus واقعی؛
- اجرای Baseline روی History واقعی؛
- مقایسه نمودارها و شاخص‌های خروجی با داده واقعی؛
- Benchmark CPU، RAM، زمان پاسخ و هم‌زمانی؛
- بررسی رفتار واقعی Windows/AV/قفل فایل در محیط مقصد.

با توجه به قواعد پروژه درباره ممنوعیت ساخت و اجرای Test Suite، هیچ تستی در این ممیزی اجرا نشده است. بنابراین مواردی که درباره تست گفته می‌شود، نتیجه تحلیل ایستای کد است، نه خروجی اجرای تست.

---

## 3. وضعیت واقعی Formula V3

### 3.1 فرمول و تنظیمات فعلی

تنظیمات فعلی `config/baseline.json`:

| پارامتر | مقدار فعلی |
|---|---:|
| Grid | 120 ثانیه |
| Grid phase | 60,000 ms |
| History weeks | 6 |
| Radius | ±3 Slot |
| حداکثر Reference | 42 |
| Sigma floor | 0.07 |
| Level window | 24 ساعت |
| Level exclusion | 2 ساعت |
| Calibration | 14 روز |
| حداقل Calibration coverage | 95% |
| حداقل نمونه Calibration | 9,576 از 10,080 |
| Default history window | 84 روز |
| Minimum history window | 60 روز |
| Reference workers | 5 |
| Reference chunk rows | 50,000 |
| Preview only | true |

فرمول اصلی در فضای `log1p` محاسبه می‌شود و ستون‌های Expected و باندها در Artifact به مقیاس خام برمی‌گردند.

### 3.2 مسیر Offline

مسیر اصلی:

`BaselineWorker → BaselineBuilder.load_historical() → apply_window() → compute_baseline() → build_formula_v3_walk_forward() → save()`

نکات تأییدشده:

- `compute_baseline()` موتور `build_formula_v3_walk_forward` را فراخوانی می‌کند.
- در این مسیر، محاسبه Baseline با الگوریتم قدیمی انجام نمی‌شود.
- Artifact و گزارش مستقل تولید می‌شوند.
- مسیر بررسی‌شده Active Baseline یا Active Pointer را منتشر نمی‌کند.
- `preview_only=true` است و فعال‌سازی عملیاتی انجام نمی‌شود.

### 3.3 مسیر Live Shadow

مسیر اصلی:

`DCNDashboardPage → fetchFormulaV3ShadowCurves() → POST /api/baselines/builder/shadow-curves → _shadow_curves_payload() → build_live_formula_v3_shadow()`

نکات تأییدشده:

- خروجی Rolling Live و Frozen Test از Active Baseline جداست.
- UI برای نمودار Rolling فقط نقاط `READY` را به‌عنوان Expected و باند رسم می‌کند.
- Frozen Test با وضعیت `FROZEN_TEST` جدا شده و در UI به‌صراحت Test Only معرفی می‌شود.
- محاسبه شاخص‌های اعتبارسنجی به تطبیق timestamp واقعی و مدل متکی است.
- مسیر Shadow یک Cache مشتق‌شده مستقل می‌نویسد؛ بنابراین «Read-only» به معنی عدم تغییر Core/Collector/Active Pointer است، نه عدم نوشتن هیچ فایلی.

---

## 4. یافته‌های مهم و مغایرت‌ها

شدت‌ها:
- **P1 — مانع پذیرش:** قبل از هرگونه اتکا به خروجی باید رفع شود.
- **P2 — مهم:** برای صحت، پایداری یا مقیاس‌پذیری باید پیش از گسترش عملیاتی تعیین تکلیف شود.
- **P3 — بهبود:** پاک‌سازی یا شفاف‌سازی کم‌ریسک.

### F-01 — عدم کنترل Cadence در Live Shadow

**شدت: P1**

در مسیر Baseline Studio، انتخاب History با شرط `source_interval_seconds == 120` کنترل می‌شود و Series پنج‌دقیقه‌ای رد می‌شود. اما در `build_live_formula_v3_shadow()`، پس از خواندن Registry، کنترل متناظر برای cadence دیده نمی‌شود. تابع `_normalise_observations()` همه Timestampها را به Slot دو‌دقیقه‌ای نگاشت می‌کند.

Registry فعلی:

- 162 Series فعال؛
- 159 Series با cadence برابر 120 ثانیه؛
- 3 Series با cadence برابر 300 ثانیه:
  - `MCI_BDC_EDGE_SESSIONS_INT`
  - `MCI_BDC_EDGE_SESSIONS_WAN`
  - `MCI_BDC_EDGE_SESSIONS_GSM`

این سه Series در مسیر Offline به‌درستی برای Formula V3 رد می‌شوند، اما مسیر Live Shadow همان کنترل را ندارد.

با cadence پنج‌دقیقه‌ای، تعداد نمونه مورد انتظار 14 روز حدود 4,032 است؛ در حالی که شرط فعلی Calibration برای Grid دو‌دقیقه‌ای 9,576 نمونه است. بنابراین این Seriesها نمی‌توانند شرط Calibration دو‌دقیقه‌ای را به‌صورت معتبر تأمین کنند و ممکن است به‌جای خطای روشن cadence، وضعیت Warm-up یا خروجی نامعتبر دریافت کنند.

**اصلاح لازم:**

1. cadence از Registry در Live Shadow خوانده شود.
2. هر cadence غیر از 120 ثانیه پیش از خواندن/محاسبه داده با وضعیت صریح `unsupported_cadence` رد شود.
3. این کنترل در API و موتور Live هر دو برقرار باشد؛ صرفاً به UI متکی نباشد.
4. در پاسخ API مقدار cadence و دلیل ردشدن ثبت شود.
5. تا زمان طراحی Formula cadence-aware، این سه Series از محاسبات V3 خارج بمانند.

### F-02 — نبود حداقل تعداد Reference و Level برای READY

**شدت: P1**

در `src/baseline_v3_model.py`:

- `reference_count` محاسبه و ذخیره می‌شود.
- `level_sample_count` محاسبه و ذخیره می‌شود.
- اما وضعیت `READY` فقط بررسی می‌کند که Base/Sigma و Level مقدار finite داشته باشند و تعداد نمونه Calibration به حداقل برسد.

به بیان دقیق‌تر:

- وجود حتی یک Reference برای finite شدن Base/Sigma کافی است.
- وجود حتی یک Residual پاک در پنجره Level می‌تواند Level finite تولید کند.
- `rolling(..., min_periods=1)` این رفتار را ممکن می‌کند.
- در شرط نهایی READY، حداقل `reference_count` یا `level_sample_count` بررسی نمی‌شود.

در نتیجه ممکن است یک نقطه با Reference بسیار کم یا Level متکی به تعداد بسیار اندک نمونه، پس از تکمیل Calibration، READY شود.

این موضوع با هدف استفاده از شش هفته سابقه و پنجره مقاوم Level سازگار نیست، مگر اینکه صریحاً تصمیم گرفته شود یک نمونه هم کفایت می‌کند؛ چنین تصمیمی در Roadmap ثبت نشده است.

**اصلاح لازم:**

1. حداقل تعداد Reference تعریف شود.
2. علاوه بر تعداد کل، پوشش هفته‌ای Reference مشخص شود؛ برای مثال مشخص شود آیا یک هفته با هفت نمونه می‌تواند جایگزین شش هفته شود یا خیر.
3. حداقل تعداد نمونه Level در پنجره 24 ساعته تعریف شود.
4. وضعیت‌های جداگانه مانند `INSUFFICIENT_REFERENCE` و `INSUFFICIENT_LEVEL` با دلیل و count حفظ شوند.
5. معیارهای جدید در Metadata و گزارش Artifact ثبت شوند.

عدد آستانه نباید بدون بررسی داده واقعی حدس زده شود؛ ابتدا باید توزیع Reference و Level در Seriesهای نماینده گزارش شود و سپس مقدار مصوب شود.

### F-03 — رفتار ناسازگار Offline و Live برای مقادیر خارج از دامنه Log1p

**شدت: P1**

قرارداد فرمول می‌گوید دامنه معتبر Log1p برابر `y > -1` است.

در موتور اصلی `build_formula_v3_walk_forward()`، وجود مقدار `y <= -1` باعث رد ورودی می‌شود.

اما در `_normalise_observations()` مسیر Live، مقادیر `value <= -1` بی‌صدا حذف می‌شوند و محاسبه با بقیه داده ادامه می‌یابد. شمارش و دلیل حذف این مقادیر نیز در Diagnostics خروجی ثبت نمی‌شود.

نتیجه: یک Series می‌تواند در Offline به علت مقدار نامعتبر رد شود، اما در Live با حذف پنهانی همان ردیف‌ها ادامه یابد.

**اصلاح لازم:**

- سیاست دامنه داده در هر دو مسیر یکسان شود.
- اگر وجود حتی یک مقدار خارج از دامنه باید Series را غیر READY کند، Live باید همان رفتار را اجرا کند.
- اگر حذف ردیف نامعتبر مجاز است، تعداد، درصد، بازه زمانی و علت حذف باید در Diagnostics ثبت و آستانه مجاز آن تعریف شود.
- سیاست مقادیر منفی برای هر Series در قرارداد per-series مشخص شود.

**ابهام مستنداتی مرتبط:** بخش فرمول می‌گوید `-1 < y < 0` از نظر Log1p معتبر است، اما معیار توقف Roadmap عبارت «Series دارای مقدار منفی» را به کار می‌برد. برای داده‌های ترافیک، احتمالاً سیاست دامنه باید نامنفی باشد؛ ولی این تصمیم باید صریح و per-series باشد، نه اینکه از دامنه ریاضی Log1p استنباط شود.

### F-04 — Cache فعلی مانع خواندن کامل تاریخچه در هر Refresh نمی‌شود

**شدت: P1**

در UI، داشبورد هر 30 ثانیه refresh می‌شود و برای هر Series، 180 timestamp آخر را به Shadow API می‌فرستد.

در Live engine:

1. برای ساخت fingerprint، داده Bus در بازه تاریخی خوانده می‌شود.
2. fingerprint از محتوا و محدوده زمانی درخواست ساخته می‌شود.
3. Cache پس از این مرحله بررسی می‌شود.

بنابراین حتی در Cache Hit نیز برای تشخیص یکسان بودن داده، خواندن و پردازش تاریخچه و ساخت digest لازم است.

علاوه بر آن، fingerprint شامل `lower_ms` و `upper_ms` است. UI با ورود نمونه جدید، پنجره 180 نقطه‌ای را جلو می‌برد؛ در نتیجه محدوده درخواست عوض می‌شود و Cache در اولین نمونه جدید invalidate می‌شود. با cadence دو دقیقه‌ای، محاسبه سنگین ممکن است با هر نمونه جدید دوباره انجام شود.

مشکل دیگر این است که `_shadow_curves_payload()` ابتدا `build_live_formula_v3_shadow()` را اجرا می‌کند و بعد Artifact ذخیره‌شده را جست‌وجو می‌کند. بنابراین حتی وقتی Artifact ذخیره‌شده تمام timestampهای درخواستی را پوشش می‌دهد، محاسبه کامل Live پیش از انتخاب Artifact انجام شده است.

همچنین `_resolve_formula_artifact()` در صورت وجود SHA، فایل CSV را برای محاسبه Hash کامل می‌خواند؛ Cache ردیف‌های آخر، این خواندن را حذف نمی‌کند.

**اصلاح لازم:**

1. انتخاب Artifact و تعیین نقاط مورد نیاز پیش از اجرای محاسبه کامل Live انجام شود.
2. اگر Artifact تمام نقاط درخواست‌شده را با READY پوشش می‌دهد، محاسبه Rolling کامل غیرضروری اجرا نشود؛ فقط داده لازم برای Frozen Test یا ادامه Live خوانده شود.
3. Cache به نسخه داده/Revision پایدار متکی باشد، نه بازه لغزان درخواست.
4. به‌روزرسانی Live به‌صورت incremental طراحی شود؛ با حفظ تاریخچه لازم برای 6 هفته، Level و 14 روز Calibration.
5. Hash فایل immutable با کلید Manifest SHA و metadata فایل Cache شود تا در هر refresh دوباره کل CSV خوانده نشود.
6. زمان Bus query، تعداد ردیف خوانده‌شده، زمان Hash، زمان مدل، Cache Hit/Miss و تعداد Series در پاسخ Diagnostics ثبت شود.
7. درخواست‌های هم‌زمان یکسان در API به‌صورت single-flight ادغام شوند.

### F-05 — احتمال صف‌شدن درخواست‌های Shadow در Refreshهای 30 ثانیه‌ای

**شدت: P1**

در `DCNDashboardPage.tsx`، refresh هر 30 ثانیه اجرا می‌شود. `requestSequence` فقط مانع اعمال پاسخ قدیمی روی UI می‌شود؛ درخواست قبلی را Abort نمی‌کند.

در Live engine نیز Lock سراسری، محاسبات Shadow را در سطح فرآیند سریالی می‌کند.

اگر یک درخواست بیش از 30 ثانیه طول بکشد:

- refresh بعدی می‌تواند آغاز شود؛
- درخواست قبلی همچنان در سرور ادامه دارد؛
- درخواست‌های بعدی پشت Lock منتظر می‌مانند؛
- UI پاسخ قدیمی را دور می‌اندازد، ولی هزینه سرور قبلاً مصرف شده است.

**اصلاح لازم:**

- جلوگیری از شروع refresh جدید در صورت فعال بودن درخواست قبلی، یا استفاده از AbortController واقعی؛
- single-flight در سرور برای درخواست‌های هم‌پوشان؛
- timeout و back-pressure؛
- محدودیت زمان و تعداد Series در هر محاسبه؛
- ثبت latency و تعداد درخواست‌های منتظر Lock.

### F-06 — SHA-256 در مسیر Artifact اجباری نیست

**شدت: P1**

در `_resolve_formula_artifact()`، اگر `baseline_artifact_sha256` موجود باشد، Hash فایل بررسی می‌شود؛ اما اگر فیلد خالی باشد، فایل صرفاً با وجود، اندازه و مسیر معتبر پذیرفته می‌شود.

در `_historical_artifact_rows()` نیز نبود Hash الزاماً باعث رد Artifact نمی‌شود.

Worker فعلی Hash تولید می‌کند، بنابراین این مشکل لزوماً در Artifactهای جدید سالم رخ نمی‌دهد؛ اما مسیر مصرف Artifact fail-open است و Manifest ناقص را می‌پذیرد.

**اصلاح لازم:**

- Hash معتبر و 64 کاراکتری برای هر Artifact الزامی شود.
- نبود Hash، Hash نامعتبر یا عدم تطابق باید Artifact را رد کند.
- در صورت استفاده از Sidecar، هویت Series، Panel، نوع Artifact و SHA آن اجباری بررسی شود.
- خطای Integrity باید در API به‌صورت وضعیت مشخص برگردد، نه اینکه به‌صورت پنهان به مدل دیگری fallback شود.

### F-07 — پارامترهای فرمول به قرارداد دقیق Roadmap قفل نشده‌اند

**شدت: P2**

در مدل، `history_weeks=6` و `window_radius_slots=3` دقیقاً enforce می‌شوند؛ اما مقادیر زیر صرفاً از نظر مثبت بودن یا بازه عددی اعتبارسنجی می‌شوند:

- `sigma_floor`
- `level_window_hours`
- `level_exclusion_hours`
- `calibration_days`
- `minimum_calibration_coverage_ratio`

مقادیر فعلی Config با Roadmap سازگارند: 0.07، 24 ساعت، 2 ساعت، 14 روز و 0.95. اما تغییر تصادفی یا تنظیم نادرست Config می‌تواند فرمول اجرایی را از قرارداد مرجع خارج کند، بدون اینکه خطای صریح نسخه فرمول رخ دهد.

**اصلاح لازم:**

- پارامترهای غیرقابل مذاکره V3 ثابت و enforce شوند؛ یا
- هر پروفایل پارامتری با شناسه نسخه مستقل، ثبت در Artifact و تأیید صریح تعریف شود.

تغییر مقدار نباید بدون تغییر نسخه فرمول یا ثبت پروفایل در Metadata امکان‌پذیر باشد.

### F-08 — تبدیل Timestamp ورودی API می‌تواند مقدار اعشاری را بی‌صدا قطع کند

**شدت: P2**

در `_shadow_curves_payload()` مقدار timestamp با `int(raw)` تبدیل می‌شود. این کار ورودی اعشاری مانند `123456.9` را به `123456` تبدیل می‌کند.

Timestamp باید عدد صحیح میلی‌ثانیه باشد؛ تبدیل اعشاری با truncation می‌تواند نقطه را به Slot دیگری منتقل کند.

**اصلاح لازم:**

- ورودی فقط عدد صحیح امن یا رشته عدد صحیح پذیرفته شود.
- مقدار float فقط در صورتی پذیرفته شود که finite و دقیقاً integral باشد.
- مقادیر اعشاری، NaN، Infinity، Boolean و خارج از محدوده رد شوند.
- API تعداد timestampهای ردشده و علت را گزارش کند.

### F-09 — Provenance نامشخص در فایل‌های Historical قدیمی

**شدت: P2**

در `BaselineBuilder.load_historical()`، اگر ستون `point_source` وجود نداشته باشد، مقدار `unknown` به ردیف‌ها داده می‌شود و این ردیف‌ها در محاسبه باقی می‌مانند.

همچنین وضعیت‌های `unknown` و `repaired` نگه داشته می‌شوند؛ فقط `interpolated` و `conflict` حذف می‌شوند.

در مسیر جدید Raw History، این موضوع تا حد زیادی کنترل شده است: داده‌های observed و conflict مشخص می‌شوند و ردیف‌های interpolation با برچسب `interpolated` از ورودی Formula V3 حذف می‌شوند. `fix_time_anomalies()` نیز Timestamp خام را تغییر نمی‌دهد و فقط Slot مشتق‌شده می‌سازد.

اما برای فایل‌های قدیمی فاقد provenance، مشخص نیست یک ردیف unknown واقعاً observed است یا قبلاً interpolate/repaired شده است.

**اصلاح لازم:**

- در پذیرش V3، provenance ورودی الزامی شود یا برای فایل‌های قدیمی یک سیاست مهاجرت صریح تعریف شود.
- تعداد observed، repaired، unknown، interpolated و conflict در Artifact ثبت شود.
- اگر provenance موجود نیست، نتیجه با هشدار قابل مشاهده یا وضعیت غیر READY مشخص شود؛ نه اینکه بدون تمایز وارد مدل شود.

### F-10 — وضعیت Shadow در سطح Series فقط بر اساس وجود یک READY تعیین می‌شود

**شدت: P2**

در Live engine و API، وضعیت `shadow_ready` با وجود حداقل یک نقطه READY در نقاط درخواست‌شده تعیین می‌شود.

در نتیجه یک Series با 1 نقطه READY از 180 نقطه می‌تواند در سطح Series `shadow_ready` گزارش شود.

خود نمودار فقط نقاط READY را رسم می‌کند و Validation Metrics نیز نقاط READY را فیلتر می‌کند؛ بنابراین نمودار به‌طور کامل نقاط warm-up را به‌عنوان Expected رسم نمی‌کند. مشکل در معنای وضعیت کلی و شاخص‌های مدیریتی است.

**اصلاح لازم:**

در پاسخ API این مقادیر جداگانه ارائه شوند:

- تعداد timestamp درخواست‌شده؛
- تعداد timestamp تطبیق‌یافته؛
- تعداد READY؛
- تعداد Calibration warm-up؛
- تعداد insufficient reference؛
- تعداد insufficient level؛
- نسبت READY در پنجره درخواستی.

وضعیت Series باید بر اساس یک قرارداد روشن مانند READY کامل، READY جزئی یا WARMUP تعیین شود.

### F-11 — سیاست Calibration فقط تعداد کل نمونه را می‌سنجد

**شدت: P2**

شرط 9,576 از 10,080 نمونه به‌درستی پیاده شده است؛ اما توزیع زمانی نمونه‌ها بررسی نمی‌شود.

برای مثال، تعداد کل ممکن است به 95% برسد، در حالی که بخش قابل توجهی از فقدان داده در یک بازه زمانی پیوسته متمرکز شده باشد.

**اصلاح پیشنهادی:**

- علاوه بر count، حداکثر gap مجاز در Calibration بررسی شود.
- پوشش روزانه یا بلوک‌های زمانی مستقل گزارش شود.
- تصمیم نهایی درباره gate جدید پس از بررسی داده واقعی گرفته شود؛ شرط 95% فعلی بدون شواهد نباید کاهش یابد.

### F-12 — Test Suite با قواعد پروژه و قرارداد Slot تعارض دارد

**شدت: P1 — انطباق پروژه**

فایل `tests/test_formula_v3_live_shadow.py` در شاخه وجود دارد؛ در حالی که `PROJECT_RULES.md` ایجاد یا اجرای Test Suite، Mock، Fixture و Harness را ممنوع کرده و حذف زیرساخت تست موجود را نیز مطالبه می‌کند.

علاوه بر آن، تست `test_conflicting_and_interpolated_observations_are_not_filled` دو Timestamp متفاوت `180001` و `180002` را که به یک Slot نگاشت می‌شوند، به‌عنوان Conflict تلقی می‌کند و انتظار حذف هر دو را دارد.

اما سیاست پیاده‌سازی‌شده در `_normalise_observations()` و قرارداد Historical پروژه، بعد از حذف ردیف‌های واقعاً conflict/interpolated، آخرین مشاهده معتبر در هر Slot را نگه می‌دارد. دو Timestamp متفاوت که فقط به یک Slot نگاشت می‌شوند، الزاماً conflict در Timestamp خام نیستند.

پس انتظار این تست با سیاست فعلی «latest valid observation per slot» سازگار نیست.

**اقدام لازم:**

- طبق قواعد پروژه، فایل تست و هر زیرساخت تست مرتبط باید تعیین تکلیف و از شاخه حذف شود.
- سیاست چند مشاهده در یک Slot در سند قرارداد روشن بماند: آخرین مشاهده معتبر حفظ می‌شود؛ ردیف‌های conflict واقعی و interpolated وارد مدل نمی‌شوند.
- این ممیزی هیچ تستی اجرا نکرده است.

### F-13 — تعارض دامنه Roadmap با PROJECT_RULES

**شدت: P2 — تصمیم محصول/معماری**

Roadmap مراحل زیر را برنامه‌ریزی کرده است:

- Stage 6: Detectorهای چندپنجره‌ای و Freeze/Recovery؛
- Stage 7: EWMA/CUSUM و خودهمبستگی؛
- Stage 8: Forecast و Prediction Interval.

اما قواعد پروژه دامنه توسعه را محدود کرده و Prediction/Forecast، مدل‌سازی تصمیم‌گیر و گسترش Detectorها را خارج از محدوده فعلی معرفی می‌کند.

این موضوع باید قبل از شروع مراحل 6 تا 8 تعیین تکلیف شود. تا زمانی که PROJECT_RULES رسماً تغییر نکرده، این مراحل نباید به‌عنوان کار مجاز یا الزام قطعی اجرای فعلی تلقی شوند.

### F-14 — Cache مشتق‌شده، بخشی از وضعیت فایل‌سیستم است

**شدت: P3 — شفاف‌سازی عملیاتی**

Live engine یک SQLite Cache مستقل برای خروجی مشتق‌شده نگه می‌دارد. این Cache Active Baseline یا Core را تغییر نمی‌دهد، اما مسیر Shadow کاملاً بدون نوشتن فایل نیست.

باید در مستند Deploy مشخص شود:

- مسیر Cache؛
- نیازمندی دسترسی نوشتن؛
- رفتار در صورت Read-only بودن مسیر؛
- سیاست پاک‌سازی و حداکثر اندازه؛
- رفتار بعد از Restart و Rebuild.

---

## 5. مواردی که درست پیاده‌سازی شده‌اند

موارد زیر در کد بررسی‌شده با قرارداد فعلی سازگارند و نباید به‌عنوان نقص گزارش شوند:

1. **جداسازی محاسبات قدیمی:** `compute_baseline()` مستقیماً موتور Formula V3 را فراخوانی می‌کند.
2. **عدم انتشار Active Baseline:** مسیر بررسی‌شده Artifact و گزارش مستقل تولید می‌کند؛ Core Active Pointer را تغییر نمی‌دهد.
3. **حفظ Timestamp خام:** `fix_time_anomalies()` فقط Slot مشتق‌شده را می‌سازد و مقدار `timestamp_ms` خام را تغییر نمی‌دهد.
4. **فاز Grid:** نگاشت نزدیک‌ترین Slot با فاز 60,000 ms و قاعده Tie به Slot قبلی در مسیر Historical و Live یکسان است.
5. **حذف Interpolation از ورودی مدل:** ردیف‌های ساخته‌شده با Linear Fill دارای `point_source=interpolated` هستند و `BaselineBuilder.load_historical()` آن‌ها را حذف می‌کند.
6. **حذف Conflict:** ردیف‌های دارای `point_source=conflict` از محاسبات Historical حذف می‌شوند.
7. **Causality هفتگی:** Referenceها از هفته‌های قبلی گرفته می‌شوند و برای timestamp جاری از داده آینده استفاده نمی‌شود.
8. **پنجره Level:** با تنظیم فعلی، بازه `[t-26h, t-2h]` و mask با sigma همان نقطه ساخته می‌شود.
9. **Calibration بدون نمونه جاری:** پنجره `[t-14d, t)` با `closed='left'` اجرا می‌شود.
10. **حداقل Calibration:** 9,576 نمونه برای Grid دو‌دقیقه‌ای به‌درستی محاسبه می‌شود.
11. **مقیاس خروجی:** Expected و باندها در مقیاس خام خروجی می‌گیرند و `expected_log1p` برای ممیزی نگه داشته می‌شود.
12. **تفکیک Frozen Test:** وضعیت `FROZEN_TEST` با READY عملیاتی یکی نیست و UI آن را Test Only معرفی می‌کند.
13. **نمایش فقط READY:** نمودار Rolling V3 نقاط غیر READY را به‌عنوان Expected و باند رسم نمی‌کند.
14. **محدودیت API:** تعداد Series و timestampها محدود شده و مسیر Artifact به ریشه مجاز Reports محدود است.
15. **اعتبارسنجی Registry در Baseline Studio:** انتخاب تاریخچه برای Formula V3 cadence غیر 120 ثانیه را رد می‌کند.

---

## 6. مغایرت بین Roadmap و رفتار فعلی کد

| موضوع | ادعای Roadmap | رفتار فعلی | نتیجه |
|---|---|---|---|
| Cadence | Series غیر 120s نباید با Grid دو دقیقه‌ای تفسیر شود | Offline رد می‌کند؛ Live Shadow کنترل متناظر ندارد | مغایرت P1 |
| SHA-256 | Hash قبل از مصرف Artifact بررسی شود | نبود Hash باعث پذیرش فایل می‌شود | مغایرت P1 |
| Cache | تاریخچه کامل در هر refresh دوباره خوانده نشود | Bus برای fingerprint خوانده/هش می‌شود؛ بازه لغزان Cache را invalidate می‌کند | مغایرت P1 |
| Artifact | Artifact ذخیره‌شده برای نقاط منطبق ترجیح دارد | ابتدا Live engine اجرا می‌شود، سپس Artifact انتخاب می‌شود | هزینه اضافی |
| READY | مرجع کافی و Level معتبر لازم است | وجود حداقل یک مرجع و یک Level کافی است | معیار ناکامل |
| تست | Stage 11 تست واحد را ذکر می‌کند | PROJECT_RULES ساخت و اجرای Test Suite را منع می‌کند | تعارض قواعد |
| Forecast/Detector | Stage 6 تا 8 برنامه‌ریزی شده | قواعد پروژه بخشی از این توسعه را خارج از محدوده می‌دانند | نیازمند تصمیم |
| Read-only | Shadow داده عملیاتی را تغییر نمی‌دهد | Cache مشتق‌شده SQLite نوشته می‌شود | نیازمند تعریف دقیق |

---

## 7. کارهای باقی‌مانده با ترتیب پیشنهادی

### فاز A — بستن قرارداد محاسباتی

- [ ] تعیین حداقل Reference قابل قبول و پوشش مورد انتظار هفته‌ها
- [ ] تعیین حداقل Level sample count
- [ ] تعیین سیاست رسمی داده منفی برای هر Series
- [ ] یکسان‌سازی رفتار `y <= -1` در Offline و Live
- [ ] قفل‌کردن پارامترهای ثابت V3 یا تعریف پروفایل نسخه‌دار
- [ ] تعریف سیاست Calibration gap و پوشش روزانه
- [ ] تثبیت قرارداد چند مشاهده در یک Slot
- [ ] تعیین وضعیت‌های READY جزئی و کامل در سطح Series

**خروجی لازم:** قرارداد نهایی Formula V3 و فهرست پارامترهای enforce‌شده.

### فاز B — اصلاح Live Shadow

- [ ] افزودن کنترل cadence به Live engine و API
- [ ] خارج‌کردن سه Series پنج‌دقیقه‌ای از Live V3 تا زمان cadence-aware شدن
- [ ] ثبت شمارش ردیف‌های ردشده و دلیل رد در Diagnostics
- [ ] رد Timestamp اعشاری به‌جای truncation
- [ ] الزام SHA-256 برای تمام Artifactها
- [ ] تعیین تکلیف unknown provenance
- [ ] افزودن آمار READY/INSUFFICIENT/WARMUP در پنجره درخواست
- [ ] جلوگیری از محاسبه Rolling کامل در صورت پوشش کامل Artifact
- [ ] اصلاح fingerprint و طراحی Cache افزایشی
- [ ] Cache کردن Hash Artifactهای immutable
- [ ] جلوگیری از درخواست‌های هم‌پوشان و صف بی‌پایان refresh
- [ ] ثبت Cache Hit/Miss، Bus rows، Artifact rows و زمان هر مرحله

**خروجی لازم:** Live Shadow با رفتار قابل پیش‌بینی، cadence-safe و قابل اندازه‌گیری.

### فاز C — تثبیت Offline Artifact و History

- [ ] الزام provenance برای History ورودی
- [ ] ثبت تعداد observed/interpolated/conflict/unknown/repaired
- [ ] تأیید اینکه هیچ ردیف interpolated وارد مدل نمی‌شود
- [ ] ثبت تعداد Reference و Level در گزارش هر پنل
- [ ] اطمینان از وجود SHA معتبر در Manifest و Sidecar
- [ ] بررسی Atomic write و Retry فایل‌های CSV/JSON در Windows
- [ ] روشن‌کردن معنای COMPLETED در برابر READY و READY coverage

**خروجی لازم:** Artifact قابل ممیزی با منبع، Hash، تنظیمات و کیفیت ورودی روشن.

### فاز D — پذیرش داده واقعی

مطابق Roadmap، ابتدا یک پنل 120 ثانیه‌ای انتخاب شود که داده کافی و رفتار قابل مشاهده داشته باشد:

1. یک Series نسبتاً Smooth؛
2. یک Series دارای Seasonality مشخص؛
3. یک Series Volatile.

برای هرکدام باید موارد زیر بررسی شود:

- تعداد ورودی خام و تعداد بعد از حذف؛
- تعداد واقعی Reference در هر timestamp؛
- توزیع `reference_count`؛
- توزیع `level_sample_count`؛
- تعداد و درصد READY؛
- مدت Warm-up؛
- توزیع Z-score؛
- Coverage واقعی باند 50% و 80% روی داده holdout؛
- WAPE/MAE/RMSE و مقایسه با benchmark هفته قبل؛
- رفتار مرز روز، هفته و تغییرات ساعت؛
- رفتار هنگام gap، duplicate، conflict و timestamp خارج از فاز.

تا زمانی که یک پنل با گزارش کامل پذیرفته نشده، اجرای انبوه توصیه نمی‌شود.

### فاز E — پذیرش چندسری و مقیاس

- [ ] بررسی 159 Series با cadence دو‌دقیقه‌ای
- [ ] ثبت و حذف صریح 3 Series پنج‌دقیقه‌ای از Formula V3 فعلی
- [ ] بررسی Seriesهای کم‌نوسان، پرنوسان و دارای تغییر سطح
- [ ] محاسبه READY ratio برای هر Series و کل مجموعه
- [ ] Benchmark با 1، 10، 50، 100 و در صورت نیاز 159 Series
- [ ] اندازه‌گیری p50/p95 زمان API، CPU، RAM، I/O و اندازه Cache
- [ ] آزمایش refresh سی‌ثانیه‌ای با ورود داده دو‌دقیقه‌ای
- [ ] آزمایش درخواست هم‌زمان و Restart سرویس
- [ ] بررسی رفتار در صورت قفل فایل یا نبود دسترسی نوشتن Cache

**نکته:** تنظیم فعلی Worker آفلاین `max_parallel_panels=4` و `reference_workers=5` است. این ترکیب می‌تواند تا حدود 20 worker مرجع هم‌زمان ایجاد کند؛ عملکرد آن باید اندازه‌گیری شود و ضریب سرعت ادعایی نباید بدون Benchmark پذیرفته شود.

### فاز F — Build و پذیرش UI/Server

- [ ] Build فرانت‌اند
- [ ] Import/Syntax در Python محیط مقصد
- [ ] اجرای Dashboard و بررسی endpoint Shadow
- [ ] بررسی نمودار Expected و باندهای 50/80
- [ ] بررسی Z-score و statusهای غیر READY
- [ ] بررسی Frozen Test و برچسب Test Only
- [ ] بررسی عدم تغییر Active Baseline و Core
- [ ] ثبت نسخه Commit و گزارش پذیرش

این مرحله باید با یک پنل شروع شود و بعد از تأیید به سایر داشبوردها گسترش یابد.

### فاز G — تصمیم Go/No-Go

فقط بعد از تکمیل مراحل قبلی:

- [ ] ثبت گزارش پذیرش الگوریتم؛
- [ ] ثبت محدودیت‌های per-series؛
- [ ] تأیید عملکرد و پایداری؛
- [ ] تأیید عدم اثر بر Core و Active Baseline؛
- [ ] تصویب صریح هرگونه اتصال عملیاتی یا فعال‌سازی؛
- [ ] تعیین Rollback و نسخه قبلی قابل بازگشت.

---

## 8. مواردی که فعلاً نباید انجام شوند

تا قبل از پذیرش مراحل 1 تا 4 و تصمیم صریح دامنه:

- Formula V3 نباید Active Baseline شود.
- Shadow نباید در Core یا Ruleهای عملیاتی اثر بگذارد.
- Frozen Test نباید به‌عنوان READY عملیاتی معرفی شود.
- cadence پنج‌دقیقه‌ای نباید با Grid دو‌دقیقه‌ای محاسبه شود.
- معیار READY نباید برای افزایش تعداد نقاط READY کاهش داده شود.
- Forecast، EWMA/CUSUM یا Detectorهای جدید نباید بدون حل تعارض PROJECT_RULES وارد دامنه فعلی شوند.
- هیچ ادعای عملکرد، دقت، سرعت یا پذیرش نباید بدون داده واقعی و Benchmark ثبت شود.

---

## 9. معیار پایان کار

Formula V3 زمانی برای پذیرش فنی آماده است که همه موارد زیر مستند و تأیید شده باشند:

1. قرارداد فرمول و پارامترهای آن قفل و نسخه‌دار باشند.
2. Cadence و value domain در Offline و Live یکسان enforce شوند.
3. READY دارای حداقل Reference، Level و Calibration مصوب باشد.
4. هیچ داده نامعتبر یا interpolated به‌صورت پنهانی وارد محاسبه نشود.
5. تمام Artifactهای مصرف‌شده Hash معتبر داشته باشند.
6. Cache واقعاً هزینه خواندن و محاسبه را کاهش دهد و در refreshهای پیوسته پایدار باشد.
7. نمودارها فقط نقاط READY را به‌عنوان خروجی عملیاتی نشان دهند.
8. شاخص‌های اعتبارسنجی با timestamp واقعی و داده holdout محاسبه شوند.
9. Build و اجرای محیط سرور تأیید شده باشد.
10. عملکرد روی تعداد Series هدف اندازه‌گیری شده باشد.
11. Active Baseline و Core تا زمان تصویب صریح بدون تغییر مانده باشند.
12. گزارش Go/No-Go و Rollback موجود باشد.

---

## 10. جمع‌بندی نهایی

هسته Formula V3 و بخش مهمی از مسیر Artifact و Shadow پیاده‌سازی شده‌اند؛ اما سه موضوع اصلی هنوز مانع پذیرش‌اند:

1. **صحت آماری READY:** حداقل Reference و Level هنوز gate ندارند.
2. **صحت Live:** cadence و داده خارج از دامنه در مسیر Live با Offline یکسان رفتار نمی‌کنند.
3. **کارایی و قابلیت اتکا:** Cache، خواندن تاریخچه و refreshهای هم‌زمان هنوز برای مقیاس هدف اثبات نشده‌اند.

بعد از این سه محور، اعتبارسنجی Hash، provenance، قفل‌کردن Config، تعارض تست/قواعد پروژه، Build و پذیرش روی داده واقعی باید بسته شوند.

**وضعیت نهایی این ممیزی: پیاده‌سازی پایه موجود است؛ پذیرش فنی و عملیاتی هنوز انجام نشده است.**
