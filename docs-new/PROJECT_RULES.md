# قوانین و اهداف قطعی پروژه Shad / Rubika Traffic Anomaly

> این سند مرجع الزام‌آور محصول است. هر تغییر کد، پیکربندی، API یا Dashboard باید با آن سازگار باشد. در صورت تعارض مستندات یا پیاده‌سازی با این سند، ابتدا تعارض باید آشکار و سپس با تصمیم صریح اصلاح شود؛ هیچ رفتار موجودی به‌تنهایی مجوز نقض این قوانین نیست.

## 1. هدف محصول — فقط هفت هدف

1. دریافت زنده داده واقعی Grafana با حفظ دقیق مقدار و timestamp منبع.
2. نگهداری تاریخچه خام بدون جایگزینی، تحریف یا overwrite.
3. ساخت Baseline دستی و خودکار از داده تاریخی معتبر.
4. اجرای Ruleهای LIVE مستقل از Baseline.
5. اجرای Ruleهای BASELINE فقط با Baseline فعال و slot دارای وضعیت READY.
6. ثبت Evaluation واحد، پایدار، idempotent و قابل توضیح در Core.
7. نمایش و مدیریت داده/تنظیمات در Dashboard، بدون موتور تشخیص مستقل.

هر تغییر باید مستقیماً یکی از این هفت هدف را ممکن کند یا قابلیت اطمینان/دقت آن را افزایش دهد. هر چیز دیگر خارج از Scope است.

## 2. قانون طلایی معماری

- Core تنها محل اجرای Rule و تصمیم anomaly است.
- Collector فقط دریافت، اعتبارسنجی، زمان‌بندی، freshness و انتقال امن داده را انجام می‌دهد.
- Baseline Builder فقط داده تاریخی را آماده و مرجع آماری می‌سازد.
- Dashboard فقط داده و نتیجه ذخیره‌شده را نمایش می‌دهد و تنظیمات مجاز را مدیریت می‌کند.
- هیچ Rule یا منطق تشخیص موازی در Collector، Baseline Builder، API یا Frontend مجاز نیست.
- یک نقطه باید از ابتدا تا انتها با یک هویت منطقی ثابت شناخته شود: `(series_id, source_timestamp_ms)`.

## 3. قوانین غیرقابل‌مذاکره داده خام

1. `source_timestamp_ms` زمان واقعی نمونه Grafana بر حسب Unix epoch milliseconds است؛ زمان محلی یا زمان Poll جایگزین آن نیست.
2. `value_raw` مقدار عددی واقعی منبع است. هیچ تبدیل واحد، normalization، scaling، rounding، smoothing یا interpolation پنهان مجاز نیست.
3. `collected_at_utc` زمان دریافت موفق است و `source_lag_seconds` فقط یک‌بار از اختلاف زمان دریافت و timestamp منبع محاسبه می‌شود.
4. timestamp و value خام immutable هستند. هر اصلاح، پاک‌سازی یا آماده‌سازی باید در داده مشتق و جداگانه انجام شود.
5. مقدار صفر واقعی، مقدار غایب، مقدار نامعتبر، duplicate و conflict پنج وضعیت متفاوت‌اند؛ خطای parse یا مقدار تهی هرگز به صفر تبدیل نشود.
6. timestamp یا مقدار نامعتبر نباید به شکل بی‌صدا اصلاح یا وارد مسیر Rule شود. علت و داده لازم برای ممیزی باید در Event Store موجود ثبت شود.
7. داده خام، Bus، Event Store، تاریخچه و Baseline عملیاتی بدون backup و migration صریح حذف یا overwrite نشوند.

## 4. قرارداد قطعی زمان

