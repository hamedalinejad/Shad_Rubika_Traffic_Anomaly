# سیستم مانیتورینگ هوشمند Grafana

سامانه‌ای برای پایش داده‌های زنده و تاریخی Grafana، ساخت Baseline، اجرای Rule در Core و نمایش Evaluation و سلامت سرویس‌ها.



> **مرجع قطعی هدف و پیاده‌سازی:** پوشه [`docs-new/`](docs-new/README.md). فایل‌های `docs/` اسناد تاریخی‌اند و در صورت اختلاف، مرجع اجرا نیستند.

## اسناد رسمی

1. [PURPOSE.md](docs-new/PURPOSE.md) — هدف محصول، هفت قابلیت مجاز و مرز Scope.
2. [task-all.md](docs-new/task-all.md) — قرارداد داده، Ruleها، Evaluation، API، Dashboard و ریزتسک‌های اجرایی.
3. [راهنمای build و اجرای Dashboard](web-dashboard/README.md) — فقط راهنمای عملیاتی؛ مرجع رفتار محصول همچنان task-all.md است.

در این مهاجرت تست خودکار جدید ساخته یا اجرا نمی‌شود. تست‌های موجود فقط inventory می‌شوند؛ تست‌های مرتبط با هفت هدف حفظ و تست‌های صرفاً مربوط به قابلیت‌های retired پس از بررسی وابستگی حذف می‌شوند؛ هیچ تستی بازنویسی نمی‌شود. دو workflow فعلی CI نیز خارج Scope هستند و حذف می‌شوند. بررسی عملیاتی فقط در محیط ایزوله با داده واقعی Grafana انجام می‌شود.

**وضعیت تشخیص:** نسخه اجرایی فعلی Rule-based است؛ ML، پیش‌بینی یا موتور تصمیم‌گیری مبتنی بر مدل در Scope فعلی نیست.

## هدف محصول

- دریافت زنده از Grafana با حفظ timestamp و value منبع.
- نگهداری تاریخچه خام بدون تغییر.
- ساخت Baseline دستی و خودکار از داده معتبر.
- Ruleهای LIVE مستقل از Baseline.
- Ruleهای BASELINE بر اساس median همان weekday/slot و نسخه فعال.
- ثبت Evaluation واحد در Core با وضعیت‌های `MATCH`, `NO_MATCH`, `SKIPPED`, `ERROR`.
- Dashboard فقط داده، Baseline، Rule، Evaluation و سلامت سرویس را نشان می‌دهد؛ Detection مستقل ندارد.

**دامنه و توسعه‌پذیری:** ۲۸ سری، دامنه هدف فعلی‌اند؛ افزودن بیش از ۱۰۰ سری در آینده باید فقط از طریق Registry واحد و بدون hardcode تعداد/نام سری انجام شود.

**هویت سری‌ها:** ترافیک Shad و Rubika یک جریان واحد با شناسه `SHAD_RUBIKA_TRAFFIC` است. `SHAD_RUBIKA_SESSIONS` شاخص مستقلی است و با ترافیک ادغام نمی‌شود. مرجع سری‌های فعال، `config/collector.json -> series[]` است؛ هر سری فعال Baseline و هویت مستقل خود را دارد.

## جریان داده

```text
Grafana Live → Collector → Point Bus → Core → Evaluation Store → Dashboard
Grafana History → Historical Collector → Raw History → Preparation
               → Manual/Automatic Baseline Builder → Versioned Baseline → Core
```

Core تنها محل اجرای Rule است. Baseline Builder فقط داده تاریخی را آماده و Baseline می‌سازد؛ Dashboard هیچ تصمیم anomaly تولید نمی‌کند.

## قرارداد زمانی

- Timezone برچسب محلی: `Asia/Tehran`.
- فاصله نمونه: ۱۲۰ ثانیه؛ نمونه معتبر در دقیقه فرد و ثانیه صفر (`:01:00`, `:03:00`, ...).
- timestamp منبع Unix epoch milliseconds است؛ timezone فقط هنگام نمایش و محاسبه weekday/slot اعمال می‌شود.
- تأخیر انتشار Grafana حدود ۳۰۰ ثانیه است؛ Poll روی دقیقه زوج به‌علاوه تأخیر تنظیم‌شده انجام می‌شود.
- timestamp خام هرگز snap، round یا shift نمی‌شود.
- نقطه off-grid وارد Bus/Core نمی‌شود و فقط در Event Store تشخیصی با مقدار خام و علت رد ثبت می‌شود.

