# Formula V4 — ممیزی وضعیت پیاده‌سازی و داشبورد وب

**تاریخ ممیزی:** 2026-12-01  
**شاخه بررسی‌شده:** `baseline-v4`  
**اسناد مبنا:** `docs/formula-v4.md` و `docs/formula-v4-implementation-plan.md`  
**دامنه:** بررسی کد واقعی Builder، Live Replay/API، Collector و نمودارهای وب. این سند وضعیت را از روی کد تفکیک می‌کند؛ صرف وجود نام یک قابلیت در UI به معنی پیاده‌سازی محاسبات آن نیست.

## 1. جمع‌بندی اجرایی

نسخه فعلی یک مسیر اولیه قابل استفاده برای ساخت Seasonal Artifact و نمایش Live خطوط Seasonal، Near، Middle و Reference دارد. همچنین خروجی محاسباتی Bias، Sigma، Z، ESS و باندهای تجربی هر مسیر به Live Replay اضافه شده است. باندهای تجربی فقط بعد از بلوغ خطاهای علّی و عبور از دروازه‌های Calibration منتشر می‌شوند؛ در Warmup فقط Seasonal MAD spread موقت قابل نمایش است.

مهم‌ترین نقص اتصال داشبورد که در این ممیزی اصلاح شد، وابستگی API به تطابق دقیق Timestamp بین Collector قدیمی داشبورد و Collector مستقل V4 بود. اکنون V4 نقطه‌های خودش را با Timestamp اصلی و در محدوده زمانی درخواستی داشبورد برمی‌گرداند؛ هیچ Timestampی Snap یا Interpolate نمی‌شود.

**وضعیت نسخه:** Live Visualization و محاسبات پایه در مرحله Review؛ هنوز Formula V4 عملیاتی/READY نهایی نیست و معیارهای پذیرش کامل سند اصلی اجرا نشده‌اند.

## 2. ممیزی نمایش وب

| الزام | وضعیت | توضیح |
|---|---|---|
| Actual خام | پیاده‌سازی‌شده | خط و نقطه‌های Actual؛ Tooltip شامل مقدار، زمان منبع/دریافت و تأخیر است. |
| Seasonal Base | پیاده‌سازی‌شده | از Artifact ثابت پس از cutoff یا Replay علّی پیش از آن می‌آید. |
| Near Expected | پیاده‌سازی‌شده | خط مستقل و به‌صورت پیش‌فرض قابل مشاهده است. |
| Middle Expected | پیاده‌سازی‌شده | خط مستقل؛ نمایش با Toggle و مدل هنوز Experimental است. |
| Reference Expected | پیاده‌سازی‌شده | خط مستقل؛ نمایش با Toggle. |
| Seasonal MAD spread | پیاده‌سازی‌شده، موقت | در صورت موجود بودن MAD Artifact؛ این باند خطای پیش‌بینی یا Warning عملیاتی نیست. |
| Near/Middle/Reference empirical bands | پیاده‌سازی‌شده در سطح Review | Inner=25–75%، Warning=5–95% و Critical=1–99% از خطاهای علّی بالغ‌شده همان مسیر؛ هر مسیر مستقل است. |
| Toggle باندها | پیاده‌سازی‌شده | کنترل کلی در نوار V4 و کنترل مستقل هر کارت Query. |
| نمایش در نمودارهای پنل و Query-level | پیاده‌سازی‌شده | هر دو سطح نمودار از لایه‌های V4 پشتیبانی می‌کنند. |
| شکاف داده | اصلاح‌شده در رسم | خطوط و باندها در فاصله‌های بزرگ به هم وصل نمی‌شوند؛ آستانه شکاف از cadence مشاهده‌شده در نقاط همان سری تخمین زده می‌شود. |
| Timestampهای مستقل دو Collector | اصلاح‌شده | API از پنجره زمانی با حاشیه 15 دقیقه استفاده می‌کند و مقدار Timestamp هر Collector را حفظ می‌کند. |
| Tooltip خطوط | پیاده‌سازی‌شده | Seasonal Tooltip آمار Seasonal را نشان می‌دهد؛ Near/Middle/Reference Tooltip خطای همان مسیر، Bias، Sigma، Z، ESS و وضعیت Calibration را نشان می‌دهد. |
| Tooltip باندها | جزئی | عنوان لایه نوع Quantile را مشخص می‌کند؛ Tooltip نقطه‌ای برای هر حد باند هنوز وجود ندارد. |
| رنگ/Legend لایه‌ها | پیاده‌سازی‌شده | مرکز Seasonal، خطوط Expected و باندهای Warning/Inner/Critical راهنمای مستقل دارند. |
| Z مستقل هر مسیر | عدد در Tooltip/Diagnostics | نمودار تشخیصی مجزای Z هنوز ساخته نشده است. |
| Residual و درصد انحراف | پیاده‌سازی‌نشده | نمودار تشخیصی مستقل ندارد. |
| فاصله مسیرها و نسبت Sigmaها | پیاده‌سازی‌نشده | در پنل Diagnostics هنوز نمودار/مقادیر کامل ندارد. |
| Walk-Forward Z قدیمی | پیاده‌سازی‌نشده در این Overlay | باید از مسیر نسخه قبلی مستقل بازیابی و با همان Timestamp مقایسه شود؛ نباید با Zهای V4 یکی شود. |
| Forecast و باند آن | پیاده‌سازی‌نشده | در سند اصلی تعریف شده، اما در برنامه نسخه اول عمداً به مرحله بعد موکول شده است. |
| Markerهای Detector و Reason | پیاده‌سازی‌نشده | D1–D5 و Event grouping هنوز وجود ندارند. |

