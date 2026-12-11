# اصلاح قطعی گیرکردن داشبورد و Recovery — نسخه 32-5 HOTFIX2

این اصلاحیه فقط خطاهای مسیر Initial Backfill، دفترچه Chunk و راه‌اندازی داشبورد را برطرف می‌کند. Queryهای اصلی Shad Traffic و Shad Sessions، داده‌های خام SQLite، الگوریتم تشخیص علت رخداد و قوانین هشدار/Core تغییر نکرده‌اند.

## علت اصلی پیدا‌شده

در `collector_v4/storage.py` دو ممیزی پوشش، مقدار `slot_index` را که یک شماره ترتیبی است با `first_slot` و `last_slot` که زمان Unix برحسب میلی‌ثانیه هستند مقایسه می‌کردند. این دو مقدار هم‌واحد نبودند؛ بنابراین ممیزی می‌توانست نقاط موجود در SQLite را صفر مشاهده کند و Chunkهای تاریخی را به‌اشتباه `partial` ثبت کند.

نتیجه زنجیره‌ای این خطا:

1. Chunkهای دارای داده کافی نیز `partial` می‌ماندند.
2. Collector همان بازه‌ها را بارها وارد Recovery می‌کرد.
3. `initial_collection.status` به `partial_history` باقی می‌ماند.
4. Startup Gate داشبورد در حلقه انتظار می‌ماند و پورت HTTP را اصلاً باز نمی‌کرد.

## اصلاحات انجام‌شده

1. **اصلاح واحد محاسبه پوشش:** `audit_range_coverage` و `audit_initial_ranges_coverage` اکنون شماره Slot را با شماره Slot مقایسه می‌کنند، نه با Unix milliseconds.
2. **ترمیم Ledger قدیمی:** اگر Chunk قدیمی قبلاً `success` بوده ولی پرچم `historical_backfill` آن ثبت نشده، ممیزی واقعی SQLite آن را با حفظ داده‌ها به‌درستی به تاریخچه اولیه منتسب می‌کند.
3. **هماهنگی با سیاست ۹۸٪:** Chunk تاریخی با پوشش حداقل `minimum_initial_history_coverage_ratio` موفق محسوب می‌شود؛ وجود چند Slot گمشده زیر این آستانه دیگر باعث Retry بی‌پایان نمی‌شود و به‌صورت Quality Warning باقی می‌ماند. Chunk پایین‌تر از آستانه همچنان برای Recovery نگه داشته می‌شود.
4. **اولویت Recovery تاریخچه:** تا وقتی Initial Backfill در حال تکمیل است، صف Recovery فقط Chunkهای تاریخی را برمی‌دارد. Chunkهای Incremental دیگر تاریخچه ۱۰۰روزه را گرسنه نگه نمی‌دارند.
5. **تکمیل مستقل Initial Backfill:** موفقیت تاریخچه فقط با Chunkهای مورد انتظار تاریخی سنجیده می‌شود. خطای یک Chunk مربوط به Live/Incremental دیگر وضعیت تاریخچه کامل را به `partial_history` برنمی‌گرداند.
6. **تعداد واقعی صف:** مقدار `pending_recovery` دیگر به ۱۰۰ ردیف محدود و به‌عنوان تعداد کل گزارش نمی‌شود؛ تعداد واقعی صف و صف تاریخی جدا گزارش می‌شوند.
7. **آمادگی مدل:** `baseline_source.py` و `baseline_worker.py` فقط Chunkهای unresolved مربوط به Initial Backfill را برای پذیرش تاریخچه بررسی می‌کنند؛ Chunkهای Incremental مستقل‌اند.
8. **راه‌اندازی غیرمسدودکننده داشبورد:** وب‌سرور دیگر تا پایان Backfill یا آماده‌سازی Checkpoint در حلقه بی‌پایان نمی‌ماند. داشبورد فوراً در حالت `DEGRADED` قابل دسترسی می‌شود؛ Baseline تا عبور از کنترل‌های واقعی، READY اعلام نمی‌شود. آماده‌سازی دو Checkpoint پس از تکمیل تاریخچه در پس‌زمینه انجام می‌شود.

## فایل‌های تغییرکرده

- `run_dashboard.py`
- `collector_v4/collector.py`
- `collector_v4/storage.py`
- `collector_v4/baseline_source.py`
- `src/baseline_worker.py`
- `tests/test_collector_v4.py`

## آزمون‌های اجراشده

- Python compile برای تمام فایل‌های تغییریافته: موفق.
- Collector V4: 47 تست موفق.
- Formula V4 Build Pipeline: 4 تست موفق.
- Formula V4 Checkpoint/Incremental منتخب: 6 تست موفق.
- تست Smoke راه‌اندازی داشبورد در حالت `partial_history`: موفق؛ Listener بدون انتظار برای تکمیل تاریخچه قابل راه‌اندازی است.
- تست مستقیم ممیزی: پنج نقطه ذخیره‌شده قبلاً به‌اشتباه صفر مشاهده می‌شدند؛ پس از اصلاح، هر پنج نقطه درست شمرده شدند.

کل مجموعه Incremental طولانی است؛ فقط تست‌های Checkpoint منتخب در این نوبت اجرا شدند. این بسته روی دیتابیس زنده کاربر اجرا نشده است.

## اعمال امن

1. تمام پنجره‌های Collector، Core و Dashboard را ببندید.
2. از کل پروژه، به‌خصوص `data/` و `config/`، پشتیبان بگیرید.
3. ZIP اصلاح‌شده را روی ریشه پروژه Extract و فایل‌های کد را جایگزین کنید.
4. فایل‌های شخصی `config/secrets.json` و تمام SQLiteها، Baselineها و Checkpointهای موجود را نگه دارید؛ چیزی را حذف یا پاک‌سازی نکنید.
5. `launch_all.bat` را اجرا کنید.

در اولین چرخه Collector، Ledger تاریخی با داده واقعی Hot/Cold ممیزی و در صورت داشتن پوشش کافی اصلاح می‌شود. هیچ داده خامی حذف یا بازنویسی نمی‌شود. اگر پوشش واقعی یک Chunk کمتر از ۹۸٪ باشد، آن Chunk همچنان در صف Recovery می‌ماند؛ بااین‌حال وب‌داشبورد در حالت DEGRADED قابل دسترسی خواهد بود.
