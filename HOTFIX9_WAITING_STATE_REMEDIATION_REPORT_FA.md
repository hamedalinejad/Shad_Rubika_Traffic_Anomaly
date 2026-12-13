# گزارش فنی HOTFIX9 — رفع انتظار دائمی Initial Backfill و ادامه خودکار Baseline

## خلاصه اجرایی

در بازبینی زنجیره کامل مشخص شد عبارت `waiting_for_initial_backfill` در دو مسیر مستقل تولید می‌شود و هر دو مسیر یک نقص چرخه عمر داشتند:

1. **Baseline Studio Worker:** اگر پنجره داده به ۹۸٪ نمی‌رسید، Worker یک بار Readiness را بررسی می‌کرد، Manifest را روی `waiting_for_initial_backfill` می‌گذاشت و با Exit Code صفر خارج می‌شد. هیچ فرآیند فعالی باقی نمی‌ماند تا پس از تکمیل Collector دوباره Baseline را ادامه دهد.
2. **Live Formula V4 API:** اگر Readiness آماده نبود، API فقط یک پاسخ انتظار بدون `calculation_id` برمی‌گرداند. Frontend فقط `shadow_processing` را Poll می‌کرد؛ بنابراین برای وضعیت انتظار هیچ مسیر قابل اتکایی جهت بررسی مجدد و شروع خودکار مدل وجود نداشت.

این دو نقص در HOTFIX9 اصلاح شدند. هدف تغییر، حذف پیام انتظار نیست؛ هدف این است که انتظار قابل مشاهده، قابل لغو و خودکار قابل ادامه باشد.

---

## ۱. اصلاح Baseline Studio Worker

**فایل:** `src/baseline_worker.py`

### رفتار قبلی
- فقط یک بار Coverage هر دو Graph بررسی می‌شد.
- اگر هرکدام زیر حداقل Coverage بود، Worker وضعیت انتظار را ثبت می‌کرد و خاتمه می‌یافت.
- Baseline تا زمانی که اپراتور دوباره Build را اجرا نمی‌کرد، شروع نمی‌شد.
- اگر انتظار چند روز طول می‌کشید، پنجره ۱۰۰روزه‌ای که در ابتدای اجرا محاسبه شده بود نیز کهنه می‌شد.

### رفتار HOTFIX9
- Worker تا آماده‌شدن هر دو Graph در حالت انتظار فعال می‌ماند.
- هر ۳۰ ثانیه Readiness هر دو Graph را دوباره بررسی می‌کند.
- در هر بررسی، مرز پنجره Rolling دوباره از زمان جاری محاسبه می‌شود؛ پنجره‌ای که چند روز قبل ساخته شده بود، به Snapshot نهایی منتقل نمی‌شود.
- پس از رسیدن هر دو Graph به حداقل Coverage و شرط پوشش ابتدا/انتهای پنجره، همان Run به مرحله Snapshot می‌رود و Replay را ادامه می‌دهد.
- هنگام انتظار، SQLite connection یا file lock نگه داشته نمی‌شود.
- `Request stop` در حداکثر حدود یک ثانیه پاسخ داده می‌شود.
- Manifest هر ۳۰ ثانیه به‌روز می‌شود و وضعیت هر Graph، Coverage، تعداد Slotهای مفقود، وضعیت Retry، Blocked و تازگی Collector را ثبت می‌کند.
- زمان پایان Run هنگام انتظار ثبت نمی‌شود؛ Run به‌عنوان کار فعال قابل مشاهده باقی می‌ماند.

### جلوگیری از انتظار یتیم
در `web-dashboard/dashboard_api/baseline_builder.py`:
- Run با وضعیت انتظار فقط وقتی Active محسوب می‌شود که PID Worker واقعاً زنده باشد.
- اگر Worker در زمان انتظار از بین رفته باشد، Manifest به‌صورت روشن به `failed` تغییر می‌کند؛ دیگر یک Waiting قدیمی و بی‌صاحب برای همیشه نمایش داده نمی‌شود.
- پس از Restart سرور Dashboard نیز Worker زنده با وضعیت انتظار دوباره شناسایی می‌شود.

