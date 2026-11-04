# تشخیص Runtime — ۲۰۲۶-۱۱-۰۴

لاگ واقعی Collector/Core روی ماشین عملیاتی بررسی شد.

---

## خلاصه یک‌خطی

| مشکل | علت اصلی |
|------|----------|
| `new=0` و وضعیت‌های گمراه‌کننده | timestampهای واقعی Grafana خارج Grid تاریخی Baseline هستند؛ نسخهٔ قبلی آن‌ها را پیش از Bus حذف می‌کرد |
| `BUDGET SKIP` | بودجه ۱۱۰ثانیه + ۳۰ پنل + تا ۴ retry تازگی × ۱۵ثانیه تمام می‌شود |
| Core `fetched=0` | در آن لحظه هیچ ردیف `processed=0` برای Core پیدا نشده؛ این به‌تنهایی ثابت نمی‌کند Bus خالی است، چون ردیف‌های قبلی ممکن است processed شده باشند |
| `too many values to unpack (expected 3)` | `active_signature()` چهارتایی برمی‌گرداند؛ Worker بازیابی و serialize به `list(item)` اصلاح شد |
| `apply_collector_v37_patch.py` | مقادیر v3.7 اکنون در `config/collector.json` قرار دارند؛ اسکریپت جداگانه حذف شد |

---

## ۱) Collector — چرا `new=0`؟

### ۱.۱ داده واقعی منبع off-grid است

نمونه از لاگ شما (Asia/Tehran):

| سری | زمان نمایش‌داده‌شده | on-grid؟ |
|-----|---------------------|----------|
| SHAD_RUBIKA_TRAFFIC | 21:51:**10**, 21:53:**10**, 21:57:**10** | خیر (ثانیه ۱۰) |
| SHAD_RUBIKA_SESSIONS | 21:51:**38** | خیر |
| MCI_TDC_EDGE_* | 21:52:**43** | خیر |
| raw `ts=1793816624000` | 21:53:**44** | خیر (`rem=44000` ms) |

قرارداد پروژه می‌گوید فقط:

`timestamp_ms % 120000 == 60000`  →  `:01:00`, `:03:00`, …

نسخهٔ قبلی `collector/runner.py` نقطهٔ off-grid را پیش از Bus حذف می‌کرد. History Collector مسیر مستقلی دارد و CSV می‌سازد؛ به‌خودی‌خود Bus، Core یا LIVE Ruleها را آزمایش نمی‌کند.

**اصلاح جدید روی main:** Collector timestamp دقیق منبع را ذخیره می‌کند و `grid_status` را ثبت می‌کند. Core timestamp معتبر off-grid را می‌پذیرد، LIVE Ruleها را اجرا می‌کند و فقط Rule مبتنی بر slot در Baseline را SKIPPED می‌کند.

**این تعارض قرارداد Grid با واقعیت منبع است — نه «خراب بودن Grafana».**

### ۱.۲ باگ رفتار: off-grid = «duplicate» و retry بیهوده (اصلاح شد)

پیش از اصلاح، off-grid با `inserted=False` به‌اشتباه duplicate فرض می‌شد، retry بیهوده می‌خورد و بودجه چرخه را مصرف می‌کرد.

**اصلاح روی `main`:** off-grid دیگر retry بیهوده نمی‌شود یا duplicate streak را افزایش نمی‌دهد؛ اکنون به‌عنوان raw point با `grid_status=off_grid` ذخیره می‌شود و Core آن را به LIVE می‌فرستد.

### ۱.۳ سری‌های مرده

`SHAD_RUBIKA_TRAFFIC_IN` / `OUT`:

- آخرین نقطه **۲۰۲۶-۰۸-۰۶**
- lag ≈ **۱۲۹۶۰۰ دقیقه**

این دو سری در لاگ فعلی آخرین نمونه‌شان ۲۰۲۶-۰۸-۰۶ است و نامزد غیرفعال‌سازی‌اند؛ اما چون در Registry فعال‌اند و query مشخص دارند، تا تأیید وضعیت itemها در Zabbix و نیاز عملیاتی، خودکار disable نمی‌شوند.

### ۱.۴ بودجه چرخه

با ۳۰ سری، `max_workers≈6`، `freshness_retry_count=4`، delay≈۱۵s:

زمان بدترین حالت >> ۱۱۰s → `BUDGET SKIP` طبیعی است.

---

## ۲) Core — چرا `fetched=0`؟

Core فقط ردیف‌های `processed=0` را می‌خواند.

اگر Collector چیزی insert نکند (یا همه قبلاً ACK شده باشند)، خروجی درست است:

```
fetched=0 processed=0 matches=0
```

LIVE فقط وقتی اجرا می‌شود که نقطه در Bus ذخیره و Core آن را consume کند. Core قبلاً off-grid را پیش از pipeline قرنطینه می‌کرد؛ این gate نیز اصلاح شده است. اکنون Baseline برای LIVE اجباری نیست و off-grid هم به LIVE می‌رسد.

