# یکپارچه‌سازی داشبورد MCI-DC با Live و History Collector

تاریخ: 2026-11-05  
منبع: `Other-Data/dashbord-dcn.json`  
عنوان: `MCI-DC`  
Grafana: `http://172.21.19.40:3000/d/GTPdwOL4k/mci-dc`

## خلاصه استخراج

این Export از ساختار جدید `dashboard.grafana.app/v2` استفاده می‌کند؛ پنل‌ها زیر `spec.elements` قرار دارند، نه آرایه قدیمی `panels[]`.

| مشخصه | مقدار |
|---|---:|
| تعداد پنل | 12 |
| Query خام | 80 |
| سری یکتا پس از حذف تکرار | 64 |
| Query تکراری | 16 |
| سری جدید Live | 64 |
| سری فعال کل پس از ادغام | 94 (30 قبلی + 64 DCN) |
| فایل Query تاریخی کل | 94 |

تمام Queryها از Data Source نوع MySQL با UID برابر `32DK0lc4z`، دیتابیس `zabbix` و جدول `history_uint` استفاده می‌کنند.

## پنل‌ها

| Panel ID | عنوان | Query |
|---:|---|---:|
| 2 | TDC - FG- Public | 2 |
| 4 | TDC - FG- SemiSecure | 2 |
| 5 | TDC - FG- Secure | 2 |
| 6 | TDC - FG- UltraSecure | 2 |
| 7 | BDC - FG - Public | 2 |
| 8 | BDC - FG- SemiSecure | 2 |
| 9 | BDC - FG- Secure | 2 |
| 10 | BDC - FG- UltraSecure | 2 |
| 11 | TDC - 7710_705_L2 | 16 |
| 12 | TDC - 7710_706_L2 | 16 |
| 13 | BDC - 7710_127_L2 | 16 |
| 15 | BDC - 7710_227_L2 | 16 |

پنل‌های 11 و 12 شانزده هدف یکسان از نظر Item ID و Alias دارند. هر هدف فقط یک‌بار در Registry، Bus و History تعریف می‌شود و هر دو Panel ID در metadata سری حفظ می‌شود؛ بنابراین داده تکراری ذخیره نمی‌شود.

## تصمیم‌های طراحی

1. برای هر Item ID/Alias یک Query مستقل در `config/queries/dcn_*.json` ساخته شده است. جدول Bus و پوشه Baseline برای هر سری یکتا هستند.
2. SQL مسیر Live زمان را به شکل `clock*1000 AS time` و مقدار را با Alias اصلی ارائه می‌کند؛ Extractor به فرمت متنی `FROM_UNIXTIME` وابسته نیست.
3. Queryهای Live فقط 10 نمونه آخر را با `ORDER BY clock DESC LIMIT 10` می‌گیرند. شرط بازه زمانی به SQL زنده اضافه نشده تا نمونه قدیمی یا timestamp آینده پنهان نشود و کنترل Freshness/Clock-Skew موجود کار کند.
4. History Collector همین Queryها را با بازه تنظیم‌شده در `history_collector/config.json` بازنویسی می‌کند؛ `ORDER BY/LIMIT` را حذف و شرط inclusive روی `clock` را اضافه می‌کند، بنابراین دانلود تاریخی به 10 نقطه محدود نمی‌شود.
5. CSVهای DCN در زیرپوشه `raw_collector/DCN` قرار می‌گیرند.
6. سری‌های DCN با Priority برابر 90 وارد شده‌اند تا در شروع، سری‌های موجود NOC زودتر پردازش شوند. سقف Worker و همزمانی Endpoint افزایش داده نشده است.
7. Refresh پنج‌دقیقه‌ای داشبورد، cadence واقعی تولید داده Zabbix را ثابت نمی‌کند؛ بنابراین cadence پنج‌دقیقه‌ای برای DCN فرض نشده است.

## تغییرات

- `config/collector.json`: نسخه 3.9؛ 64 سری فعال DCN اضافه شده؛ مجموع 94 سری فعال و 106 ورودی در کل Registry.
- `config/queries/dcn_*.json`: 64 Query مستقل برای Live و History.
- `history_collector/config.json`: نسخه 3؛ انتخاب 64 فایل جدید و مسیر خروجی DCN. بازه تاریخی موجود حفظ شده است.
- `scripts/sync_dcn_dashboard.py`: Generator تکرارپذیر برای استخراج، Deduplicate و تولید تنظیمات از Export اصلی.
- کنترل ساختار، Deduplication، قرارداد SQL، یکتایی شناسه‌ها و همگامی فایل‌های تولیدی از طریق `scripts/sync_dcn_dashboard.py --check` در مرحله اعتبارسنجی Production.
- Quality Gate: کنترل `sync_dcn_dashboard.py --check` در CI.

## راه‌اندازی روی سرور

1. آخرین `main` را Deploy/Pull کنید.
2. کنترل همگامی فایل‌های تولیدشده:

   ```powershell
   python scripts/sync_dcn_dashboard.py --check
   ```

3. ایجاد جدول‌های Bus سری‌های جدید:

   ```powershell
   python -m collector init
   ```

4. اجرای آزمایشی Live و مشاهده وضعیت:

   ```powershell
   python -m collector once
   python -m collector status
   ```

5. ابتدا Dry Run برای History:

   ```powershell
   python -m history_collector --dry-run
   ```

   سپس دانلود تاریخی با تأیید صریح:

   ```powershell
   python -m history_collector --yes
   ```

   بازه فعلی History در این توسعه تغییر نکرده است. اجرای کامل شامل 64 فایل DCN و فایل‌های فعال قبلی است. برای یک سری خاص از `--panel dcn_<itemid>_<alias>` استفاده کنید.

6. پس از تکمیل History، Historical Preparation و Baseline Creator را برای سری‌های تازه اجرا کنید. تا پیش از ساخت Baseline، داده Live وارد Bus/Core می‌شود ولی Baseline همان سری آماده نیست.
7. Core و Live Collector را Restart کنید و تعداد کل سری‌ها و وضعیت 64 سری DCN را بررسی کنید.

## فشار بار و موارد نیازمند اعتبارسنجی محیط واقعی

این تغییر 64 درخواست مستقل به چرخه Live اضافه می‌کند؛ مجموع فعال‌ها 94 سری است. Workerها و سقف همزمانی Endpoint عمداً افزایش داده نشده‌اند. اگر چرخه از بودجه 110 ثانیه‌ای عبور کند، سری‌های کم‌اولویت DCN ممکن است `BUDGET SKIP` شوند. در این حالت باید مدت اجرای واقعی و latency پاسخ Grafana اندازه‌گیری شود؛ افزایش concurrency بدون مشاهده بار Grafana توصیه نمی‌شود.

ساختار JSON، تعداد هدف‌ها، Deduplication، SQL تولیدی، نام جدول‌ها و اتصال تنظیمات دو Collector در CI کنترل می‌شوند. اجرای واقعی Queryها، دسترسی Item IDها در Zabbix، زمان چرخه روی Windows Server، تعداد نقاط تاریخی برگشتی و موفقیت ساخت Baseline فقط پس از اجرای واقعی روی سرور قابل تأیید است.
