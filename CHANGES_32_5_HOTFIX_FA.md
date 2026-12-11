# فهرست تغییرات اصلاحیه 32-5

## فایل‌های تغییرکرده
- `run_dashboard.py` — آماده‌سازی دو منحنی بصری Formula V4 پیش از شروع Listener داشبورد.
- `src/baseline_worker.py` — آماده‌سازی Checkpoint بصری مستقل از پذیرش Replay هشدارها؛ گزارش جداگانه Visual Ready.
- `web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py` — ارتقای Checkpoint به Schema 5 و پشتیبانی امن از JSON فشرده در نبود PyArrow.
- `web-dashboard/dist/dashboard_api/web_dashboard_live_formula_v3.py` — همگام‌سازی نسخه Backend داخل پوشه Dist با نسخه اصلی.
- `web-dashboard/src/SourceDashboardPage.tsx` — نمایش Expected متناهی حتی پیش از READY، تطبیق کل پنجره پس از تغییر Revision، و نشان دادن Feed کهنه.
- `web-dashboard/src/FormulaV3AnalysisChart.tsx` — نمایش Level اعمال‌شده واقعی به‌جای Level ذخیره‌شده/منقضی.
- `web-dashboard/src/BaselineStudioPage.tsx` — نمایش صحیح آماده‌سازی بصری و وضعیت مستقل Replay.
- `web-dashboard/dist/assets/index-XMfEJihT.js` — همگام‌سازی Bundle اجرایی با تغییرات Frontend.
- `tests/test_formula_v4_build_pipeline.py` و `tests/test_formula_v4_incremental.py` — اصلاح Regression Test و افزودن تست Visual Readiness.
- `HOTFIX_LIVE_GRAPH_FA.md` — راهنمای اصلاح و اعمال امن.

## محدودیت تأیید
در آرشیو 32-5 دیتابیس واقعی Collector V4 و لاگ اجرای زنده وجود نداشت. تست‌های خودکار و صحت ساختار کد اجرا شده‌اند، اما تأیید نهایی رفتار روی SQLite عملیاتی باید بعد از نصب روی سیستم شما انجام شود.
