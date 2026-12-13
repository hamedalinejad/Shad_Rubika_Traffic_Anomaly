# گزارش اصلاح HOTFIX6 — خطای Initial Backfill در Snapshot

## خطای ورودی

`SHAD_RUBIKA_SESSIONS: refusing to publish a snapshot before Initial Backfill is complete.`

این خطا از `create_graph_snapshot` صادر می‌شود. در نسخه قبلی، متن خطا مشخص نمی‌کرد که علت دقیق کدام است: فایل Metadata قابل خواندن نیست یا وضعیت `initial_collection.status` هنوز موفق نشده است. شرط ایمنی درست بود و نباید حذف می‌شد.

## تحلیل فنی

`create_graph_snapshot` ابتدا `read_graph_points` را اجرا می‌کرد؛ یعنی ممکن بود کل بازه تاریخی Hot/Cold خوانده و در حافظه ادغام شود، و تازه بعد از آن مشخص شود که Initial Backfill ناقص است. همچنین Baseline Worker برای هر گراف Snapshot را به ترتیب می‌ساخت؛ در نتیجه اگر Traffic آماده بود ولی Sessions ناقص بود، Snapshot ترافیک ممکن بود بی‌جهت نوشته شود.

## اصلاح

- یک preflight سبک و read-only به نام `read_initial_backfill_health` اضافه شد.
- این preflight فقط Metadata و جدول `collection_chunks` را می‌خواند.
- مرز chunkها از یک تابع مشترک محاسبه می‌شود.
- قبل از خواندن 100 روز داده، وضعیت initial و ledger بررسی می‌شود.
- قبل از ساخت اولین Snapshot، هر دو گراف با هم preflight می‌شوند.
- پیام خطا اکنون وضعیت Metadata، last collection status، تعداد chunkهای موفق/مورد انتظار، وضعیت‌های ledger، blocked/exhausted و آخرین خطاهای chunk را نشان می‌دهد.
- یک اسکریپت read-only برای تولید گزارش وضعیت اضافه شد.

## محدودیت مهم

از روی traceback به‌تنهایی نمی‌توان مشخص کرد Sessions به علت توقف Collector، خطای Grafana، chunkهای blocked، retry exhaustion، یا خرابی Metadata ناقص مانده است. برای تشخیص علت واقعی باید گزارش محلی SQLite تولید شود. این نسخه عمداً هیچ مسیر ناقصی را به‌عنوان موفق قبول نمی‌کند.

## آزمون‌ها

مجموعاً 71 تست مرتبط موفق شدند: 66 تست منبع/Collector/Ownership و 5 تست Formula build pipeline و startup. 8 تست انتشار Parquet در محیط اجرا به علت نصب نبودن `pyarrow`/`fastparquet` اجرا نشدند. Full integration با Grafana و دیتابیس عملیاتی کاربر در این محیط ممکن نبود.

## اجرای تشخیص در ویندوز

از ریشه پروژه:

```powershell
python diagnose_collector_v4_initial_backfill.py
```

خروجی شامل اطلاعات ledger و آخرین خطاهای chunk است؛ داده‌های خام و اطلاعات ورود Grafana را چاپ نمی‌کند.