## 3. ممیزی محاسبات و API

| الزام | وضعیت | توضیح |
|---|---|---|
| Slot هم‌ساعت، بدون گروه‌بندی غالب روز هفته | پیاده‌سازی‌شده | کلید Seasonal بر اساس ساعت محلی و بازه دو‌دقیقه‌ای است؛ تقویم/روز هفته وزن اصلی ندارد. |
| حفظ Raw Timestamp و Raw Value | پیاده‌سازی‌شده | محاسبه و رسم، Timestamp منبع را Snap نمی‌کنند. |
| Seasonal شش‌هفته‌ای | پیاده‌سازی‌شده | Artifact اولیه بر اساس 42 روز و Median/MAD مقاوم ساخته می‌شود. |
| Near با τ≈6m | پیاده‌سازی‌شده | Update علّی بعد از امتیازدهی Target انجام می‌شود. |
| Middle با τ≈24m | پیاده‌سازی‌شده | مستقل و Experimental؛ هنوز آزمایش چند τ و تصمیم نهایی ندارد. |
| Reference-24h | پیاده‌سازی‌شده | پنجره وزنی 26h تا 2h قبل از Target. |
| Reference-8h و EWMA | پیاده‌سازی‌نشده | در Artifact به‌عنوان گزینه ثبت می‌شوند، اما محاسبه و مقایسه موازی ندارند. |
| Calibration علّی با خطاهای بالغ‌شده | پیاده‌سازی‌شده | Target حداقل 2 ساعت قبل از ورود به Calibration بالغ می‌شود؛ خطا فقط پس از تولید Expected وارد صف می‌شود. |
| پنجره 28 روز | پیاده‌سازی‌شده | شرط بازه زمانی، تعداد نمونه، ESS، پوشش سطل‌های 2 دقیقه‌ای و Sigma مثبت بررسی می‌شود. |
| ESS مستقل از نرخ 10/15/120 ثانیه | پیاده‌سازی‌شده با تخمین | ابتدا Median خطا در هر سطل 2 دقیقه‌ای ساخته می‌شود؛ سپس ESS تقریبی بر پایه خودهمبستگی lag-1 محاسبه می‌شود. این تخمین جایگزین Validation آماری کامل نیست. |
| Empirical bands نامتقارن | پیاده‌سازی‌شده در سطح Review | Quantileهای تجربی هر مسیر از خطاهای علّی بالغ‌شده محاسبه می‌شوند؛ Bounds به Expected همان مسیر اضافه می‌شوند. |
| READY نهایی | پیاده‌سازی‌نشده | `CALIBRATED_REVIEW` فقط نشان‌دهنده عبور از حداقل‌های فعلی Calibration است، نه مجوز عملیاتی. |
| Sigma Floor و Floor Hit Ratio | پیاده‌سازی‌نشده | عمداً Floor عددی عمومی یا ساختگی اعمال نمی‌شود؛ باید برای هر Metric با Validation تعیین شود. |
| Shrinkage و منبع وزن | پیاده‌سازی‌نشده | ESS و Coverage گزارش می‌شوند، اما Shrinkage هنوز نداریم. |
| Outlier comparison | پیاده‌سازی‌نشده | مسیر مقاوم جایگزین و اثر حذف/نگهداری Outlier گزارش نمی‌شود؛ Raw Data حذف نمی‌شود. |
| Semantics و Transform | محدود/ایمن | تا زمان اثبات نوع Metric، `unknown` و `none` حفظ می‌شود؛ log1p یا counter-rate حدسی فعال نیست. |
| Age و کیفیت دریافت | جزئی | Source lag ذخیره و در Tooltip نشان داده می‌شود؛ طبقه‌بندی کامل Stale/Off-grid و گزارش Data Quality هنوز کامل نیست. |
| Replay/Live parity | جزئی | آزمون Causality و رفتار Replay وجود دارد؛ آزمون برابری عددی یک ورودی از دو مسیر واقعی API هنوز کامل نیست. |
| Cache invalidation | پیاده‌سازی‌شده | Fingerprint شامل نسخه موتور و امضای DB است؛ تغییر منطق نمایش/محاسبه Cache قدیمی را نامعتبر می‌کند. |

