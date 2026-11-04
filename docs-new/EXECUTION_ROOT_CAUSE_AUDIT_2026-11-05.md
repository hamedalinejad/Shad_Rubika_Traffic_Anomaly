# گزارش ممیزی ریشه‌ای لاگ‌های Collector / Core / Dashboard
**تاریخ ممیزی:** 2026-11-05  
**شاخه:** `main`  
**دامنه:** Collector، Grafana Queryها، SQLite Bus، Core/Baseline، Dashboard و زمان‌بندی

## 1. خلاصه اجرایی

ممیزی کد فعلی و لاگ‌های ارسالی نشان داد چند مشکل واقعی هم‌زمان وجود داشته‌اند؛ مهم‌ترین آن‌ها این بود که **هر ۳۰ Query فعال، تاریخچهٔ Zabbix را بدون محدودیت زمانی مناسب می‌خواندند**. دو Query مربوط به SHAD Traffic IN/OUT نیز قدیمی‌ترین ۳۰ رکورد را برمی‌گرداندند؛ در نتیجه دادهٔ قدیمی می‌توانست به‌عنوان نقطهٔ جدید وارد Bus شود.

مشکل دوم، اختلاف قرارداد گرید Baseline با timestamp واقعی مبدأ بود. Collector نقاط off-grid را ذخیره می‌کرد، اما Historical Preparation و Core برای آن‌ها کلید Baseline تولید نمی‌کردند. بنابراین Live می‌توانست اجرا شود، ولی خانوادهٔ Baseline برای همهٔ این نقاط کنار گذاشته می‌شد.

اصلاحات کدی روی `main` اعمال شده‌اند؛ با این حال **آماده‌بودن عملیاتی نهایی هنوز نیازمند اجرای نسخهٔ جدید روی سرور، بازسازی Baseline و مشاهدهٔ لاگ زنده است**. به‌دلیل نداشتن دسترسی به Grafana، فایل SQLite سرور و محیط اجرایی ویندوز، هیچ ادعایی دربارهٔ موفقیت Runtime یا Build مطرح نمی‌شود.

## 2. یافته‌های قطعی و اصلاحات

| مورد | یافتهٔ تأییدشده | اصلاح |
|---|---|---|
| Queryهای تاریخچه | هر ۳۰ Query فعال فاقد سقف ردیف/ترتیب مناسب بودند؛ SHAD IN/OUT قدیمی‌ترین ردیف‌ها را می‌گرفتند | همهٔ ۳۰ Query اکنون `ORDER BY clock DESC LIMIT 10` دارند؛ lower-bound زمانی عمداً حذف شد تا حتی آخرین نمونهٔ بسیار قدیمی به Collector برسد و stale_error قابل محاسبه باشد |
| SHAD IN/OUT | `ORDER BY clock ASC LIMIT 30` قدیمی‌ترین رکوردها را انتخاب می‌کرد | SQL به `ORDER BY clock DESC LIMIT 10` اصلاح شد و aliasها حفظ/یکسان شدند؛ هیچ فیلتر زمانی بالا/پایین ندارد تا نمونهٔ stale و timestamp آینده هر دو به Collector برسند |
| cadence سری‌های BDC | فاصلهٔ نمونه‌های لاگ تقریباً ۲۷۹ تا ۳۰۷ ثانیه است؛ Poll عمومی ۱۲۰ ثانیه بود | برای سه سری BDC مقدار `source_interval_seconds=300` ثبت شد |
| retry سری‌های کند | هر duplicate بدون توجه به سن داده retry می‌شد | retry فقط وقتی انجام می‌شود که lag از deadline مختص cadence عبور کند؛ برای BDC آستانهٔ retry برابر ۵۷۰ ثانیه می‌شود |
| هشدار duplicate سری کند | duplicate طبیعی بین دو انتشار می‌توانست هشدار تکراری تولید کند | duplicate streak برای سری کند شمارش می‌شود ولی هشدار تکراری صادر نمی‌کند؛ stale warning/error مستقل باقی می‌ماند. برای BDC با lag مشاهده‌شده تا حدود ۵۵۰ ثانیه، stale warn/error به‌ترتیب ۶۰۰/۹۰۰ ثانیه شد |
| LIVE برای BDC | فاصلهٔ مجاز مقایسه با مقدار عمومی ۲ دقیقه‌ای برای cadence پنج‌دقیقه‌ای کافی نبود | `max_comparison_gap_slots=3` برای سه سری BDC تنظیم شد |
| Baseline grid | Historical و Core نقاط off-grid را از خانوادهٔ Baseline خارج می‌کردند | هر دو مسیر اکنون از الگوریتم مشترک nearest-slot با حداکثر فاصلهٔ ۶۰ ثانیه استفاده می‌کنند |
| برخورد چند نقطه در یک slot | چند timestamp خام ممکن است به یک slot نگاشت شوند | هیچ Raw Point حذف نمی‌شود؛ در آمار Baseline تاریخی فقط آخرین نقطهٔ هر سری/روز/slot شمرده می‌شود |
| نام سری‌ها | چند گزینهٔ داشبورد فقط panel_title یکسان داشتند | API نام نمایشی را با axis_name تفکیک می‌کند |
| ساعت داشبورد | زمان مبدأ epoch و زمان جمع‌آوری UTC نمایش داده می‌شد | هر دو در UI به Asia/Tehran تبدیل می‌شوند؛ epoch/UTC اصلی در tooltip حفظ می‌شود |
| برچسب ساعت Collector | `now_pair()` خودش پسوند IRAN داشت و یک محل دیگر دوباره IRAN اضافه می‌کرد | پسوند تکراری حذف شد |
| زمان‌بندی | یک زمان واقعی مثل 23:46:48 به‌تنهایی ثابت نمی‌کند Scheduler اشتباه است | اکنون لاگ شروع چرخه planned و actual را جداگانه نشان می‌دهد |
| Progress | جدول Rich فقط بخشی از ۳۰ سری را نشان می‌داد | همهٔ سری‌های تعریف‌شده در جدول زنده نمایش داده می‌شوند |
| Alias استخراج | غلط املایی SHAD با fallback تک‌ستونی پنهان می‌شد | aliasها یکسان و fallback پنهان‌کننده حذف شد؛ نام ستون نامعتبر باید صریحاً خطا بدهد |
| Timestamp آینده | lag منفی به صفر clamp می‌شد و clock skew پنهان می‌ماند | lag منفی حفظ و رویداد `future_source_timestamp` ثبت می‌شود؛ Core نیز timestampهای بیش از ۵ ثانیه جلوتر را از LIVE کنار می‌گذارد |

