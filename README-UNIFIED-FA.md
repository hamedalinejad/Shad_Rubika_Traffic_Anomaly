# TrafficWatch 1.2.3 — ادغام نسخه 1.0.6 و 1.2.0
از ریشه پروژه: `python -m pip install -r requirements.txt` سپس `launch_all.bat`.
داشبورد React: http://127.0.0.1:8765/ — منوی Shad Rubika V4.
اجرای فقط داشبورد: `run_dashboard.bat`. نیازی به Node روی سرور نیست.
فایل dist اصلی با تغییر مستقیم bundle فعال و نام جدید cache-safe به‌روزرسانی شده؛ npm build جدید انجام نشده است. سورس App.tsx نیز تغییر کرده است. صفحه V4 داخل iframe هم‌مبدأ است، نه بازنویسی کامل React.
موتور V4 و API در همان سرور Python اجرا می‌شوند. تنظیمات جدید config/baseline_v4.json و تنظیمات قدیمی config/baseline.json جدا هستند. منطق خواندن قدیمی برای سازگاری نگه داشته شده است. API جدید /api/v4/status و /api/v4/monitor است. برای اجرای دستی ساخت baseline: build_baseline.bat.
قبل از جایگزینی از data و config نسخه عملیاتی بکاپ بگیرید؛ secrets.json در بسته نیست و باید تنظیمات محرمانه خود را منتقل کنید. سرویس قدیمی را قبل از اجرا متوقف کنید. اتصال واقعی Grafana، اجرای Windows، مرورگر و حالت remote token تست نشده‌اند. حالت پیش‌فرض localhost است؛ در حالت token، رابط V4 فعلاً توکن Bearer را ارسال نمی‌کند و نیازمند تنظیمات اضافی است.
تست‌ها: 47 تست V4 موفق؛ مجموعه کامل 103 موفق و 8 ناموفق به علت نبود pyarrow (وابستگی در requirements موجود است). HTTP صفحه React، فایل JS فعال، صفحه V4 و دو API جدید بررسی شدند. سلامت API قدیمی بدون دیتابیس عملیاتی قابل تأیید نیست.
