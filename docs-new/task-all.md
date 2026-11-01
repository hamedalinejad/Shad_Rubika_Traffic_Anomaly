# سیستم مانیتورینگ هوشمند Grafana — برنامه اجرایی نهایی

**مخزن:** `hamedalinejad/Shad_Rubika_Traffic_Anomaly` — **شاخه:** `main`
**هدف محصول:** `docs-new/PURPOSE.md` (اول آن را بخوان؛ بر این سند اولویت دارد).
**ماهیت:** اصلاح و مهاجرت کد موجود؛ نه بازنویسی از صفر، نه قابلیت تازه. در تعارض اجرایی، این فایل مرجع نهایی است.

---

## ۱. هدف قطعی محصول

فقط این هفت قابلیت در مسیر اصلی بمانند: (۱) دریافت زنده با حفظ مقدار/زمان واقعی؛ (۲) تاریخچه خام؛ (۳) Baseline دستی و خودکار؛ (۴) Rule های LIVE؛ (۵) Rule های BASELINE؛ (۶) Evaluation قابل توضیح و ماندگار در Core؛ (۷) Dashboard فقط‌نمایش/مدیریت.

```
Grafana Live → Collector → Point Bus → Core → Evaluation Store → Dashboard API/UI
Grafana History → Historical Collector → Raw History → Preparation → Baseline Builder → Versioned Baseline Store → Core
```

**قانون طلایی:** Core تنها محل اجرای Rule است. Dashboard و Baseline Builder روی داده زنده anomaly محاسبه نمی‌کنند.

---

## ۲. قوانین اجرا

### ۲.۱ محدوده
- فقط کاری که مستقیماً یکی از هفت هدف را ممکن می‌کند. abstraction/framework/فایل جدید بدون مصرف‌کننده ممنوع.
- حذف‌شونده از مسیر اصلی: ML، Prediction، Feedback/TP-FP، ACK انسانی، Ticket/Webhook/Notify، Replay/Regression/Shadow، Auto-tuning، Profile classification، Multi-window، consensus، confidence، Priority/Drift/Hard، L2/L3/L4.
- چند موتور تشخیص → یک Evaluator با دو خانواده LIVE و BASELINE. آستانه‌های high/low per-series فعلی بدون تغییر منتقل شوند. severity، critical_pct، hit-streak، cooldown و consensus جزو آستانه تشخیص نیستند و حذف می‌شوند.
- AuthN/Login/RBAC و CI جدید در Scope نیست.

### ۲.۲ اعتبارسنجی (بدون تست‌سازی)
- تست/fixture/mock/harness/CI جدید نساز.
- اعتبارسنجی کد با `python -m py_compile <فایل‌های برنامه تغییرکرده>` و `grep`/`git grep` برای ردیابی caller انجام شود؛ این‌ها تست خودکار نیستند.
- بررسی عملیاتی فقط با سرویس واقعی و منبع واقعی Grafana مجاز است و باید روی کپی ایزوله از Config، SQLite، Queue و Baseline انجام شود؛ مسیرهای تولیدی هرگز برای پذیرش/مهاجرت دست‌کاری نشوند.
- fixture، mock، داده ساختگی، harness، فایل تست جدید، اجرای pytest یا اجرای workflowهای CI ممنوع است. فایل‌های تست موجود فقط inventory و طبقه‌بندی می‌شوند؛ قواعد نگه‌داری/حذف در D-1 و تسک E2.1.3 آمده است.

### ۲.۳ حفاظت داده
- داده خام Grafana، تاریخچه خام، Queue (Bus) و Baselineهای موجود بدون migration و backup حذف/بازنویسی نشوند. purge/retention جدید ممنوع.
- migration باید برگشت‌پذیر یا دارای backup باشد. مقدار خام و timestamp منبع immutable‌اند.

