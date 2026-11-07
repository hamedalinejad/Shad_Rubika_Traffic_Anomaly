# عیب‌یابی سری‌های خالی Zabbix / Grafana

این راهنما برای سری‌هایی است که Grafana پاسخ می‌دهد، اما Frame خالی یا بدون ردیف برمی‌گرداند. Collector نباید برای این حالت مقدار صفر بسازد یا آخرین مقدار قبلی را به‌عنوان نمونه تازه ثبت کند.

## شناسه‌های مورد بررسی

- MCI-WAN Receive-IG: `819593`
- MCI-WAN Transmit-IG: `819596`
- MCI-WAN FG-Sessions: `667134`
- DCN Secure-1-IN: `819522`

Datasource فعلی MySQL در فایل‌های Query با UID برابر `32DK0lc4z` مشخص شده است. تمام SQLهای این بخش را در Grafana Explore و با همان Datasource اجرا کنید.

**نکتهٔ مهم دربارهٔ بازهٔ زمانی Grafana:** SQLهای MySQL مربوط به این چهار شناسه (از جمله DCN `819522`) در حالت Live، شرط زمانی روی `clock` یا ماکروی `$__timeFilter` ندارند. بنابراین انتخاب `now-15m` در پنل، این Raw SQLها را به ۱۵ دقیقه محدود نمی‌کند. اگر SQL مستقیم با همان Datasource و دیتابیس، صفر ردیف برگرداند، علت را در وجود Item، نوع جدول، دیتابیس/مجوز یا نبودن هرگونه history برای آن itemid جست‌وجو کنید؛ نه صرفاً بازهٔ ۱۵ دقیقه.

## ۱. بررسی Item در Zabbix

این Query فقط خواندنی است:

```sql
SELECT
    itemid,
    hostid,
    name,
    key_,
    status,
    value_type,
    state,
    error,
    lastclock,
    lastvalue,
    history,
    trends
FROM zabbix.items
WHERE itemid IN (819593, 819596, 667134, 819522)
ORDER BY itemid;
```

تفسیر فیلدهای مهم:

- نبودن ردیف یعنی Item با این شناسه در دیتابیسی که Datasource به آن متصل است پیدا نشده؛ ابتدا تطابق دیتابیس، Host و itemid را بررسی کنید.
- `status = 1` یعنی Item غیرفعال است؛ `status = 0` یعنی فعال است.
- `state = 1` معمولاً وضعیت Not supported را نشان می‌دهد؛ مقدار `0` وضعیت عادی است. متن `error` را هم بررسی کنید.
- `value_type = 3` یعنی Numeric unsigned و تاریخچه آن در `history_uint` ذخیره می‌شود.
- `value_type = 0` یعنی Numeric float و تاریخچه آن در `history` ذخیره می‌شود.
- سایر نوع‌ها از جدول‌های مناسب نوع خود استفاده می‌کنند؛ برای مثال داده رشته‌ای را نباید از `history_uint` خواند.
- `lastclock` زمان آخرین مقدار ثبت‌شده است. آن را با زمان فعلی و فرکانس جمع‌آوری Item مقایسه کنید؛ فعال بودن Item به‌تنهایی به معنی تولید داده تازه نیست.

## ۲. جست‌وجوی داده در هر دو جدول عددی

این Query کمک می‌کند تشخیص دهید داده واقعاً در `history_uint` است یا `history`:

```sql
SELECT
    source_table,
    itemid,
    COUNT(*) AS retained_rows,
    MAX(clock) AS latest_clock,
    FROM_UNIXTIME(MAX(clock)) AS latest_sample_time_db_timezone
FROM (
    SELECT 'history_uint' AS source_table, itemid, clock
    FROM zabbix.history_uint
    WHERE itemid IN (819593, 819596, 667134, 819522)

    UNION ALL

    SELECT 'history' AS source_table, itemid, clock
    FROM zabbix.history
    WHERE itemid IN (819593, 819596, 667134, 819522)
) AS samples
GROUP BY source_table, itemid
ORDER BY itemid, source_table;
```

نکته: شرط بازه از زمان Unix فعلی دیتابیس (UNIX_TIMESTAMP() - 900) استفاده می‌کند تا اختلاف timezone نشست MySQL در ترکیب UTC_TIMESTAMP() با UNIX_TIMESTAMP(datetime) نتیجه را جابه‌جا نکند.

نتیجه‌ها:

