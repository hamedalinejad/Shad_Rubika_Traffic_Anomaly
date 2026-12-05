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
| ESS مستقل از نرخ 10/15/120 ثانیه | پیاده‌سازی‌شده با تخمین چندلگ | ابتدا Median خطا در هر سطل 2 دقیقه‌ای ساخته می‌شود؛ سپس ACF چندلگ با FFT و Geyer initial-positive sequence تا 48 ساعت محاسبه می‌شود. سطل‌های خالی حفظ می‌شوند و فاصله‌های زمانی فشرده نمی‌شوند. این ESS تخمینی است و جایگزین Validation پوشش/عرض باند در Holdout نیست. |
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



## 10. Hardening Review — baseline-v4-hardening

### اصلاحات کد در این Branch

- **Degraded initial artifact gate:** Live Replay دیگر Seasonal slot profile یا Near/Middle seeds را از artifact با وضعیت DEGRADED/ناقص فعال نمی‌کند. در این حالت causal replay پیوسته ادامه می‌یابد؛ diagnostics دلیل رد artifact را ثبت می‌کنند.
- **Quantile-specific ESS:** Inner، Warning و Critical برای هر مسیر مستقل gate دارند. حداقل ESS فعلی در Review برابر 30، 100 و 1,000 است. کمبود ESS برای یک tail دیگر Warning یا Critical را با وضعیت Calibration عمومی اشتباه نمی‌گیرد.
- **UI readiness per band:** availability و Legend برای Inner/Warning/Critical مستقل شده‌اند؛ Critical در صورت نبود حمایت نمونه‌ای نمایش داده/اعلام READY نمی‌شود. Diagnostics بین Warmup مدل و کمبود حمایت Band تفکیک می‌شوند.
- **Tests updated:** آزمون Artifact degraded با slot map ناقص و شرط readiness هر quantile به‌روزرسانی شده است.

### مواردی که هنوز تأیید نشده‌اند

- این Branch در محیط فعلی قابل اجرای محلی نیست (دسترسی شبکه برای clone و اجرای repository فراهم نبود). بنابراین Unit Tests، TypeScript build و GitHub Actions هنوز باید اجرا و تأیید شوند.
- ESS فعلی فقط بر مبنای lag-1 autocorrelation تخمین زده می‌شود؛ برای tailهای کم‌احتمال، Validation مستقل و بررسی پوشش واقعی لازم است. آستانه‌ها review gates هستند و هنوز از Injection Lab بهینه نشده‌اند.
- برای «باند باریک اما معتبر»، پذیرش نهایی بر اساس Coverage و Width در holdout و Event Budget خواهد بود؛ باریک‌کردن عددی یا shrinkage بدون evidence مجاز نیست.


### Causal calibration eligibility correction

- **Full causal calibration context:** Live Replay now reads about 70.1 days (42-day seasonal training + 28-day independent holdout + 2-hour maturity/edge margin). The causal replay Seasonal fallback requires at least 28 adequately covered completed days before those targets can contribute calibration errors. This prevents the newest 28-day calibration window from being built primarily on early replay targets with a short seasonal history.
- The cache engine version was bumped to invalidate artifacts generated with the old 44-day replay window and calibration eligibility logic.
- This improves the causal calibration data contract, but the ESS estimator and 30/100/1,000 quantile support gates still need actual coverage/width validation on the two real metrics.


### Provisional seasonal line versus Calibration eligibility

- The causal replay now preserves a provisional Seasonal/Expected line once 8 adequately covered completed days and 8 same-slot samples are available, so early history is still inspectable.
- The same provisional points are marked `seasonal_calibration_eligible=false` and their errors are not added to the 28-day calibration pool. Calibration eligibility requires 28 adequately covered completed days. The dashboard displays this separately from model Warmup.
- Replay diagnostics expose both total Seasonal-ready points and Calibration-eligible Seasonal points. This prevents line availability from being confused with band-calibration support.


### Cadence-neutral state initialization and Reference support

