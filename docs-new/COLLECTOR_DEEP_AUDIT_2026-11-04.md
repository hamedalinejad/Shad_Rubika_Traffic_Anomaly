# گزارش بازبینی عمیق Collector — 2026-11-04

این گزارش بر اساس کد فعلی شاخه `main` تهیه شده است. موارد زیر از فهرست بازبینی بررسی و اصلاح شده‌اند.

## نتیجه کلی

- ۱۸ مورد مطرح‌شده بررسی شد.
- مواردی که باگ یا ریسک واقعی بودند اصلاح شدند.
- در مورد Grid، به‌جای پشتیبانی ظاهری از فاصله‌های زمانی ناسازگار، Registry اکنون صریحاً مدل پشتیبانی‌شده فعلی را enforce می‌کند: `slot_seconds=120` و `phase_sec=60`.
- راه‌اندازی schema در طول حلقهٔ Live از مسیر هر چرخه خارج شد؛ جدول‌ها و Event Store فقط یک‌بار در هر پروسس initialize می‌شوند.
- هیچ timestamp معتبری به‌دلیل off-grid بودن از مسیر Raw Live حذف نمی‌شود.

## بررسی ۱۸ مورد

| # | موضوع | نتیجه |
|---:|---|---|
| 1 | گیر کردن Circuit در half-open | **رفع شد.** خطاهای محلی پس از پاسخ HTTP، permit را با `record_success` تکمیل می‌کنند. برای probe زمان انقضا اضافه شد؛ permit منقضی‌شده generation جدید می‌گیرد و پس از cooldown امکان probe مجدد فراهم می‌شود. API قدیمی `allow_request` نیز با completion بدون permit سازگار نگه داشته شد، ولی probe آن هم timeout دارد. |
| 2 | Migration و checksum کامل در هر چرخه | **رفع شد.** marker نسخهٔ migration اضافه شد. جدول canonical پس از ثبت marker فقط بررسی ثابت و O(1) دارد؛ checksum فقط هنگام migration واقعی اجرا می‌شود. UPDATEهای backfill شرطی شدند. Cache پروسسی برای جدول‌های Bus اضافه شد و ensure تکراری از مسیر هر چرخه حذف شد. |
| 3 | FAILED اشتباه در پایان بودجه freshness | **رفع شد.** وقتی زمان retry باقی نمانده، حلقه دیگر با `break` از مسیر تعیین نتیجه عبور نمی‌کند؛ پاسخ معتبر آخر به NEW / NEW OFF-GRID / DUPLICATE / STALE-DUP طبقه‌بندی می‌شود و محدودیت بودجه در `retry_exhausted` منعکس می‌شود. |
| 4 | Backup کامل در هر استارت | **رفع شد.** Backup فقط وقتی جدول واقعاً migration لازم داشته باشد ساخته می‌شود. حداکثر ۵ backup از هر نوع نگهداری می‌شود. |
| 5 | ناتمام ماندن progress برای off-grid | **رفع شد.** `NEW OFF-GRID` و `OFF_GRID DUPLICATE` به final states و رنگ‌های جدول اضافه شدند. |
| 6 | Reset نشدن duplicate streak با off-grid جدید | **رفع شد.** نقطهٔ جدید off-grid همانند هر نقطهٔ جدید streak را صفر می‌کند و timestamp آخر را به‌روز می‌کند. off-grid duplicate نیز دیگر از شمارش streak خارج نیست. Freshness retry هم مستقل از Grid eligibility انجام می‌شود. |
| 7 | نادیده گرفتن مقدار صفر در Schedule | **رفع شد.** پیش‌فرض فقط برای `None` اعمال می‌شود؛ مقدارهای صفر برای delay، expected lag و stale slack حفظ می‌شوند. slot صفر نامعتبر است و خطای صریح می‌دهد، نه اینکه بی‌صدا به پیش‌فرض تبدیل شود. |
| 8 | Override شدن تنظیمات Endpoint با Grafana legacy | **رفع شد.** مقادیر legacy فقط نقش fallback دارند؛ timeout، auth، TLS و env overrideهای endpoint/series حفظ می‌شوند. URL legacy فقط جای base_url خالی را پر می‌کند. |
| 9 | تفاوت فرم‌های query_file | **رفع شد.** اعتبارسنج Registry و GrafanaClient از یک تابع نرمال‌سازی مشترک استفاده می‌کنند؛ فرم‌های `config/queries/x.json`، `queries/x.json`، `x.json` و بک‌اسلش ویندوزی با یک قانون resolve می‌شوند. مسیر absolute و traversal همچنان رد می‌شود. |
| 10 | بسته نشدن اتصال‌های SQLite | **رفع شد.** در Bus و Event Store، context manager تراکنش را commit/rollback می‌کند و در `finally` اتصال را می‌بندد. همهٔ call siteها از این wrapper استفاده می‌کنند. |
| 11 | محاسبهٔ اشتباه delay بزرگ‌تر از ۶۰ ثانیه | **رفع شد.** جست‌وجوی زمان اجرا از بازهٔ قبلی به‌اندازهٔ delay کامل شروع می‌شود و نزدیک‌ترین fire time معتبر آینده را انتخاب می‌کند. |
| 12 | تداخل وضعیت off-grid و stale | **رفع شد.** وضعیت Grid و freshness در کانال‌های جداگانه ثبت می‌شوند؛ stale دیگر وضعیت off-grid را بازنویسی نمی‌کند. |
| 13 | نمایش threshold اشتباه stale | **رفع شد.** Status اکنون warn/error threshold واقعی هر سری را از `SeriesSchedule` نشان می‌دهد، نه مقدار عمومی `policy.stale_lag_seconds`. |
| 14 | ورودی نامعتبر CLI | **رفع شد.** `recent` و `events` فقط عدد صحیح مثبت می‌پذیرند؛ مقدار نامعتبر، صفر، منفی و آرگومان اضافه با پیام خطا و exit code 2 رد می‌شود، بدون traceback ناشی از تبدیل عدد. |
| 15 | event emit مستقیم و parsing ناامن | **رفع شد.** emitهای init و ping از `_safe_emit` عبور می‌کنند. parsing مقدار `max_consecutive_failures_warn` نیز در برابر مقدار نامعتبر محافظت شده است. |
| 16 | HTTP 408 و 425 غیرقابل retry | **رفع شد.** کدهای 408، 425 و 429 به‌عنوان پاسخ گذرا وارد مسیر retry می‌شوند؛ خطاهای دائمی 4xx همچنان retry نمی‌شوند. |
| 17 | اعتبارسنجی ناقص Registry | **رفع شد با قید معماری.** endpoint ناشناخته، URL خالی، bus_table تکراری با تفاوت حروف و مسیر query نامعتبر رد می‌شوند. چون مدل Baseline/Core فعلی بر Grid دو دقیقه‌ای ثابت است، هر slot غیر از 120 یا phase غیر از 60 با خطای روشن رد می‌شود تا Collector و Core دو تعریف متفاوت از Grid نداشته باشند. |
| 18 | EVENT_TYPES و کدهای بلااستفاده | **اصلاح شد.** فهرست eventها با eventهای واقعی هم‌راستا شد؛ helper بلااستفاده `_seconds_until_next_slot`، cacheهای بی‌مصرف stale/last-point، متغیر `remaining_active` و متغیر محلی بلااستفاده `pol` حذف شدند. |