## 3. تصمیم نهایی دربارهٔ Baseline grid

قرارداد جدید:

1. `source_timestamp_ms` خام هرگز تغییر نمی‌کند.
2. LIVE با timestamp واقعی منبع اجرا می‌شود.
3. فقط کلید زمانی Baseline به نزدیک‌ترین slot دو دقیقه‌ای نگاشت می‌شود.
4. فاصلهٔ مجاز حداکثر ۶۰ ثانیه است؛ در حالت تساوی دقیق، slot قبلی انتخاب می‌شود.
5. Historical Preparation و Core از همین الگوریتم استفاده می‌کنند.
6. اگر دو Raw Point به یک slot برسند، هر دو در Bus باقی می‌مانند و هر دو می‌توانند در LIVE با timestamp خام ارزیابی شوند؛ در ساخت آمار تاریخی Baseline فقط آخرین نقطهٔ همان روز و slot لحاظ می‌شود.
7. Bus یک مخزن خام/ممیزی است؛ وجود رکورد در Bus به‌تنهایی به معنی مجاز بودن ارزیابی Real-time نیست. Core سن timestamp را در لحظهٔ پردازش محاسبه می‌کند (نه صرفاً lag زمان جمع‌آوری) و رکوردهای قدیمی‌تر از بودجهٔ freshness را بدون تغییر state یا نوشتن Evaluation رد می‌کند؛ بنابراین رکوردی که هنگام ورود تازه بوده ولی ساعت‌ها در صف مانده نیز stale تشخیص داده می‌شود. مقدار پیش‌فرض ۶۰۰ ثانیه است؛ سه سری BDC با cadence پنج‌دقیقه‌ای ۹۰۰ ثانیه دارند.

برای نمونه، timestamp برابر `1793823775000` معادل **2026-11-04 23:52:55 IRAN** است و Baseline slot متناظر آن **23:53:00 IRAN** با offset پنج ثانیه خواهد بود. مقدار خام timestamp همچنان 23:52:55 باقی می‌ماند.

**اقدام عملی ضروری:** نسخه‌های Baseline موجود از قبل با قرارداد قبلی ساخته شده‌اند. پس از Deploy باید Historical Preparation و سپس Baseline Builder برای سری‌های فعال دوباره اجرا شوند تا فایل‌های تاریخی دارای `baseline_slot_timestamp_ms`، `baseline_date` و `baseline_slot_offset_ms` شوند. تا قبل از این بازسازی، فعال بودن کد جدید به‌تنهایی تضمین نمی‌کند Baselineهای قدیمی آماده باشند.

## 4. تفسیر زمان‌های لاگ ارسالی

در نمونهٔ لاگ:

