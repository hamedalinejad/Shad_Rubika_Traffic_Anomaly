# HOTFIX6 — اصلاح تشخیص Initial Backfill

## علت خطای گزارش‌شده

خطای `refusing to publish a snapshot before Initial Backfill is complete` یک محافظ صحت داده است. این خطا نباید با حذف شرط یا انتشار Snapshot ناقص رفع شود. شرط فعلی یعنی برای حداقل یکی از گراف‌ها، metadata قابل خواندن نبوده یا وضعیت Initial Backfill هنوز `success` / `success_with_quality_warnings` نشده است.

## تغییرات محدود

1. تابع read-only به نام `read_initial_backfill_health` اضافه شد. این تابع فقط `metadata.json` و ledger مربوط به chunkهای تاریخی را می‌خواند و کل Raw Data صدروزه را اسکن نمی‌کند.
2. مرزبندی مورد انتظار chunkهای Initial Backfill در یک تابع مشترک قرار گرفت تا گزارش readiness و Snapshot از یک قرارداد مرزی واحد استفاده کنند.
3. `create_graph_snapshot` قبل از بارگذاری کامل Hot/Cold history، readiness را بررسی می‌کند. در حالت ناقص، سریع و با جزئیات واقعی خطا می‌دهد.
4. Baseline Worker قبل از ساخت Snapshot هر دو گراف را بررسی می‌کند؛ اگر Sessions ناقص باشد، ابتدا Snapshot ترافیک را بی‌جهت تولید نمی‌کند.
5. خطای آماده‌نبودن اکنون status، تعداد chunkهای موفق/مورد انتظار، وضعیت‌های unresolved، blocked و retry-exhausted و نمونه آخرین خطاها را نشان می‌دهد.
6. خواندن Metadata با `utf-8-sig` انجام می‌شود تا فایل JSON دارای BOM نیز قابل خواندن باشد.
7. اسکریپت `diagnose_collector_v4_initial_backfill.py` برای تشخیص read-only وضعیت هر دو گراف اضافه شد.

## چیزهایی که عمداً تغییر نکردند

- هیچ شرطی برای پذیرش Baseline ناقص حذف نشده است.
- هیچ chunk ناقصی به‌صورت خودکار success اعلام نمی‌شود.
- هیچ داده SQLite، تاریخچه، checkpoint یا artifact حذف/بازنویسی نشده است.
- فرمول Formula V4، quantileها، باندها و revision الگوریتم تغییر نکرده‌اند.
- سقف retry و تنظیمات concurrency تغییر نکرده‌اند.

## آزمون‌ها

- `tests/test_baseline_v4_source.py`, `tests/test_collector_v4.py`, `tests/test_collector_ownership.py`: 66 passed.
- `tests/test_formula_v4_build_pipeline.py`, `tests/test_dashboard_startup.py`: 5 passed.
- Python compile برای فایل‌های تغییرکرده موفق.
- 8 تست از مجموعه `test_baseline_integrity.py` در محیط بررسی به علت نبود `pyarrow` و `fastparquet` اجرا نشدند؛ این شکست‌ها به وابستگی Parquet مربوط‌اند، نه assertionهای تغییرات HOTFIX6.

## اقدام عملیاتی

ابتدا Collector V4 باید وضعیت Initial Backfill را به success برساند. اگر blocked یا retry-exhausted گزارش شد، علت آخرین خطای chunk باید قبل از re-queue بررسی و رفع شود. سپس Baseline Builder اجرا شود.