- Initial Builder Near/Middle seeds now use the last 30 two-minute bucket medians (~60 minutes) instead of the last 30 raw points.
- Live Replay seeds Near/Middle from 30 completed two-minute residual medians, so seed duration is no longer 5 minutes at 10-second cadence versus 60 minutes at 120-second cadence.
- Reference state now receives one residual median per two-minute bucket. Its minimum support of 8 samples therefore represents the same 16-minute minimum across source cadences; artifact-activation Reference seed history is also bucket-medianized.
- Engine versions were bumped to invalidate previous Builder and Live Replay artifacts/caches. A cadence-neutral test compares 10-second and 120-second synthetic streams, but it has not run in this environment.


### Active READY artifact pointer

- `latest.json` continues to identify the newest saved build (including DEGRADED versions), while `active.json` is updated only by a READY build. Live Replay prefers `active.json`; a degraded build cannot displace a prior usable artifact.
- For legacy installations without `active.json`, the live selector searches versioned artifacts for the newest READY profile before falling back to a degraded latest artifact. Invalid pointer/artifact JSON is skipped safely.
- Unit tests cover active-pointer preservation and selector migration fallback; CI is still in progress.


### Independent holdout calibration contract

- The initial builder now requires a full 42-day Seasonal training window plus 28 days of independent holdout and a 2-hour/edge maturity margin (about 70.1 days total raw history) before a READY artifact is published.
- Seasonal slots and Near/Middle seeds are constructed from training data only. The artifact cutoff is the final training timestamp; validation observations are excluded from the seasonal profile and seed snapshots.
- Live Replay applies the frozen READY artifact to the post-cutoff holdout, then clears pre-cutoff causal calibration errors. Only matured holdout errors can calibrate empirical bands. This removes the previous profile mismatch/in-sample contamination risk.
- Build reports expose training/holdout counts, spans, valid ratios, and separate snapshot hashes. DEGRADED short-history builds still produce diagnostic profiles but never activate.


### Multi-lag ESS review

- ESS now uses FFT autocorrelation and Geyer initial-positive-sequence pairs up to 48 hours on the two-minute calibration buckets; lag count is emitted in point diagnostics and displayed in the dashboard.
- The new unit test uses block-correlated errors to distinguish multi-lag support from the previous lag-1 AR approximation. This does not substitute for holdout Coverage/Width validation.


## 10. بازبینی تکمیلی ESS — 2026-12-02

- **ایراد محاسباتی پیدا شد:** نسخه قبلی ESS، سطل‌های دو‌دقیقه‌ای خالی را از آرایه حذف می‌کرد و سپس ACF را روی مقادیر باقی‌مانده اجرا می‌کرد. در نتیجه دو مشاهده که از نظر زمانی چندین سطل فاصله داشتند، به‌اشتباه همسایه تلقی می‌شدند و lagهای محاسبه‌شده دیگر معادل lag زمانی واقعی نبودند.
- **اصلاح در `baseline-v4`:** ESS اکنون روی Grid واقعی دو‌دقیقه‌ای محاسبه می‌شود؛ ماسک حضور داده برای شمارش زوج‌های معتبر در هر lag استفاده می‌شود و سطل‌های گمشده فشرده نمی‌شوند. سقف بررسی همچنان 48 ساعت و روش Geyer initial-positive sequence است.
- **Regression test اضافه شد:** سری با فاصله ثابت 10 سطل بین مشاهدات باید ESS برابر تعداد سطل‌های مشاهده‌شده و صفر lag استفاده‌شده داشته باشد؛ این تست جلوی بازگشت رفتار فشرده‌سازی زمان را می‌گیرد.
- **وضعیت اعتبارسنجی:** تغییر کد و تست روی GitHub ثبت شده‌اند، اما تا زمان اجرای موفق Workflow روی آخرین Commit، نتیجه تست را Pass اعلام نمی‌کنیم. ESS همچنان باید با داده واقعی Traffic و Sessions و مقایسه Coverage/Width در Holdout ارزیابی شود.


## 11. تکمیل لایه‌های مقایسه‌ای و آزمایشی — 2026-12-02

### پیاده‌سازی‌شده در این مرحله

