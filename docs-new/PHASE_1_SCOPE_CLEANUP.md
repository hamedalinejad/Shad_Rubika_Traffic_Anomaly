# فاز یک — پاک‌سازی Scope و ساده‌سازی Core/Dashboard

**وضعیت:** سند تصمیم و دامنه پاک‌سازی.  
**مبنای معماری:** اسناد نهایی Phase 0 در همین پوشه.  
**هدف:** حذف انحرافات محصولی و نگه‌داشتن مسیر اصلی دریافت داده، Baseline، Rule و Dashboard.  
**برنامه اجرایی:** `task-all.md`

> **قانون تعارض:** در صورت تعارض جزئیات اجرایی بین این سند و `task-all.md`، **`task-all.md` مرجع نهایی است.**

> این سند مجوز حذف کورکورانه فایل‌ها نیست. هر حذف باید پس از بررسی وابستگی Runtime، مسیرهای import، CLI، API، config و داده‌های موجود انجام شود.

## ۱. مأموریت نهایی محصول

محصول فقط این قابلیت‌ها را دارد:

1. دریافت زنده از Grafana.
2. دریافت و نگهداری تاریخچه خام.
3. آماده‌سازی داده تاریخی و ساخت Baseline دستی/خودکار.
4. تعریف و اجرای شروط LIVE مستقل از Baseline.
5. تعریف و اجرای شروط BASELINE متکی به نسخه مشخص Baseline.
6. ثبت Evaluation قابل توضیح برای هر Rule.
7. نمایش داده، Baseline، Rule، Evaluation و سلامت سیستم در Dashboard.

هر قابلیت خارج از این زنجیره باید حذف یا از مسیر اصلی خارج شود.

## ۲. اصول پاک‌سازی

- سادگی محصول بر حفظ قابلیت‌های توسعه‌یافته اما غیرضروری اولویت دارد.
- قابلیت پایداری زیرساخت با قابلیت محصولی اشتباه نشود.
- داده خام، تنظیمات ضروری، Baselineهای موجود و مسیرهای عملیاتی بدون مهاجرت امن حذف نشوند.
- Dashboard هرگز تصمیم تشخیصی مستقل نسازد.
- یک Rule Engine و یک Evaluation contract وجود داشته باشد.
- LIVE و BASELINE دو خانواده مستقل باشند.
- هیچ قابلیت جانبی صرفاً به دلیل هزینه توسعه قبلی در Scope باقی نماند.
- فاز پاک‌سازی نباید Grid یا داده تاریخی را به شکل ضمنی تغییر دهد.
- **هیچ تست خودکاری ساخته یا اجرا نمی‌شود.**

## ۳. اجزایی که باید حفظ شوند

| جزء | مسیر/محدوده | تصمیم |
|---|---|---|
| Live Collector | `collector/` | حفظ؛ اصلاح قرارداد زمان و Poll |
| Grafana Client/Extractor | `collector/grafana_client.py`, `extract.py` | حفظ |
| Time normalization | `collector/time_normalize.py` | حفظ؛ بدون Snap خاموش |
| Scheduler | `collector/schedule.py` | حفظ؛ جداسازی sample phase و availability phase |
| Point Bus | `collector/bus.py` | حفظ؛ بدون Purge ناایمن |
| Collector Events/Resilience | `collector/events.py`, `resilience.py` | حفظ در حد سلامت و پایداری |
| Historical Collector | `history_collector/` | حفظ |
| Historical Preparation | `src/prepare_historical.py` | حفظ و همسان‌سازی Grid |
| Baseline Builder | `src/baseline.py` | حفظ و اصلاح انتشار نسخه |
| Automatic Creator | `src/baseline_creator.py` | حفظ |
| Baseline Store | `core/baseline_store.py` | حفظ؛ تنها مرجع Core |
| Core Worker/Consumer | `core/worker.py`, `bus_consumer.py` | حفظ و ساده‌سازی |
| Rule execution | `core/` | بازطراحی به Evaluator واحد |
| Evaluation/Alert persistence | `core/stores.py` یا Store مستقل | حفظ مفهوم؛ ساده‌سازی schema |
| Dashboard API | `web-dashboard/dashboard_api/` | حفظ و ساده‌سازی |
| React UI | `web-dashboard/src/` | حفظ و بازطراحی |
| Launchers اصلی | `run_collector.py`, `run_core.py`, `run_dashboard.py` | حفظ و اصلاح |

### ۳.۱ قابلیت‌های پایداری که نباید حذف شوند

