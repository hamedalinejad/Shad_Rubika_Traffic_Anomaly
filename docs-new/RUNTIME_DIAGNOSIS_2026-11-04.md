# تشخیص Runtime — ۲۰۲۶-۱۱-۰۴

لاگ واقعی Collector/Core روی ماشین عملیاتی بررسی شد.

---

## خلاصه یک‌خطی

| مشکل | علت اصلی |
|------|----------|
| `new=0` همه‌چیز DUPLICATE/FAILED | timestampهای واقعی Grafana **روی Grid نیستند** (ثانیه ≠ ۰) → یا در Bus نمی‌روند، یا به‌اشتباه «duplicate» retry می‌شوند |
| `BUDGET SKIP` | بودجه ۱۱۰ثانیه + ۳۰ پنل + تا ۴ retry تازگی × ۱۵ثانیه تمام می‌شود |
| Core `fetched=0` | هیچ نقطهٔ pending در Bus نیست (چون Live عملاً چیزی پایدار و جدید برای Core نمی‌گذارد) |
| `too many values to unpack (expected 3)` | `active_signature()` چهارتایی برمی‌گرداند؛ status writer سه‌تایی unpack می‌کند |
| `apply_collector_v37_patch.py` | اسکریپت **یک‌باره** مهاجرت config؛ جزئی از Runtime نیست |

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

### ۱.۲ باگ رفتار: off-grid = «duplicate» و retry بیهوده

وقتی نقطه off-grid است:

1. `inserted=False` برمی‌گردد
2. `_should_retry_data` فقط به `not inserted` نگاه می‌کند → **retry تازگی**
3. پیام: `duplicate timestamp — waiting for next source point`
4. بعد از ۴ تلاش → `DUPLICATE` / `FAILED`
5. بودجه چرخه می‌سوزد → `BUDGET SKIP` برای پنل‌های آخر

یعنی حتی پیام UI گمراه‌کننده است: بیشتر این‌ها duplicate واقعی نیستند.

### ۱.۳ سری‌های مرده

`SHAD_RUBIKA_TRAFFIC_IN` / `OUT`:

- آخرین نقطه **۲۰۲۶-۰۸-۰۶**
- lag ≈ **۱۲۹۶۰۰ دقیقه**

این‌ها باید `enabled=false` شوند تا بودجه و لاگ را آلوده نکنند.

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

`BaselineStore.active_signature()` → `(series_id, baseline_id, mtime_ns, size)` **۴ فیلد**

`CoreWorker._write_baseline_runtime_status` هنوز ۳ فیلد unpack می‌کند.

این فقط status JSON را خراب می‌کند؛ حلقه Core را متوقف نمی‌کند.

---

## ۳) فایل `scripts/apply_collector_v37_patch.py`

اسکریپت **یک‌باره** برای:

- alias فیلد SHAD IN/OUT
- `collect_delay_seconds=25`
- `retry_lag_tolerance=90`
- version=3.7

**Launcher یا سرویس Runtime نیست.** بعد از اعمال موفق روی `collector.json` می‌تواند آرشیو/حذف شود تا با اسکریپت‌های اجرا قاطی نشود.

---

## ۴) تصمیم محصول لازم (Grid)

بدون تصمیم صریح، دو راه سازگار با لاگ فعلی وجود ندارد:

| گزینه | رفتار | پیامد |
|-------|--------|--------|
| **A. حفظ Grid سخت** | off-grid هرگز به Bus/Rule نرود | Live با منبع فعلی **تقریباً همیشه خالی** می‌ماند تا Zabbix/item روی ثانیهٔ صفر تنظیم شود |
| **B. ذخیره raw + علامت off_grid** | نقطه با timestamp واقعی ذخیره شود؛ Baseline فقط on-grid؛ LIVE روی raw مجاز | با هدف ۱ (دریافت زنده واقعی) و لاگ فعلی سازگارتر است؛ slot Baseline از nearest grid فقط برای خانواده BASELINE |

پیشنهاد عملیاتی کوتاه‌مدت تا تصمیم A/B:

1. سری‌های مرده IN/OUT را disable کنید.
2. باگ retry/off_grid و unpack signature را در کد درست کنید (پایین).
3. `cycle_budget_seconds` را موقتاً بالا ببرید (مثلاً ۱۸۰–۲۴۰) و/یا freshness retry را کم کنید.
4. یک `SELECT` روی `data/bus/points.sqlite` بزنید: آیا اصلاً ردیف دارید؟ `processed` چند است؟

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