- **Reference-8h:** مسیر مستقل علّی با پنجره `[t-9h,t-1h]`، وزن‌دهی نمایی و حداقل 8 سطل دو‌دقیقه‌ای اضافه شد.
- **Reference-EWMA:** مسیر مستقل EWMA با `tau=4h` و بلوغ یک‌ساعته اضافه شد. هیچ‌کدام State مسیر Reference-24h را تغییر نمی‌دهند.
- **Calibration مستقل:** هر دو Reference جدید وارد صف خطاهای causal، maturity، آمار MAD/ESS/quantile و gateهای مستقل Band شده‌اند. کمبود داده به معنی WARMUP است، نه READY.
- **Detectorهای D1–D5 آزمایشی:** D1 آستانه Z+اثر خام، D2 پایداری سه‌نقطه‌ای، D3 CUSUM، D4 توافق هم‌جهت سه مسیر Near/Middle/Reference و D5 شیب Ramp اضافه شدند. تمام Markerها `EXPERIMENTAL_UNCALIBRATED` هستند و هیچ اتصالی به Core/Alarm ندارند.
- **Event grouping:** Markerهای متوالی در رخدادهای قابل شمارش گروه‌بندی می‌شوند؛ Gap بزرگ رخداد را جدا می‌کند.
- **Forecast candidate:** Persistence و Mean-Reversion محافظه‌کارانه در Leadهای 1/3/5 Grid تولید می‌شوند. این خروجی فعلاً Candidate است و تا مقایسه‌ی Walk-forward با Persistence/Reversion مستقل، پیش‌بینی معتبر یا READY محسوب نمی‌شود.
- **Injection helpers:** Step/Ramp/Spike/Oscillation/Recovery روی کپی مشتق‌شده از نقاط اجرا می‌شوند؛ داده‌ی اصلی تغییر نمی‌کند و Seed/محدوده/شدت در Metadata تزریق ثبت می‌شود.
- **Dashboard:** دو Reference آزمایشی به‌صورت Toggle مستقل قابل نمایش‌اند؛ Diagnostics و Markerهای آزمایشی با هشدار صریح غیرعملیاتی بودن نمایش داده می‌شوند.
- **Cache invalidation:** نسخه Replay به‌روزرسانی شد تا خروجی‌های قبلی فاقد این فیلدها استفاده نشوند.

### تست‌های Regression اضافه‌شده

- تشخیص D1/D2 و وضعیت غیرعملیاتی.
- عدم عبور D2 از Gap طولانی.
- تاریخ آینده Forecast و تفاوت Persistence/Reversion.
- عدم تغییر داده‌ی منبع توسط Injection.
- اعتبارسنجی ورودی Injection.
- بلوغ یک‌ساعته و تولید Reference-8h/EWMA از سطل‌های دو‌دقیقه‌ای.
- تست ESS با حفظ Gapهای زمانی (بخش 10).

### محدودیت‌هایی که عمداً باز مانده‌اند

1. آستانه‌های D1–D5 هنوز روی داده‌ی واقعی با Event Budget کالیبره نشده‌اند؛ Markerها برای Review هستند و نباید Alarm تلقی شوند.
2. Forecast فعلاً دو Candidate ساده است؛ معیارهای MAE/MedAE/RMSE/WAPE/Bias و رقابت Walk-forward با داده‌ی واقعی هنوز اجرا نشده‌اند.
3. Injection helpers آماده‌اند، اما اجرای کامل ماتریس Injection روی تاریخچه‌ی واقعی هر دو Series و تولید جدول Recall/Delay/False Events/MDC هنوز انجام نشده است.
4. برچسب‌گذاری رخدادهای واقعی توسط کارشناس و سنجش Recall واقعی هنوز در دسترس نیست.
5. مقایسه‌ی Reference-24h/8h/EWMA باید با Coverage، Width، Bias، Step/Ramp Detection و False Event Budget روی Holdout واقعی انجام شود؛ پیاده‌سازی variant به معنی انتخاب بهترین variant نیست.
6. نمودارهای مستقل Z/Residual، فاصله‌ی مسیرها، Sigma ratio و نمودار Forecast با باند Lead هنوز کامل نیستند. Tooltipهای موجود هنوز تمام فیلدهای جدید را در همه‌ی نقاط نشان نمی‌دهند.
7. Timestamp classification عملیاتی کامل و تأیید Semantics واقعی Traffic/Sessions همچنان نیازمند داده/تعریف منبع هستند.
8. CI و TypeScript production build روی آخرین Commit و اجرای سرور واقعی هنوز باید تأیید شوند.

