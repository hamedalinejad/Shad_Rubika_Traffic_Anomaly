# راهنمای نصب HOTFIX9

## قبل از نصب
- از کل پروژه و پوشه `data` نسخه پشتیبان بگیرید.
- هیچ دیتابیس، Metadata، Raw Data یا Checkpoint را حذف نکنید.
- Dashboard API را متوقف کنید تا فایل‌های Python و Frontend بدون تداخل جایگزین شوند.
- اگر Worker قدیمی هنوز واقعاً Active است، از Baseline Studio گزینه Request stop را بزنید و تا توقف آن صبر کنید.

## فایل‌های جایگزین
این پنج فایل را از بسته HOTFIX9 با مسیر اصلی جایگزین کنید:

1. `src/baseline_worker.py`
2. `web-dashboard/dashboard_api/baseline_builder.py`
3. `web-dashboard/src/SourceDashboardPage.tsx`
4. `web-dashboard/src/BaselineStudioPage.tsx`
5. `web-dashboard/src/App.css`

## Build و راه‌اندازی
در PowerShell:

```powershell
cd web-dashboard
npm ci
npm run build
```

سپس Dashboard API را دوباره اجرا کنید.

Collector V4 را اگر در حال کار صحیح است روشن نگه دارید. نمونه دوم از Collector Loop اجرا نکنید.

## شروع مجدد Baseline
Run قبلی که در نسخه V8 با `waiting_for_initial_backfill` خاتمه یافته، دیگر Worker فعالی ندارد. بعد از نصب V9:
1. وارد Baseline Studio شوید.
2. منبع Collector V4 و هر دو سری Traffic و Sessions را انتخاب کنید.
3. یک بار Start Baseline build را بزنید.

اگر تاریخچه هنوز ناقص باشد، Run جدید فعال می‌ماند، هر ۳۰ ثانیه وضعیت را به‌روز می‌کند و پس از رسیدن هر دو گراف به حداقل ۹۸٪، Snapshot و Replay را خودکار شروع می‌کند. لازم نیست دوباره Start بزنید.

## اگر هنوز Waiting بود
در کارت Collector V4 source readiness این موارد را بررسی کنید:
- Coverage و Missing Slots
- Retry Due / Backoff
- Blocked
- Collector activity
- Next action و Next check

اگر وضعیت `source_gap_unqueued` یا خطای منبع دیده شد، در ریشه پروژه اجرا کنید:

```powershell
python diagnose_collector_v4_source_gaps.py
```

این اسکریپت فقط خواندنی است و داده‌ای را تغییر نمی‌دهد. اگر Grafana/Zabbix واقعاً داده تاریخی را در اختیار نداشته باشد، کد نمی‌تواند آن داده را بازسازی کند. در این حالت باید Retention یا Backup منبع بررسی شود.

## نکته صحت
حداقل Coverage برابر ۹۸٪ و پنجره تاریخی ۱۰۰روزه حفظ شده‌اند. هیچ Baseline ناقصی منتشر نمی‌شود و هیچ فرمول یا باندی برای رفع ظاهری Waiting تغییر نکرده است.