### ۲.۴ هویت سری
- مرجع Registry فقط `config/collector.json -> series[]`؛ فقط `enabled=true` پردازش می‌شود. وضعیت فعلی فایل: **۴۰ سری تعریف‌شده، ۲۸ فعال**؛ ۲۸ فقط وضعیت فعلی است نه سقف؛ ۱۰۰+ هدف رشد است.
- ممنوع: `28`/`100` یا نام سری در منطق اجرایی؛ فهرست/mapping موازی؛ fallback به جدول `points`.
- ترافیک Shad و Rubika فقط `SHAD_RUBIKA_TRAFFIC`؛ `SHAD_RUBIKA_SESSIONS` جدا و هرگز ادغام نشود.
- هر سری فعال دقیقاً یک `series_id` و یک `bus_table` معتبر دارد؛ تخطی → startup fail.

### ۲.۵ قالب هر تسک و قاعده commit
- هر تسک یک خروجی و یک نوبت کار. قالب ثابت: **پیش‌نیاز / فایل هدف / اقدام / معیار پایان / اعتبارسنجی**. تسک‌های `read-only` فقط می‌خوانند و `نتیجه` را در همین فایل زیر تسک ثبت می‌کنند.
- فقط فایل‌ها و callerهای مستقیم همان تسک را بخوان؛ refactor سلیقه‌ای، rename گسترده و format کل فایل ممنوع.
- **commit:** هر تسک پس از تحقق معیارش یک commit مستقل با پیام `<ID>: <خلاصه>` می‌گیرد و پیش از تسک بعدی push می‌شود. تغییر Status و `نتیجه` در `task-all.md` داخل همان commit می‌آید. حذف فایل‌ها: هر گروه یک commit جدا.
- Status: `TODO` | `REVIEW` (بخشی انجام/نیازمند تأیید) | `DONE` (فقط وقتی معیار در Runtime واقعی برقرار شد). تسک بعدی با پیش‌نیاز ناتمام شروع نشود.

### ۲.۶ تصمیم‌های مرزی و پیش‌فرض قطعی اجرا

| کد | موضوع | پیش‌فرض تا تصمیم |
|---|---|---|
| D-1 | در نسخه فعلی مخزن `tests/` شامل ۲۱ فایل Python، `history_collector/tests/` شامل یک فایل تست + `__init__.py` و `.github/workflows/` شامل دو workflow است. بخشی از تست‌ها رفتارهای داخل Scope مانند Grid/Freshness، دریافت تاریخچه و کنترل‌های امنیتی موجود را پوشش می‌دهند؛ بخشی دیگر فقط به detectorها/Alert/Feedback قدیمی وابسته‌اند. | هیچ تستی اجرا، بازنویسی یا توسعه داده نمی‌شود. در E2.1.3 تک‌تک فایل‌ها بر اساس هدف و import طبقه‌بندی می‌شوند: تست‌های کاملاً مربوط به هفت هدف حفظ؛ تست‌های صرفاً مربوط به قابلیت حذف‌شده حذف؛ فایل مختلط فقط وقتی حذف شود که وابستگی‌های حذف‌شده مانع استفاده از کل فایل شود و بخش قابل‌استفاده مستقلی نداشته باشد. دو workflow فعلی صرفاً CI هستند و در E2.3.9 حذف می‌شوند. |
| D-2 | `launch_all.bat`, `run_tt_monitor.bat`, `run_tt_monitor.ps1` پروژه بیرونی `e:\\SDM_TT_Monitor` را اجرا می‌کنند که جزو این محصول نیست. | قطعی: هیچ launcher یا wrapperی در این مخزن TT Monitor خارجی را اجرا نمی‌کند؛ ارجاع از `launch_all.bat` قطع و هر دو wrapper حذف می‌شوند. استفاده از آن ابزار، در صورت نیاز مستقل از این مخزن و خارج از سه سرویس محصول است؛ هیچ وابستگی/قابلیت TT Monitor در معماری نهایی حفظ نمی‌شود. |
| D-3 | ۱۲ سری غیرفعال WAF در Registry. | به‌عنوان داده Registry می‌مانند (`enabled=false`)؛ فقط query فایل‌های بدون ارجاع حذف می‌شوند. |
| D-4 | `Other-Data/` در نسخه فعلی فقط `Fetch-Full.py` (استخراج‌کننده مستقل و قدیمی Selenium/Grafana)، سه dashboard JSON و `datasources.json` دارد؛ فایل خام نقطه‌ای CSV/Parquet/SQLite در آن نیست. | چون این extractor/exports در هیچ مسیر Runtime یا query config ارجاع ندارند و Historical Collector فعلی وظیفه دریافت تاریخچه را دارد، پس از تأیید inventory در E2.1.2 کل پوشه در E2.3.8 حذف شود؛ کد یا dashboard export قدیمی به‌عنوان قابلیت موازی نگه‌داری نشود. اگر در inventory نهایی فایل خام نقطه‌ای جدیدی پیدا شد، آن فایل استثناست و قبل از حذف باید به `data/raw/` منتقل و checksum کامل آن تطبیق شود. |