این موارد زیرساخت ضروری‌اند، نه Scope اضافه:
- bounded retry و timeout؛
- جلوگیری از درج تکراری و پردازش دوباره منطقی؛
- کنترل Out-of-order؛
- جداسازی خطای یک سری از سری‌های دیگر؛
- کنترل هم‌زمانی Collector؛
- Core single-writer/lock؛
- اعتبارسنجی تنظیمات و فایل Baseline؛
- ذخیره اتمیک Config؛
- ثبت رخدادهای عملیاتی ضروری؛
- نگهداری داده خام و provenance؛
- recovery و عدم ACK زودهنگام.

## ۴. قابلیت‌هایی که باید از محصول پایه خارج شوند

### ۴.۱ Feedback و تأیید انسانی
خارج از Scope:
- TP/FP/Expected/Unknown؛
- یادداشت‌گذاری صحت Alert؛
- Feedback statistics و Precision/FP rate؛
- Auto-tuning بر اساس Feedback؛
- تأیید یا رد دستی Alert؛
- ACK workflow و دکمه‌های مربوط.

**حفظ شود:** بسته شدن خودکار وضعیت رخداد وقتی Rule دیگر MATCH نیست. این رفتار با تأیید انسانی تفاوت دارد.

### ۴.۲ موتورهای جانبی و تصمیم‌گیری چندلایه
از مسیر پایه خارج شوند یا منطق مفیدشان به Rule ساده منتقل شود:
- Profile classification و پیشنهاد Threshold؛
- Replay و Regression framework؛
- Shadow decision/store؛
- Multi-window به‌عنوان موتور مستقل؛
- Priority engine؛
- Taxonomy پیچیده severity؛
- Drift engine مستقل EWMA/CUSUM، مگر اینکه نیاز مشخصی به شکل Rule ساده و مصوب تعریف شود؛
- Hard rule framework مستقل، مگر شروط ضروری آن به Ruleهای روشن تبدیل شوند؛
- consensus چند Detector و confidence score.

منطق عملیاتی مفید، مثل جهش نسبت به نقطه قبل، مقدار صفر در شرایط تعریف‌شده یا انحراف از Baseline، در صورت نیاز باید به Rule مستقل با پارامتر روشن تبدیل شود؛ نه اینکه با موتورهای موازی و state جداگانه نگهداری شود.

### ۴.۳ Notification و Integration
از Scope پایه خارج:
- Webhook delivery و تنظیمات آن؛
- Notification outbox برای سرویس خارجی؛
- Ticketing و adapterها؛
- گزارش‌های تکراری که همان داده را در Dashboard ارائه می‌کنند.

گزارش کیفیت داده و گزارش ساخت Baseline حفظ شوند؛ این‌ها بخشی از فرایند مدیریت Baseline هستند.

### ۴.۴ ابزارهای آزمایشگاهی و مسیرهای تشخیص موازی
- Quick Test و Labهای قدیمی؛
- مسیرهای تشخیص مستقل از Core؛
- Baseline smoothing experiment و خروجی‌هایی که در مسیر عملیاتی مصرف نمی‌شوند.

### ۴.۵ مواردی که در این فاز موضوع کار نیستند
این مأموریت شامل ورود به موضوع تست، بازنویسی یا حذف فایل‌های تست، تغییر CI یا تعریف فرآیند تست جدید نیست. فایل‌ها و Workflowهای موجود در این فاز دست‌نخورده می‌مانند.

## ۵. Baseline Creator و ابزارهای تاریخی

هر دو روش Manual و Automatic حفظ شوند، اما یک مسیر مشترک داشته باشند:

1. انتخاب سری یا پنل.
2. انتخاب بازه تاریخی.
3. دریافت داده خام و Metadata.
4. آماده‌سازی با Grid قطعی.
5. Gap handling محدود و ثبت provenance.
6. تنظیم window و min_samples.
7. ساخت Baseline.
8. تولید Manifest و گزارش کیفیت.
9. انتشار نسخه جدید به شکل اتمیک.
10. حفظ نسخه قبلی و امکان بازگشت.

`main.py` باید فقط عملیات مرتبط با Baseline را ارائه کند. منوی ابزارهای آزمایشگاهی و تشخیص موازی خارج از Scope است. Launcher مربوط به Core باید واقعاً Core را اجرا کند (`run_core.py loop`) و نباید به Baseline Creator هدایت شود.

داده خام Grafana نباید با مقدار interpolated، rounded یا normalized جایگزین شود. هر تغییر مشتق‌شده باید با provenance و سیاست ورود به Baseline مشخص باشد.

## ۶. پاک‌سازی Dashboard