### نکته مهم درباره کیفیت داده

Collector اکنون Observationهای incremental تازه را با `grid_status="accepted"`، داده‌های Initial/Recovery را با `historical_backfill`، داده‌های incremental با Source Lag بیش از آستانه را با `stale` و Timestampهای بیش از tolerance در آینده را با `future_timestamp` ثبت می‌کند. Conflictها در جدول جداگانه ثبت و از محاسبه کنار گذاشته می‌شوند. در قرارداد فعلی V4، برچسب‌های قدیمی `off_grid`، `out_of_order` و `duplicate` به‌تنهایی دلیل حذف یک Observation نیستند: Timestamp اصلی حفظ می‌شود، ترتیب ورودی با Sort اصلاح می‌شود و نمونه‌های هم‌زمان در Storage Deduplicate می‌شوند. `invalid`، `conflict`، `stale`، `future_timestamp`، `collector_error` و `interpolated` از محاسبه کنار گذاشته می‌شوند. Builder اکنون شمارش تفکیکی وضعیت‌ها و Conflictها را در Artifact ثبت می‌کند. طبقه‌بندی Off-grid عمداً تا تعریف یک معیار phase-neutral به تعویق افتاده است.

## 4. قابلیت‌های سند اصلی که هنوز باقی مانده‌اند

این موارد در سند Formula V4 تعریف شده‌اند اما در برنامه نسخه اول عمداً بعد از تثبیت Live Lines و Bands قرار گرفته‌اند:

1. نمودارهای مستقل Walk-Forward Z، Z هر مسیر، Residual، درصد انحراف، فاصله مسیرها، Sigma و نسبت Sigmaها.
2. کامل‌کردن Diagnostics شامل Sigma Floor، Floor Hit Count/Ratio، Shrinkage، Band Coverage، Tail Count، Band Width، Outlier comparison و Event Budget.
3. پیاده‌سازی و مقایسه Reference-8h و Reference-EWMA در کنار Reference-24h.
4. Forecast افق 1 تا 10 گام با Lead واقعی و مقایسه اجباری با Persistence و Reversion.
5. Detectorهای D1 تا D4 و D5 آزمایشی، Event grouping و Reason Code؛ بدون اتصال به Alarm/Core.
6. Injection Lab برای Step/Drop/Ramp/Oscillation و گزارش Recall، Delay و False Events/Day.
7. گزارش پذیرش عددی Step/Ramp/False Event/Band Calibration/Forecast.
8. Replay/Live parity کامل و بازیابی یکسان پس از Restart.