- timezone برچسب محلی: `Asia/Tehran`.
- Grid تاریخی Baseline با فاصله ۱۲۰ ثانیه تعریف می‌شود.
- فاز epoch برای Baseline: `timestamp_ms % 120000 == 60000`.
- timestamp خام منبع immutable است و برای ذخیره‌سازی، ترتیب نقاط و Ruleهای LIVE هرگز snap/round نمی‌شود.
- فقط کلید زمانی مشتق Baseline به نزدیک‌ترین اسلات ۱۲۰ ثانیه‌ای نگاشت می‌شود؛ فاصله مجاز حداکثر ۶۰ ثانیه است و در حالت تساوی دقیق، اسلات قبلی انتخاب می‌شود.
- همین الگوریتم در Historical Preparation و Core یکسان است؛ weekday/slot از timestamp اسلات مشتق‌شده محاسبه می‌شود.
- چند نقطه خام که به یک اسلات نگاشت شوند حذف نمی‌شوند: همه در Bus و LIVE باقی می‌مانند؛ در ساخت Baseline تاریخی فقط آخرین نقطه هر سری/روز/اسلات در آمار آن اسلات شمرده می‌شود.
- weekday: شنبه=۰ تا جمعه=۶؛ slot روز در بازه ۰ تا ۷۱۹.
- timezone فقط برای weekday/slot و نمایش استفاده می‌شود؛ timestamp epoch خام تغییر نمی‌کند.
- lag انتشار Grafana و cadence هر سری دو مفهوم جدا هستند؛ cadence کندتر نباید به‌عنوان outage یا دلیل retryهای بی‌فایده تفسیر شود.
- `grid_status` وضعیت انطباق دقیق timestamp خام را گزارش می‌کند؛ off-grid بودن به‌تنهایی مانع اجرای Baseline نیست، چون Baseline از nearest-slot mapping استفاده می‌کند.
- Core روی هر timestamp معتبر، LIVE را با زمان خام اجرا می‌کند و Rule خانواده BASELINE را با slot مشتق‌شده و Baseline فعال/READY اجرا می‌کند.
- Poll روی زمان دسترس‌پذیری نمونه (مرز دقیقه زوج به‌علاوه تأخیر تنظیم‌شده) اجرا می‌شود؛ فاز Poll را با فاز نمونه اشتباه نگیرید.
- زمان منبع، زمان دریافت و source lag سه مفهوم مستقل‌اند.
- age منفی ناشی از timestamp آینده clock-skew است؛ نباید با clamp به صفر پنهان شود.
- Collector freshness و Core missing-data دو قرارداد مستقل‌اند و آستانه‌هایشان نباید با هم ادغام شوند.
- duplicate/no-new-sample قبل از deadline انتشار بعدی stale نیست؛ نبود نقطه جدید هرگز به معنی مقدار صفر نیست.

## 5. قوانین Registry و هویت سری

- تنها مرجع تعریف، فعال‌سازی و routing سری‌ها `config/collector.json -> series[]` است.
- فقط `enabled=true` در مسیر زنده پردازش می‌شود.
- تعداد سری‌ها نباید در منطق اجرایی hardcode شود؛ معماری باید با افزودن سری از طریق Registry توسعه یابد.
- هیچ فهرست یا mapping موازی در Core، Historical Collector یا Frontend مجاز نیست.
- نام سری نباید رفتار یا priority را تعیین کند؛ سیاست باید در تنظیمات صریح باشد.
- هر سری فعال باید شناسه یکتا، query معتبر، endpoint، جدول Bus و تنظیمات زمانی معتبر داشته باشد؛ نقص باید در startup/config validation آشکار شود، نه در میانه پردازش.
- Shad و Rubika traffic فقط یک سری canonical با شناسه `SHAD_RUBIKA_TRAFFIC` است.
- `SHAD_RUBIKA_SESSIONS` مستقل است و هرگز با traffic ادغام نمی‌شود.
- شناسه فیزیکی SQLite هویت نقطه نیست؛ از کلید منطقی سری+timestamp استفاده کنید.

## 6. قوانین Baseline

- Baseline از داده تاریخی معتبر با nearest-slot mapping ساخته می‌شود؛ داده خام off-grid نگهداری می‌شود و در اسلات متناظر وارد آمار Baseline می‌شود.
- داده خام هرگز برای آماده‌سازی تغییر نمی‌کند؛ duplicate/conflict/gap در خروجی مشتق با سیاست روشن مدیریت می‌شود.
- داده interpolated یا conflict نباید وارد آمار Baseline تصمیم‌گیری شود.
- کلید مرجع Baseline برابر `series_id + weekday_index + slot_index` است.
- Baseline برای هر سری مستقل است؛ median یک سری یا panel نباید برای سری دیگر استفاده شود.
- فقط نسخه فعال و manifest/artifact معتبر قابل مصرف Core است.
- slot فاقد حداقل نمونه READY نباید به‌عنوان مرجع معتبر استفاده شود.
- حداقل نمونه از `config/baseline.json` می‌آید؛ مقدار اجرایی فعلی ۳ است؛ README و config/baseline.json مرجع یکسان این مقدار هستند..
- نبود Baseline یا slot غیر READY فقط Rule خانواده BASELINE را SKIPPED می‌کند؛ Ruleهای LIVE باید اجرا شوند.
- CSV یا فایل legacy نباید بدون قرارداد صریح وارد مسیر تصمیم Core شود.
- فعال‌سازی و rollback نسخه باید atomic و قابل ممیزی باشد.