### ۶.۱ صفحات هدف
1. **Live Data:** نمودار و مقدار خام، timestamp منبع، collected_at، lag و وضعیت دریافت.
2. **Baseline:** تاریخچه، کیفیت، Manual/Automatic build، نسخه فعال و rollback.
3. **Rules:** فهرست و تنظیم Ruleهای LIVE و BASELINE، scope و effective config.
4. **Evaluations:** نتیجه واقعی Core و دلیل هر نتیجه.
5. **System Status:** سلامت Collector، Core، Bus، Baseline و Storage.

### ۶.۲ موارد خارج از Scope در UI
- Feedback و TP/FP؛
- ACK/تأیید انسانی؛
- Webhook و Ticket؛
- تشخیص مستقل داخل صفحه SHAD/RUBIKA؛
- CSV fallback به‌عنوان مرجع تشخیص؛
- Alertهای تخمینی کنار Alertهای واقعی Core؛
- پنل‌های تکراری و KPIهای بدون تصمیم عملیاتی؛
- گزارش‌هایی که صرفاً Evaluationهای موجود را دوباره محاسبه می‌کنند.

### ۶.۳ اصل نمایش داده
Dashboard باید:
- مقدار خام ذخیره‌شده را بدون تبدیل واحد نمایش دهد؛
- timestamp منبع را از زمان دریافت جدا کند؛
- تأخیر ساختاری Grafana را به‌عنوان freshness نشان دهد، نه جابه‌جایی زمان نمونه؛
- Evaluation را از Core بخواند؛
- نبود Baseline و SKIPPED را از NO_MATCH جدا کند؛
- خطای داده/زیرساخت را anomaly ترافیک معرفی نکند.

## ۷. فایل‌ها و مسیرهای نیازمند تصمیم موردی

هیچ‌یک از موارد زیر صرفاً بر اساس نام حذف نشوند:
- `core/feedback.py` و `feedback_tune.py` و تمام import/API/UI وابسته؛
- `core/replay.py`, `regression.py`, `shadow.py`, `profiles/`;
- `core/rules/multi_window.py`, `priority.py`, `drift.py`, `hard.py`;
- `core/notify.py`, `reports.py`, `maintenance.py`;
- `src/detect.py`, `baseline_smooth.py`, تنظیمات آزمایشگاهی؛
- API routes و React components مربوط به قابلیت‌های خارج از Scope؛
- launcherها و پوشه‌های archive/Other-Data؛
- queryهای غیرفعال یا بدون مرجع.

برای هر مورد باید تمام referenceها، importها، routeها، configها، CLIها و فایل‌های داده مرتبط شناسایی شوند. داده خام و Baselineهای فعلی خارج از محدوده حذف قابلیت‌ها هستند.

## ۸. ترتیب پیشنهادی پاک‌سازی

از ترتیب اجرایی `task-all.md` پیروی شود. خلاصه:

1. تثبیت قرارداد TimeGrid و availability.
2. تعیین مرجع واحد Series Registry و Bus path.
3. تثبیت قرارداد Rule و Evaluation.
4. طراحی مهاجرت Baseline به نسخه‌های immutable.
5. حذف مسیر تشخیص مستقل Dashboard و CSV decision fallback.
6. ساده‌سازی Core به Evaluator واحد با خانواده‌های LIVE/BASELINE.
7. خارج کردن Feedback/TP-FP/ACK و قابلیت‌های جانبی از API/UI/CLI.
8. ساده‌سازی Baseline Manager و اتصال Manual/Automatic به یک Builder.
9. ساده‌سازی صفحات Dashboard به پنج بخش اصلی.
10. اصلاح launcherها و اسناد عملیاتی.
11. پاک‌سازی فایل‌های خارج از Scope فقط پس از بررسی وابستگی و حفاظت داده.

## ۹. معیار پایان فاز یک

فاز یک از نظر معماری/Scope کامل است وقتی:
- مرز محصول و موارد خارج از Scope روشن باشد؛
- هیچ مسیر مستقل Detection در Dashboard در معماری هدف باقی نماند؛
- LIVE و BASELINE به‌عنوان دو خانواده Rule تعریف شده باشند؛
- Baseline فقط یک منبع معتبر داشته باشد؛
- Manual و Automatic Baseline از مسیر مشترک استفاده کنند؛
- سلامت Collector/Core از نتیجه Rule جدا باشد؛
- قابلیت‌های پایداری زیرساخت حفظ شده باشند؛
- هیچ داده خام، Queue یا Baseline بدون تصمیم مهاجرت حذف نشود؛
- هر حذف اجرایی با وابستگی‌هایش مشخص و قابل ردیابی باشد.

این سند دامنه و ترتیب کار را مشخص می‌کند؛ به‌تنهایی به معنی اجرای حذف‌ها یا تغییر Runtime نیست. برنامه اجرایی دقیق در `task-all.md` است.