## 5. عدم تطابق مستندات Storage

`docs/formula-v4-implementation-plan.md` هنوز Cold Storage را Parquet و Hot را SQLite توصیف می‌کند. اما Collector V4 فعلی و تصمیم اجرایی بعدی پروژه از فایل SQLite مستقل Hot و Cold برای هر Graph استفاده می‌کند؛ `collector_v4/README.md` همین پیاده‌سازی را توضیح می‌دهد. این دو سند باید در یک مرحله به‌روزرسانی شوند تا برنامه اجرا معماری منسوخ را به‌عنوان وضعیت فعلی نشان ندهد. در این ممیزی Storage موجود تغییر داده نشده است.

## 6. معیار تکمیل مرحله Live Visualization

پیش از رفتن به Detector/Forecast، موارد زیر باید با داده واقعی دو Metric روی سرور تأیید شوند:

- هر دو Series به‌طور هم‌زمان Actual، Seasonal، Near، Middle و Reference را با Timestamp خام خودشان نمایش دهند.
- Warmup، نبود داده و خطای API به‌صورت روشن و مستقل نمایش داده شوند.
- Seasonal MAD spread از empirical path bands کاملاً متمایز باشد.
- پس از تکمیل Calibration، باندهای Near/Middle/Reference با تعداد نمونه، ESS، Coverage و Quantileهای خودشان ظاهر شوند.
- خطوط و باندها از Gap عبور نکنند.
- Tooltip هر نقطه به Raw و خروجی همان مسیر قابل ردیابی باشد.
- API بعد از Restart از Raw Hot/Cold و Artifact قابل بازسازی باشد و به Cache قدیمی وابسته نباشد.
- هیچ تغییری به Baseline/Alarm عملیاتی فعلی وارد نشود.

## 7. اعتبارسنجی انجام‌شده و محدودیت ممیزی

- آزمون‌های Python مربوط به Builder و Live Replay در CI اجرا می‌شوند.
- Build تولیدی Frontend در CI اجرا می‌شود.
- این ممیزی از کد Repository و خروجی CI انجام شده است؛ مرورگر روی سرور کاربر، داده زنده سرور و ظاهر واقعی پس از Deploy در این مرحله قابل مشاهده/تأیید نبوده‌اند.
- بنابراین موفقیت Build و Unit Test به معنی تأیید نهایی رندر در Production نیست. پس از استقرار Bundle و Backend جدید، باید دو نمودار Traffic و Sessions در محیط واقعی کنترل شوند.

**نتیجه:** مرحله بعد باید تثبیت نمایش Live دو Series، صحت هم‌ترازی بازه زمانی، کیفیت داده و Parity باشد. افزودن Detector/Forecast پیش از تأیید این مرحله، نتیجه را قابل اتکا نمی‌کند.

## 8. پیگیری ممیزی تکمیلی — 2026-12-01

این بخش تغییرات اعمال‌شده پس از دریافت بازبینی تکمیلی را ثبت می‌کند؛ مواردی که هنوز نیازمند اجرای CI یا داده واقعی سرور هستند، عمداً «تأییدشده» معرفی نشده‌اند.

### اصلاح‌شده در شاخه baseline-v4

