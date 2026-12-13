# HOTFIX4 — اصلاح خطاهای Baseline، دسترسی SQLite و سرعت Live

## محدوده

این Hotfix فقط خطاهای مشاهده‌شده در اجرای HOTFIX3 و مسیر عملیاتی دو نمودار `SHAD_RUBIKA_TRAFFIC` و `SHAD_RUBIKA_SESSIONS` را هدف می‌گیرد. منطق اصلی تشخیص، آستانه‌های هشدار، Queryهای Grafana و داده‌های تاریخی تغییر نکرده‌اند.

## اصلاحات

### 1) خطای قطعی `DAY_MS`

- ثابت `DAY_MS = 86_400_000` به `collector_v4/baseline_source.py` اضافه شد.
- تستی اضافه شد که مسیر اعتبارسنجی حداقل ۹۸ روز را اجرا می‌کند و اطمینان می‌دهد به‌جای `NameError` خطای سیاست تاریخچه (در بازه آزمایشی کوتاه) دریافت می‌شود.

### 2) دسترسی و قفل SQLite در Windows

- `GraphStore(initialize=False)` دیگر پوشه Graph را ایجاد یا تغییر نمی‌دهد؛ مسیر خواندن صرفاً خواندنی باقی می‌ماند.
- قفل‌های Collector و Dashboard به مسیر مشترک `data/graphs/.locks/` منتقل شدند تا فایل قفل قدیمی/Read-only داخل پوشه یک Graph نتواند خواندن یا نوشتن همان Graph را متوقف کند.
- اگر مسیر قفل پروژه به علت ACL یا Read-only بودن قابل باز شدن نباشد، از قفل جایگزین قطعی در پوشه Temp همان کاربر استفاده می‌شود. تمام پردازش‌های نسخه جدید برای یک Graph از همان مسیر قفل استفاده می‌کنند.
- خطاهای قفل اکنون مسیر دقیق فایل قفل را گزارش می‌کنند.
- انتظار قفل در مسیر خواندن Dashboard از ۶۰ ثانیه به حداکثر ۳ ثانیه کاهش یافت؛ انتظار SQLite read-only نیز از ۳۰ به ۵ ثانیه محدود شد تا درخواست HTTP بی‌دلیل معطل نماند.
- فاصله بازبینی آمادگی تاریخی در Worker پس‌زمینه داشبورد از ۶۰ به ۱۰ ثانیه کاهش یافت؛ این Worker هیچ‌گاه Listener وب را متوقف نمی‌کند.
- خطای PermissionError یا I/O هر Graph به‌صورت جداگانه ثبت می‌شود و باعث توقف Scheduler گراف دیگر نمی‌شود.
- فایل‌های قفل قدیمی حذف یا دستکاری نمی‌شوند.

### 3) اصلاح گلوگاه سرعت Incremental Formula V4

یک خطای پیچیدگی محاسباتی در `src/formula_v4_incremental.py` پیدا شد:

- داخل حلقه پیمایش تاریخچه، عبارت‌های `dict.get(key, [default] * history_length)` استفاده شده بود.
- در Python، مقدار پیش‌فرض `dict.get` حتی وقتی کلید وجود دارد نیز ابتدا ساخته می‌شود.
- در نتیجه برای هر ردیف تاریخچه، لیست‌های بزرگ ۷۲هزارعضوی دوباره ساخته می‌شدند؛ یعنی مسیر Incremental عملاً یک کار O(history²) غیرضروری انجام می‌داد.
- ستون‌های Calibration و Forecast Error یک‌بار پیش از حلقه گرفته می‌شوند.
- `history_bool_window` نیز دیگر برای هر فراخوانی یک لیست بزرگ پیش‌فرض نمی‌سازد.
- خروجی محاسباتی تغییر نکرده است؛ تست‌های برابری Batch و Incremental برای Expected، باندها، S95 و فیلدهای Level اجرا شدند.

### 4) کنترل Query سشن

- Query و Registry سشن تغییر داده نشدند.
- تست خودکار تأیید می‌کند که `SHAD_RUBIKA_SESSIONS` همچنان به `itemid=771818` و Alias برابر `Shad-Sessions` متصل است.
- `run_collector_v4.py --check` هر دو Query را معتبر شناخت؛ این دستور عمداً هیچ درخواست Grafana ارسال نمی‌کند.

### 5) ابزار تشخیص فقط‌خواندنی

فایل `scripts/diagnose_v4_runtime.py` اضافه شد.

