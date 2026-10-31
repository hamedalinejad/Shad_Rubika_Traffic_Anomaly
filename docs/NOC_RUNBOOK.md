# NOC Runbook — استفاده محلی

این راهنما برای اپراتور/کارشناس NOC روی همان ماشین یا شبکه داخلی است.

## ۱. سرویس‌هایی که باید بالا باشند

1. **Collector loop** — داده از Grafana  
2. **Core loop** — تشخیص و آلارم  
3. **Dashboard** — مشاهده (اختیاری ولی توصیه‌شده)

اگر Collector بایستد، Core فقط روی نقاط قدیمی/نبودن داده (MISSING) حساس می‌شود.  
اگر Core بایستد، داده جمع می‌شود ولی آلارم جدید ساخته نمی‌شود.

## ۲. چک سلامت سریع

| چک | چطور |
|----|------|
| Collector زنده است؟ | در CLI باید cycle جدید ببینید؛ در داشبورد منوی Collector |
| نقطه جدید می‌آید؟ | `lag` نزدیک expected (~۵ دقیقه برای بعضی پنل‌ها) و وضعیت NEW نه فقط DUP پشت‌سرهم طولانی |
| Core زنده است؟ | CLI Core هر poll یک خط وضعیت؛ آلارم OPEN در داشبورد |
| داشبورد API | مرورگر روی host/port؛ اگر HTML به‌جای JSON آمد، `server.py` درست سرو نمی‌شود |

دستورات مفید:

```text
bin\python\python.exe run_core.py status
bin\python\python.exe run_core.py health
bin\python\python.exe run_collector.py status
```

## ۳. معنی آلارم‌ها (خلاصه)

| نوع | معنی عملی |
|-----|-----------|
| **point_change HIGH/LOW** | نسبت به نقطهٔ قبلی همان سری جهش/افت |
| **MISSING** | نقطهٔ تازه در بازهٔ مجاز (با احتساب lag منبع) نرسیده |
| **Baseline HIGH/LOW** | نسبت به میانهٔ تاریخی همان weekday+slot |
| **HARD / Drift** | فقط اگر در config فعال باشد |

آلارم رسمی = ردیف‌های **Core Alerts**.  
برآورد روی نمودار SHAD به‌تنهایی تیکت/اقدام قطعی نیست.

## ۴. کار با آلارم در داشبورد

- **TP** — درست بوده  
- **FP** — اشتباه؛ با یادداشت. به‌طور پیش‌فرض آلارم Resolve می‌شود (مگر `NORESOLVE` در متن)  
- **Resolve** — بستن دستی بدون برچسب بازخورد  

بعد از FPهای زیاد روی یک سری: از **Core Config** آستانه را شل‌تر کنید یا از CLI:

```text
bin\python\python.exe run_core.py tune-feedback --dry-run
```

## ۵. تغییر Threshold

1. داشبورد → **Core Config** (یا ویرایش `config/core.json`)  
2. Save  
3. صبر برای hot-reload Core (چند ثانیه تا یک poll)  

سری‌های پرنوسان (۱۰۰٪+ نرمال): `ops_monitor.series_overrides` یا detectors همان سری را جداگانه بازتر کنید.

## ۶. Baseline دستی (هفتگی / بعد از تغییر الگو)

```text
bin\python\python.exe main.py
```

مسیر پیشنهادی: Prepare Historical → Detect/Fix time در صورت نیاز → Validate → Build Baseline  
خروجی هر پنل جدا در `data/baseline/<folder>/`.

اگر gap را fill کرده‌اید و می‌خواهید baseline «تمیز» باشد، ترجیحاً از بازه‌ای استفاده کنید که fill سنگین نداشته یا fill را در آن پنل محدود کنید.

## ۷. Webhook (اختیاری)

در `config/core.json` → `notify.webhook`:

- `enabled`, `url`, `min_severity`  

تست:

```text
bin\python\python.exe run_core.py webhook-test
```

شکست webhook آلارم را برنمی‌گرداند.

## ۸. نگهداری سبک

```text
bin\python\python.exe run_core.py maintenance
bin\python\python.exe run_core.py maintenance --write
```

پیش‌فرض: لاگ notify/shadow قدیمی پاک می‌شود؛ feedback و detections تا وقتی `keep_days=0` باشد حذف نمی‌شوند.

## ۹. خرابی‌های رایج

| علامت | کار |
|-------|-----|
| فقط DUP و lag بالا | Grafana دیر شده یا schedule جمع‌آوری جابه‌جا است |
| همه MISSING | Collector یا Grafana از دسترس خارج؛ یا ساعت/lag غلط |
| پورت داشبورد اشغال | `--port` دیگر یا بستن پروسه قبلی |
| Config ذخیره شد ولی اثر نکرد | Core در حال اجرا است؟ فایل JSON معتبر است؟ |
| آلارم SHAD با Core یکی نیست | به Core Alerts اعتماد کنید |

## ۱۰. آنچه این سیستم عمداً نیست

- جایگزین Grafana کامل  
- سامانه تیکت  
- مدل ML که خودش هفتگی train شود (فعلاً baseline آماری دستی)  


## Baseline خودکار (منوی گزینه 11)

```text
bin\python\python.exe main.py
# انتخاب 11 — Automatic Baseline Creator
```

رفتار:
1. دانلود تاریخچه پنل‌های فعال از Grafana (از `config/baseline_creator.json` → start)
2. آماده‌سازی / اصلاح گرید ۲ دقیقه‌ای
3. پر کردن فقط gapهای ۱–۲ نقطه‌ای (قابل تنظیم)
4. ساخت baseline روی پنجرهٔ N روزه (پیش‌فرض ۱۲۰)
5. **نقاط interpolated در آمار baseline حساب نمی‌شوند**

تنظیمات: `config/baseline_creator.json`  
گزارش اجرا: `data/reports/baseline_creator/latest.json`  
قفل همزمان: `data/runtime/baseline_creator.lock` (اگر process مرده باشد قفل کهنه پاک می‌شود)