- اگر ردیف در `history_uint` باشد، جدول فعلی Query از نظر نوع داده محتمل است.
- اگر داده فقط در `history` باشد، احتمالاً `value_type` برابر Float است و جدول Query فعلی اشتباه است.
- اگر Item در `items` وجود دارد اما در هیچ‌یک از دو جدول ردیفی ندارد، Item ممکن است هنوز مقداری دریافت نکرده باشد یا تاریخچه آن پاک‌سازی/منقضی شده باشد.
- اگر آخرین `clock` قدیمی باشد، مسئله می‌تواند در دریافت Item، Host، Proxy یا وضعیت Unsupported باشد؛ تغییر Alias در Collector راه‌حل آن نیست.

خروجی Query شماره ۲ به‌صورت تجمیعی برای هر ترکیب جدول و itemid است؛ بنابراین محدودیت ۱۰۰ ردیفی سراسری دیگر باعث نمی‌شود دادهٔ یک Item، نتیجهٔ Itemهای دیگر را از خروجی حذف کند. این Query تعداد ردیف‌های موجود و جدیدترین timestamp ذخیره‌شده را مشخص می‌کند.

## ۳. تعداد نمونه‌های ۱۵ دقیقه اخیر و سن آخرین نمونه

```sql
SELECT
    source_table,
    itemid,
    COUNT(*) AS samples_15m,
    MAX(clock) AS last_clock,
    UNIX_TIMESTAMP() - MAX(clock) AS age_seconds
FROM (
    SELECT 'history_uint' AS source_table, itemid, clock
    FROM zabbix.history_uint
    WHERE itemid IN (819593, 819596, 667134, 819522)
      AND clock >= UNIX_TIMESTAMP() - 900

    UNION ALL

    SELECT 'history' AS source_table, itemid, clock
    FROM zabbix.history
    WHERE itemid IN (819593, 819596, 667134, 819522)
      AND clock >= UNIX_TIMESTAMP() - 900
) AS recent
GROUP BY source_table, itemid
ORDER BY itemid, source_table;
```

خالی بودن بازه ۱۵ دقیقه‌ای به‌تنهایی ثابت نمی‌کند Item حذف یا غیرفعال شده است. وضعیت Item، نوع داده، آخرین زمان ثبت‌شده و نتایج Query شماره ۲ را با هم بررسی کنید.

## ۴. مسیر تصمیم‌گیری

| مشاهده | تشخیص محتمل | اقدام |
|---|---|---|
| Item در `zabbix.items` پیدا نمی‌شود | itemid اشتباه/حذف‌شده یا اتصال به دیتابیس دیگر | تطبیق itemid، Host و Datasource |
| Item غیرفعال یا Unsupported است | Zabbix مقدار جدید تولید نمی‌کند | رفع وضعیت Item، Host یا Proxy |
| `value_type=0` و داده در `history` است | جدول Query اشتباه است | اصلاح `source_table` و SQL بر اساس نوع واقعی Item |
| Item فعال است اما `lastclock` قدیمی است | دریافت مقدار متوقف شده یا داده دیررس است | بررسی polling، آخرین مقدار، Zabbix Server/Proxy و interval |
| SQL مستقیم ردیف می‌دهد اما Frame در Grafana خالی است | مشکل در اجرای Datasource، مجوز، query context یا بازه زمانی | همان Query را در Explore اجرا و Generated SQL و خطا را بررسی کنید |
| Frame دارای ردیف است اما Collector آن را رد می‌کند | مشکل ساختار Frame، ستون زمان/مقدار یا مقدار غیرعددی | متن کامل extraction diagnostic و نام فیلدها را بررسی کنید |

## ۵. رفتار مورد انتظار Collector

- پاسخ موفق با صفر ردیف باید با وضعیت `NO DATA` گزارش شود، نه مقدار صفر و نه خطای عمومی Alias.
- خطای SQL، خطای شبکه و Frame ناسازگار باید طبقه‌بندی جداگانه داشته باشند.
- Collector به صورت خودکار از `history_uint` به `history` تغییر مسیر نمی‌دهد؛ تغییر جدول تنها پس از تأیید `value_type` واقعی Item انجام می‌شود.
- پاسخ خالی در یک چرخه نباید به چند درخواست یکسان و بی‌فایده در همان چرخه منجر شود؛ چرخه بعدی دوباره منبع را کنترل می‌کند.