- بدون گزینه `--grafana`: خواندن Hot/Cold SQLite از همان مسیر Dashboard و گزارش تعداد نقاط واجدشرایط، آخرین Timestamp و خطای دقیق مسیر.
- با گزینه `--grafana`: علاوه بر SQLite، یک Query فقط‌خواندنی ۳۰ دقیقه‌ای برای هر Graph به Grafana می‌فرستد تا معلوم شود مشکل از منبع، ذخیره‌سازی یا خواندن Dashboard است.
- این ابزار هیچ نقطه‌ای را درج/حذف نمی‌کند و Baseline، Checkpoint یا Metadata عملیاتی را تغییر نمی‌دهد. فقط فایل قفل همگام‌سازی می‌تواند ایجاد شود.

## اندازه‌گیری سرعت

روی داده مصنوعی ۱۰۰روزه با ۷۲٬۰۰۰ نقطه دو‌دقیقه‌ای برای یک Graph:

| عملیات | پیش از اصلاح | پس از اصلاح |
|---|---:|---:|
| Full Walk-Forward rebuild | حدود ۹٫۵ تا ۱۰ ثانیه | بدون تغییر الگوریتم، حدود ۹٫۵ ثانیه |
| Incremental append یک نقطه جدید | حدود ۶٫۷ تا ۶٫۹ ثانیه | حدود ۰٫۶ ثانیه |

این اعداد Benchmark محیط تست هستند، نه اندازه‌گیری سرور عملیاتی. Full rebuild فقط برای اولین محاسبه/تغییر غیرAppend لازم است؛ مسیر عادی هر دو دقیقه باید Incremental باشد.

## تست‌ها

- `78 passed, 6 subtests passed` در مجموعه تست‌های Storage، Collector، Schema 3، Local Volatility، Level Mask، Live Shadow و Build Pipeline.
- `4 passed, 71 subtests passed` در تست‌های کلیدی Incremental/Batch parity.
- Python compileall موفق.
- اعتبارسنجی Registry: دو Graph معتبر، بدون ارسال درخواست Grafana.
- ابزار Diagnostic از نظر Syntax و CLI Help بررسی شد.

## نکات نصب و ایمنی

1. پیش از جایگزینی، تمام پنجره‌ها/پردازش‌های نسخه قبلی Collector، Baseline Worker و Dashboard را متوقف کنید. دو نسخه با مسیرهای قفل متفاوت نباید هم‌زمان اجرا شوند.
2. از کل پروژه، به‌خصوص `data/` و `config/secrets.json` نسخه پشتیبان بگیرید.
3. فایل `config/secrets.json` خود را حفظ کنید؛ این فایل داخل بسته توزیع نیست.
4. هیچ SQLite، داده خام، Baseline یا Checkpoint قدیمی را حذف نکنید.
5. پس از نصب، ابتدا Collector را اجرا کنید؛ سپس Dashboard.

## محدودیت اعتبارسنجی

این محیط به Grafana و SQLite عملیاتی ویندوز کاربر دسترسی ندارد. بنابراین بازیابی واقعی Session live و ACL فایل‌های موجود فقط پس از اجرای HOTFIX4 روی همان سرور قابل تأیید نهایی است. در صورت باقی‌ماندن خطا، دستور زیر مسیر شکست را دقیق تفکیک می‌کند:

```bat
bin\Python\python.exe scripts\diagnose_v4_runtime.py --grafana
```


---

## Remediated V2 — اصلاحات محدود Collector، Incremental و نمای NOC

### Collector و مالکیت داده
- برای حلقه بلندمدت Collector V4 قفل Process-level اضافه شد تا دو حلقه مستقل هم‌زمان اجرا نشوند.
- مالکیت دو سری `SHAD_RUBIKA_TRAFFIC` و `SHAD_RUBIKA_SESSIONS` به `collector_v4` واگذار شد؛ Legacy آن‌ها را دریافت نمی‌کند اما Registry آن‌ها فعال می‌ماند.
- Status CLI تعداد سری‌های Legacy و V4-owned را جدا نشان می‌دهد.
- بازه جاری پیش از Recovery ارسال می‌شود و ظرفیت درخواست Grafana برای Live رزرو می‌شود.
- Retry Exhausted/Blocked در پیام آماده‌سازی Baseline به‌صورت صریح گزارش می‌شود و دستور Retry دستی ارائه می‌شود.
- Initialize در مسیر Retry دستی نیز زیر Snapshot Lock انجام می‌شود.

### Formula V4 و Checkpoint
- Append بزرگ‌تر از ۱۲۰ نقطه دیگر به‌خاطر اندازه Append باعث Full Replay نمی‌شود؛ پردازش در Batchهای متوالی حداکثر ۱۲۰تایی انجام می‌شود.
- Full Replay برای تغییر تاریخی، حذف/ورود دیرهنگام، تغییر تنظیمات یا Checkpoint نامعتبر حفظ شده است.
- درخواست Formula در Frontend برای Append خالص به Timestampهای جدید محدود می‌شود؛ تغییر تاریخی یا Revision مبهم همچنان محدوده قابل مشاهده را مجدداً ارزیابی می‌کند.