- `source_timestamp_ms=1793823775000` → **23:52:55 IRAN**
- `collected_at_utc=2026-11-04T20:27:45.762Z` → **23:57:45.762 IRAN**
- `source_lag_seconds=290.762` → اختلاف حدود **۴ دقیقه و ۵۰٫۷۶۲ ثانیه**

این سه مقدار متناقض نیستند:
- زمان شروع Poll/چرخه، زمان نمونه در مبدأ و زمان دریافت سه رخداد متفاوت‌اند.
- زمان 23:46:48 که در لاگ Collector دیده شده، زمان ثبت/شروع چرخه است و نباید با timestamp نمونه یا collected_at مربوط به چرخه‌ای دیگر مقایسه شود.
- برای تشخیص drift زمان‌بندی، نسخهٔ جدید `planned`، `started` و `finished` چرخه را کنار هم چاپ می‌کند. `collected_at_utc` زمان پایان Query همان سری است و لزوماً با زمان شروع کل چرخه یکی نیست.

اگر `23:46:48` و `23:57:45.762` واقعاً متعلق به یک چرخه باشند، فاصلهٔ شروع تا پایان آن Query حدود **۱۰ دقیقه و ۵۷ ثانیه** است؛ این با چرخه‌های ۴۸ تا ۹۶ ثانیه‌ای هم‌خوان نیست. در آن حالت یا لاگ‌ها از دو چرخهٔ متفاوت کنار هم قرار گرفته‌اند، یا چرخه واقعاً بسیار طولانی شده است. لاگ جدید start/finish این ابهام را قابل اثبات می‌کند.

## 5. تطبیق Registry و داشبورد

بررسی Registry فعلی نشان داد:
- ۳۰ سری فعال وجود دارد.
- ۱۲ سری WAF غیرفعال‌اند؛ نبودن آن‌ها در dropdown فعلی مورد انتظار است.
- ۳۰ Query فعال دارای alias مطابق با `value_field_names` هستند.
- پس از افزودن axis_name، تعداد برچسب‌های نمایشی یکتا ۳۰ از ۳۰ است.

بنابراین اختلاف شناسه بین لیست ۳۰تایی کاربر و Registry فعال مشاهده نشد؛ ایراد اصلی در عنوان‌های تکراری بود، نه در series_idها.

## 6. موردی که باگ تشخیص داده نشد

**انتخاب latest در Raw Points:** API ابتدا از SQLite با ترتیب نزولی می‌خواند، اما سپس `items.reverse()` اجرا می‌کند و آرایه را به ترتیب زمانی صعودی به UI می‌دهد. بنابراین انتخاب `points[points.length - 1]` درست است. این مورد به‌عنوان باگ ثبت نشد و تغییر آزمایشی معکوس نیز برگردانده شد.

## 7. دادهٔ قدیمی SHAD که قبلاً در SQLite ذخیره شده است

اصلاح Query مانع ورود مجدد تمام تاریخچه به Bus می‌شود؛ اما آخرین رکورد قدیمی همچنان عمداً برای تشخیص stale به Collector می‌رسد. Core سن آن را در زمان پردازش دوباره محاسبه می‌کند و آن را به‌عنوان نمونهٔ Real-time ارزیابی نمی‌کند، حتی اگر `source_lag_seconds` زمان ورود به Bus کوچک بوده باشد. رکوردی که قبلاً وارد `points_shad_traffic_in` یا `points_shad_traffic_out` شده، خودکار پاک نمی‌شود.

پاک‌سازی از راه دور انجام نشده است. قبل از حذف:
1. از فایل SQLite با SQLite Backup API یا ابزار مطمئن نسخهٔ پشتیبان بگیرید.
2. رکوردهای قدیمی را با SELECT بررسی کنید.
3. فقط پس از اطمینان از `processed=1` و تأیید شناسهٔ همان رکورد، حذف موردی با `id` انجام دهید؛ حذف گستردهٔ همهٔ رکوردهای قدیمی بدون بررسی توصیه نمی‌شود.

نمونهٔ بررسی:

```sql
SELECT id, series_id, source_timestamp_ms, value_raw, collected_at_utc, processed
FROM points_shad_traffic_in
WHERE series_id = 'SHAD_RUBIKA_TRAFFIC_IN'
  AND source_timestamp_ms < CAST(strftime('%s', 'now', '-30 minutes') AS INTEGER) * 1000
ORDER BY source_timestamp_ms DESC;
```

برای حذف، پس از Backup و بررسی، فقط ردیف مشخص‌شده را با `id` و شرط `processed=1` حذف کنید. همین بررسی برای جدول `points_shad_traffic_out` نیز انجام شود.

## 8. وضعیت اعتبارسنجی

