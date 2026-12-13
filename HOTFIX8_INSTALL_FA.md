# راهنمای نصب HOTFIX8

1. ابتدا از کل پروژه و پوشه `data` نسخه پشتیبان تهیه کنید.
2. همه پردازش‌های فعلی Collector V4 را متوقف کنید؛ فقط یک Loop باید پس از نصب اجرا شود.
3. از بسته HOTFIX8 این چهار فایل را با مسیر اصلی جایگزین کنید:
   - `collector_v4/storage.py`
   - `collector_v4/baseline_source.py`
   - `src/baseline_worker.py`
   - `web-dashboard/dashboard_api/baseline_builder.py`
4. Dashboard API را Restart کنید.
5. Collector V4 را طبق روال فعلی فقط یک‌بار اجرا کنید.
6. نیازی به `npm run build` نیست؛ فایل Frontend تغییر نکرده است.
7. دیتابیس‌ها، Metadata، Raw Data و Checkpointها را حذف نکنید.
8. برای Chunkهای `partial` و خطاهای موقت، Retry خودکار با Backoff انجام می‌شود؛ `--retry-exhausted` لازم نیست.
9. پس از اینکه Coverage پنجره Rolling صدروزه هر دو گراف به ۹۸٪ رسید، Baseline Studio را دوباره اجرا کنید.

نکته: اگر Queryهای Grafana برای بازه‌ای واقعاً هیچ داده‌ای برنگردانند، Collector نمی‌تواند داده منقضی‌شده را بسازد. در آن حالت اسکریپت `diagnose_collector_v4_source_gaps.py` را اجرا کنید تا وضعیت Grafana و SQLite مقایسه شود.