## اجرای سرویس‌ها

از ریشه مخزن:

```powershell
python run_collector.py loop
python run_core.py loop
python run_dashboard.py
```

ترتیب اجرا: Collector، سپس Core، سپس Dashboard. Dashboard به‌صورت پیش‌فرض روی `127.0.0.1:8765` گوش می‌دهد؛ برای تغییر پورت:

```powershell
python run_dashboard.py --port 8766
```

Baseline Creator ابزار اجرایی است، نه سرویس دائمی:

```powershell
python main.py
```

- Manual: آماده‌سازی تاریخچه و ساخت Baseline از داده خام موجود.
- Automatic: دریافت تاریخچه پنل‌های فعال و ساخت Baseline خودکار.
- پنجره پیش‌فرض فعلی Manual برابر ۶۰ روز و Automatic برابر ۱۲۰ روز است؛ هر دو از یک الگوریتم و حداقل نمونه معتبر استفاده می‌کنند.
- `min_samples_ready` پیش‌فرض ۷ است؛ تاریخچه کوتاه باعث READY کمتر/INSUFFICIENT می‌شود، نه کاهش خودکار حداقل.

برای build رابط وب (فقط روی ماشین توسعه):

```powershell
cd web-dashboard
npm ci
npm run build
```

روی ماشین اجرای Dashboard به Node.js نیاز نیست؛ `run_dashboard.py` از خروجی build شده `web-dashboard/dist` استفاده می‌کند.

## فایل‌های تنظیمات

| فایل | مسئولیت در معماری هدف |
|---|---|
| `config/collector.json` | Registry واحد و توسعه‌پذیر سری‌ها، endpoint/query، Grid، Poll، Bus و freshness |
| `config/core.json` | تنظیمات Runtime ضروری Core، Ruleهای نهایی و آستانه‌های `system_status`؛ نه Registry مستقل سری‌ها |
| `history_collector/config.json` | تنظیمات اختصاصی دریافت تاریخچه؛ فهرست سری‌ها باید از Registry Collector مشتق شود |
| `config/baseline.json` | حداقل نمونه، قرارداد آماری و تنظیم Manual Baseline |
| `config/baseline_creator.json` | پنجره و تنظیمات Automatic Baseline |
| متغیرهای محیطی `GRAFANA_USER` و `GRAFANA_PASSWORD` | اعتبار دسترسی Grafana؛ در محیط اجرا تنظیم شوند و هرگز در Git ذخیره نشوند |

## داده و مسیرهای اصلی

| مسیر | محتوا |
|---|---|
| `data/bus/` | Point Bus و صف پردازش |
| `data/raw/` | فایل‌های خام تاریخچه Grafana |
| `data/historical/` | خروجی‌های مشتق‌شده آماده‌سازی |
| `data/baseline/` | Baseline هر سری |
| `data/core/detections.sqlite` | Store موجود؛ جدول Evaluation هدف در همین فایل اضافه می‌شود |
| `data/core/alerts.sqlite` | داده قدیمی Alert؛ در بازطراحی حذف یا پاک نمی‌شود |
| `data/events/` | رویدادهای Collector |
| `data/reports/` | Manifest و گزارش ساخت/اجرای سرویس‌ها |

هیچ فایل خام، Queue، SQLite یا Baseline موجود بدون inventory، backup و migration سازگار حذف یا بازنویسی نمی‌شود.

## وضعیت مهاجرت

کد فعلی هنوز بخشی از معماری قدیمی را دارد؛ از جمله detectorهای متعدد، AlertStore، محاسبه نمایشی در Dashboard و فایل‌های Baseline با نام `baseline_current.*`. این موارد به معنی تکمیل معماری هدف نیستند. وضعیت واقعی هر اصلاح فقط وقتی تکمیل‌شده است که ریزتسک متناظر در [task-all.md](docs-new/task-all.md) انجام و در Runtime بازبینی شده باشد.

**قاعده نهایی:** هر تغییر باید یکی از هفت هدف PURPOSE را محقق کند یا مانع مشخصی از مسیر اجرای آن بردارد؛ در غیر این صورت خارج از Scope است.
