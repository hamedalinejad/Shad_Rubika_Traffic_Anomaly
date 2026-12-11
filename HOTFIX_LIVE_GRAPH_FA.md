# اصلاحیه بازگشت نمودار زنده Shad / Rubika

این بسته بر اساس آرشیو `Shad_Rubika_Traffic_Anomaly32-1.rar` ساخته شده است.

## تغییرات

1. داده خام Collector بلافاصله پس از پاسخ Source Dashboard در UI ثبت می‌شود؛ رسم Telemetry دیگر منتظر محاسبه Formula V4 نمی‌ماند.
2. درخواست سنگین Formula V4 از مسیر HTTP خارج شده و در یک worker پس‌زمینه اجرا می‌شود. پاسخ اولیه `202 / shadow_processing` است و UI وضعیت را Poll می‌کند.
3. خط Observed در نمودار Formula از نقاط خام Collector رسم می‌شود، مستقل از READY بودن مدل.
4. در پنل Live، Artifact تاریخی جایگزین Live V4 نمی‌شود. Preview مربوط به Revision قبلی نیز `STALE_CACHE` است و اجازه Alert ندارد.
5. وقتی باند ۹۵٪ یا S95 معتبر نیست، تصمیم به‌درستی `CALIBRATION UNAVAILABLE` نمایش داده می‌شود؛ `WITHIN 95% BAND` صادر نمی‌شود.
6. Crosshair در حالت نبود نقطه مدل، مقدار و timestamp واقعی Telemetry را دنبال می‌کند.
7. وضعیت Poll طوری جدا شده که تغییر وضعیت Pending باعث Restart یا بی‌اعتبار کردن درخواست در حال اجرا نشود.
8. برای Background API دو تست قراردادی افزوده شده است.

## وضعیت Build و اجرای فوری

به‌دلیل خطای DNS هنگام دریافت بسته‌های npm (`EAI_AGAIN`)، اجرای کامل Vite Build در این محیط ممکن نشد. برای اینکه همین بسته بتواند گراف را بدون انتظار برای Build مجدد نشان دهد، bundle فعلی `web-dashboard/dist/assets/index-Xdvmac-9.js` نیز با همان اصلاحات اصلی UI به‌صورت مستقیم Hotfix شده و `node --check` روی آن موفق بوده است. نام فایل asset و مسیر ارجاع آن در `index.html` حفظ شده است. پس از استخراج بسته، ابتدا با اجرای `python run_dashboard.py` و Hard Refresh مرورگر، نسخه اصلاح‌شده را آزمایش کنید.

برای Build رسمی و یکپارچه‌سازی مجدد سورس TypeScript و bundle، روی سیستمی که Node.js 22 و دسترسی به npm registry دارد، از ریشه پروژه اجرا کنید:

```powershell
cd web-dashboard
npm ci
npm run build
cd ..
python run_dashboard.py
```

`npm run build` علاوه بر TypeScript و Vite، اسکریپت `copy-server.cjs` را هم اجرا می‌کند و API پایتون را در dist همگام می‌سازد. پوشه `Other-Data` که در آرشیو ارسالی نبود، از چهار فایل منبع معتبر موجود در dist بازیابی شده تا مرحله بسته‌بندی Dashboard قابل اجرا باشد.

## نتیجه تست

- تست‌های Formula V3/V4 و Level: موفق.
- تست‌های جدید Background API: موفق.
- بقیه تست‌ها بدون `test_baseline_integrity.py`: `69 passed` و `4 subtests passed`.
- کل تست‌ها: `75 passed` و `4 subtests passed`؛ 8 تست `test_baseline_integrity.py` فقط به‌دلیل نصب نبودن `pyarrow` یا `fastparquet` در محیط اجرا نشده‌اند.
- Syntax بررسی دو فایل TSX: موفق.
- Syntax bundle جاوااسکریپت اصلاح‌شده با Node: موفق.
- Production Vite build کامل: به‌دلیل خطای DNS در npm registry انجام نشد؛ برای انتشار رسمی، فرمان Build بالا را اجرا کنید.

## مرز این اصلاحیه

محاسبه سنگین کامل در Background انجام می‌شود تا HTTP و نمایش Telemetry قفل نشوند؛ الگوریتم هنوز به محاسبه افزایشی نقطه‌به‌نقطه تبدیل نشده است. این اصلاحیه فرمول، آستانه‌ها، پروفایل Level یا رفتار Core/Collector را تغییر نمی‌دهد و به‌تنهایی تأیید آمادگی عملیاتی Formula V4 محسوب نمی‌شود.