---

## ۲. اصلاح Live Formula V4 Waiting Lifecycle

**فایل‌ها:**
- `web-dashboard/dashboard_api/baseline_builder.py`
- `web-dashboard/src/SourceDashboardPage.tsx`

### رفتار قبلی
- Gate تاریخچه ناقص، پاسخ `waiting_for_initial_backfill` بدون شناسه محاسبه برمی‌گرداند.
- درخواست در صف قابل Poll قرار نمی‌گرفت.
- `formulaV4Pending` فقط `shadow_processing` را می‌شناخت.
- وقتی Collector بعداً داده را کامل می‌کرد، ممکن بود هیچ درخواست تازه‌ای برای شروع مدل ارسال نشود.

### رفتار HOTFIX9
- هر درخواست منتظر یک `calculation_id` پایدار دریافت می‌کند.
- آخرین Payload و Series IDهای آن در یک Waiting Job سبک نگهداری می‌شوند؛ این Waiting Job از تنها Worker سنگین Formula استفاده نمی‌کند.
- Frontend وضعیت انتظار را هر ۳۰ ثانیه Poll می‌کند.
- Status API هر ۲۵ ثانیه حداکثر یک بار Gate را دوباره ارزیابی می‌کند؛ درخواست‌های هم‌زمان نیز با Lock و `poll_in_flight` کنترل می‌شوند.
- به‌محض آماده‌شدن هر دو Graph، Payload ذخیره‌شده خودکار به Background Executor فرستاده می‌شود.
- Frontend گذار `WAITING → MODEL CALCULATING → READY/FAILED` را نمایش می‌دهد.
- در صورت Restart API و از بین رفتن حافظه Job، Frontend Timestampهای همان Batch را دوباره صف‌بندی می‌کند تا Waiting Job مجدداً ثبت شود.
- اگر یک محاسبه قدیمی هنوز در حال اجرا باشد، درخواست جدید به‌صورت محدود منتظر آزادشدن همان Worker می‌ماند؛ محاسبه موازی ناخواسته ایجاد نمی‌شود.

### وضعیت قابل مشاهده در نمودار
- `LIVE · WAITING FOR HISTORY`
- `LIVE · MODEL CALCULATING`
- `LIVE · FULLY READY`
- `LIVE · CALCULATION FAILED`

علت انتظار نیز زیر نمودار نمایش داده می‌شود.

---

## ۳. بهبود Baseline Studio UI

**فایل‌ها:**
- `web-dashboard/src/BaselineStudioPage.tsx`
- `web-dashboard/src/App.css`

هنگام انتظار، کارت تشخیصی زیر نمایش داده می‌شود:
- Coverage فعلی در برابر حداقل ۹۸٪
- تعداد Slotهای مفقود
- تعداد Retryهای Due و Backoff
- تعداد Chunkهای Blocked
- وضعیت تازگی Collector
- زمان آخرین و بررسی بعدی
- اقدام پیشنهادی برای اپراتور

وضعیت انتظار Badge مشخص دارد. دکمه Stop در زمان انتظار فعال می‌ماند و دکمه Start به‌علت فعال‌بودن Worker، از ساخت Run تکراری جلوگیری می‌کند.

---

## ۴. چه چیزهایی تغییر نکرده‌اند؟

- فرمول Formula V4 و منطق Seasonal Base / Adaptive Level / Calibration.
- حداقل Coverage برابر ۹۸٪.
- تاریخچه ۱۰۰روزه تنظیم‌شده و شرط ابتدا/انتهای پنجره.
- سیاست Retry و Backoff نسخه V8.
- Grafana Item IDها و Queryها.
- Cadence دو دقیقه‌ای و Slot Phase.
- SQLite Schema، Hot/Cold، Raw Data، Metadata و Checkpointها.
- هیچ Baseline ناقصی منتشر نمی‌شود.
- هیچ داده‌ای حذف، بازنویسی یا دوباره دانلود اجباری نشده است.

