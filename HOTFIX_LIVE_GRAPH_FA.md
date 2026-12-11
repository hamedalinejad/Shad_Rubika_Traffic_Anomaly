# اصلاحیه امن نمودارهای Live و Baseline شاد / روبیکا — نسخه 32-5

این اصلاحیه فقط روی دو سری `SHAD_RUBIKA_TRAFFIC` و `SHAD_RUBIKA_SESSIONS` متمرکز است. منطق تشخیص علت رخداد، هشدارها، قوانین Core و Queryهای Collector تغییر داده نشده‌اند.

## تغییرات اصلی

1. **آماده‌سازی پیش از باز شدن داشبورد:** پس از تأیید Backfill تاریخی Collector V4، هر دو منحنی Formula V4 از تاریخچه SQLite محاسبه و Checkpoint/Cache آن‌ها ذخیره می‌شود. تا زمانی که هر دو منحنی دارای `Base` و `Expected` کامل در پنجره قابل‌مشاهده نباشند، سرور داشبورد شروع به گوش‌دادن نمی‌کند.
2. **آمادگی بصری از آمادگی هشدار جدا شد:** آماده بودن منحنی تاریخی به `READY` بودن Calibration یا Feed وابسته نیست. اگر `Base` و `Expected` معتبر باشند، گراف قابل نمایش است؛ وضعیت تازگی داده و آمادگی Calibration جداگانه گزارش می‌شوند.
3. **Baseline Studio پس از Replay ناموفق متوقف نمی‌شود:** اگر Replay پروفایل جدید را تأیید نکند، پروفایل قبلی دست‌نخورده باقی می‌ماند؛ اما آماده‌سازی دو منحنی بصری و Checkpoint ادامه پیدا می‌کند. Replay تأییدنشده به‌عنوان Warning ثبت می‌شود، نه خطای مانع نمایش گراف.
4. **نمایش منحنی Expected در گراف اصلی:** نقاط دارای مقدار متناهی `Expected` حتی اگر هنوز وضعیت تصمیم‌گیری آن‌ها `READY` نشده باشد، در Overlay تاریخی نمایش داده می‌شوند. نقاط نامعتبر یا فاقد مقدار همچنان حذف/پر نمی‌شوند.
5. **هم‌نسخه ماندن کل پنجره:** با تغییر Revision داده Collector، تمام Timestampهای پنجره قابل‌مشاهده دوباره از Checkpoint جاری درخواست می‌شوند تا گراف از نقاط محاسبه‌شده با دو Revision متفاوت تشکیل نشود. این کار به معنی Full Replay نیست؛ موتور از Checkpoint استفاده می‌کند و در صورت Append عادی فقط نقاط جدید را محاسبه می‌کند.
6. **نمایش Feed کهنه:** اگر در پنجره به‌روزرسانی داده جدیدی نرسد و آخرین مشاهده بیش از ۷ دقیقه قدیمی باشد، وضعیت سری از `ready` به `stale` تغییر می‌کند؛ مقدار قبلی حذف نمی‌شود.
7. **Checkpoint بدون وابستگی اجباری به PyArrow:** فرمت Checkpoint به Schema 5 ارتقا یافت. در صورت نبودن `pyarrow/fastparquet`، ذخیره‌سازی با JSON فشرده‌شده و شناسه فرمت انجام می‌شود. Checkpointهای قدیمی حذف نمی‌شوند؛ فقط به‌علت تفاوت Schema دوباره ساخته می‌شوند.
8. **اصلاح برچسب‌ها:** عنوان‌های قابل‌مشاهده از Formula V3 به Formula V4 اصلاح شدند و متن Refresh با چرخه واقعی ۲ دقیقه‌ای هماهنگ شد.
9. **نمایش Level واقعی:** جزئیات نمودار اکنون `level_applied` را نمایش می‌دهد، نه Level ذخیره‌شده‌ای که ممکن است به‌دلیل کهنگی روی Expected اعمال نشده باشد. این کار اختلاف ظاهری بین مقدار Level و Expected را رفع می‌کند.

## فایل‌های اصلی تغییرکرده

- `run_dashboard.py`
- `src/baseline_worker.py`
- `web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py`
- `web-dashboard/src/SourceDashboardPage.tsx`
- `web-dashboard/src/BaselineStudioPage.tsx`
- `web-dashboard/dist/assets/index-XMfEJihT.js`
- `tests/test_formula_v4_build_pipeline.py`
- `tests/test_formula_v4_incremental.py`

## اعتبارسنجی انجام‌شده

- Python compile: موفق.
- JavaScript bundle syntax (`node --check`): موفق.
- TypeScript/TSX syntax transpile برای دو فایل تغییریافته: موفق.
- تست‌های Incremental/Checkpoint: ۱۱ موفق.
- تست‌های Build Pipeline: ۴ موفق.
- تست‌های Background API: ۲ موفق.
- تست‌های Shadow Job Status: ۳ موفق.
- تست‌های Collector V4 Baseline Source: ۳ موفق.

دو Subtest در `tests/test_formula_v4_replay.py` همچنان در آزمون Warning مربوط به Spike مثبت/منفی ناموفق‌اند. این مورد مربوط به منطق هشدار و استمرار رخداد است و عمداً در این اصلاحیه تغییر داده نشده، چون محدوده فعلی فقط نمایش صحیح Live در برابر Baseline است.

## روش اعمال امن

1. همه سرویس‌های TrafficWatch را متوقف کنید.
2. از کل پوشه پروژه و به‌خصوص `data/` و `config/` یک نسخه پشتیبان بگیرید.
3. ZIP اصلاح‌شده را روی ریشه پروژه استخراج و فایل‌های کد را جایگزین کنید.
4. فایل شخصی `config/secrets.json` را حفظ کنید؛ این فایل عمداً در ZIP قرار نگرفته است.
5. `data/`، SQLiteهای Collector، Snapshotها و Baselineهای قبلی را حذف نکنید.
6. `launch_all.bat` را اجرا کنید. ابتدا Collector باید Backfill را تأیید کند؛ سپس دو منحنی Formula V4 آماده و ذخیره می‌شوند؛ بعد Dashboard شروع می‌شود.

در اولین اجرا پس از این اصلاحیه، Checkpoint مشتق‌شده با Schema جدید یک بار بازسازی می‌شود. داده خام Collector و فایل‌های Baseline تاریخی حذف یا بازنویسی نمی‌شوند.