**مرزبندی ایمنی:** تمام Detectorها و Forecastهای جدید فقط در Formula V4 Live Overlay هستند. هیچ تغییری به Baseline legacy، Collector/Core عملیاتی، Alarm یا Event Lifecycle وارد نشده است.


### تکمیل ممیزی Timestamp و اتصال UI

- `_audit_timestamps` به Replay اضافه شد: cadence median، phase مشاهده‌شده، phase مورد انتظار 60,000ms برای cadence دو‌دقیقه‌ای، conformity، تعداد off-phase، gap count، conflict count، شمارش quality labelها و Source Lag در P50/P95.
- این ممیزی **غیرمخرب** است: Timestampها گرد، جابه‌جا یا حذف نمی‌شوند و off-phase به‌تنهایی باعث حذف Actual نمی‌شود.
- داشبورد این مقادیر را در Diagnostics نمایش می‌دهد.
- Detector D5 شیب را بر اساس زمان واقعی و Grid دو‌دقیقه‌ای محاسبه می‌کند، نه تعداد Raw sample؛ وضعیت آن همچنان Experimental است.
- Detector/Event state روی کل Replay محاسبه می‌شود و فقط پس از آن 2,000 نقطه‌ی آخر برای UI نگه داشته می‌شوند؛ در نتیجه CUSUM و persistence در هر Refresh از نو روی پنجره‌ی نمایشی کوتاه reset نمی‌شوند.


### Injection evaluation runner

- تابع `run_injection_lab` اضافه شد تا سناریوهای تعریف‌شده را روی نسخه مشتق‌شده از Replay اجرا کند و Detection Rate، Detection Delay، False Eventهای قبل از تزریق و Reason Code را گزارش دهد.
- این Runner هنوز UI/API اجرایی برای انتخاب سناریو ندارد و ماتریس کامل چند Slot/روز را خودکار اجرا نمی‌کند؛ برای همین در وضعیت «زیرساخت محاسباتی پیاده‌سازی‌شده، اجرای Validation کامل باقی‌مانده» ثبت می‌شود.


---

## 10. اصلاحات رابط کاربری و وضعیت به‌روزشده — 2026-12-04

این بخش وضعیت را بر اساس کد فعلی شاخه `baseline-v4` به‌روزرسانی می‌کند. در صورت اختلاف با جدول‌های قدیمی‌تر همین سند، این بخش جدیدتر ملاک است.

### اصلاحات انجام‌شده در کد داشبورد

- **Actual دوگانه:** در نمودار Shad/Rubika، خط Raw مستقل فقط زمانی به‌عنوان مسیر جایگزین رسم می‌شود که Actual در خروجی V4 هنوز حاضر نباشد. وقتی Actual از V4 موجود است، همان یک مسیر رسم می‌شود. خاموش کردن Toggle مربوط به Actual اکنون هر دو مسیر را کنترل می‌کند.
- **Legend باندها:** وجود Inner، Warning و Critical مستقل بررسی می‌شود. نمایش هرکدام دیگر به وجود Warning وابسته نیست؛ بنابراین Inner یا Critical به‌تنهایی نیز در Legend معرفی می‌شود.
- **نمودار Z:** یک نمودار تشخیصی جداگانه برای Z مسیرهای Near، Middle، Reference-24h، Reference-8h و Reference-EWMA اضافه شده است.
- **نمودار Residual:** اختلاف Actual و Expected برای همین مسیرها در نموداری جداگانه نمایش داده می‌شود. Residual مثبت یعنی Actual بالاتر از Expected و Residual منفی یعنی پایین‌تر از Expected.
- **Forecast در UI:** دو سناریوی Persistence و Reversion برای افق‌های ۲، ۶ و ۱۰ دقیقه به شکل نمودار مقایسه‌ای نمایش داده می‌شوند. این خروجی همچنان Candidate است و پیش‌بینی تأییدشده محسوب نمی‌شود.
- **Detector markerها:** به‌صورت پیش‌فرض خاموش‌اند و فقط با انتخاب صریح کاربر نمایش داده می‌شوند. وضعیت آن‌ها همچنان `EXPERIMENTAL_UNCALIBRATED` است و هیچ اتصال به Core/Alarm ندارد.
- **واحد و Semantic:** Export پنل Grafana برای آیتم Traffic با شناسه 771910 واحد نمایشی `bps` را نشان می‌دهد؛ Registry اکنون `unit=bps` و `semantic=traffic_rate` دارد. پنل Sessions با شناسه 771818 از قالب `short` استفاده می‌کند که واحد فیزیکی نیست؛ Registry آن را `unit=count` و `semantic=session_count` ثبت می‌کند. مقدار Raw همچنان بدون تبدیل نمایش داده می‌شود. تطبیق نهایی با تنظیمات خود Item در Zabbix هنوز لازم است.