---

## ۵. آزمون‌ها و اعتبارسنجی

| آزمون | نتیجه |
|---|---|
| Baseline Worker از حالت Waiting دوباره Readiness را بررسی می‌کند | PASS |
| پس از Ready شدن منبع، همان Worker به Snapshot ادامه می‌دهد | PASS |
| Stop هنگام انتظار | PASS |
| API در Waiting شناسه پایدار می‌دهد | PASS |
| API در Waiting محاسبه سنگین را اجرا نمی‌کند | PASS |
| Status Poll پس از Ready شدن، محاسبه را شروع می‌کند | PASS |
| محاسبه قبلی، Worker سنگین دوم ایجاد نمی‌کند | PASS |
| Worker انتظار از دست‌رفته به‌عنوان Failed تشخیص داده می‌شود | PASS |
| Collector، Baseline Source و Background API suite | ۷۸ تست موفق |
| Python Compile برای فایل‌های اجرایی تغییرکرده | PASS |
| TypeScript/TSX syntax transpilation برای دو فایل UI | PASS |

### محدودیت اعتبارسنجی
- `npm run build` در این محیط اجرا نشد؛ `web-dashboard/node_modules` در محیط بررسی موجود نبود. Syntax دو فایل TSX با TypeScript transpile بررسی شد، اما Type-check کامل و Vite production build باید در محیط مقصد انجام شود.
- دیتابیس عملیاتی Hot/Cold و اتصال واقعی Grafana در این محیط موجود نبود؛ بنابراین گذار واقعی Coverage به ۹۸٪ و تکمیل Build روی سرور هنوز تأیید عملیاتی نشده است.
- تست‌ها روی کد و داده‌های آزمایشی اجرا شدند؛ ۷۸ تست موفق به معنی تأیید داده واقعی سرور نیست.

---

## ۶. فایل‌های Runtime تغییرکرده

1. `src/baseline_worker.py`
2. `web-dashboard/dashboard_api/baseline_builder.py`
3. `web-dashboard/src/SourceDashboardPage.tsx`
4. `web-dashboard/src/BaselineStudioPage.tsx`
5. `web-dashboard/src/App.css`

فایل‌های تست:
- `tests/test_formula_v4_background_api.py`
- `tests/test_baseline_worker_readiness.py` (جدید)

---

## ۷. نصب

1. از پروژه و پوشه `data` نسخه پشتیبان تهیه کنید.
2. Dashboard API را متوقف کنید.
3. پنج فایل Runtime بالا را با نسخه HOTFIX9 جایگزین کنید.
4. در `web-dashboard` اجرا کنید:

```powershell
npm ci
npm run build
```

5. Dashboard API را دوباره اجرا کنید.
6. Collector V4 را در صورت سالم و فعال بودن متوقف نکنید و نمونه دوم از آن اجرا نکنید.
7. Run قدیمی که در نسخه قبلی با `waiting_for_initial_backfill` خاتمه یافته، Worker فعالی ندارد؛ پس از نصب V9 یک بار `Start Baseline build` را بزنید. Run جدید در صورت ناقص بودن داده فعال می‌ماند و پس از Ready شدن خودکار ادامه می‌دهد.

دیتابیس، Metadata، Raw Data و Checkpointها را حذف نکنید.

---

## ۸. معیار پذیرش عملیاتی

کار فقط وقتی تأیید نهایی می‌شود که روی سرور واقعی:
1. Baseline Studio در Waiting بماند اما Worker زنده و قابل Stop باشد.
2. هر ۳۰ ثانیه Coverage و Recovery diagnostics به‌روز شوند.
3. با آماده‌شدن هر دو Graph، Snapshot بدون کلیک مجدد ساخته شود.
4. Formula V4 Live نیز از Waiting به Calculating و سپس Ready برود.
5. اگر Coverage زیر ۹۸٪ ماند، دلیل دقیق (Retry Backoff، Blocked، Collector Stale یا Source Gap Unqueued) نمایش داده شود و هیچ Snapshot ناقصی منتشر نشود.