---
## ۳. قرارداد قطعی زمان و داده

### ۳.۱ TimeGrid منبع

**تفسیر timestamp:** مقدار Grafana از نوع Unix epoch milliseconds است؛ timezone به خود timestamp تعلق ندارد. تبدیل به `Asia/Tehran` فقط برای اعتبارسنجی برچسب محلی، weekday، slot و نمایش انجام می‌شود. Grid epoch معادل `timestamp_ms % 120000 == 60000` است. مقایسه timestampها و محاسبه lag در UTC انجام می‌شود.

| ویژگی | مقدار قطعی |
|---|---|
| Timezone برچسب‌های محلی | `Asia/Tehran` |
| فاصله نمونه‌ها | دقیقاً ۱۲۰ ثانیه |
| فاز نمونه | دقیقه فرد، ثانیه صفر |
| نمونه معتبر | `:01:00`, `:03:00`, `:05:00`, `:07:00`, ... |
| فاز Epoch معادل | `timestamp_ms % 120000 == 60000` |
| تأخیر انتشار Grafana | حدود ۳۰۰ ثانیه |
| تأخیر دریافت اضافه | چند ثانیه مجاز |

نمونه‌های تأییدشده:
- ساعت دیواری `:10` → آخرین نمونه قابل مشاهده `:05:00`.
- ساعت دیواری `:12` → آخرین نمونه قابل مشاهده `:07:00`.

قواعد پیاده‌سازی:
1. زمان منبع را با timezone-aware conversion به `Asia/Tehran` تبدیل و اعتبارسنجی کن.
2. دقیقه باید فرد و ثانیه و میلی‌ثانیه باید صفر باشند.
3. timestamp خارج از Grid را از Bus پردازش رد کن و فقط در Event Store تشخیصی با value خام، query identity و reason ثبت کن؛ هرگز snap، round یا shift نکن.
4. برای نمونه معتبر: `slot_index = (hour * 60 + minute - 1) // 2`
5. روز هفته مطابق قرارداد فعلی: شنبه=۰ تا جمعه=۶.
6. Grid در Collector، Historical Preparation، Baseline Builder و Core باید یکسان باشد. Dashboard زمان را دوباره تفسیر نمی‌کند.

### ۳.۲ زمان نمونه با زمان Poll یکی نیست

سه مقدار مستقل:
- `source_timestamp_ms`: زمان دقیق نمونه در Grafana؛ تغییرناپذیر.
- `collected_at_utc`: زمان دریافت موفق نمونه توسط Collector.
- `source_lag_seconds`: اختلاف این دو زمان؛ معمولاً حدود ۳۰۰ ثانیه به‌علاوه تأخیر دریافت.

Scheduler باید بر اساس زمان دسترس‌پذیرشدن نمونه کار کند:
- نمونه دقیقه فرد، حدود پنج دقیقه بعد در مرز دقیقه زوج قابل مشاهده می‌شود.
- Poll روی مرز دقیقه زوج به‌علاوه تأخیر قابل تنظیم انجام شود.
- Poll، زمان HTTP یا تأخیر دریافت نباید timestamp نمونه را تغییر دهد.
- تأخیر ۳۰۰ ثانیه‌ای منبع از تأخیر درخواست و Scheduler جدا گزارش شود.