### وضعیت موارد باز

| موضوع | وضعیت فعلی | توضیح |
|---|---|---|
| هزینه Full Replay بعد از تغییر Raw | بهینه‌سازی اولیه انجام شد؛ Checkpoint هنوز باز است | برای Artifact کامل READY با 720 Slot پشتیبانی‌شده، Replay اکنون فقط Holdout مستقل حدود ۲۹ روزه به‌علاوه ۲۷ ساعت سابقه لازم برای Seed کردن Referenceها را می‌خواند؛ ۴۲ روز Training دوباره Replay نمی‌شود. Artifact ناقص/Degraded همچنان مسیر کامل Causal را می‌گیرد. تغییر Raw در Holdout هنوز کل پنجره Holdout را Replay می‌کند؛ ادامه افزایشی از Checkpoint هنوز پیاده‌سازی نشده است. |
| تأیید Unit و Semantic | Metadata از Grafana ثبت شد؛ تأیید Item در Zabbix باز است | Traffic از پنل Grafana با bps و traffic_rate ثبت شده؛ Sessions به‌صورت count و session_count ثبت شده است. تنظیمات خود Item در Zabbix هنوز باید با Export پنل تطبیق داده شود. |
| اعتبارسنجی Detector | Review-only | Markerها از مسیر دید عملیاتی جدا شده‌اند. تا داشتن رخدادهای برچسب‌خورده و معیارهای False Events/Day، Detection Delay و Recall، مجاز به معرفی به‌عنوان Detector عملیاتی نیستند. |
| اعتبارسنجی Forecast | Review-only | نمودار سناریوها نمایش داده می‌شود؛ مقایسه عددی روی Holdout با روش‌های ساده Persistence/Reversion هنوز باید انجام شود. |
| مسیرهای قدیمی Dashboard | پاک‌سازی شد | شاخه Shad/Rubika مسیر مستقل V4 را زودتر اجرا می‌کند؛ fallback قدیمی و غیرقابل‌دسترسی Shad/Rubika از ادامه مسیر مشترک حذف شد. مسیرهای DCN، MCI-WAN و Keyhan همچنان مسیر منبع و Baseline خود را دارند. |
| Replay/Live parity | نیازمند پذیرش | وجود مسیر Replay و Live به‌تنهایی برابری عددی آن‌ها را ثابت نمی‌کند؛ پذیرش عددی روی محیط واقعی هنوز لازم است. |

### توضیح ساده برای خواندن نمودارهای تشخیصی

- **Z:** نشان می‌دهد اختلاف فعلی نسبت به میزان خطای معمول همان مدل چقدر بزرگ است؛ Z مثبت یعنی بالاتر از انتظار و Z منفی یعنی پایین‌تر از انتظار. Z بدون Calibration معتبر باید خالی بماند.
- **Residual:** اختلاف خام Actual و Expected است و در واحد خود Metric بیان می‌شود. چون واحد Metric هنوز تأیید نشده، فعلاً فقط مقدار عددی نمایش داده می‌شود.
- **Persistence:** سناریویی است که فرض می‌کند مقدار فعلی برای چند گام بعد ثابت می‌ماند.
- **Reversion:** سناریویی است که فرض می‌کند اختلاف فعلی به‌تدریج به سمت Expected برمی‌گردد.
- این دو Forecast صرفاً دو فرض مقایسه‌ای هستند؛ هیچ‌کدام تا زمان ارزیابی روی داده‌های کنارگذاشته‌شده، پیش‌بینی قابل اتکا نیستند.

### بهینه‌سازی Replay — 2026-12-04