### بررسی ایستا انجام‌شده
- ۳۰ از ۳۰ Query: ترتیب DESC و LIMIT 10 تأیید شد؛ هیچ فیلتر زمانی وجود ندارد تا stale detection و clock-skew detection از بین نروند.
- ۳۰ از ۳۰ Query: alias SQL با value_field_names تطبیق داده شد.
- Registry: ۳۰ فعال و ۱۲ غیرفعال.
- نام نمایشی: ۳۰ برچسب یکتا.
- سه سری BDC: cadence برابر ۳۰۰ ثانیه، retry threshold برابر ۵۷۰ ثانیه و stale warn/error برابر ۶۰۰/۹۰۰ ثانیه.
- Core: max comparison gap برای سه سری BDC برابر ۳ slot.
- API/Frontend: تبدیل زمان به Asia/Tehran، نمایش Baseline slot و حفظ ترتیب صحیح latest بررسی شد.
- مسیر Historical/Core: وجود الگوریتم nearest-slot و dedupe آماری همان روز/slot بررسی شد.
- تست‌های جدید برای nearest-slot، cadence کند، stale thresholdهای BDC، رد رکورد صف‌مانده با lag اولیهٔ تازه، timestamp قدیمی/آینده در Core و alias نامعتبر اضافه شدند.
- GitHub Actions workflow به شاخهٔ main اضافه شد تا Python compile/tests و Dashboard production build به‌صورت خودکار اجرا شوند؛ وضعیت اجرای CI باید پس از ثبت commit در GitHub Actions بررسی شود.

### مواردی که هنوز اجرا نشده‌اند
- اجرای Python test suite و compileall
- اجرای TypeScript/Vite production build
- اجرای واقعی Queryها روی Grafana/MySQL
- اجرای Collector/Core روی Windows Server
- مشاهدهٔ SQLite واقعی و تأیید حذف/عدم ورود رکورد قدیمی
- بازسازی Baseline و بررسی READY بودن slotها

تلاش برای دریافت Clone جهت اجرای محلی به‌دلیل نبود دسترسی DNS به GitHub در محیط اجرا موفق نشد. بنابراین وضعیت تست‌ها **Static Review انجام شده / Runtime تأیید نشده** است.

## 9. ترتیب پیشنهادی استقرار و پذیرش

1. توقف Collector و Core Worker.
2. Backup از Bus SQLite، Events DB، Baselineها و configهای فعلی.
3. دریافت آخرین `main` و Deploy.
4. اجرای بررسی Registry و یک اجرای محدود Collector.
5. بررسی اینکه SHAD IN/OUT آخرین ۱۰ timestamp را برمی‌گردانند، حتی اگر قدیمی یا جلوتر از ساعت Collector باشند؛ برای دادهٔ ۹۰روزه باید stale_error رخ دهد و Core آن را از LIVE کنار بگذارد؛ timestamp آینده نیز باید clock-skew event بسازد.
6. با `SHOW INDEX FROM zabbix.history_uint` وجود ایندکس ترکیبی `(itemid, clock)` را تأیید کنید؛ سپس `EXPLAIN` روی یکی از Queryها بگیرید تا استفاده از range/ref index و توقف با LIMIT 10 تأیید شود.
7. اجرای Historical Preparation و Baseline Builder برای سری‌های فعال.
8. بررسی گزارش هر سری: تعداد exact off-grid، تعداد mapped، حداکثر offset، تعداد ردیف‌های collapse شده در Baseline و تعداد READY/INSUFFICIENT slotها.
9. راه‌اندازی Core و بررسی اینکه برای نمونه‌های off-grid، LIVE با timestamp خام و Baseline با nearest slot اجرا می‌شوند.
10. بررسی BDC: duplicateهای طبیعی نباید ۴ بار retry شوند؛ stale warning/error همچنان باید بر اساس lag واقعی ظاهر شود.
11. بررسی Dashboard: source time، Baseline slot و collected time همگی با برچسب IRAN دیده شوند.
12. مقایسهٔ planned/started/finished چرخه با `collected_at_utc` هر سری؛ اگر اختلاف بیش از مدت چرخه است، لاگ‌ها به چرخه‌های متفاوت تعلق دارند یا Query/چرخه کند شده است.

**نتیجه:** مشکلات قطعی کد و قراردادهای زمانی اصلاح شده‌اند و روی `main` قرار دارند. اصلاحات تکمیلی مانع از گم شدن stale_error در اثر فیلتر ۳۰ دقیقه‌ای و مانع از ارزیابی دادهٔ بسیار قدیمی در Core می‌شوند. با این حال اعلام Production Ready نهایی فقط پس از اجرای CI، تأیید ایندکس Zabbix، Deploy، بازسازی Baseline و مشاهدهٔ لاگ واقعی سرور مجاز است.
