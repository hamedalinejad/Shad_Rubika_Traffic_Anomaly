# گزارش تکمیلی ممیزی و اصلاحات V3 — Collector V4 / Baseline / Shad-Rubika Dashboard

**مبنای کار:** نسخه `HOTFIX4_REMEDIATED_V2` و سورس موجود در همین بسته.  
**هدف:** بستن باگ‌های باقی‌مانده با حداقل تغییر، بدون بازنویسی معماری، تغییر Formula V4 یا دست‌کاری داده‌های عملیاتی.

## ۱. نتیجه کلی

در بازبینی مجدد، یک باگ واقعی در مسیر خواندن Metadata پیدا و بازتولید شد. علاوه بر آن، چند نقص در اولویت Live هنگام Backfill اولیه، Fresh/Stale در اولین نمایش داشبورد، حفظ Zoom دستی و آماده‌سازی اولیه Baseline باقی مانده بود.

این موارد در V3 با تغییرات محدود اصلاح شدند. ساختار SQLite، داده‌های خام، Checkpointها، Item IDها، Queryهای Grafana و فرمول‌های Baseline تغییر نکرده‌اند.

## ۲. باگ‌ها و اصلاحات انجام‌شده

### V3-01 — Crash در صورت خرابی یا نامعتبر بودن `metadata.json`

**فایل:** `collector_v4/baseline_source.py`

- متغیر Metadata پیش از خواندن با مقدار پیش‌فرض معتبر مقداردهی می‌شود.
- JSON باید یک Object باشد؛ JSON معتبر ولی با نوع اشتباه (مثلاً Array) نیز به‌عنوان Metadata نامعتبر شناخته می‌شود.
- `initial_collection` نیز فقط در صورت Object بودن خوانده می‌شود.
- `chunk_days` در صورت مقدار نامعتبر با مقدار تشخیصی محافظه‌کارانه ۵ روز جایگزین می‌شود.
- خرابی Metadata دیگر خواندن Raw Telemetry را با `UnboundLocalError` متوقف نمی‌کند.
- در عین حال `metadata_available=False` حفظ می‌شود؛ بنابراین Baseline Startup Readiness به‌اشتباه تاریخچه را کامل اعلام نمی‌کند.

**بازآزمایی:** با Metadata خراب (`{broken`) خطای `UnboundLocalError` در نسخه قبلی بازتولید شد. پس از اصلاح، Snapshot داده‌ها بدون Crash خوانده شد و Metadata به‌درستی unavailable گزارش شد. JSON با نوع Array نیز جداگانه تست شد.

**تصحیح گزارش قبلی:** نتیجه‌گیری قبلی مبنی بر اینکه این باگ در سورس قابل تأیید نیست، دقیق نبود. بازتولید مستقیم آن را تأیید کرد و در V3 اصلاح شد.

### V3-02 — اولویت واقعی Live در اولین Backfill

**فایل:** `collector_v4/collector.py`

در حالت `initial`، تمام `current_ranges` در عمل Chunkهای تاریخچه ۱۰۰روزه بودند؛ بنابراین عبارت «current tail first» به‌تنهایی تضمین نمی‌کرد که داده جاری قبل از Backfill دریافت شود.

اصلاح:

- یک بازه کوتاه Live مستقل، حداکثر ۳۰ دقیقه و متناسب با `max_source_lag_seconds`، در ابتدای صف قرار می‌گیرد.
- این بازه به‌عنوان `historical_backfill` ثبت نمی‌شود.
- Chunkهای واقعی تاریخچه همچنان با مرزها و قرارداد اولیه خود ثبت می‌شوند.
- در اولین Backfill نیز Chunkهای تاریخی از Shared Recovery Semaphore عبور می‌کنند؛ در نتیجه تمام ظرفیت Grafana را اشغال نمی‌کنند.
- حداقل دو ظرفیت درخواست Grafana لازم است. اگر `max_concurrent_grafana_requests` برابر ۱ باشد، Scheduler با پیام روشن متوقف می‌شود تا Live در پشت Recovery قرار نگیرد.

این تغییر فقط یک درخواست کوتاه اضافی برای هر گراف در اولین Backfill ایجاد می‌کند؛ فرمول، تعداد روزهای تاریخچه، اندازه Chunkهای تاریخی و وضعیت نهایی Baseline تغییر نمی‌کند.

### V3-03 — Fresh/Stale از همان اولین نمایش و پس از خطای دریافت

**فایل:** `web-dashboard/src/SourceDashboardPage.tsx`