- اگر Artifact فعال READY باشد، هر 720 Slot Seasonal را داشته باشد و پوشش Slot آن حداقل 99.9% باشد، Replay از حدود 27 ساعت پیش از Cutoff آموزش شروع می‌شود.
- این سابقه فقط برای آماده‌سازی Reference-24h، Reference-8h و EWMA استفاده می‌شود؛ سپس Expectedها و Calibration روی Holdout مستقل محاسبه می‌شوند.
- پنجره محاسباتی در این حالت از حدود 72 روز به حدود 29 روز کاهش می‌یابد. اگر Artifact کامل نباشد، سیستم برای حفظ رفتار صحیح به Full Causal Replay قبلی برمی‌گردد.
- نسخه Engine افزایش یافته تا Cacheهای قدیمی با پنجره و منطق قبلی دوباره استفاده نشوند.
- **محدودیت باقی‌مانده:** هر تغییر مؤثر در Raw هنوز Replay کل Holdout را از ابتدا اجرا می‌کند. Checkpoint و ادامه افزایشی Tail هنوز وجود ندارد.

**محدودیت اعتبارسنجی این به‌روزرسانی:** تغییرات در منبع کد ثبت شده‌اند؛ تا اجرای Build تولیدی Frontend و مشاهده روی سرور واقعی، رندر نهایی Production تأییدشده تلقی نمی‌شود. اجرای تست‌ها و پذیرش عددی روی داده واقعی در این مرحله انجام نشده است.


### پاک‌سازی مسیر غیرقابل‌دسترسی Dashboard — 2026-12-04

- مسیر مستقل Shad/Rubika در ابتدای Refresh داده Raw را از SQLite V4 می‌خواند، Overlay را جداگانه بارگذاری می‌کند و از تابع Refresh خارج می‌شود.
- پس از این خروج زودهنگام، fallback قدیمی Shad/Rubika در ادامه همان تابع دیگر قابل اجرا نبود. بخش‌های مربوط به دریافت Legacy Shad/Rubika، درخواست V4 دوم و ادغام مجدد آن‌ها حذف شدند.
- مسیرهای DCN، MCI-WAN و Keyhan حفظ شدند؛ درخواست Baseline آن‌ها همچنان مستقل و پس از نمایش Raw اجرا می‌شود.
- این پاک‌سازی رفتار مسیر مستقل Shad/Rubika را تغییر نمی‌دهد و فقط شاخه مرده را از نگهداری خارج می‌کند.


---

## 13. ممیزی زنجیره Collector V4 و مرزبندی داشبورد — 2026-12-05

### اصلاحات پایداری Collector V4

- **بازیابی جزئی در Payload Split:** اگر Grafana پاسخ یک Chunk بزرگ را رد کند، Collector آن را بازگشتی تقسیم می‌کند. اکنون موفقیت یک شاخه مستقل از شکست شاخه دیگر ذخیره می‌شود؛ داده موفق از دست نمی‌رود و فقط بازه ناموفق در Ledger باقی می‌ماند.
- **طبقه‌بندی Retry:** Timeout، خطای شبکه، JSON ناقص، HTTP 408/425/429 و 5xx قابل Retry هستند. خطاهای احراز هویت، تنظیمات، Query/Schema و Payload بیش‌ازحد بزرگ در حداقل اندازه Chunk، به وضعیت `blocked` می‌روند و هر دو دقیقه بی‌دلیل تکرار نمی‌شوند.
- **Preflight پایدار:** خطای خواندن Query یا ساخت Client/احراز هویت بعد از ثبت محدوده Initial Backfill، Chunkهای مربوط را `blocked` می‌کند. پس از اصلاح تنظیمات، Operator با `--retry-exhausted` آن‌ها را آگاهانه به صف برمی‌گرداند.
- **اعتبارسنجی پیش از اجرا:** دستور `collector_v4.collector --check` شناسه‌های یکتا، Item ID عددی، مسیر امن Query، نوع MySQL/raw-table و تطبیق دقیق `zabbix.history_uint` و Item ID را بدون اتصال به Grafana بررسی می‌کند. اسکریپت راه‌اندازی V4 و CI نیز این Check را اجرا می‌کنند.
- **بستن Recovery اولیه:** اگر Initial Run با وضعیت `error` متوقف شده باشد، پس از موفقیت Recovery و صفر شدن Chunkهای unresolved، وضعیت Initial نیز به Success ارتقا می‌یابد.
- **آمار Duplicate:** تکرار Timestamp در یک پاسخ، حتی اگر آن Timestamp از قبل در Hot/Cold وجود داشته باشد، در شمارنده `duplicates_in_batch` ثبت می‌شود.
- **معنای Last Successful:** اجرای `partial` یا `partial_history` دیگر زمان آخرین موفقیت کامل را جلو نمی‌برد؛ زمان آخرین تلاش جداگانه ثبت می‌شود و فقط `success`/`success_with_quality_warnings` مقدار `last_successful_collection_utc` را به‌روزرسانی می‌کند.
- **Retention واقعی Ledger:** Chunkهای موفق پس از دوره نگهداری، حتی اگر هشدار کیفیت داشته باشند، پاک می‌شوند؛ Chunkهای unresolved/blocked حفظ می‌شوند. مشاهده‌های تکراری Conflict پس از Retention فشرده می‌شوند و یک Marker برای هر Timestamp متعارض باقی می‌ماند تا حذف از مدل حفظ شود.
- **شمارش درخواست‌های Split:** تعداد واقعی درخواست‌های Grafana در درخت Split ثبت می‌شود؛ با تعداد Retry اشتباه گرفته نمی‌شود.
- **نوشتن اتمیک مقاوم به Windows Lock:** Metadata مربوط به Collector V4، Artifact و Pointerهای Builder، Build Jobها، Active Pointer و Replay Cache از Writer اتمیک مشترک و مقاوم به قفل‌های موقت Windows استفاده می‌کنند. در صورت شکست نهایی، فایل مرحله‌ای کامل حفظ می‌شود و JSON ناقص جایگزین فایل قبلی نمی‌شود.