### ۲.۱ باگ جدا: unpack signature

```
baseline runtime status could not be published: too many values to unpack (expected 3)
```

`BaselineStore.active_signature()` برای هر سری چهار عضو برمی‌گرداند. Worker قبلی سه عضو unpack می‌کرد. **اصلاح روی `main`:** `core/worker.py` از commit سالم قبل از placeholder بازیابی شد و `loaded_file_signature` با `list(item)` serialize می‌شود.

نکته مهم: commit `582044e8` به‌جای تغییر یک بلوک، کل ۶۲۱ خط `core/worker.py` را به یک خط `PLACEHOLDER` تبدیل کرده بود. فایل کامل بازیابی شده است.

---

## ۳) Registry و راه‌اندازی

تنظیمات v3.7 شامل aliasها، زمان‌بندی و سیاست Poll هم‌اکنون در `config/collector.json` ثبت شده‌اند. چون پروژه در حال راه‌اندازی تازه است، اسکریپت جداگانهٔ `apply_collector_v37_patch.py` حذف شد؛ راه‌اندازی معمول فقط از Registry رسمی می‌خواند و migration دستی لازم ندارد.

---

## ۴) قرارداد Grid بعد از اصلاح

Grid دو دقیقه‌ای فقط برای محاسبهٔ slot و Rule خانوادهٔ BASELINE است؛ نه شرط ورود raw point به Bus و نه شرط اجرای LIVE.

- timestamp معتبر منبع عیناً در Bus ذخیره می‌شود.
- `grid_status=on_grid|off_grid` در Bus و Dashboard قابل مشاهده است.
- LIVE روی هر timestamp معتبر اجرا می‌شود؛ Rule تغییر درصدی از فاصلهٔ واقعی بین دو timestamp و `max_comparison_gap_slots` استفاده می‌کند.
- `baseline.median_deviation` فقط برای timestampهای on-grid قابل ارزیابی است.
- هیچ timestampی snap یا round نمی‌شود.

وضعیت پیاده‌سازی روی `main`:

1. Collector off-grid را دیگر دور نمی‌اندازد و raw point را ذخیره می‌کند.
2. Core off-grid معتبر را قرنطینه نمی‌کند؛ LIVE را اجرا و Baseline را SKIPPED می‌کند.
3. Dashboard مقدار خام، `grid_status` و source lag را نشان می‌دهد.
4. مقادیر v3.7 در Registry رسمی هستند؛ اسکریپت پچ جداگانه حذف شده است.
5. IN/OUT همچنان فعال‌اند؛ دربارهٔ غیرفعال‌سازی آن‌ها تصمیم خودکار گرفته نشده است.

---

## ۵) بررسی عملیاتی روی ماشین شما

بدون تصمیم صریح، دو راه سازگار با لاگ فعلی وجود ندارد:

| گزینه | رفتار | پیامد |
|-------|--------|--------|
| **A. حفظ Grid سخت** | off-grid هرگز به Bus/Rule نرود | Live با منبع فعلی **تقریباً همیشه خالی** می‌ماند تا Zabbix/item روی ثانیهٔ صفر تنظیم شود |
| **B. ذخیره raw + علامت off_grid** | نقطه با timestamp واقعی ذخیره شود؛ Baseline فقط on-grid؛ LIVE روی raw مجاز | با هدف ۱ (دریافت زنده واقعی) و لاگ فعلی سازگارتر است؛ slot Baseline از nearest grid فقط برای خانواده BASELINE |

وضعیت پس از اصلاحات روی `main`:

1. طبقه‌بندی off-grid و retry بیهوده اصلاح شد؛ ذخیره off-grid هنوز انجام نمی‌شود.
2. `core/worker.py` از placeholder بازیابی و warning signature اصلاح شد.
3. IN/OUT هنوز فعال‌اند؛ disable آن‌ها نیازمند تأیید عملیاتی است.
4. افزایش cycle budget درمان ریشه‌ای نیست و فعلاً پیشنهاد نمی‌شود.
5. برای تشخیص Bus باید `total` و `pending` هر جدول جدا بررسی شود؛ `fetched=0` فقط نبود pending را نشان می‌دهد.

---

## ۵) چک‌لیست روی ماشین شما

```bat
bin\Python\python.exe -c "import sqlite3; c=sqlite3.connect(r'data/bus/points.sqlite'); print(c.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall())"

bin\Python\python.exe -c "import sqlite3; c=sqlite3.connect(r'data/bus/points.sqlite');
import sys
for t in [r[0] for r in c.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()]:
  tot,pen=c.execute(f'SELECT COUNT(*),SUM(CASE WHEN processed=0 THEN 1 ELSE 0 END) FROM {t}').fetchone()
  print(t, 'total',tot,'pending',pen)"
```

اگر همه `total=0` → Collector چیزی ننوشته (هم‌راستا با off-grid).
اگر `pending=0` و `total>0` → Core قبلاً همه را ACK کرده یا هیچ‌وقت pending نمانده.