## بهینه‌سازی تکمیلی مسیر Live

علاوه بر موارد بالا:

- `PointBus` جدول هر DB/table را فقط یک‌بار در هر پروسس آماده می‌کند.
- `EventStore` نیز schema و index را فقط یک‌بار در هر پروسس initialize می‌کند.
- `cmd_once` دیگر بعد از `for_table` همان جدول را دوباره `ensure_table` نمی‌کند.
- در اجرای daemon یعنی `cmd_once(quiet=True)`، شمارش کامل `COUNT(*)` جدول‌های Bus اجرا نمی‌شود؛ این آمار O(N) فقط در اجرای تعاملی/وضعیت دستی محاسبه می‌شود.
- اجرای freshness retry برای دادهٔ off-grid هم فعال است؛ off-grid فقط Baseline eligibility را محدود می‌کند، نه دریافت Raw Live را.
- وضعیت off-grid در خروجی Collector به معنی «داده ذخیره نشده» نیست؛ اگر نقطه جدید باشد، با `NEW OFF-GRID` گزارش می‌شود.

## بررسی ایستای Registry و مخزن

در نسخهٔ فعلی Registry:
- ۴۲ سری تعریف شده است.
- ۳۰ سری فعال هستند.
- همهٔ query_fileهای تعریف‌شده در مخزن وجود دارند.
- همهٔ endpoint referenceها معتبرند.
- bus_tableها با مقایسهٔ case-insensitive تکراری نیستند.
- Grid فعلی `120s / phase 60s` با قرارداد Baseline/Core سازگار است.

## محدودیت اعتبارسنجی

این تغییرات روی `main` ثبت و فایل‌های نهایی دوباره از GitHub خوانده و به‌صورت ایستا بررسی شدند. در این مرحله به Grafana، SQLite عملیاتی و ماشین Windows Server شما دسترسی اجرایی نداشتم؛ بنابراین اجرای واقعی Collector/Core، بررسی قفل‌های هم‌زمان در محیط شما و صحت Build داشبورد را **تأییدشده اعلام نمی‌کنم**. در مخزن نیز workflow خودکار GitHub Actions تعریف نشده است.

پس از استقرار، معیار تأیید عملیاتی باید برای یک سری مشخص این زنجیره باشد:

1. Collector یک نقطهٔ خام با timestamp اصلی را در Bus ثبت کند.
2. `grid_status` درست ذخیره شود.
3. Core همان ردیف را consume کند و LIVE Ruleها را اجرا کند.
4. برای off-grid فقط Baseline Rule، به دلیل نبود slot معتبر، SKIPPED شود.
5. نتیجهٔ Evaluation و آخرین نقطه در Dashboard دیده شود.
6. با restart پروسس، schema migration و backup غیرضروری تکرار نشود.