### ۳.۳ Freshness

تعریف محاسباتی:
- `source_age_seconds = now_utc - source_timestamp_utc`؛ مقدار منفی نباید با `max(0, ...)` به صفر تبدیل شود و باید به‌عنوان clock-skew/future-source-time ثبت شود.
- `source_lag_seconds = collected_at_utc - source_timestamp_utc`؛ این مقدار در لحظه دریافت ثبت می‌شود و از ساعت دریافت بعدی دوباره محاسبه/بازنویسی نمی‌شود.
- آستانه‌ها از تنظیم سری در Collector خوانده شوند؛ برای تنظیم فعلی SHAD مقدار expected lag برابر ۳۰۰ ثانیه و retry tolerance برابر ۶۰ ثانیه است. stale warning/error از slackهای تنظیم‌شده همان سری به دست می‌آیند؛ عدد مستقل در Core یا Dashboard نساز.
- `duplicate/no_new_sample` نتیجه یک چرخه Poll است، نه وضعیت نهایی سلامت. تا قبل از deadline انتشار بعدی، duplicate به‌تنهایی stale نیست.
- `transport_failure` خطای درخواست است و از stale بودن داده جدا ثبت می‌شود؛ ممکن است هر دو هم‌زمان برقرار باشند.
- Freshness نهایی هر سری: تا `expected_lag_seconds + stale_slack_seconds` وضعیت fresh؛ پس از آن stale-warning؛ پس از `expected_lag_seconds + stale_error_slack_seconds` stale-error. مقادیر slack از config سری می‌آیند. برای SHAD فعلی expected=300s، warning slack=120s و error slack=300s؛ در نتیجه مرزها 420s و 600s هستند.

حداقل وضعیت‌های لازم:
- `new/fresh`: نمونه جدید و در محدوده lag مورد انتظار.
- `duplicate/no_new_sample`: هنوز نمونه جدیدی منتشر نشده و موعد بعدی نرسیده است.
- `stale_warning`: از `expected_lag + stale_slack` عبور شده؛ `stale_error`: از `expected_lag + stale_error_slack` عبور شده است.
- `off_grid/invalid`: timestamp یا مقدار منبع نامعتبر است؛ فقط Event Store تشخیصی، نه Point Bus.
- `transport_failure`: ارتباط یا دریافت از Grafana شکست خورده است.

نبود نمونه جدید، مقدار صفر جدید نیست. نقطه قبلی حفظ می‌شود و freshness جداگانه نمایش داده می‌شود. duplicate پیش از موعد نمونه بعدی، قطع منبع محسوب نمی‌شود.


**سیگنال جداگانه Core برای missing-data:** این محاسبه با Collector freshness یکی نیست و باید جدا حفظ شود. برای ۲۸ سری فعال فعلی: `expected_lag_seconds=360` از overrideهای Core، `lag_slack_seconds=120`، `warn_after_missed_slots=2` و `critical_after_missed_slots=3`؛ بودجه lag برابر ۴۸۰ ثانیه و مرزهای هشدار/عدم‌دسترس‌پذیری به‌ترتیب ۷۲۰ و ۸۴۰ ثانیه پس از آخرین نقطه است. برای سری بدون override، expected lag از schedule همان Registry و default فعلی warn/critical برابر ۲/۲ و lag slack برابر ۱۲۰ ثانیه استفاده می‌شود. برای never-seen مرزهای ۶۰۰/۹۰۰ ثانیه حفظ شوند. این تنظیمات به `core.json -> system_status` منتقل می‌شوند؛ با Collector freshness یعنی ۴۲۰/۶۰۰ ادغام یا جایگزین نشوند.

### ۳.۴ RawPoint

