# تغییرات نسخه 32-5 HOTFIX2

- رفع مقایسه اشتباه ordinal slot index با epoch milliseconds در ممیزی پوشش SQLite.
- اصلاح مهاجرت provenance برای Chunkهای تاریخی قدیمی.
- هماهنگ‌کردن پذیرش Chunk تاریخی با حداقل پوشش ۹۸٪.
- جداسازی صف Recovery تاریخی از Chunkهای Incremental.
- تکمیل Initial Backfill بر اساس Chunkهای تاریخی مورد انتظار، نه کل دفترچه Chunk.
- گزارش تعداد واقعی pending و unresolved تاریخی.
- اصلاح کنترل پذیرش Baseline در `baseline_source.py` و `baseline_worker.py`.
- حذف حلقه مسدودکننده Startup Gate؛ داشبورد در حالت DEGRADED فوراً بالا می‌آید و آماده‌سازی Checkpoint در پس‌زمینه انجام می‌شود.
- افزودن Regression Test برای ممیزی پوشش، provenance تاریخی، صف Recovery و ارتقای وضعیت Initial Backfill.

هیچ تغییری در Queryهای اصلی، داده‌های خام، مدل تشخیص علت رخداد، هشدارها یا Core انجام نشده است.
