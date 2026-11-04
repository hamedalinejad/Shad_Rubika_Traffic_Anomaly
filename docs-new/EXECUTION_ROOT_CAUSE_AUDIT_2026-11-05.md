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
| Queryهای تاریخچه | هر ۳۰ Query فعال فیلتر زمانی نداشتند؛ ۲۸ مورد فاقد ORDER BY و LIMIT بودند | همهٔ ۳۰ Query به ۳۰ دقیقهٔ اخیر، زمان نزولی و حداکثر ۱۰ رکورد محدود شدند |
| SHAD IN/OUT | `ORDER BY clock ASC LIMIT 30` قدیمی‌ترین رکوردها را انتخاب می‌کرد | SQL به فیلتر زمانی، `ORDER BY clock DESC LIMIT 10` اصلاح شد و alias ورودی نیز تصحیح شد |
| cadence سری‌های BDC | فاصلهٔ نمونه‌های لاگ تقریباً ۲۷۹ تا ۳۰۷ ثانیه است؛ Poll عمومی ۱۲۰ ثانیه بود | برای سه سری BDC مقدار `source_interval_seconds=300` ثبت شد |
| retry سری‌های کند | هر duplicate بدون توجه به سن داده retry می‌شد | retry فقط وقتی انجام می‌شود که lag از deadline مختص cadence عبور کند؛ برای BDC آستانهٔ retry برابر ۵۷۰ ثانیه می‌شود |
| هشدار duplicate سری کند | duplicate طبیعی بین دو انتشار می‌توانست هشدار تکراری تولید کند | duplicate streak برای سری کند شمارش می‌شود ولی هشدار تکراری صادر نمی‌کند؛ stale warning/error مستقل باقی می‌ماند |
| LIVE برای BDC | فاصلهٔ مجاز مقایسه با مقدار عمومی ۲ دقیقه‌ای برای cadence پنج‌دقیقه‌ای کافی نبود | `max_comparison_gap_slots=3` برای سه سری BDC تنظیم شد |
| Baseline grid | Historical و Core نقاط off-grid را از خانوادهٔ Baseline خارج می‌کردند | هر دو مسیر اکنون از الگوریتم مشترک nearest-slot با حداکثر فاصلهٔ ۶۰ ثانیه استفاده می‌کنند |
| برخورد چند نقطه در یک slot | چند timestamp خام ممکن است به یک slot نگاشت شوند | هیچ Raw Point حذف نمی‌شود؛ در آمار Baseline تاریخی فقط آخرین نقطهٔ هر سری/روز/slot شمرده می‌شود |
| نام سری‌ها | چند گزینهٔ داشبورد فقط panel_title یکسان داشتند | API نام نمایشی را با axis_name تفکیک می‌کند |
| ساعت داشبورد | زمان مبدأ epoch و زمان جمع‌آوری UTC نمایش داده می‌شد | هر دو در UI به Asia/Tehran تبدیل می‌شوند؛ epoch/UTC اصلی در tooltip حفظ می‌شود |
| برچسب ساعت Collector | `now_pair()` خودش پسوند IRAN داشت و یک محل دیگر دوباره IRAN اضافه می‌کرد | پسوند تکراری حذف شد |
| زمان‌بندی | یک زمان واقعی مثل 23:46:48 به‌تنهایی ثابت نمی‌کند Scheduler اشتباه است | اکنون لاگ شروع چرخه planned و actual را جداگانه نشان می‌دهد |
| Progress | جدول Rich فقط بخشی از ۳۰ سری را نشان می‌داد | همهٔ سری‌های تعریف‌شده در جدول زنده نمایش داده می‌شوند |
| Alias استخراج | غلط املایی SHAD با fallback تک‌ستونی پنهان می‌شد | aliasها یکسان و fallback پنهان‌کننده حذف شد؛ نام ستون نامعتبر باید صریحاً خطا بدهد |
| Timestamp آینده | lag منفی به صفر clamp می‌شد و clock skew پنهان می‌ماند | lag منفی حفظ و رویداد `future_source_timestamp` ثبت می‌شود |

## 3. تصمیم نهایی دربارهٔ Baseline grid

قرارداد جدید:

1. `source_timestamp_ms` خام هرگز تغییر نمی‌کند.
2. LIVE با timestamp واقعی منبع اجرا می‌شود.
3. فقط کلید زمانی Baseline به نزدیک‌ترین slot دو دقیقه‌ای نگاشت می‌شود.
4. فاصلهٔ مجاز حداکثر ۶۰ ثانیه است؛ در حالت تساوی دقیق، slot قبلی انتخاب می‌شود.
5. Historical Preparation و Core از همین الگوریتم استفاده می‌کنند.
6. اگر دو Raw Point به یک slot برسند، هر دو در Bus و LIVE باقی می‌مانند. در ساخت آمار تاریخی Baseline فقط آخرین نقطهٔ همان روز و slot لحاظ می‌شود.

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
- برای تشخیص drift زمان‌بندی، نسخهٔ جدید planned و actual را کنار هم چاپ می‌کند.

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

اصلاح Query مانع ورود مجدد دادهٔ قدیمی می‌شود، اما رکوردی که قبلاً وارد `points_shad_traffic_in` یا `points_shad_traffic_out` شده، خودکار پاک نمی‌شود.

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
- ۳۰ از ۳۰ Query: فیلتر ۳۰ دقیقه‌ای، upper bound زمان فعلی، ترتیب DESC و LIMIT 10 تأیید شد.
- ۳۰ از ۳۰ Query: alias SQL با value_field_names تطبیق داده شد.
- Registry: ۳۰ فعال و ۱۲ غیرفعال.
- نام نمایشی: ۳۰ برچسب یکتا.
- سه سری BDC: cadence برابر ۳۰۰ ثانیه.
- Core: max comparison gap برای سه سری BDC برابر ۳ slot.
- API/Frontend: تبدیل زمان به Asia/Tehran، نمایش Baseline slot و حفظ ترتیب صحیح latest بررسی شد.
- مسیر Historical/Core: وجود الگوریتم nearest-slot و dedupe آماری همان روز/slot بررسی شد.
- تست‌های جدید برای nearest-slot، cadence کند و alias نامعتبر اضافه شدند.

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
5. بررسی اینکه SHAD IN/OUT فقط timestampهای داخل پنجرهٔ ۳۰ دقیقه‌ای را برمی‌گردانند.
6. اجرای Historical Preparation و Baseline Builder برای سری‌های فعال.
7. بررسی گزارش هر سری: تعداد exact off-grid، تعداد mapped، حداکثر offset، تعداد ردیف‌های collapse شده در Baseline و تعداد READY/INSUFFICIENT slotها.
8. راه‌اندازی Core و بررسی اینکه برای نمونه‌های off-grid، LIVE با timestamp خام و Baseline با nearest slot اجرا می‌شوند.
9. بررسی BDC: duplicateهای طبیعی نباید ۴ بار retry شوند؛ stale warning/error همچنان باید بر اساس lag واقعی ظاهر شود.
10. بررسی Dashboard: source time، Baseline slot و collected time همگی با برچسب IRAN دیده شوند.
11. بررسی planned/actual cycle time و مدت اجرای هر چرخه برای تشخیص drift و فشار Query.

**نتیجه:** مشکلات قطعی کد و قراردادهای زمانی اصلاح شده‌اند و روی `main` قرار دارند؛ اما اعلام Production Ready نهایی فقط پس از اجرای مراحل بالا و مشاهدهٔ لاگ واقعی سرور مجاز است.