- **Builder/Replay slot aggregation:** Replay اکنون تمام Observationهای هر Slot در هر روز محلی را نگه می‌دارد و Median روزانه را در زمان نهایی‌سازی روز محاسبه می‌کند؛ رفتار با Initial Builder یکسان شده و به آخرین نمونه Slot وابسته نیست.
- **قانون مقدار منفی:** Live Replay مانند Builder مقدار منفی را وارد مدل نمی‌کند. Raw Store همچنان مرجع داده خام است و داده حذف یا بازنویسی نمی‌شود.
- **Calibration cadence-neutral:** Bias، MAD/Sigma و Quantileهای تجربی از یک Median به‌ازای هر سطل دو‌دقیقه‌ای محاسبه می‌شوند. تعداد نمونه Calibration اکنون تعداد سطل‌های مستقل‌شده است و raw_count جداگانه برای شفافیت نگهداری می‌شود.
- **Data freshness جدا از آمادگی آماری:** خروجی Replay اکنون model_readiness را از data_health جدا می‌کند؛ FRESH، DELAYED، STALE و CLOCK_SKEW اضافه شده‌اند. Age منفی clamp نمی‌شود و سن آخرین Observation معتبر از سن آخرین رکورد ذخیره‌شده جداست. آستانه‌های فعلی موقت و قابل تنظیم در مرحله Validation هستند.
- **Artifact lineage:** Artifact اکنون Query Hashهای موجود در Raw، Registry Hash، نسخه Builder و Snapshot Hash ورودی را ثبت می‌کند.
- **اتصال مستقل داشبورد:** درخواست V4 برای Traffic و Sessions حتی در غیاب نقاط Collector قدیمی ارسال می‌شود؛ در این حالت پنجره پیش‌فرض شش‌ساعته برای بازیابی Overlay استفاده می‌شود.
- **Empty Chunk و Recovery:** پاسخ موفق بدون Observation دیگر به‌تنهایی Run را ناقص نمی‌کند. وضعیت Initial که به‌دلیل شکست Chunkها partial_history شده، پس از موفقیت Recovery و صفر شدن صف Pending به success ارتقا می‌یابد.
- **Single Instance:** برای هر Graph قفل OS-level افزوده شده است تا اجرای موازی Collector روی یک Graph رد شود.
- **Ledger و Metadata:** Index وضعیت/زمان برای Recovery اضافه شده، Ledgerهای قدیمی Run و Chunk موفق پس از Retention پاک می‌شوند و Chunkهای Pending حفظ می‌شوند. شمارنده و حدود Timestamp هر Hot/Cold با Triggerهای SQLite به‌روزرسانی می‌شوند؛ Refresh دیگر برای شمارش کل تاریخچه Cold، جدول خام را اسکن نمی‌کند. تخمین Cadence نیز با Merge حداکثر 10,001 Timestamp اخیر از هر Store انجام می‌شود.

### موارد باز برای ادامه کار

1. طبقه‌بندی عملیاتی کامل Timestamp در Collector شامل On-grid/Off-grid، Stale و Future هنوز کامل نشده است. تا زمان تعریف tolerance متناسب با cadence واقعی، برچسب accepted نباید به‌عنوان تأیید کامل کیفیت زمانی تفسیر شود.
2. خواندن Builder به پنجره 43روزه محدود شده است (42 روز Seasonal به‌اضافه یک روز حاشیه محلی) و دیگر کل Cold را وارد حافظه نمی‌کند. Snapshot Hash روی تمام ردیف‌های همین پنجره خوانده‌شده محاسبه می‌شود؛ کارایی آن باید با حجم واقعی Cold در سرور نیز کنترل شود.
3. مرزهای آستانه Freshness و طبقه‌بندی داده باید با Source Lag و رفتار واقعی هر دو Metric روی سرور اعتبارسنجی شوند.
4. Parity عددی Builder/Replay با Cadenceهای 10s، 15s و 120s باید با Fixtureهای چندنمونه‌ای و Replay واقعی به‌صورت مستقل تست شود.
5. اجرای موفق CI و مشاهده‌ی خروجی واقعی سرور برای تأیید رندر و تطابق پنجره زمانی هنوز الزامی است.

هیچ تغییری به main، Baseline عملیاتی، Core یا Alarm وارد نشده است.

## 9. بازبینی پس از گزارش Live Overlay و Calibration — 2026-12-01

### اصلاحات جدید روی Branch