- وضعیت دو سیگنال اصلی از سن آخرین Timestamp واقعی محاسبه می‌شود.
- این محاسبه در Snapshot اولیه، پس از تکمیل Enrichment، پس از Tail Refresh و هنگام خطای Tail Refresh انجام می‌شود.
- اگر منبع دریافت قطع شود، داده‌های قبلی حذف نمی‌شوند؛ اما با گذشت زمان، وضعیت به `stale` تغییر می‌کند.
- آستانه فعلی UI همان ۷ دقیقه باقی مانده است.

**تفکیک سیاست‌ها:** `max_source_lag_seconds=1800` در Collector، سیاست پذیرش/طبقه‌بندی Observation در زمان ذخیره است؛ آستانه ۷ دقیقه UI برای تشخیص کهنگی Feed زنده کارشناس است. این دو الزاماً یک مفهوم نیستند و در V3 به‌صورت بی‌دلیل یکسان نشده‌اند.

### V3-04 — حذف درخواست غیرضروری Core Baseline برای Shad/Rubika

**فایل:** `web-dashboard/src/SourceDashboardPage.tsx`

در صفحه Shad/Rubika منبع عملیاتی Baseline، Formula V4 Shadow روی SQLite کالکتور V4 است. درخواست جداگانه Core Baseline برای این دو سری هیچ نقشی در نمودار Formula-only نداشت.

در V3 این درخواست برای Shad/Rubika Skip شده است؛ سایر داشبوردها همچنان مسیر قبلی خود را دارند. این کار فقط بار و I/O غیرضروری را حذف می‌کند.

### V3-05 — حفظ Zoom و Pan دستی نمودار

**فایل:** `web-dashboard/src/FormulaV3AnalysisChart.tsx`

- Wheel و Drag واقعی کاربر در نمودار اصلی و نمودار S95 تشخیص داده می‌شوند.
- پس از تعامل دستی، حالت Auto-Fit خاموش و Range به `custom` تغییر می‌کند.
- ورود داده جدید دیگر نباید Zoom/Pan دستی را به Fit کامل برگرداند.
- کلیک ساده برای جابه‌جایی Crosshair به‌تنهایی حالت Auto-Fit را خاموش نمی‌کند.
- Event Listenerها هنگام Unmount حذف می‌شوند.

### V3-06 — Retry محدود برای آماده‌سازی اولیه Baseline

**فایل:** `run_dashboard.py`

- خطای موقت در Readiness Check باعث Crash شدن Thread پس‌زمینه نمی‌شود.
- پس از آماده بودن تاریخچه، آماده‌سازی Visual Checkpoint حداکثر سه بار اجرا می‌شود.
- فاصله Retryها ۱۰ و ۲۰ ثانیه است.
- در صورت شکست قطعی پس از سه تلاش، Dashboard فعال می‌ماند و پیام روشن ثبت می‌شود؛ حلقه بی‌پایان یا مصرف منابع دائمی ایجاد نمی‌شود.
- Payload برگشتی نامعتبر نیز به‌صورت کنترل‌شده مدیریت می‌شود.

### V3-07 — کد خروج صحیح برای فرمان Retry دستی

**فایل:** `collector_v4/collector.py`

فرمان `--retry-exhausted` در صورت عدم امکان به‌روزرسانی یک یا چند Graph اکنون Exit Code غیرصفر می‌دهد. بنابراین Script یا اپراتور دیگر نمی‌تواند خطای قفل/دسترسی را با نتیجه موفق اشتباه بگیرد.

### V3-08 — خلوت‌کردن نمای NOC بدون افزودن قابلیت جدید

**فایل:** `web-dashboard/src/SourceDashboardPage.tsx`

در حالت Formula-only شاد/روبیکا، کارت‌های مدیریتی WAPE/مقایسه هفتگی و شمارنده Core Active Baseline نمایش داده نمی‌شوند. این اطلاعات به صحت نمایش دو سیگنال کمک مستقیمی نمی‌کردند و شمارنده Core نیز در این صفحه مرجع عملیاتی نیست. عنوان صفحه نیز به `Shad/Rubika Live Baseline` تغییر می‌کند. کارت‌های هر سیگنال، مقدار آخر، وضعیت Feed و نمودار Observed/Base/Expected/Bands حفظ شده‌اند.

## ۳. فایل‌های تغییرکرده

- `collector_v4/baseline_source.py`
- `collector_v4/collector.py`
- `run_dashboard.py`
- `web-dashboard/src/SourceDashboardPage.tsx`
- `web-dashboard/src/FormulaV3AnalysisChart.tsx`
- `tests/test_baseline_v4_source.py`
- `tests/test_collector_v4.py`
- `tests/test_dashboard_startup.py` (جدید)
- `AUDIT_AND_REMEDIATION_REPORT_V3_FA.md`
- `BASELINE_OPERATION_GUIDE_FA.md`
- `HOTFIX4_CHANGELOG_FA.md`
- `FRONTEND_BUILD_REQUIRED.txt`