### مرزبندی History Collector و Baseline

- فقط صفحه و سرویس History Collector مجاز به اجرای Query تاریخی Grafana و دانلود History است.
- خروجی خام جدید فقط در مسیر تنظیم‌شده History Collector ذخیره می‌شود؛ مسیر پیش‌فرض `raw_collector/YYYY-MM-DD/{run_id}/` است و هر Run باید Manifest و metadata/checksum معتبر داشته باشد.
- Baseline Builder فقط از Raw History Run کامل‌شده‌ای که از قبل وجود دارد، یا از نسخه Prepared ساخته‌شده از همان History استفاده می‌کند؛ Baseline هرگز History Collector را اجرا یا به Grafana متصل نمی‌کند.
- حالت Automatic Selected از آخرین Run کامل‌شده همان Series استفاده می‌کند؛ Automatic All و New DCN نیز فقط Seriesهایی را می‌پذیرند که History دانلودشده معتبر دارند.
- نبود History باید پیش از شروع ساخت Baseline به‌صورت خطای روشن گزارش شود؛ Baseline نباید برای رفع آن دانلود را به‌طور پنهانی شروع کند.
- `data/raw/` فقط برای خواندن و سازگاری با Runهای قدیمی مجاز است؛ هیچ پردازش جدیدی نباید در آن فایل خام بنویسد.

## 7. سه Rule نهایی

هیچ موتور تشخیص موازی یا Rule خارج از این فهرست به مسیر محصول اضافه نشود:

1. `live.value_threshold`: مقایسه مقدار با threshold صریح و comparator معتبر.
2. `live.change_pct_from_previous`: تغییر درصدی نسبت به آخرین نقطه معتبر و پذیرفته‌شده همان سری، با کنترل ترتیب و محاسبه فاصله از timestamp واقعی و حداکثر فاصله مجاز.
3. `baseline.median_deviation`: درصد انحراف از median همان slot در Baseline فعال و READY.

قواعد اجرای Rule:

- تنظیمات هر Rule شامل default و override per-series است؛ merge باید deterministic و قابل مشاهده باشد.
- هیچ threshold یا واحدی حدس زده نشود. Rule بدون پارامتر معتبر باید SKIPPED شود، نه اینکه مقدار پیش‌فرض پنهان بسازد.
- `rule_version` برای تغییر معنای Rule یا پارامترهای معنایی به‌روزرسانی شود.
- فاصله مقایسه برحسب slot می‌تواند اعشاری باشد؛ تبدیل خاموش به integer و truncation ممنوع است.
- مقادیر عددی باید finite باشند؛ NaN و ±Infinity پذیرفته نیستند.
- شرط بین دو کران، ترتیب low/high و علامت thresholdهای high/low باید اعتبارسنجی شوند.
- اگر previous point قدیمی، خارج از ترتیب یا ناموجود است، Rule مربوط باید SKIPPED با reason مشخص شود.
- هر SKIPPED باید reason_code غیرخالی داشته باشد.

## 8. قرارداد Evaluation و پایداری

فقط چهار status مجاز است:

- `MATCH`
- `NO_MATCH`
- `SKIPPED`
- `ERROR`

Evaluation منبع حقیقت تصمیم Rule است. کلید idempotency:
`(series_id, source_timestamp_ms, rule_id, rule_version)`.

- نتیجه همه Ruleهای همان نقطه باید در یک transaction ذخیره شود.
- Duplicate واقعی باید idempotent باشد؛ constraint failure دیگری نباید به اشتباه duplicate گزارش شود.
- ACK کردن Bus فقط پس از ذخیره پایدار Evaluation و state ضروری مجاز است.
- نقطه‌ای که به علت freshness خارج از بازه LIVE رد می‌شود، باید پیش از ACK با علت و جزئیات lag در ledger پایدار Core به‌صورت terminal quarantine ثبت شود؛ شکست ثبت این disposition به معنی عدم ACK و retry است.
- خطای persistence باید باعث retry شود؛ پس از سقف تلاش، quarantine با سابقه خطا لازم است.
- timestamp نامعتبر یا مقدار نامعتبر نباید Rule را اجرا کند. نقطه معتبر off-grid باید LIVE را با زمان خام و BASELINE را با nearest slot اجرا کند؛ فقط نبود Baseline یا slot غیر READY باعث SKIPPED شدن Rule Baseline می‌شود.
- خطاها نباید بی‌صدا بلعیده شوند؛ لاگ باید شناسه سری، timestamp/point و علت کافی برای عیب‌یابی داشته باشد.
- هیچ تبدیل exception به NO_MATCH یا مقدار صفر مجاز نیست.