- **Timestamp window در Frontend:** درخواست قبلی V4 در نبود Timestampها، دو Timestamp مصنوعی با فاصله 44 روز ارسال می‌کرد؛ API این را بازه کامل تفسیر نمی‌کرد و می‌توانست انتخاب نقاط/مقیاس نمودار را خراب کند. اکنون پنجره V4 با Timestampهای واقعی Series Live ساخته می‌شود و در fallback فقط زمان فعلی درخواست می‌شود.
- **Replay هم‌زمان:** درخواست‌های V4 در Refreshهای متداخل 30ثانیه‌ای تا حد ممکن از یک Promise مشترک استفاده می‌کنند تا Replayهای CPU-heavy دوباره هم‌زمان آغاز نشوند.
- **خطای Overlay:** خطای لایه تحلیلی در Dashboard دیگر Silent Catch خالی نیست و به Source Notice منتقل می‌شود.
- **Build endpoint test regression:** endpoint بعد از ارسال 202 به handler.wfile.flush دسترسی مستقیم داشت؛ handler تست/سازگار بدون wfile موجب CI failure می‌شد. Flush اکنون optional/guarded است. CI بعد از اصلاح موفق شد.
- **Calibration maturity window (باگ مهم):** calibration errors با 2 ساعت تأخیر maturity وارد مجموعه می‌شوند، اما cutoff قبلی دقیقاً 28 روز بود. بنابراین آخرین خطای mature حدود 2 ساعت قدیمی و span قابل اندازه‌گیری همیشه کمتر از 28 روز می‌شد؛ شرط 28-day history می‌توانست هرگز پاس نشود. Cutoff اکنون 28 روز + 2 ساعت maturity + یک Grid bucket tolerance را نگه می‌دارد و شرط span نیز حداکثر یک Grid bucket tolerance دارد. تست integration حداقل 28 روز Calibration days و انتشار Empirical Warning/Critical bounds پس از عبور از gate را بررسی می‌کند.
- **UI wording:** وضعیت Pending در گزارش Builder اکنون مشخص می‌کند که artifact اولیه seasonal-only است و Live Replay کالیبراسیون علّی مستقل انجام می‌دهد؛ Pending بودن artifact به معنی توقف محاسبه Live نیست.

### وضعیت اعتبارسنجی

- CI commit اصلاح flush: Python tests و dashboard production build موفق شده‌اند.
- تغییرات Calibration maturity window و تست جدید هنوز باید در CI اجرا و تأیید شوند.
- تأیید Browser/Server روی سیستم واقعی کاربر، دو Series هم‌زمان، رندر تمام Lines/Bands، Restart، Cache و زمان Replay هنوز انجام نشده است؛ بنابراین تا اجرای این پذیرش روی محیط واقعی، V4 را READY عملیاتی نهایی نمی‌نامیم.

### ریسک‌ها و کار باز

1. Replay روی تغییر SQLite signature کل پنجره را دوباره محاسبه می‌کند؛ نیاز به اندازه‌گیری و احتمالاً incremental replay/persisted checkpoints دارد.
2. Calibration خروجی `CALIBRATED_REVIEW` است، نه مجوز Alert؛ برای عملیاتی شدن، validation split و coverage/false-event acceptance مستقل لازم است.
3. Seasonal spread بر پایه MAD Artifact یک band provisional است و نباید با prediction-error bands یا Alert limits یکی گرفته شود.
4. Grid audit در Build Report شمارش برچسب‌ها را نشان می‌دهد؛ شمارش زیاد off_grid با 100% valid ratio لزوماً تناقض نیست چون off_grid فعلاً quality-excluded نیست، اما UI باید تفاوت Validity و Timestamp-grid conformity را شفاف کند.
5. API response/status و diagnostics باید برای هر Series قابل مشاهده بماند حتی وقتی points خالی است؛ خطای API، NO_MATCHING_TIME_WINDOW، RAW_ONLY، WARMUP و calibration pending نباید با یک عنوان generic مخلوط شوند.

