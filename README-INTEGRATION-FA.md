# TrafficWatch 1.2.2 Unified

1. `python -m pip install -r requirements-react.txt`
2. اطلاعات Grafana را طبق README-FA.md در config/secrets.json قرار دهید.
3. `launch_all.bat` برای Collector جدید و داشبورد واحد، یا `run_dashboard.bat` برای فقط داشبورد.
4. http://127.0.0.1:8765 — گزینه Shad Rubika V4 در منوی React.

`run_react_dashboard.bat` نیز همین داشبورد را اجرا می‌کند؛ همزمان دو فایل اجرا نکنید.
V4 در iframe هم‌مبدأ و داخل صفحه React نمایش داده می‌شود. موتور V4 یک فرایند داخلی با پورت تصادفی loopback و توکن تصادفی است؛ کاربر فقط یک پورت دارد. API جدید /api/v4/status و /api/v4/monitor است.
سورس React و فایل‌های public/v4 و dist در legacy-react/web-dashboard قرار دارند. بیلد موجود به صورت مستقیم اصلاح شده، npm build کامل اجرا نشده است.
داده‌ها و سرویس‌های قدیمی همچنان مستقل هستند؛ برای صفحات قدیمی باید Collector/Core قدیمی و تنظیمات آنها موجود باشند. برای اجرای آنها از اسکریپت‌های legacy-react/scripts استفاده کنید، نه launch_all.bat قدیمی که وب جدا باز می‌کند.
برای دسترسی شبکه، DASHBOARD_API_TOKEN حداقل 32 کاراکتر و DASHBOARD_ALLOWED_ORIGINS با آدرس HTTPS دقیق تنظیم شود؛ از TLS reverse proxy استفاده کنید. نام کاربری monitor و رمز همان توکن است.
تست HTTP محلی: صفحه اصلی، صفحه V4، فایل JS، status و monitor موفق؛ health قدیمی بدون داده/سرویس قدیمی 503. اتصال واقعی Grafana و تست مرورگر/Windows انجام نشده است.