## 9. اصول سلامت و freshness

- Collector freshness و Core System Status جداگانه محاسبه و نمایش داده شوند.
- transport failure با stale data یکی نیست؛ می‌توانند هم‌زمان رخ دهند اما باید جدا ثبت شوند.
- duplicate چرخه Poll است، نه sample جدید.
- timestamp آینده باید به‌عنوان clock skew/future source time آشکار شود.
- هر سری باید با پارامترهای Registry/Core خودش ارزیابی شود؛ آستانه پنهان یا ثابت پراکنده در کد ممنوع است.
- سلامت منبع نباید به عنوان anomaly مقدار وارد Ruleهای تغییر/median شود.

## 10. Dashboard و API

- Dashboard فقط نمایش، فیلتر، جزئیات و مدیریت تنظیمات مجاز را انجام می‌دهد.
- داده خام باید به‌عنوان داده خام نمایش داده شود؛ API نباید واحد یا زمان را بی‌سند تبدیل کند.
- API باید از Registry و Storeهای رسمی بخواند؛ queryهای SQL فقط با identifier اعتبارسنجی‌شده و value پارامتری ساخته شوند.
- نوشتن Rule Config باید revision/checksum را بررسی کند و update اتمیک باشد.
- API و Frontend نباید endpoint، field یا fallback بازنشسته را دوباره احیا کنند.
- هیچ Alert، feedback یا تشخیص مستقل در Dashboard اضافه نشود.

## 11. موارد خارج از Scope

بدون درخواست و تصمیم صریح مالک محصول، این موارد اضافه یا احیا نشوند:

- Machine Learning، پیش‌بینی، auto-tuning یا تصمیم‌گیری مبتنی بر مدل
- Feedback، TP/FP، ACK انسانی یا confidence scoring
- Webhook، Ticket، اعلان خارجی و Notification engine
- Replay، Shadow، Regression framework یا چند موتور/consensus
- L2/L3/L4 و detectorهای موازی قدیمی
- Alert lifecycle، severity ladder و priority engine قدیمی
- Login، احراز هویت جدید، RBAC یا نقش‌های کاربری جدید
- CI جدید، test framework، mock، fixture یا harness جدید
- abstraction، framework، لایه یا فایل جدید بدون نیاز و caller مشخص


### مجوز محدود و صریح Formula V4 — شاخه \`newbaseline-v3.2\` (2026-12-10)

