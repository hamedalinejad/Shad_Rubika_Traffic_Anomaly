# داشبورد سیستم مانیتورینگ هوشمند Grafana — Build و اجرا

این راهنما فقط فرمان‌های build و اجرای Dashboard را توضیح می‌دهد. مرجع رفتار نهایی Dashboard و API، سند [docs-new/task-all.md](../docs-new/task-all.md) است؛ به‌خصوص بخش‌های D0.1 تا D6.2.

## 1. Build روی ماشین توسعه

از ریشه مخزن:

~~~powershell
cd .\web-dashboard
npm ci
npm run build
Test-Path .\dist\index.html
~~~

فرمان آخر باید True برگرداند. در این فرایند تست خودکار جدید ساخته یا اجرا نمی‌شود؛ فقط bundle تولیدی Vite ساخته می‌شود.

Node.js/npm ابزار زمان build هستند. ماشین اجرای Dashboard به Node.js نیاز ندارد و فقط Python و خروجی web-dashboard/dist/ را لازم دارد.

## 2. انتقال Build به ماشین اجرا

از ریشه مخزن روی ماشین توسعه:

~~~powershell
$ProjectRoot = "C:\Path\To\Shad_Rubika_Traffic_Anomaly"
$WebDir = Join-Path $ProjectRoot "web-dashboard"
$ZipPath = Join-Path $env:TEMP "dashboard-dist.zip"
Compress-Archive -Path (Join-Path $WebDir "dist\*") -DestinationPath $ZipPath -Force
~~~

فقط فایل ZIP خروجی dist/ و در صورت تغییر، فایل‌های Python لازم از web-dashboard/ را منتقل کن. node_modules/، دیتابیس‌های عملیاتی SQLite و secrets را منتقل یا overwrite نکن.

روی ماشین اجرا، از ریشه پروژه:

~~~powershell
$ProjectRoot = "C:\Path\To\Shad_Rubika_Traffic_Anomaly"
$WebDir = Join-Path $ProjectRoot "web-dashboard"
$ZipPath = Join-Path $env:TEMP "dashboard-dist.zip"
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"

if (Test-Path (Join-Path $WebDir "dist")) {
    Rename-Item -Path (Join-Path $WebDir "dist") -NewName "dist_backup_$Stamp"
}
New-Item -ItemType Directory -Path (Join-Path $WebDir "dist") -Force
Expand-Archive -Path $ZipPath -DestinationPath (Join-Path $WebDir "dist") -Force
Test-Path (Join-Path $WebDir "dist\index.html")
~~~

نسخه قبلی dist_backup_* را تا زمان اطمینان از اجرای نسخه جدید نگه دار. دیتابیس، Baseline، فایل خام و Config را با این فرایند جایگزین نکن.

## 3. اجرای Dashboard

از ریشه مخزن:

~~~powershell
python run_dashboard.py
~~~

یا برای اجرای مستقیم:

~~~powershell
python .\web-dashboard\server.py
~~~

آدرس پیش‌فرض محلی:

http://127.0.0.1:8765/

برای تغییر پورت از launcher استفاده کن:

~~~powershell
python run_dashboard.py --port 8766
~~~

در اجرای عملیاتی، Collector و Core باید جداگانه و طبق ترتیب مستندات ریشه اجرا شده باشند. Dashboard جایگزین هیچ‌یک از آن‌ها نیست.

## 4. قرارداد Dashboard در معماری هدف

- فهرست سری‌ها فقط از `GET /api/series` دریافت می‌شود؛ Frontend هیچ فهرست یا تعداد ثابتی از سری‌ها ندارد.
- یک صفحه عمومی سری‌ها با `series_id` انتخاب‌شده کار می‌کند؛ افزودن سری جدید نباید نیازمند ساخت صفحه/کامپوننت اختصاصی باشد.

- Live points فقط از GET /api/points و با series_id دقیق خوانده می‌شوند.
- Evaluation فقط از GET /api/core/evaluations و Core Store خوانده می‌شود.
- Baseline فقط از GET /api/core/baselines و active pointer/Manifest معتبر نمایش داده می‌شود.
- Ruleها از GET/POST /api/core/config مدیریت می‌شوند؛ ذخیره باید revision-aware باشد.
- ساخت و rollback Baseline فقط از APIهای تعریف‌شده در D0.4.2 و Builder مشترک انجام می‌شود.
- صفحه عمومی سری‌ها نباید _live_detection، L1/L2/L3 محلی، consensus، P10/P90، baseline CSV fallback یا مسیر مستقل Alert داشته باشد.
- System Status فقط سلامت سرویس، Store، backlog و freshness را نشان می‌دهد؛ Alert/severity قدیمی معیار سلامت نیست.

**وضعیت مهاجرت:** کد فعلی هنوز بخشی از API و Dashboard قدیمی را دارد؛ از جمله مسیر /api/shad-rubika/dashboard و محاسبه نمایشی قدیمی. این‌ها قرارداد هدف نیستند و تا تکمیل D0.1 تا D6.2 باید مطابق ریزتسک‌ها جایگزین شوند. این راهنما ادعا نمی‌کند endpointهای هدف از قبل پیاده‌سازی شده‌اند.

## 5. مرز امنیت و شبکه

- Bind پیش‌فرض روی 127.0.0.1 باقی بماند.
- بدون تصمیم صریح، آن را به 0.0.0.0 تغییر نده.
- در Scope فعلی Login، RBAC یا سامانه کاربری جدید اضافه نمی‌شود؛ کنترل‌های موجود API و دسترسی منبع Grafana بی‌دلیل حذف نشوند.
- هیچ secret یا credential در Git یا bundle فرانت‌اند قرار نگیرد.
- فایل‌های SQLite از جمله -wal و -shm را هنگام اجرای سرویس حذف نکن.

## Typography آفلاین

UI در صورت وجود web-dashboard/public/fonts/InterVariable.woff2 از فونت محلی Inter Variable استفاده می‌کند؛ در نبود آن از فونت سیستم استفاده می‌شود و درخواست remote انجام نمی‌دهد. راهنمای فونت در [public/fonts/README.md](public/fonts/README.md) است. فایل‌های public/ هنگام npm run build به dist/ منتقل می‌شوند.