### داشبورد
- صفحه Shad/Rubika از Poll سراسری وضعیت Collector جدا شد تا نمودار به‌دلیل Poll پانزده‌ثانیه‌ای بازسازی نشود.
- نمایش تکراری PanelCard/Core برای این صفحه کنار گذاشته شد و دو سری یکتا در نمای Formula V4 نمایش داده می‌شوند.
- ادغام داده‌های دو سری بر اساس Slot canonical دو دقیقه‌ای انجام می‌شود.
- شکاف Slotهای مفقود در Observed، Expected، Base، S95 و ناحیه باند حفظ می‌شود.
- خط Seasonal Base در واحد خام اضافه شد؛ مقدار Base از log1p با `expm1` تبدیل می‌شود.
- Level در Crosshair به درصد نسبت به Seasonal Base نمایش داده می‌شود.
- انتخاب Crosshair هنگام به‌روزرسانی داده حفظ می‌شود، تا وقتی نقطه انتخاب‌شده هنوز موجود باشد.

### اعتبارسنجی
- Collector و Ownership: ۵۱ تست موفق.
- تست‌های منتخب Incremental/Checkpoint: چهار تست و ۵۴ Subtest موفق.
- آزمون واقعی Append ۲۴۵نقطه‌ای: یک تست موفق؛ خروجی Batchهای ۱۲۰/۱۲۰/۵ با Append یک‌مرحله‌ای برابر شد.
- Background API: دو تست موفق.
- Registry check: دو Graph معتبر، بدون درخواست Grafana.
- Python compile و Syntax parsing سه فایل TSX موفق.
- Build کامل Vite/TypeScript به‌علت نبود وابستگی‌های Node در محیط بررسی انجام نشد.
- Replay واقعی روی دیتابیس عملیاتی و تأیید پوشش ۹۵٪ انجام نشده است؛ نسخه هنوز تأیید عملیاتی نهایی نیست.

---

## تکمیل V3 — اصلاحات باقی‌مانده با حداقل تغییر

- رفع Crash مسیر Baseline Source هنگام خرابی یا نوع نامعتبر `metadata.json`؛ Metadata خراب همچنان Baseline Readiness را مسدود می‌کند.
- اولویت‌دهی به یک Live tail کوتاه در Backfill اولیه و محدودکردن هم‌زمانی درخواست‌های تاریخچه.
- ردکردن تنظیم `max_concurrent_grafana_requests=1` برای جلوگیری از اشغال تنها ظرفیت درخواست توسط Recovery.
- Fresh/Stale بر اساس آخرین Timestamp واقعی از اولین نمایش تا خطای دریافت.
- حذف درخواست Core Baseline غیرضروری در صفحه Formula-only شاد/روبیکا.
- حفظ Zoom/Pan دستی هنگام به‌روزرسانی داده‌های نمودار.
- Retry محدود سه‌مرحله‌ای برای Visual Checkpoint Startup.
- Exit Code غیرصفر در صورت شکست فرمان `--retry-exhausted`.
- هیچ تغییری در فرمول Formula V4، داده‌های SQLite، Checkpointها یا پارامترهای مدل انجام نشده است.
- جزئیات تست و محدودیت‌ها در `AUDIT_AND_REMEDIATION_REPORT_V3_FA.md` ثبت شده‌اند.

- خلوت‌شدن نمای NOC شاد/روبیکا: حذف کارت‌های مدیریتی WAPE/Core Baseline از حالت Formula-only و عنوان روشن‌تر برای صفحه عملیاتی.

### V3.1 — اصلاح TypeScript Build در Formula V4 Chart
- رفع خطاهای TS2339 در محاسبه `chartYValues` برای Union type مربوط به `GapAwareLinePoint`.
- افزودن Type Guard محدود `isFiniteGapAwarePoint` و استفاده از آن برای Base، Expected و Observed.
- Gap markerهای فاقد `value` همچنان در سری نمودار حفظ می‌شوند تا شکست خط در Missing Slot از بین نرود؛ فقط از محاسبه محور Y کنار گذاشته می‌شوند.
- هیچ تغییر در فرمول، داده، API، تنظیمات، وابستگی‌ها یا ساختار پروژه اعمال نشده است.
- Type Guard در آزمون مستقل TypeScript strict موفق بود؛ Build کامل پروژه باید در محیط مقصد دوباره اجرا شود.