### مرزبندی واقعی Shad/Rubika Dashboard و Formula V4

- صفحه Shad/Rubika در وضعیت فعلی، Actual را از Raw Hot/Cold می‌خواند و Forecast پنج‌گامی را مستقلاً در لایه وب می‌سازد. این مسیر عمداً Baseline تاریخی، Formula V4 Replay و Core Alarm را فراخوانی نمی‌کند؛ با تصمیم قبلی درباره مستقل بودن Forecast سازگار است.
- صفحه `Build Baseline V4` فقط Artifact اولیه را می‌سازد و وضعیت Build/Run را نمایش می‌دهد. ساخت Artifact به‌تنهایی به معنی Calibration نهایی یا فعال شدن Active Pointer نیست.
- API مربوط به `/api/baseline-v4/live` و منطق Replay/فعال‌سازی Candidate در Backend وجود دارند؛ اما در UI فعلی Shad/Rubika فراخوانی نمی‌شوند. بنابراین نباید ادعا شود که خطوط Seasonal/Near/Middle/Reference یا Diagnostics مربوط به Replay در همین داشبورد فعلی نمایش داده می‌شوند. اتصال یک نمای جداگانه برای Replay، اگر موردنیاز باشد، باید مستقل از Forecast طراحی شود.
- غیرفعال بودن دو Series شاد/روبیکا در `config/collector.json` عمدی است: مالک جمع‌آوری آن‌ها Collector مستقل V4 و `collector_v4/registry.json` است. فعال‌کردن هم‌زمان آن‌ها در Collector قدیمی خطر جمع‌آوری دوگانه و دو منبع داده را ایجاد می‌کند.
- Queryهای V4 به `zabbix.history_uint` و Item IDهای 771910 (Traffic) و 771818 (Sessions) اشاره می‌کنند و با Registry تطبیق دارند. Metadata نمایشی فعلی Traffic را `bps` و Sessions را `count` می‌داند؛ تطبیق نهایی این Semantic/Unit با تنظیمات خود Item در Zabbix همچنان پذیرش محیطی می‌خواهد.

### محدودیت اعتبارسنجی

- CI روی Repository، تست‌های واحد/قراردادی و Build تولیدی Frontend را اجرا می‌کند؛ این‌ها جای آزمون واقعی Grafana، تأخیر منبع، Restart ویندوز، قفل فایل Antivirus و مشاهده نمودار پس از Deploy را نمی‌گیرند.
- هیچ تغییری به `main`، Collector قدیمی، Bus عملیاتی یا Core Alarm منتقل نشده است. تغییرات این ممیزی فقط روی شاخه `baseline-v4` هستند.
