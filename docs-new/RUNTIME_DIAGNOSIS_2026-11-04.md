# تشخیص Runtime — ۲۰۲۶-۱۱-۰۴

لاگ واقعی Collector/Core روی ماشین عملیاتی بررسی شد.

---

## خلاصه یک‌خطی

| مشکل | علت اصلی |
|------|----------|
| `new=0` و وضعیت‌های گمراه‌کننده | timestampهای واقعی Grafana **روی Grid نیستند**؛ طبق قرارداد فعلی ذخیره نمی‌شوند. پیش از اصلاح، off-grid به‌اشتباه duplicate و retry می‌شد |
| `BUDGET SKIP` | بودجه ۱۱۰ثانیه + ۳۰ پنل + تا ۴ retry تازگی × ۱۵ثانیه تمام می‌شود |
| Core `fetched=0` | در آن لحظه هیچ ردیف `processed=0` برای Core پیدا نشده؛ این به‌تنهایی ثابت نمی‌کند Bus خالی است، چون ردیف‌های قبلی ممکن است processed شده باشند |
| `too many values to unpack (expected 3)` | `active_signature()` چهارتایی برمی‌گرداند؛ Worker بازیابی و serialize به `list(item)` اصلاح شد |
| `apply_collector_v37_patch.py` | اسکریپت **یک‌باره** مهاجرت Registry است؛ به `scripts/migrations/` منتقل شد |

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

کد فعلی (`collector/time_normalize.py` + `runner.py`) نقطهٔ off-grid را **در Bus ذخیره نمی‌کند**.

در نتیجه برای دادهٔ واقعی فعلی Grafana/Zabbix شما، مسیر Live عملاً خالی می‌ماند.

History تمیز کار می‌کند چون مسیر/سیاست جدا دارد و این قفل سخت را روی آخرین نقطهٔ زنده با همین شدت اعمال نمی‌کند (یا دادهٔ تاریخی شما on-grid بوده).

**این تعارض قرارداد Grid با واقعیت منبع است — نه «خراب بودن Grafana».**

### ۱.۲ باگ رفتار: off-grid = «duplicate» و retry بیهوده (اصلاح شد)

پیش از اصلاح، off-grid با `inserted=False` به‌اشتباه duplicate فرض می‌شد، retry بیهوده می‌خورد و بودجه چرخه را مصرف می‌کرد.

**اصلاح روی `main`:** off-grid دیگر retry نمی‌شود، duplicate streak را افزایش نمی‌دهد و با وضعیت مستقل `OFF_GRID` و جزئیات `not stored` نمایش داده می‌شود. این اصلاح طبقه‌بندی و مصرف بودجه را درست می‌کند؛ هنوز نقطه را ذخیره نمی‌کند.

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

LIVE بدون نقطهٔ جدید در Bus اجرا نمی‌شود. این اثر جانبی مشکل Collector است، نه لزوماً باگ جداگانهٔ Bus path (البته بعد از رفع Collector باید path/table دوباره verify شود).

Baseline برای LIVE اجباری نیست؛ ولی بدون نقطه، Rule LIVE هم چیزی برای ارزیابی ندارد.

### ۲.۱ باگ جدا: unpack signature

```
baseline runtime status could not be published: too many values to unpack (expected 3)
```

`BaselineStore.active_signature()` برای هر سری چهار عضو برمی‌گرداند. Worker قبلی سه عضو unpack می‌کرد. **اصلاح روی `main`:** `core/worker.py` از commit سالم قبل از placeholder بازیابی شد و `loaded_file_signature` با `list(item)` serialize می‌شود.

نکته مهم: commit `582044e8` به‌جای تغییر یک بلوک، کل ۶۲۱ خط `core/worker.py` را به یک خط `PLACEHOLDER` تبدیل کرده بود. فایل کامل بازیابی شده است.

---

## ۳) فایل مهاجرت v3.7

این اسکریپت یک مهاجرت idempotent برای به‌روزرسانی Registry به قرارداد v3.7 است؛ launcher یا سرویس Runtime نیست. برای تفکیک ابزارهای روزمره از migrationهای یک‌باره، به `scripts/migrations/apply_collector_v37_patch.py` منتقل شده و راهنمای آن در همان پوشه قرار دارد.

---

## ۴) تصمیم محصول لازم (Grid)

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