درخواست صریح مالک محصول برای ساخت Formula V4 در شاخه \`newbaseline-v3.2\` مجوز محدود زیر را اضافه می‌کند:

- تغییر هسته Formula V3 به مدل V4، به‌روزرسانی مصرف‌کننده‌های موجود API/UI و اصلاح تست‌های رگرسیون موجود فقط برای همین شاخه مجاز است.
- یک فرمان Replay تخصصی و read-only برای انتخاب پروفایل و سناریوهای پذیرش همین مدل مجاز است؛ ساخت یک Test Framework عمومی، mock/fake Collector یا موتور موازی مجاز نیست.
- اجرای عادی Replay فقط گزارش می‌سازد. تغییر \`level_profiles\` نیازمند اجرای صریح \`--apply\` است و فقط پس از عبور از معیارهای انتخاب و Holdout انجام می‌شود.
- هرگونه انتشار Active Baseline، تغییر Active Pointer، تغییر Core Rules/Evaluation یا اثرگذاری بر تصمیم عملیاتی همچنان خارج از این مجوز است.
- Adaptive Conformal و correction ساعت‌محور Level تا زمان اثبات نیاز از طریق Replay اضافه نمی‌شوند.
- مجوز فوق فقط به \`newbaseline-v3.2\` و توسعه Formula V4 محدود است؛ به \`main\` یا سایر شاخه‌ها تعمیم ندارد.

### استثنای محدود و مجاز مالک محصول — شاخه new-baseline-3

درخواست صریح مالک محصول در 2026-11-27 برای توسعه موتور فرمول‌محور جدید، مجوز محدود تغییرات در شاخه `new-baseline-3` است. این شاخه مسیر مستقل الگوریتمی دارد و اسناد اجرایی آن در `docs-new/ANOMALY_ENGINE_IMPLEMENTATION_TARGET.md` و `docs-new/BASELINE_V3_STEPWISE_ROADMAP.md` تعریف شده‌اند.

- Baseline v2 و روش‌های قبلی نباید در محاسبات یا معیار پذیرش این شاخه استفاده شوند؛ توسعه و بررسی آن‌ها فقط در شاخه `new-baseline` انجام می‌شود.
- Baseline Studio در این شاخه فقط موتور فرمولی v3 را اجرا می‌کند.
- خروجی فعلی باید Artifact آفلاین مجزا باشد؛ Active Pointer، Baseline Store عملیاتی، Core Evaluation و تصمیم Live نباید تغییر کنند.
- تا پذیرش خروجی Walk-Forward روی داده واقعی، هیچ اتصال عملیاتی به Core مجاز نیست.
- توسعه باید مرحله‌ای، کوچک و قابل Deploy/Rollback باشد.
- این استثنا به `main` یا شاخه‌های دیگر تعمیم ندارد.
- ممنوعیت ساخت/اجرای Test Suite، mock و fixture همچنان برقرار است؛ پذیرش رفتاری با اجرای واقعی روی سرور و داده واقعی انجام می‌شود.

## 12. استاندارد تغییر کد

1. پیش از تغییر، callerها، importها، CLI، API routeها و تنظیمات مصرف‌کننده را بررسی کنید؛ صرفاً نبودن یک import مستقیم دلیل حذف نیست.
2. تغییر باید کوچک، هدفمند و با کمترین سطح اثر باشد؛ refactor سلیقه‌ای، rename گسترده و format کل فایل ممنوع.
3. نام تابع، ورودی/خروجی، نوع داده، exception و side-effect باید با قرارداد caller هماهنگ باشد.
4. اعتبارسنجی ورودی در مرز سیستم انجام شود؛ کد داخلی نباید به داده نامعتبر اعتماد کند.
5. exception فقط در مرزی گرفته شود که امکان recovery یا گزارش معنی‌دار وجود دارد. `except: pass` و `None`های بی‌توضیح ممنوع.
6. توابع نباید چند مسئولیت مستقل یا side-effect پنهان داشته باشند؛ state تغییرپذیر باید مالک و زمان persist مشخص داشته باشد.
7. hardcode نام سری، تعداد سری، path، threshold و رفتار محیطی ممنوع؛ config/Registry مرجع است.
8. حذف یا migration داده نیازمند backup، سازگاری نسخه و مسیر rollback است.
9. تغییرات مستقیم روی `main` باید منسجم، قابل ردیابی و با پیام commit روشن باشند؛ هرگز تاریخچه را force-push یا داده Runtime را با Git دستکاری نکنید.
10. هیچ تست نرم‌افزاری، Test Suite، mock، fixture یا test harness ساخته یا اجرا نشود؛ هرگونه فایل و زیرساخت تست موجود نیز باید حذف شود. اعتبارسنجی رفتاری فقط با دادهٔ واقعی و اجرای واقعی برنامه انجام می‌شود. کنترل syntax، import، قراردادها و production build فقط کنترل ساخت/کد هستند و نباید تست نامیده شوند.
11. در گزارش نهایی، «بررسی استاتیک»، «بررسی syntax»، «production build» و «پذیرش Runtime با Grafana واقعی» را یکی قلمداد نکنید. هر مورد فقط در صورت اجرای واقعی DONE اعلام شود.

## 13. معیار پذیرش هر تغییر

یک تغییر فقط وقتی قابل قبول است که:

- یکی از هفت هدف محصول را پشتیبانی کند.
- قراردادهای داده خام، زمان، هویت سری و جداسازی Bus را نقض نکند.
- callerها و مسیرهای اجرا با امضای توابع و خروجی جدید سازگار باشند.
- خطاهای ورودی و persistence قابل مشاهده و قابل بازیابی باشند.
- قابلیت خارج Scope یا موتور موازی را احیا نکند.
- داده عملیاتی را بدون پشتیبان و migration تغییر ندهد.
- سطح اعتبارسنجی انجام‌شده و محدودیت‌های باقی‌مانده صادقانه گزارش شوند.

**خلاصه قطعی:** داده واقعی را دست‌نخورده دریافت کن؛ فقط در Core با سه Rule صریح ارزیابی کن؛ نتیجه را پایدار و قابل توضیح ذخیره کن؛ Dashboard فقط نمایش دهد؛ هیچ توسعه‌ای خارج از این هدف‌ها انجام نده.