**مرز اعتبار و نگهداری:** فقط نقطه on-grid و دارای value معتبر وارد Point Bus قابل پردازش می‌شود. نقطه off-grid نباید به Core یا Baseline برسد؛ اما Collector باید در Event Store موجود، timestamp خام، value خام، series_id، query identity و offset/reason را ثبت کند تا رد شدن آن قابل ممیزی باشد. برای این کار جدول/صف جدید نساز.

هر نقطه زنده حداقل این داده‌ها را با نام‌گذاری یکنواخت نگه دارد:
- هویت منطقی پایدار بر پایه `(series_id, source_timestamp_ms)`؛ `point_id` فیزیکی جدول فقط داخلی است و نباید در کلید Evaluation استفاده شود؛
- `series_id`؛
- `source_timestamp_ms` دقیق؛
- `value_raw` دقیق، بدون تبدیل واحد یا rounding خاموش؛
- `collected_at_utc`؛
- `source_lag_seconds`؛
- `query_identity` و در صورت وجود `query_hash`؛
- `grid_status` و وضعیت کیفیت؛
- `schema_version`.

اگر schema فعلی از `timestamp_ms` استفاده می‌کند، مهاجرت به `source_timestamp_ms` باید سازگار با داده موجود باشد. دو نام نباید در بخش‌های مختلف معنای متفاوت داشته باشند. تا پایان مهاجرت، mapping قدیمی/جدید صریح باشد.

مقدار نامعتبر، مقدار غایب و صفر واقعی سه حالت متفاوت‌اند. هیچ تبدیل خطایی به `0.0` مجاز نیست. هیچ تبدیل واحدی بدون تأیید واحد واقعی منبع انجام نشود.

---

## ۴. برنامه اجرایی (فقط تسک‌های برگ؛ ترتیب قطعی در بخش ۵)

### PHASE A — مسیر داده زنده

#### A1.1 — ثبت schema و مسیر واقعی Bus `DONE` (read-only) — جزئیات: docs-new/A1.1-RESULT.md
- پیش‌نیاز: —
- فایل هدف: `collector/schema.py`, `collector/bus.py`, `data/bus/points.sqlite` (اگر موجود)
- اقدام: نام جدول(ها)، ستون‌ها، primary key و ایندکس‌های مؤثر را در `نتیجه` ثبت کن. هیچ UPDATE/DELETE.
- معیار پایان: چهار مورد ثبت شده است (یا محدودیت دسترسی دقیق ثبت شده).
- اعتبارسنجی: `sqlite3 -readonly data/bus/points.sqlite ".schema"`
- **نتیجه:** ثبت شد در `docs-new/A1.1-RESULT.md` (مسیر Bus، DDL، PK/UNIQUE/INDEX، ۴۰ bus_table، Event Store جدا؛ points.sqlite در Git نبود).

#### A1.2 — مقایسه مسیر DB در Collector و Core `TODO` (read-only)
- پیش‌نیاز: A1.1
- فایل هدف: `config/collector.json` (`bus`, `series[].bus_table`), `config/core.json` (`bus`), `core/config.py`
- اقدام: مسیر مطلق مؤثر و نام جدول هر سرویس را ثبت کن؛ هر mismatch = مانع.
- معیار پایان: جدول «سرویس ← مسیر ← جدول» و فهرست موانع در `نتیجه`.
- اعتبارسنجی: `git grep -n "sqlite_path\|bus_table" -- config core collector`

#### A1.3 — inventory فقط‌خواندنی Queue و Baseline `TODO` (read-only)
- پیش‌نیاز: A1.1
- فایل هدف: `data/bus/`, `data/core/`, `data/baseline/` (مسیرهای Runtime)
- اقدام: تعداد/بازه رکوردهای هر جدول Bus و فهرست نسخه‌های Baseline را ثبت کن؛ موانع A1.1–A1.3 را در یک بند کوتاه جمع کن.
- معیار پایان: اعداد واقعی یا محدودیت دقیق؛ بدون جعل داده.
- اعتبارسنجی: `ls -R data/baseline | head`, `sqlite3 -readonly ...`

REMAINDER_IN_NEXT_CHUNK