## ۴. تست‌ها و شواهد

| آزمون | نتیجه |
|---|---:|
| تست‌های Collector V4، Baseline Source، Ownership، Dashboard Startup، Background API، Schema، Shadow Job و Source History | **۷۴ موفق** |
| دو تست منتخب Incremental بزرگ و برابری Batch با Append یک‌مرحله‌ای | **۲ موفق** |
| تست‌های Formula V4 Build Pipeline | **۴ موفق** |
| Python `compileall` برای فایل‌های تغییرکرده | **موفق** |
| TypeScript `transpileModule` برای دو TSX تغییرکرده | **Syntax موفق** |
| تست Metadata خراب و JSON با نوع نامعتبر | **موفق** |
| تست Live Tail قبل از Backfill و محدودسازی Recovery | **موفق** |
| تست Retry محدود Startup Worker | **موفق** |

**جمع تست‌های هدفمند موفق در گروه‌های فوق: ۸۰ تست.** این عدد به معنی اجرای کامل همه تست‌های مخزن نیست.

### محدودیت‌ها و تست‌های انجام‌نشده

- در `tests/test_baseline_integrity.py`، ۶ تست موفق و ۸ تست به‌علت نبود هر دو موتور Parquet یعنی `pyarrow` و `fastparquet` با ImportError متوقف شدند؛ این ۸ مورد Assertion Failure نبودند.
- اجرای کامل تست‌های سنگین Walk-forward/Local Volatility و برخی تست‌های Level Mask در زمان مجاز محیط تکمیل نشد. دو تست منتخب Batch Incremental به‌صورت مستقل موفق شدند.
- نصب `npm ci` در محیط بررسی تا سقف زمان اجرا تکمیل نشد. بنابراین Full TypeScript type-check و Vite Build اجرا نشدند.
- `transpileModule` فقط Syntax TSX را بررسی می‌کند؛ جایگزین Type-check کامل نیست.
- `web-dashboard/dist` در این مرحله بازسازی نشده است. تغییرات UI تا زمان Build در محیط مقصد فعال نمی‌شوند.
- دیتابیس واقعی Hot/Cold، دسترسی Grafana و شرایط عملیاتی NOC در محیط بررسی موجود نبودند؛ بنابراین Replay واقعی ۱۰۰روزه، پوشش ۹۵٪ و آزمون Stop/Restart واقعی تأیید نشده‌اند.

## ۵. مواردی که عمداً تغییر نکردند

- Formula V4، Seasonal Base، Adaptive Level، Winsorization، Calibration و Quantileها.
- پارامترهای Traffic و Sessions.
- Item IDها: Traffic `771910` و Sessions `771818`.
- Queryها و Aliasهای Grafana.
- Cadence دو دقیقه‌ای، تاریخچه ۱۰۰روزه و Chunk پنج‌روزه.
- داده‌های Raw، فایل‌های SQLite، Hot/Cold، Checkpoint و Baseline Cache.
- Core Active Baseline و منطق انتشار آن.
- آلارم، سیستم تشخیص علت و قابلیت‌های جدید خارج از محدوده.

## ۶. اقدام لازم پیش از نصب

در محیط مقصد:

```bat
cd web-dashboard
npm ci
npm run build
```

سپس باید خروجی `web-dashboard/dist` جدید با نسخه موجود جایگزین شود. پس از آن آزمون‌های عملیاتی زیر اجرا شوند:

1. فقط یک حلقه V4 فعال باشد و Legacy دو سیگنال Shad/Rubika را دریافت نکند.
2. هنگام Backfill اولیه، Live tail بدون انتظار برای تکمیل تاریخچه دریافت شود.
3. Baseline از تاریخچه کامل و معتبر ساخته شود.
4. Stop/Restart در توقف‌های ۱، ۸ و ۲۴ساعته انجام شود.
5. خروجی Incremental و Full Replay روی داده واقعی مقایسه شود.
6. پوشش و پهنای باند ۹۵٪ در کل روز و بازه‌های دوساعته اندازه‌گیری شود.
7. Zoom دستی و Crosshair هنگام ورود داده جدید حفظ شوند.

## ۷. وضعیت تحویل

**وضعیت V3: اصلاحات سورس و تست‌های هدفمند انجام شده‌اند؛ Build کامل Frontend و تأیید عملیاتی نهایی باقی است.**

این بسته را بدون Build و آزمون روی دیتابیس عملیاتی، نسخه نهایی Production تلقی نکنید.
