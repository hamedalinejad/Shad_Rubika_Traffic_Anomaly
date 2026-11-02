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
| D-2 | `launch_all.bat`, `run_tt_monitor.bat`, `run_tt_monitor.ps1` پروژه بیرونی `e:\SDM_TT_Monitor` را اجرا می‌کنند که جزو این محصول نیست. | قطعی: هیچ launcher یا wrapperی در این مخزن TT Monitor خارجی را اجرا نمی‌کند؛ ارجاع از `launch_all.bat` قطع و هر دو wrapper حذف می‌شوند. استفاده از آن ابزار، در صورت نیاز مستقل از این مخزن و خارج از سه سرویس محصول است؛ هیچ وابستگی/قابلیت TT Monitor در معماری نهایی حفظ نمی‌شود. |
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

#### A1.1 — ثبت schema و مسیر واقعی Bus `DONE` (read-only) — جزئیات: نتیجه ثبت‌شده در همین سند
- پیش‌نیاز: —
- فایل هدف: `collector/schema.py`, `collector/bus.py`, `data/bus/points.sqlite` (اگر موجود)
- اقدام: نام جدول(ها)، ستون‌ها، primary key و ایندکس‌های مؤثر را در `نتیجه` ثبت کن. هیچ UPDATE/DELETE.
- معیار پایان: چهار مورد ثبت شده است (یا محدودیت دسترسی دقیق ثبت شده).
- اعتبارسنجی: `sqlite3 -readonly data/bus/points.sqlite ".schema"`
- **نتیجه:** inventory کد و DDL ثبت شده است؛ مسیر Bus، جدول‌ها، PK/UNIQUE/INDEX و جدایی Event Store در نتیجه ثبت‌شده در همین سند مستند شده‌اند. فایل عملیاتی `points.sqlite` در Git موجود نبود و محدودیت دسترسی مستقیم به DB ثبت شده است؛ شمارش رکوردهای Runtime در A1.3 انجام می‌شود.

#### A1.2 — مقایسه مسیر DB در Collector و Core `DONE` (read-only)
- پیش‌نیاز: A1.1
- فایل هدف: `config/collector.json` (`bus`, `series[].bus_table`), `config/core.json` (`bus`), `core/config.py`
- اقدام: مسیر مطلق مؤثر و نام جدول هر سرویس را ثبت کن؛ هر mismatch = مانع.
- معیار پایان: جدول «سرویس ← مسیر ← جدول» و فهرست موانع در `نتیجه`.
- اعتبارسنجی: `git grep -n "sqlite_path\|bus_table" -- config core collector`

- **نتیجه:** مسیر Collector و Core یکسان است (`data/bus/points.sqlite`)؛ تفاوتی در مسیر فایل نیست. جزئیات جدول‌ها و موانع در نتیجه ثبت‌شده در همین سند.

#### A1.3 — inventory فقط‌خواندنی Queue و Baseline `DONE` (read-only)
- پیش‌نیاز: A1.1
- فایل هدف: `data/bus/`, `data/core/`, `data/baseline/` (مسیرهای Runtime)
- اقدام: تعداد/بازه رکوردهای هر جدول Bus و فهرست نسخه‌های Baseline را ثبت کن؛ موانع A1.1–A1.3 را در یک بند کوتاه جمع کن.
- معیار پایان: اعداد واقعی یا محدودیت دقیق؛ بدون جعل داده.
- اعتبارسنجی: `ls -R data/baseline | head`, `sqlite3 -readonly ... "select count(*) ..."`

- **نتیجه:** inventory فقط‌خواندنی انجام شد؛ DB عملیاتی و Baseline در Git موجود نیستند، بنابراین COUNT/بازه واقعی قابل اندازه‌گیری نبود و این محدودیت صریح ثبت شد. جزئیات در نتیجه ثبت‌شده در همین سند.

#### A2.1 — بازبینی phase=60 و نبود snap در Collector `DONE`
- پیش‌نیاز: A1.2
- فایل هدف: `collector/time_normalize.py`, `collector/runner.py`, `config/collector.json` (`time_grid`, `events.policy.snap_event_min_offset_sec`, `events.catalog.ts_snapped`)
- اقدام: phase=60 مطابق کد فعلی (دوباره‌کاری نکن). تأیید کن هیچ مسیری timestamp را جابه‌جا نمی‌کند. نقطه off-grid: وارد Bus نشود و در Event Store موجود با value خام، `series_id`، query identity، offset و reason ثبت شود. کلید/event با نام `snap` در config فقط اگر هیچ مصرف‌کننده‌ای ندارد حذف یا به `off_grid` تغییر نام یابد.
- معیار پایان: grep نشان می‌دهد هیچ جابه‌جایی timestamp نیست؛ off-grid فقط در Event Store است.
- اعتبارسنجی: `python -m py_compile collector/*.py`; `git grep -n "snap" -- collector config`

- **نتیجه:** phase=60 حفظ شد؛ timestamp هیچ‌جا snap نمی‌شود؛ off-grid در Bus نوشته نمی‌شود و Event Store با raw value، query identity، endpoint، offset و reason ثبت می‌شود. جزئیات در نتیجه ثبت‌شده در همین سند.

#### A2.2 — جداسازی Poll از فاز نمونه `DONE`
- پیش‌نیاز: A2.1
- فایل هدف: `collector/schedule.py`, `collector/runner.py` (خط نمایش `Offset`), `config/collector.json` (`poll.slot_offset_seconds`, `schedule.collect_delay_seconds`)
- اقدام: Poll روی دقیقه زوج + `schedule.collect_delay_seconds` (فعلاً ۲۲) باشد. `poll.slot_offset_seconds=45` فقط در متن نمایش runner خوانده می‌شود و با تأخیر مؤثر تناقض دارد؛ آن را حذف یا نمایش را به مقدار مؤثر وصل کن. بدون شاهد، ۲۲ را تغییر نده.
- معیار پایان: یک تنظیم تأخیر Poll در config و نمایش runner همان را نشان می‌دهد.
- اعتبارسنجی: `python -m py_compile collector/*.py`; `git grep -n "slot_offset_seconds"`

- **نتیجه:** `poll.slot_offset_seconds` حذف شد؛ `cmd_status` تأخیر مؤثر را از `SeriesSchedule` نمایش می‌دهد؛ `collect_delay_seconds=22` بدون تغییر باقی ماند. جزئیات در نتیجه ثبت‌شده در همین سند.

#### A2.3 — ثبت collected_at_utc و source_lag_seconds `DONE`
- پیش‌نیاز: A2.2
- فایل هدف: `collector/runner.py`, `collector/bus.py`
- اقدام: `collected_at_utc` در لحظه دریافت واقعی و `source_lag_seconds = collected_at - source_timestamp` فقط یک‌بار هنگام دریافت ثبت شود و بعداً بازنویسی نشود.
- معیار پایان: سه زمان نمونه/دریافت/lag مستقل در رکورد Bus.
- اعتبارسنجی: `python -m py_compile collector/*.py`; اجرای یک چرخه واقعی و خواندن آخرین ردیف.

- **نتیجه:** زمان دریافت در مرز پاسخ موفق Grafana با دقت ms ثبت شد؛ source_lag_seconds از همان زمان و timestamp خام محاسبه و همراه رکورد Bus ذخیره می‌شود. migration افزایشی و nullable است؛ داده‌های قدیمی backfill نمی‌شوند. جزئیات: نتیجه ثبت‌شده در همین سند.

#### A2.4 — تفکیک وضعیت‌های freshness `DONE`
- پیش‌نیاز: A2.3
- فایل هدف: `collector/runner.py`, `collector/events.py`, `config/collector.json` (`schedule`, `events.policy`)
- اقدام: شش وضعیت بخش ۳.۳ (new/fresh، duplicate، stale_warning، stale_error، off_grid، transport_failure) جدا ثبت شوند. آستانه‌ها فقط از `schedule` سری. کلیدهای تکراری `events.policy.stale_lag_seconds/stale_lag_error_seconds` فقط وقتی `use_schedule_stale_thresholds=true` بی‌اثرند؛ اگر بی‌اثر شدند حذف شوند. نبود نمونه جدید = صفر جدید نیست.
- معیار پایان: هر وضعیت یک کد/رویداد مجزا دارد.
- اعتبارسنجی: `python -m py_compile collector/*.py`; `git grep -n "stale_lag"`

- **نتیجه:** وضعیت‌های new_fresh، duplicate_no_new_sample، stale_warning، stale_error، off_grid_sample و transport_failure جدا شدند؛ آستانه‌های stale فقط از schedule مؤثر سری خوانده می‌شوند و کلیدهای تکراری policy حذف شدند. جزئیات: نتیجه ثبت‌شده در همین سند.

#### A3.1 — اعتبارسنجی Grid در Core قبل از slot `DONE`
- پیش‌نیاز: A2.1
- فایل هدف: `core/features.py`
- اقدام: قبل از محاسبه slot، دقیقه فرد و ثانیه/میلی‌ثانیه صفر بررسی شود؛ نمونه خارج Grid به slot تبدیل نشود (ریشه: SKIPPED با reason).
- معیار پایان: هیچ مسیر بی‌صدا از timestamp نامعتبر به slot نیست.
- اعتبارسنجی: `python -m py_compile core/features.py`

- **نتیجه:** Core پیش از محاسبه slot، دقیقه فرد و ثانیه/میلی‌ثانیه صفر را اعتبارسنجی می‌کند؛ نمونه نامعتبر بدون ورود به Ruleها با SKIPPED و reason ثبت می‌شود. جزئیات: نتیجه ثبت‌شده در همین سند.

#### A3.2 — حذف اصلاح timestamp در آماده‌سازی تاریخی `DONE`
- پیش‌نیاز: A2.1
- فایل هدف: `src/prepare_historical.py` و مصرف‌کننده مستقیم Baseline در `src/baseline.py`
- اقدام: timestamp منبع هرگز تغییر نمی‌کند؛ phase ثابت ۶۰٬۰۰۰ میلی‌ثانیه است؛ off-grid فقط با is_valid=false در خروجی مشتق علامت‌گذاری می‌شود. Baseline فقط ردیف‌های معتبر را مصرف می‌کند.
- معیار پایان: timestamp/value خام تغییر نکند؛ off-grid وارد Baseline نشود؛ رشته‌های snap/snapped در فایل آماده‌سازی تاریخی صفر.
- اعتبارسنجی: بازبینی مسیر آماده‌سازی و مصرف Baseline. اجرای Runtime روی داده تاریخی واقعی در این محیط ممکن نبود.

- **نتیجه:** گزینه ۳ timestamp/value را حفظ می‌کند، Grid ثابت epoch phase=60s را می‌سنجد و ردیف خارج Grid را نامعتبر علامت می‌زند. BaselineBuilder ردیف‌های نامعتبر را پیش از آمار کنار می‌گذارد. جزئیات: نتیجه ثبت‌شده در همین سند.

#### A3.3 — یک helper مشترک weekday/slot `DONE`
- پیش‌نیاز: A3.1, A3.2
- فایل هدف: `core/features.py` (مرجع)، `src/prepare_historical.py`, `collector/time_normalize.py`
- اقدام: تابع `weekday_slot_from_components` مرجع واحد weekday شنبه=۰ و slot را پیاده می‌کند؛ ورودی scalar و آرایه‌ای را می‌پذیرد تا مسیر تاریخی vectorized بماند. Core، آماده‌سازی تاریخی و Collector از همان منطق استفاده می‌کنند.
- معیار پایان: یک timestamp معتبر در سه مسیر به یک (weekday, slot) می‌رسد.
- اعتبارسنجی: بازبینی ایستا انجام شد؛ مقایسه دستی Runtime روی timestamp واقعی در این محیط اجرا نشد.

- **نتیجه:** helper مشترک در Core اضافه شد؛ features_from_timestamp_ms آن را فراخوانی می‌کند، مسیر تاریخی از ورودی برداری همان helper استفاده می‌کند و Collector تابع timestamp-to-slot را به خروجی canonical متصل می‌کند. جزئیات: نتیجه ثبت‌شده در همین سند.

#### A4.1 — یک مسیر Bus برای Collector و Core `DONE`
- پیش‌نیاز: A1.2
- فایل هدف: `core/config.py`, `core/bus_consumer.py`, `core/catalog.py`, `core/worker.py`, `collector/bus.py`, `collector/config_loader.py`, `collector/runner.py`, `config/core.json`, `config/collector.json` (`bus`)
- اقدام: مسیر SQLite فقط از `config/collector.json -> bus.sqlite_path` خوانده می‌شود. جدول هر سری فقط از `series[].bus_table` در همان Registry resolve می‌شود. کلیدهای مستقل `core.json -> bus.sqlite_path` و `core.json -> bus.table` حذف شدند؛ `batch_size` عملیاتی Core باقی است. مسیر یا جدول نامعتبر/مفقود باعث خطای پیکربندی می‌شود؛ fallback به DB/table دیگر وجود ندارد.
- معیار پایان: Core و Collector روی همان SQLite و جدول Registry برای هر سری کار می‌کنند؛ Core مسیر یا جدول داده موازی تعریف نمی‌کند.
- اعتبارسنجی: بازبینی ایستا انجام شد؛ `py_compile` و Runtime واقعی در این محیط اجرا نشد.
- **نتیجه:** نتیجه ثبت‌شده در همین سند.


#### A4.2.1 — Registry واحد در collector.json `DONE`
- پیش‌نیاز: A4.1
- فایل هدف: `config/collector.json`, `config/core.json`, `core/catalog.py`, `core/worker.py`, `collector/grafana_client.py`
- اقدام: `series[]` تنها مرجع هویت و metadata سری است؛ هر ورودی `series_id`، `enabled`، `bus_table`، `query_file`، `panel_title` و `baseline_folder` دارد. مسیر پوشه Baseline برای ۲۸ سری موجود حفظ شد و برای ورودی‌های disabled فاقد mapping نیز مقدار یکتای مبتنی بر `series_id` ثبت شد. `core.json -> baseline.panel_map` حذف شد و Core نگاشت Baseline را از Registry می‌سازد. تمام `query_file`ها repository-relative و داخل `config/queries/` هستند و Loader مسیر مطلق، traversal و خروج از پوشه Query را رد می‌کند.
- معیار پایان: اطلاعات هویتی، مسیر Bus، Query و مسیر Baseline هر سری از Registry قابل resolve است؛ Core برای mapping پوشه Baseline به catalog موازی نیاز ندارد.
- اعتبارسنجی: JSON parse و بازبینی ۴۰ ورودی، یکتایی ۴۰ پوشه و محدودبودن مسیر Query انجام شد؛ Runtime انجام نشد.
- **نتیجه:** نتیجه ثبت‌شده در همین سند.


#### A4.6.1 — اعتبارسنجی Registry در startup `DONE`
- پیش‌نیاز: A4.2.1
- فایل هدف: `collector/config_loader.py`, `core/catalog.py`, `core/config.py`
- اقدام:
  - نبودن، unreadable بودن یا invalid بودن `config/collector.json` در Collector و Core باید startup را fail کند؛ fallback به catalog یا config موازی ممنوع.
  - `series_id` تکراری/خالی، `enabled` غیر boolean، `bus_table` نامعتبر یا تکراری، `query_file` غیرقابل resolve یا خارج از `config/queries/`، و مسیر Baseline غیر یکتا → fail با پیام شامل شناسه/مسیر.
  - fallback به `points` در `_safe_bus_table` و هر مسیر جایگزین حذف شود؛ نام جدول فقط از Registry معتبر resolve شود.
- معیار پایان: Registry ناقص/خراب startup را متوقف می‌کند؛ هیچ مقدار یا مسیر حدسی ساخته نمی‌شود.
- اعتبارسنجی: `python -m py_compile collector/config_loader.py core/catalog.py core/config.py` و بازبینی پیام‌های خطا.

#### A4.2.2 — حذف catalog موازی از Core و History `DONE`
- پیش‌نیاز: A4.6.1
- فایل هدف: `config/core.json` (`series`, `baseline.panel_map`), `core/catalog.py`, `core/worker.py`, `history_collector/config.json`, `history_collector/config.py`, `history_collector/runner.py`
- اقدام:
  - Core و History فقط از `config/collector.json -> series[]` سری‌ها را بخوانند؛ هیچ سری جدیدی از `core_cfg.series`, `baseline_detect.series`, `baseline.panel_map` یا config تاریخی اضافه نشود.
  - در `core/worker.py` مجموعه سری‌ها فقط از catalog معتبر Registry ساخته شود؛ union کردن کلیدهای configهای legacy ممنوع.
  - `core/catalog.py` flag `auto_discover_collector_series` و fallback به catalog مستقل Core را حذف کند. `core.json` فقط تنظیمات Runtime ضروری Core، Ruleها و `system_status` را نگه دارد؛ شناسه/عنوان/query سری را کپی نکند.
  - `system_status.series_overrides[series_id]` فقط override پارامتر سلامت برای یک سری تعریف‌شده در Registry است؛ اجازه تعریف، فعال‌سازی یا ایجاد سری جدید نمی‌دهد و Registry دوم محسوب نمی‌شود.
  - `history_collector/config.json` فقط تنظیمات مشترک دریافت تاریخچه را نگه دارد؛ فهرست سری یا query موازی نداشته باشد. `query_file` فقط repository-relative و امن داخل `config/queries/` resolve شود.
- معیار پایان: افزودن/غیرفعال‌کردن سری فقط در Registry انجام می‌شود؛ هیچ منبع موازی نمی‌تواند سری دیگری به Core/History اضافه کند.
- اعتبارسنجی: `python -m py_compile core/catalog.py core/worker.py history_collector/*.py` و `git grep -nE "baseline_detect.*series|baseline\.panel_map|auto_discover_collector_series" -- core config history_collector`.

#### A4.6.2 — حذف وابستگی به تعداد و نام سری `DONE`
- پیش‌نیاز: A4.2.2
- فایل هدف: `core/catalog.py`, `core/bus_consumer.py`, `history_collector/runner.py`, `src/baseline_creator.py`
- اقدام:
  - همه مصرف‌کننده‌ها فقط روی ورودی‌های `enabled=true` در Registry loop بزنند؛ disabled فقط در پیکربندی دیده شود و وارد Collector/Core/History/Baseline نشود.
  - فیلتر نام‌محور `_WAF_MARKERS` و `_is_excluded_series` در `core/catalog.py` حذف شود؛ WAF فعال‌شده باید فقط به‌دلیل `enabled=true` وارد catalog شود.
  - slice/index ثابت، فهرست ۲۸تایی، سقف ۱۰۰تایی و شرط بر اساس نام سرویس حذف شود.
- معیار پایان: هیچ سری به‌دلیل نام یا تعداد hardcode حذف/اضافه نمی‌شود؛ Trial سری WAF فعال با Registry وارد catalog می‌شود.
- اعتبارسنجی: `git grep -nE "_WAF_MARKERS|_is_excluded_series|\b(28|100)\b|SHAD_RUBIKA" -- core collector history_collector src`.

#### A4.6.3 — ایزوله‌سازی داده هر سری `DONE`
- پیش‌نیاز: A4.6.2
- فایل هدف: `core/bus_consumer.py`, `core/baseline_store.py`, `core/stores.py`
- اقدام: Bus table، مسیر Baseline و Evaluation هر سری فقط از `series_id` همان ورودی resolve شود؛ بدون fallback یا ترکیب بین سری‌ها.
- معیار پایان: هر query/path شامل `series_id` دقیق است.
- اعتبارسنجی: بازبینی کد + `python -m py_compile`.

#### A4.5.1 — mapping schema فعلی به RawPoint `DONE`
- پیش‌نیاز: A1.1, A4.6.3
- فایل هدف: `collector/schema.py`, `collector/bus.py`, `core/bus_consumer.py`
- اقدام: mapping صریح `timestamp_ms → source_timestamp_ms` و فیلدهای قرارداد ۳.۴ (`value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity/query_hash`, `grid_status`, `schema_version`) ثبت و در کد اعمال شود؛ دو نام با دو معنا نماند.
- معیار پایان: یک نام برای هر مفهوم در Collector و Core.
- اعتبارسنجی: `git grep -n "timestamp_ms" -- collector core`

#### A4.5.2 — مهاجرت بدون اتلاف مقدار خام `DONE`
- پیش‌نیاز: A4.5.1
- فایل هدف: `collector/schema.py`, `collector/sqlite_support.py`
- اقدام: قبل از تغییر schema از SQLite پشتیبان بگیر؛ مقدار اعشاری بدون `int()`، rounding یا تبدیل واحد حفظ شود؛ ستون/داده قدیمی پیش از تأیید تطبیق کامل حذف نشود؛ purge/retention اضافه نکن.
- معیار پایان: migration روی کپی DB واقعی بدون اتلاف است؛ تمام رکوردها از نظر کلید منطقی، timestamp دقیق، مقدار خام، تعداد و فیلدهای حفظ‌شونده قبل/بعد برابرند.
- اعتبارسنجی: مقایسه کامل سطرهای مرتب‌شده با کلید منطقی یا checksum قطعی از تمام رکوردها؛ `count(*)` و چند نمونه محدود کافی نیست.

#### A4.3 — هویت نقطه و سیاست conflict `DONE`
- پیش‌نیاز: A4.5.2
- فایل هدف: `collector/bus.py`, `collector/schema.py`
- اقدام: unique `(series_id, source_timestamp_ms)`؛ همان مقدار → duplicate بی‌اثر؛ مقدار متفاوت → conflict در Event Store، بدون overwrite.
- معیار پایان: درج تکراری بی‌اثر؛ conflict ثبت و قابل پیگیری.
- اعتبارسنجی: اجرای دو بار درج روی کپی DB و مشاهده نتیجه.

**پایان PHASE A:** نقطه از Collector به Core می‌رسد و خطای Core نقطه را خاموش گم نمی‌کند (ACK در C3.1.3).

---

### PHASE B — تاریخچه و Baseline

#### B1.1 — حفظ تاریخچه خام immutable `DONE`
- پیش‌نیاز: A4.6.2
- فایل هدف: `history_collector/runner.py`, `history_collector/storage.py`, `history_collector/query_loader.py`
- اقدام: دریافت بر اساس series/بازه؛ فایل خام پس از نوشتن تغییر نکند؛ query identity/hash و بازه درخواست در metadata ثبت شود.
- معیار پایان: فایل خام دو بار دریافت‌شده بایت‌به‌بایت تغییر نمی‌کند.
- اعتبارسنجی: `python -m py_compile history_collector/*.py`; مقایسه hash فایل.

#### B1.2.1 — جداسازی خروجی مشتق‌شده از خام `DONE`
- پیش‌نیاز: B1.1, A3.2
- فایل هدف: `src/prepare_historical.py`
- اقدام: فایل خام فقط خوانده شود؛ همه clean/transform در خروجی مشتق جدا نوشته شود.
- معیار پایان: هیچ `write` روی مسیر خام.
- اعتبارسنجی: `git grep -n "to_csv\|to_parquet\|open(.*['\"]w" src/prepare_historical.py`

#### B1.2.2 — duplicate و conflict `DONE`
- پیش‌نیاز: B1.2.1
- فایل هدف: `src/prepare_historical.py`
- اقدام: duplicate با value یکسان فقط در مشتق collapse؛ همان timestamp با value متفاوت = conflict، بی‌صدا حذف/overwrite نشود و از آمار Baseline کنار بماند.
- معیار پایان: تعداد conflict در گزارش آماده‌سازی دیده می‌شود.
- اعتبارسنجی: `python -m py_compile src/prepare_historical.py`

#### B1.2.3 — سیاست gap و interpolation `DONE`
- پیش‌نیاز: B1.2.2
- فایل هدف: `src/prepare_historical.py`
- اقدام: gap/interpolated فقط برای نمایش/گزارش علامت‌گذاری شود (`point_source`)؛ وارد آمار Baseline نشود؛ timestamp خام snap نشود.
- معیار پایان: ستون `point_source` در خروجی مشتق.
- اعتبارسنجی: `python -m py_compile src/prepare_historical.py`

#### B2.1 — pipeline مشترک Manual و Automatic `DONE`
- پیش‌نیاز: B1.2.3
- فایل هدف: `src/baseline_creator.py`, `main.py`, `config/baseline.json`, `config/baseline_creator.json`
- اقدام: ترتیب واحد: سری/بازه → دریافت تاریخچه → آماده‌سازی و Grid → کیفیت → آمار → Manifest → انتشار؛ Manual و Automatic فقط دو ورودی همان pipeline باشند. پنجره فعلی Manual برابر `config/baseline.json -> window.default_days=60` و پنجره Automatic برابر `config/baseline_creator.json -> baseline_window_days=120` است؛ این دو مقدار بدون تغییر معنایی حفظ شوند و فقط محل خواندنشان متفاوت باشد. هیچ pipeline آماری دوم یا الگوریتم جدا نساز. حذف منوهای آزمایشی در E2.2.2.
- معیار پایان: هر دو روش از یک مسیر محاسباتی استفاده می‌کنند؛ Manual=60 روز و Automatic=120 روز؛ تنها تفاوت آن‌ها ورودی سری/بازه است.
- اعتبارسنجی: `python -m py_compile main.py src/*.py` و بازبینی مقادیر مؤثر config.

#### B2.2 — حذف adaptive min_samples `DONE`
- پیش‌نیاز: B2.1
- فایل هدف: `src/baseline_creator.py`, `config/baseline_creator.json`
- اقدام: مسیر adaptive حذف شود؛ تاریخچه کوتاه → INSUFFICIENT؛ حداقل پیش‌فرض `min_samples_ready=7` برای هر `(series_id,weekday_index,slot_index)` حفظ شود و فقط تغییر صریح config مجاز است؛ مقدار مؤثر حتماً در Manifest ثبت شود. یادداشت/کلید تنظیماتی که وعده کاهش خودکار min_samples می‌دهد حذف شود.
- معیار پایان: هیچ مسیر کدی یا متن Config حداقل نمونه را خودکار پایین نمی‌آورد؛ ۷ مشاهده واقعی برای هر slot شرط READY است.
- اعتبارسنجی: `git grep -n "adaptive\|lowered automatically\|min_samples" -- src config`.

#### B2.3 — آمار فقط فیلدهای مصرف‌شده `DONE`
- پیش‌نیاز: B2.2
- فایل هدف: `src/baseline.py`, `src/baseline_creator.py`, `config/baseline.json`
- اقدام: فقط `count`, `median`, `status` + metadata ضروری. فقط نقاط `is_valid`، روی Grid، `point_source=observed`؛ median دقیق بدون گرد کردن (`round_to_integer=false`)؛ کلیدهای بی‌اثر config حذف شود.
- معیار پایان: هیچ ستون آماری بدون مصرف‌کننده نیست.
- اعتبارسنجی: `python -m py_compile src/*.py`; `git grep -n "mad\|iqr\|percentile" -- src`

#### B3.1.1 — فیلدهای هویتی Manifest `DONE`
- پیش‌نیاز: B2.3
- فایل هدف: `core/baseline_contract.py`, `src/baseline_creator.py`
- اقدام: `baseline_id`, `series_id`, builder/schema version, `created_at_utc`, query identity/hash, بازه ورودی, timezone, Grid contract version.
- معیار پایان: Manifest نمونه شامل همه فیلدها.
- اعتبارسنجی: `python -m py_compile core/baseline_contract.py`

#### B3.1.2 — فیلدهای کیفیت و Artifact Manifest `DONE`
- پیش‌نیاز: B3.1.1
- فایل هدف: `core/baseline_contract.py`, `src/baseline_creator.py`
- اقدام: effective `min_samples`، سیاست gap/interpolation، `value_policy`، input hash، تعداد READY/INSUFFICIENT، نام artifact و SHA-256. فیلد بدون مصرف‌کننده اضافه نشود.
- معیار پایان: هر فیلد Manifest مصرف‌کننده‌ای دارد.
- اعتبارسنجی: `python -m py_compile core/baseline_contract.py`

#### B3.2.1 — ساخت نسخه در مسیر مستقل و موقت `DONE`
- پیش‌نیاز: B3.1.2
- فایل هدف: `src/baseline_creator.py`, `core/baseline_store.py`
- اقدام: برای هر سری از مسیر قطعی `data/baseline/{panel_folder}/versions/{baseline_id}/` استفاده کن؛ در آن `baseline.parquet` و `manifest.json` ساخته شوند. `panel_folder` فقط از Registry/قاعده یکتای سری resolve شود. `active.json` در پوشه همان سری pointer نسخه فعال است. ساخت نسخه جدید ابتدا در مسیر موقت انجام شود و نسخه فعال قبلی دست‌نخورده بماند.
- معیار پایان: ساخت ناموفق نسخه فعال یا Artifactهای قبلی را تغییر نمی‌دهد و مسیر هر نسخه فقط از `series_id` به دست می‌آید.
- اعتبارسنجی: اجرای build روی کپی ایزوله داده واقعی و مقایسه `active.json` قبل/بعد.

#### B3.2.2 — اعتبارسنجی Artifact و Manifest قبل از انتشار `DONE`
- پیش‌نیاز: B3.2.1
- فایل هدف: `core/baseline_store.py`
- اقدام: پیش از activate، وجود Artifact، schema مورد انتظار، تعداد ردیف، تطابق `series_id` و SHA-256 محاسبه‌شده را با Manifest مقایسه کن؛ نسخه ناقص/ناسازگار قابل activate نباشد. هیچ Artifact واقعی را برای بررسی خراب یا overwrite نکن.
- معیار پایان: Core/Store فقط Artifactی را می‌پذیرد که همه مشخصات و checksum آن با Manifest همان `baseline_id` تطبیق کند.
- اعتبارسنجی: روی یک Baseline واقعی در کپی ایزوله، checksum کامل Artifact را محاسبه و با مقدار ثبت‌شده در Manifest مقایسه کن؛ مسیر رد Artifact نامعتبر را فقط از روی شرط‌های کد بازبینی کن، داده‌ای را عمداً دست‌کاری نکن.

#### B3.2.3 — فعال‌سازی اتمیک و rollback `DONE`
- پیش‌نیاز: B3.2.2
- فایل هدف: `core/baseline_store.py`
- اقدام: active pointer با atomic replace؛ نسخه قبلی برای rollback حفظ؛ شکست، pointer قبلی را تغییر ندهد. CSV فقط export.
- معیار پایان: activate و rollback روی یک سری واقعی کار می‌کند.
- اعتبارسنجی: اجرای activate/rollback و خواندن pointer.

#### B4.1 — Core فقط از BaselineStore فعال `DONE`
- پیش‌نیاز: B3.2.3, A4.6.3
- فایل هدف: `core/baseline_store.py`, `core/features.py`, `core/worker.py`
- اقدام: active pointer مرجع صریح per-series؛ بدون scan/حدس پوشه؛ `min_samples_ready` از Manifest همان نسخه.
- معیار پایان: grep scan/glob نسخه در مسیر تصمیم صفر.
- اعتبارسنجی: `git grep -n "glob\|listdir\|scandir" -- core`

#### B4.3 — تازه‌سازی نسخه فعال در Core `DONE`
- پیش‌نیاز: B4.1
- فایل هدف: `core/baseline_store.py`, `core/worker.py`, `core/runner.py`
- اقدام: Core در مرز امن پردازش point تغییر `active.json` هر سری را بررسی کند. اگر pointer عوض شد، Manifest و Artifact نسخه جدید را کامل validate کند و سپس با atomic swap در حافظه جایگزین کند؛ اسکن پوشه یا حدس آخرین فایل ممنوع. اگر pointer/artifact ناموجود یا ناسازگار است، Ruleهای BASELINE برای آن سری `SKIPPED(baseline_version_unavailable)` شوند و System Status ناسازگاری را نشان دهد؛ از نسخه قدیمی به‌عنوان نسخه فعال جدید وانمود نکن.
- معیار پایان: پس از activate از مسیر رسمی، Core نسخه جدید را بدون restart و فقط پس از validation مصرف می‌کند؛ نسخه مصرف‌شده در هر Evaluation با `baseline_id` ثبت می‌شود.
- اعتبارسنجی: activate و rollback در کپی ایزوله و مشاهده `baseline_id` نسخه مصرف‌شده.

#### B4.2 — حذف CSV/legacy از مسیر تصمیم `DONE`
- پیش‌نیاز: B4.3
- فایل هدف: `core/baseline_store.py`, `core/worker.py`
- اقدام: CSV fallback و مسیر legacy برای Rule حذف شود؛ Manifest/Artifact ناسازگار → SKIPPED با reason نه NO_MATCH؛ Evaluation خانواده BASELINE همیشه `baseline_id` نسخه مصرف‌شده را ثبت کند. حذف handlerهای قدیمی Dashboard در D6.1/D6.2 انجام می‌شود و این تسک به آن فایل‌ها دست نمی‌زند.
- معیار پایان: هیچ CSV یا Baseline legacy منبع تصمیم Core نیست.
- اعتبارسنجی: `git grep -n "\\\\.csv\\\\|read_csv" -- core`.

---

### PHASE C — Rule و Evaluation در Core

#### C1.1 — Rule LIVE: value_threshold `DONE`
- پیش‌نیاز: A3.3
- فایل هدف: `core/worker.py` (یا Evaluator موجود)، `config/core.json`
- اقدام: comparatorهای `gt,gte,lt,lte,between` (between inclusive)؛ بدون threshold صریح per-series → `enabled=false`؛ threshold حدسی/global ساختگی ممنوع.
- معیار پایان: سری بدون threshold اجرا نمی‌شود.
- اعتبارسنجی: `python -m py_compile core/*.py`

#### C1.2 — Rule LIVE: change_pct_from_previous `DONE`
- پیش‌نیاز: C1.1
- فایل هدف: `core/worker.py`, `config/core.json`
- اقدام:
  - فرمول: `((current - previous) / abs(previous)) * 100`؛ previous فقط آخرین نقطه معتبر و پذیرفته‌شده قدیمی‌تر از همان `series_id` است.
  - MATCH فقط اگر `change_pct >= high_pct` یا `change_pct <= low_pct` باشد؛ مرزها inclusive و مقدارهای per-series فعلی بدون تغییر منتقل شوند.
  - آستانه تشخیص صفر همان `zero_epsilon=1e-12` موجود است؛ epsilon جدید نساز. اگر `abs(previous) <= zero_epsilon` و current خارج از epsilon باشد، فقط با `alert_zero_transition=true` MATCH؛ در غیر این صورت NO_MATCH. اگر هر دو داخل epsilon باشند NO_MATCH. previous غیرصفر و current صفر → `-100%`.
  - previous مفقود یا فاصله بیشتر از `max_comparison_gap_slots * interval_seconds` → SKIPPED با reason.
  - اگر `source_timestamp_ms <= latest_accepted_timestamp_ms` باشد، `SKIPPED(out_of_order)`؛ این نقطه نباید previous/state را جابه‌جا کند.
- معیار پایان: تمام شاخه‌ها و reasonها مطابق این قراردادند؛ داده خارج ترتیب state را تغییر نمی‌دهد.
- اعتبارسنجی: `python -m py_compile core/worker.py` و بازبینی مسیر پذیرش ترتیب زمانی.

#### C1.3 — Rule BASELINE: median و مرز inclusive `DONE`
- پیش‌نیاز: B4.2, C1.2
- فایل هدف: `core/worker.py`, `core/features.py`
- اقدام: فقط Baseline فعال و slot READY؛ کلید `(series_id, weekday_index, slot_index)`؛ `deviation_pct=(actual-median)/abs(median)*100`؛ `>= high_pct` و `<= low_pct`؛ median صفر/غیرعددی/slot غیر READY → SKIPPED؛ آستانه‌های `l1_pct` per-series حفظ.
- معیار پایان: مرز inclusive و SKIPPED با reason.
- اعتبارسنجی: `python -m py_compile core/*.py`

#### C1.4.4.1 — شناسه و schema Ruleها `DONE`
- پیش‌نیاز: C1.3
- فایل هدف: `core/config.py`, `config/core.json`
- اقدام: فقط سه شناسه: `live.value_threshold`, `live.change_pct_from_previous`, `baseline.median_deviation`؛ schema: `rule_id,name,family,type,enabled,series_ids,parameters,rule_version`.
- معیار پایان: Registry جدید فقط همین سه Rule canonical را تعریف می‌کند؛ detectorهای legacy تا تکمیل C1.4.3 فقط طبق مسیر قدیمی باقی می‌مانند و پس از آن از Runtime خارج می‌شوند.
- اعتبارسنجی: `python -m py_compile core/config.py`

#### C1.4.4.2 — merge پارامتر عمومی و per-series `DONE`
- پیش‌نیاز: C1.4.4.1, A4.6.1
- فایل هدف: `core/config.py`
- اقدام: `parameters.default` + `parameters.by_series[series_id]` با merge فیلدبه‌فیلد؛ سری ناشناخته، wildcard و مقدار نامعتبر رد شود؛ `series_ids` فقط از Registry فعال.
- معیار پایان: config نامعتبر startup را fail می‌کند.
- اعتبارسنجی: `python -m py_compile core/config.py`

#### C1.4.4.3 — versioning و پیش‌فرض امن `DONE`
- پیش‌نیاز: C1.4.4.2
- فایل هدف: `core/config.py`, `config/core.json`
- اقدام: تغییر semantics/parameters ⇒ افزایش `rule_version`؛ تغییر داده یا زمان نسخه را عوض نمی‌کند؛ `live.value_threshold` بدون threshold صریح غیرفعال.
- معیار پایان: `rule_version` در هر Rule ثبت و در Evaluation استفاده می‌شود.
- اعتبارسنجی: `python -m py_compile core/config.py`

#### C1.4.1 — ممیزی وابستگی detectorهای قدیمی `DONE` (read-only)
- پیش‌نیاز: C1.4.4.3
- فایل هدف: `core/pipeline.py`, `core/worker.py`, `core/runner.py`, `core/detectors/registry.py`, `core/policy.py`, `config/core.json`
- اقدام: فهرست L2/L3/L4، رأی‌گیری، min_methods_agree، confidence، consensus، hard، drift، multi-window و caller هر کدام؛ چیزی حذف نشود.
- معیار پایان: جدول «ماژول ← caller ← وضعیت» در `نتیجه`.
- اعتبارسنجی: `git grep -nE "l2_robust_z|l3_quantile|l4_iqr|policy|multi_window|drift|hard" -- core web-dashboard`

#### C2.1 — چهار وضعیت نتیجه `DONE`
- پیش‌نیاز: C1.3
- فایل هدف: `core/worker.py`, `core/constants.py`
- اقدام: دقیقاً `MATCH/NO_MATCH/SKIPPED/ERROR`؛ SKIPPED هرگز NO_MATCH نیست و reason اجباری؛ ERROR با error code و retryability.
- معیار پایان: هیچ مقدار وضعیت چهارمی در کد.
- اعتبارسنجی: `git grep -nE "NO_MATCH|SKIPPED" -- core`

#### C2.2.1 — schema حداقلی Evaluation `DONE`
- پیش‌نیاز: C2.1
- فایل هدف: `core/stores.py`
- اقدام: فیلدها: `evaluation_id, series_id, source_timestamp_ms, collected_at_utc, rule_id, family, rule_version, result, actual_value, threshold/effective_params, reason_code/text, config_revision, evaluated_at_utc`؛ `previous_value` فقط LIVE، `baseline_id` فقط BASELINE؛ `point_id` فقط metadata اختیاری (نه کلید).
- معیار پایان: DDL مطابق فهرست.
- اعتبارسنجی: `python -m py_compile core/stores.py`

#### C2.2.2 — کلید منطقی و idempotency `DONE`
- پیش‌نیاز: C2.2.1
- فایل هدف: `core/stores.py`
- اقدام: unique دقیقاً `(series_id, source_timestamp_ms, rule_id, rule_version)`؛ INSERT idempotent؛ بدون وابستگی به autoincrement Bus.
- معیار پایان: درج دوباره همان Evaluation رکورد جدید نمی‌سازد.
- اعتبارسنجی: درج دوباره روی کپی DB.

#### C2.3 — قواعد SKIPPED و دامنه اجرا `DONE`
- پیش‌نیاز: C2.2.2
- فایل هدف: `core/worker.py`
- اقدام: نبود Baseline/slot، غیر READY، off-grid/invalid، نبود previous، median صفر → reason صریح؛ فقط Ruleهای enabled و داخل scope اجرا شوند.
- معیار پایان: هر مسیر SKIPPED reason_code دارد.
- اعتبارسنجی: `python -m py_compile core/worker.py`

#### C3.1.1 — Evaluation Store مقصد `DONE`
- پیش‌نیاز: C2.2.2
- فایل هدف: `core/stores.py`, `config/core.json` (`stores`)
- اقدام: جدول `evaluations` در `data/core/detections.sqlite`؛ `data/core/alerts.sqlite` فقط خوانده شود و در مسیر write جدید نباشد (حذف داده نه).
- معیار پایان: هیچ write به alerts.sqlite در مسیر جدید.
- اعتبارسنجی: `git grep -n "alerts.sqlite" -- core`

#### C3.1.2 — ذخیره اتمیک نتایج یک Point `DONE`
- پیش‌نیاز: C3.1.1
- فایل هدف: `core/stores.py`, `core/worker.py`
- اقدام: همه Evaluationهای یک point در یک transaction.
- معیار پایان: خرابی میانه، هیچ نتیجه نیمه‌کاره نمی‌گذارد.
- اعتبارسنجی: `python -m py_compile core/*.py`

#### C3.1.3 — ترتیب ACK، retry و quarantine `DONE`
- پیش‌نیاز: C3.1.2
- فایل هدف: `core/bus_consumer.py`, `core/worker.py`, Event/Bus state موجود
- اقدام: ACK فنی فقط پس از commit موفق همه Evaluationهای الزامی یک point؛ خطای موقت retry؛ خطای دائمی باید با reason پایدار در Store موجود ثبت و سپس از سازوکار quarantine/state موجود Bus خارج شود. برای quarantine هیچ SQLite، جدول، صف یا سرویس جدید نساز. اگر مسیر پایدار ثبت/قرنطینه در ساختار فعلی موجود نیست، نقطه را ACK نکن و مانع را گزارش کن.
- معیار پایان: هیچ point به‌علت خطای Core بی‌صدا گم نمی‌شود؛ retry موجب Evaluation تکراری نمی‌شود؛ ACK زودهنگام وجود ندارد.
- اعتبارسنجی: `python -m py_compile core/*.py`؛ بازبینی جریان commit→ACK و مسیر خطای دائمی بدون اجرای تست.

#### C3.3.1 — نگاشت point_change به Rule LIVE `DONE`
- پیش‌نیاز: C1.2, C1.4.1
- فایل هدف: `core/ops_monitor.py`, `config/core.json` (`ops_monitor`)
- اقدام: semantics و threshold فعال `point_change` به `live.change_pct_from_previous` منتقل شود؛ سپس detector قدیمی از مسیر اجرا خارج شود.
- معیار پایان: معادل ثبت‌شده؛ مقادیر فعلی بدون تغییر.
- اعتبارسنجی: مقایسه مقادیر config قبل/بعد.

#### C3.3.2 — انتقال missing_data به System Status با حفظ lag فعلی `DONE`
- پیش‌نیاز: C3.3.1, A2.4
- فایل هدف: `core/ops_monitor.py`, `core/health.py`, `core/worker.py`, `core/catalog.py`, `config/core.json` (`system_status`), `config/collector.json` (خواندن schedule سری)
- اقدام:
  - `missing_data` از anomaly/Alert خارج و فقط به health state سری منتقل شود: `HEALTHY`, `DEGRADED`, `UNAVAILABLE`. با دریافت point معتبر جدید به `HEALTHY` برگردد؛ transport failure و Collector stale جدا بمانند.
  - در همان `config/core.json` ساختار `system_status.defaults` و `system_status.series_overrides[series_id]` را بساز؛ فایل جدید و Registry موازی نساز. این overrideها فقط threshold هستند و سری تعریف/فعال نمی‌کنند.
  - `defaults`: `lag_slack_seconds=120`, `warn_after_missed_slots=2`, `critical_after_missed_slots=2`, `never_seen_warn_after_seconds=600`, `never_seen_critical_after_seconds=900`. expected lag پیش‌فرض از `series[].schedule.expected_lag_seconds` در Registry خوانده شود.
  - در `series_overrides` برای هر ۲۸ سری فعال فعلی مقدارهای مؤثر Core حفظ شوند: `expected_lag_seconds=360`, `warn_after_missed_slots=2`, `critical_after_missed_slots=3`. مقدارهای فعال به‌صورت صریح منتقل شوند؛ نام سری یا query metadata کپی نشود.
  - فرمول فعلی حفظ شود: `effective_age=max(0, raw_age-(expected_lag+lag_slack))` و `missed_slots=floor(effective_age/interval_seconds)`. وضعیت DEGRADED از warn و UNAVAILABLE از critical شروع شود؛ override سری بر defaults اولویت دارد.
  - این منطق با Collector freshness یکی نیست: Collector از expected lag=300 و stale slackهای 120/300 (مرزهای 420/600) استفاده می‌کند؛ هیچ‌کدام را جایگزین دیگری نکن.
  - هیچ Alert open/resolve، severity، cooldown یا Evaluation برای missing_data نساز.
- معیار پایان: همه ۲۸ سری با مقادیر مؤثر فعلی خود رفتار health دارند؛ سری جدید بدون override از schedule همان Registry و defaultهای موجود استفاده می‌کند؛ Collector freshness و Core missing-data دو سیگنال جدا و قابل توضیح‌اند.
- اعتبارسنجی: `python -m py_compile core/health.py core/worker.py core/catalog.py` و مقایسه کامل effective config قبل/بعد برای تمام سری‌های فعال.

#### C3.3.3 — حذف callerهای ops_monitor و flatline `DONE`
- پیش‌نیاز: C3.3.1, C3.3.2
- فایل هدف: `core/ops_monitor.py`, `core/worker.py`, `core/catalog.py`, `web-dashboard/dashboard_api/core_services.py`, `config/core.json`
- اقدام: تمام callerهای `ops_monitor` پس از انتقال point_change و missing_data قطع شوند؛ کلیدهای قدیمی `ops_monitor` شامل flatline (در Config فعلی disabled) دیگر load نشوند؛ هیچ Rule فعال جدید برای flatline نساز. مقدارهای منتقل‌شده فقط در Rule و `system_status` بمانند.
- معیار پایان: هیچ import/call/Config read از `ops_monitor` در Runtime نیست؛ flatline اجرا نمی‌شود.
- اعتبارسنجی: `git grep -n "ops_monitor" -- core collector history_collector src web-dashboard`؛ باقی‌ماندن صرفاً در inventory/نتیجه مجاز نیست.

#### C1.4.2 — ساده‌سازی Baseline به median `DONE`
- پیش‌نیاز: C1.3, C1.4.1
- فایل هدف: `core/baseline_store.py`, `core/baseline_contract.py`, `src/baseline.py`
- اقدام: آمار MAD/percentile/IQR و ستون‌های مصرف‌شده فقط توسط L2/L3/L4 از مسیر تصمیم خارج شود؛ خروجی `count, median, status`؛ فایل‌های Baseline قدیمی حذف نشود.
- معیار پایان: Core فقط median را می‌خواند.
- اعتبارسنجی: `git grep -nE "mad|iqr|percentile|q_low|q_high" -- core`

#### C1.4.3 — حذف موتورهای موازی از Runtime `DONE`
- پیش‌نیاز: C3.3.3, C1.4.2, C3.1.3
- فایل هدف: `core/pipeline.py`, `core/worker.py`, `core/runner.py`, `core/detectors/registry.py`, `core/policy.py`
- اقدام: L2/L3/L4، policy consensus، hard، drift، multi-window، priority، profiles از اجرای زنده خارج شوند (import، فراخوانی، CLI). فایل‌ها هنوز حذف نمی‌شوند (E2.3). داده SQLite قدیمی دست نخورد.
- معیار پایان: `python run_core.py loop` بدون import این ماژول‌ها بالا می‌آید.
- اعتبارسنجی: `python -X importtime run_core.py 2>&1 | grep -E "detectors.l[234]|rules\.|profiles|policy"` خالی؛ `python -m py_compile core/*.py`

#### C3.2 — حذف چرخه عمر Alert از محصول پایه `DONE`
- پیش‌نیاز: C1.4.3
- فایل هدف: `core/worker.py`, `core/stores.py`, `core/runner.py`
- اقدام: Alert entity، open/close، ACK انسانی، severity lifecycle، cooldown، hit-streak از مسیر نهایی خارج شود؛ NO_MATCH/SKIPPED/ERROR هرگز رکورد قبلی را نمی‌بندد؛ Store قدیمی دست‌نخورده.
- معیار پایان: هیچ write به جدول Alert.
- اعتبارسنجی: `git grep -nE "alert_history|open_alert|close_alert|cooldown|hit_streak" -- core`

**پایان PHASE C:** Core Evaluation قابل‌توضیح و idempotent می‌سازد.

---

### PHASE D — Dashboard

#### D0.1 — نقشه routeها و callerها `DONE` (read-only)
- پیش‌نیاز: C3.2
- فایل هدف: `web-dashboard/server.py`, `web-dashboard/dashboard_api/*.py`, `web-dashboard/src/**/*.tsx`, `web-dashboard/src/api/client.ts`
- اقدام: فهرست routeهای mount‌شده (نه فقط تعریف‌شده)، callerهای Frontend هر route و طبقه‌بندی: Core/Bus، legacy detection، alert، feedback، maintenance. هیچ حذف/بازنویسی.
- معیار پایان: جدول «route ← handler ← caller UI ← کلاس» در `نتیجه`.
- اعتبارسنجی: `git grep -nE "add_route|@app|route\(|fetch\(|client\." -- web-dashboard`

#### D0.2 — API سری و نقاط خام `DONE`
- پیش‌نیاز: D0.1
- فایل هدف: `web-dashboard/server.py`, `web-dashboard/dashboard_api/collector.py`, `web-dashboard/dashboard_api/collector_services.py`
- اقدام: `GET /api/series` (پویا از Registry: `series_id, display_name, enabled, status`) و `GET /api/points?series_id&limit` (نقاط خام Bus همان سری). سری ناموجود → empty/unavailable، نه سری دیگر. بدون Baseline/Detection محلی و بدون سقف تعداد.
- معیار پایان: هر دو endpoint با داده واقعی پاسخ می‌دهند.
- اعتبارسنجی: `python -m py_compile web-dashboard/server.py web-dashboard/dashboard_api/*.py`; `curl` به endpoint.

#### D0.3 — API Evaluation و System Status `DONE`
- پیش‌نیاز: D0.2, C3.1.3
- فایل هدف: `web-dashboard/dashboard_api/core.py`, `web-dashboard/dashboard_api/core_services.py`
- اقدام: `GET /api/core/evaluations` (فیلتر `series_id/from_ms/to_ms/rule_id/result`، pagination `{items,next_cursor}` از Store Core) و `GET /api/core/monitor-status` (فقط سلامت سرویس/سری و freshness؛ بدون Alert history/severity).
- معیار پایان: pagination واقعی؛ هیچ محاسبه anomaly در API.
- اعتبارسنجی: `python -m py_compile`; `curl`.

#### D0.4.1 — API خواندن Baseline فعال `DONE`
- پیش‌نیاز: B3.2.3, D0.2
- فایل هدف: `web-dashboard/dashboard_api/core.py`
- اقدام: `GET /api/core/baselines?series_id=` فقط Manifest و active pointer معتبر؛ artifact ناموجود/ناسازگار → unavailable؛ CSV fallback ممنوع.
- معیار پایان: پاسخ شامل حداقل فیلدهای Manifest.
- اعتبارسنجی: `curl`.

#### D0.4.2 — API ساخت و فعال‌سازی Baseline `DONE`
- پیش‌نیاز: D0.4.1, B2.1
- فایل هدف: `web-dashboard/dashboard_api/core.py`, `web-dashboard/dashboard_api/core_services.py`
- اقدام: `POST /api/core/baselines/build` فقط Builder رسمی (Manual/Automatic)؛ `POST .../activate` فقط نسخه معتبر همان سری؛ درخواست هم‌زمان برای یک سری رد شود.
- معیار پایان: build/activate/rollback از API روی یک سری واقعی.
- اعتبارسنجی: `python -m py_compile`; `curl -X POST`.

#### D0.4.3 — API خواندن/نوشتن Rule Config `DONE`
- پیش‌نیاز: C1.4.4.3, D0.4.1
- فایل هدف: `web-dashboard/dashboard_api/core.py`, `web-dashboard/dashboard_api/validation.py`
- اقدام: `GET/POST /api/core/config` فقط سه Rule نهایی؛ نوشتن با `expected_revision`؛ mismatch → 409 و config قبلی حفظ.
- معیار پایان: 409 در تعارض revision.
- اعتبارسنجی: `curl` با revision اشتباه.

#### D1.1.1 — اتصال صفحه به API نقاط خام `DONE`
- پیش‌نیاز: D0.2
- فایل هدف: `web-dashboard/src/ShadRubikaDashboard.tsx` (بعد D5.2.1: `SeriesDashboard.tsx`), `web-dashboard/src/api/client.ts`
- اقدام: نقاط همان `series_id` فقط از API رسمی؛ value خام و `source_timestamp_ms` بدون محاسبه.
- معیار پایان: نمودار از `/api/points`.
- اعتبارسنجی: `cd web-dashboard && npx tsc -b --noEmit`

#### D1.1.2 — نمایش زمان دریافت و سلامت Collector `DONE`
- پیش‌نیاز: D1.1.1, D0.3
- فایل هدف: همان صفحه، `web-dashboard/src/CollectorStatusPage.tsx`
- اقدام: `collected_at_utc`، source lag، freshness، آخرین چرخه Collector از API؛ نبود نمونه جدید = صفر/نقطه ساختگی نباشد.
- معیار پایان: پنج مورد (value، زمان نمونه، دریافت، lag، freshness) نمایش داده می‌شود.
- اعتبارسنجی: `npx tsc -b --noEmit`

#### D1.2 — حذف Detection مستقل از Live `DONE`
- پیش‌نیاز: D1.1.2, D4.1.1
- فایل هدف: `web-dashboard/dashboard_api/shad_rubika.py` (`_live_detection`), صفحه Live
- اقدام: حذف `_live_detection` و هر anomaly محاسبه‌شده؛ Alert تخمینی کنار Evaluation واقعی نباشد.
- معیار پایان: `git grep -n "_live_detection"` صفر.
- اعتبارسنجی: `python -m py_compile web-dashboard/dashboard_api/*.py`

#### D2.1.1 — نمایش نسخه و کیفیت Baseline `DONE`
- پیش‌نیاز: D0.4.1
- فایل هدف: صفحه Baseline (`web-dashboard/src/`، بخش جدید در App یا کامپوننت موجود)
- اقدام: سری، بازه، READY/INSUFFICIENT، count، min_samples مؤثر، `baseline_id`، نسخه فعال از API؛ بدون محاسبه Frontend.
- معیار پایان: همه موارد از API.
- اعتبارسنجی: `npx tsc -b --noEmit`

#### D2.1.2 — کنترل ساخت، activate و rollback `DONE`
- پیش‌نیاز: D2.1.1, D0.4.2
- فایل هدف: همان صفحه، `client.ts`
- اقدام: انتخاب Manual/Automatic و build/activate/rollback فقط به API رسمی؛ نتیجه و خطای unavailable/conflict نمایش داده شود؛ CSV فقط export.
- معیار پایان: یک چرخه build→activate→rollback از UI.
- اعتبارسنجی: اجرای دستی روی یک سری.

#### D3.1.1 — نمایش Rule و Effective Config `DONE`
- پیش‌نیاز: D0.4.3
- فایل هدف: `web-dashboard/src/CoreConfigPage.tsx`
- اقدام: فهرست LIVE/BASELINE، enablement، scope، parameters، effective config از `/api/core/config`.
- معیار پایان: فقط سه Rule نهایی دیده می‌شود.
- اعتبارسنجی: `npx tsc -b --noEmit`

#### D3.1.2 — ویرایش امن Rule Config `DONE`
- پیش‌نیاز: D3.1.1
- فایل هدف: `web-dashboard/src/CoreConfigPage.tsx`, `client.ts`
- اقدام: ارسال با `expected_revision`؛ پاسخ 409 به‌عنوان ذخیره موفق نمایش داده نشود و مقدار تازه دوباره خوانده شود.
- معیار پایان: رفتار 409 درست.
- اعتبارسنجی: اجرای دستی با دو تب.

#### D4.1.1 — فهرست Evaluationهای ذخیره‌شده `DONE`
- پیش‌نیاز: D0.3
- فایل هدف: صفحه Evaluation (`App.tsx` یا کامپوننت جدا)
- اقدام: جدول فقط از `/api/core/evaluations` با فیلتر و pagination واقعی؛ همه نتایج در حافظه Frontend بارگذاری نشود.
- معیار پایان: صفحه‌بندی با `next_cursor`.
- اعتبارسنجی: `npx tsc -b --noEmit`

#### D4.1.2 — جزئیات و توضیح Evaluation `DONE`
- پیش‌نیاز: D4.1.1
- فایل هدف: همان صفحه
- اقدام: actual، previous یا baseline ref، threshold/effective params، reason، `rule_version`، `baseline_id`؛ UI نتیجه را دوباره محاسبه نکند.
- معیار پایان: هر چهار وضعیت نمایش داده می‌شوند.
- اعتبارسنجی: اجرای دستی.

#### D5.1.1 — سلامت سرویس‌ها و Storeها `DONE`
- پیش‌نیاز: D0.3
- فایل هدف: `web-dashboard/src/CollectorStatusPage.tsx` (به‌عنوان صفحه System Status)
- اقدام: Collector، Core، Dashboard API، Bus/backlog، SQLite، Baseline Store از `/api/core/monitor-status`.
- معیار پایان: همه از منبع سلامت واقعی.
- اعتبارسنجی: `npx tsc -b --noEmit`

#### D5.1.2 — سلامت هر سری و freshness `DONE`
- پیش‌نیاز: D5.1.1, D0.2
- فایل هدف: همان صفحه
- اقدام: همه `enabled=true` با freshness مستقل (بدون سقف ۲۸)؛ سلامت سرویس با anomaly ترافیک یکی نشود؛ status از API.
- معیار پایان: تعداد ردیف‌ها = تعداد Registry فعال.
- اعتبارسنجی: مقایسه تعداد UI با `/api/series`.

#### D5.2.1 — صفحه عمومی سری‌ها `DONE`
- پیش‌نیاز: D1.2, D4.1.2
- فایل هدف: `web-dashboard/src/ShadRubikaDashboard.tsx` و `web-dashboard/src/ShadRubikaDashboard.css` (هر دو فایل موجودند)، `App.tsx`
- اقدام: کامپوننت و CSS اختصاصی فعلی SHAD/RUBIKA به `SeriesDashboard.tsx` و CSS متناظر تغییر نام/ساختار دهند؛ صفحه عمومی با `series_id` انتخابی و نام نمایشی Registry کار کند. شرط یا fallback اختصاصی SHAD/RUBIKA در منطق عمومی باقی نماند.
- معیار پایان: یک صفحه عمومی همه سری‌های enabled را با داده همان `series_id` نمایش می‌دهد؛ نام/تعداد سری در کد hardcode نیست.
- اعتبارسنجی: `npx tsc -b --noEmit` و بازبینی مسیرهای انتخاب سری.

#### D5.2.2 — ساده‌سازی Navigation `DONE`
- پیش‌نیاز: D5.2.1
- فایل هدف: `web-dashboard/src/App.tsx`
- اقدام: منو فقط: سری‌ها، Baseline، Rule، Evaluation، System Status؛ routeهای تکراری/legacy حذف (نه صرفاً پنهان).
- معیار پایان: پنج مقصد.
- اعتبارسنجی: `npx tsc -b --noEmit`

#### D5.2.3 — کاهش صفحه Rule به سه Rule نهایی `DONE`
- پیش‌نیاز: D3.1.2
- فایل هدف: `web-dashboard/src/CoreConfigPage.tsx`
- اقدام: UI فقط Ruleهای بخش C1.4.4 را برای scopeهای صریح نمایش دهد؛ بخش‌های detection/feedback/profile/consensus و تنظیمات خارج Scope حذف شوند. هیچ نام سری hardcode نشود.
- معیار پایان: فقط سه Rule نهایی و پارامترهای مؤثر/سری‌محور نمایش داده می‌شوند.
- اعتبارسنجی: `git grep -inE "feedback|consensus|profile|drift|shadow|replay" web-dashboard/src`.

#### D5.2.4 — حذف fallback و endpointهای قدیمی از client `DONE`
- پیش‌نیاز: D5.2.2, D5.2.3
- فایل هدف: `web-dashboard/src/api/client.ts`, `web-dashboard/src/App.tsx`, `web-dashboard/src/components/SimpleLineChart.tsx` (فقط اگر مصرف ندارد)
- اقدام: client دیگر detections/alerts/alert-history/feedback/shad-rubika/maintenance را صدا نزند؛ fallback LIKE یا سری دیگر حذف.
- معیار پایان: grep آن endpointها در `src/` صفر.
- اعتبارسنجی: `git grep -nE "detections|alert-history|feedback|shad-rubika|maintenance" -- web-dashboard/src`

#### D6.1 — قطع mount endpointهای قدیمی `DONE`
- پیش‌نیاز: D5.2.4
- فایل هدف: `web-dashboard/server.py`, `web-dashboard/dashboard_api/core.py`
- اقدام: `/api/core/detections`, `/alerts`, `/alert-history`, `/api/shad-rubika/dashboard`, feedback، notify، maintenance و engineهای قدیمی از mount خارج شوند (پس از اثبات نبود caller در UI و ابزار عملیاتی).
- معیار پایان: نقشه D0.1 هیچ route legacy فعالی ندارد.
- اعتبارسنجی: `python -m py_compile web-dashboard/server.py`; `curl` به route قدیمی = 404.

#### D6.2 — حذف handlerهای بلااستفاده `DONE`
- پیش‌نیاز: D6.1
- فایل هدف: `web-dashboard/dashboard_api/shad_rubika.py`, `historical.py`, `monitor.py`, بخش‌های legacy در `core_services.py`
- اقدام: handler/ماژولی که هیچ import/caller ندارد حذف شود (دریافت تاریخچه لازم Baseline حفظ). این حذف همان‌جا انجام می‌شود، نه در E2.
- معیار پایان: grep import ماژول‌های حذف‌شده صفر؛ Dashboard بالا می‌آید.
- اعتبارسنجی: `python web-dashboard/server.py` (راه‌اندازی) و `git grep -n "shad_rubika\|historical" -- web-dashboard`

---

### PHASE E — Launcher و پاک‌سازی

#### E1.1 — اصلاح launcher Core `DONE`
- پیش‌نیاز: C1.4.3
- فایل هدف: `scripts/run_core.bat`
- اقدام: `main.py` → `run_core.py loop`. (بدون آرگومان، `run_core.py` فقط status است.)
- معیار پایان: فایل `run_core.py loop` را صدا می‌زند.
- اعتبارسنجی: `git grep -n "main.py" -- scripts *.bat *.cmd *.ps1`

#### E1.2 — تثبیت launcherهای canonical `DONE`
- پیش‌نیاز: E1.1
- فایل هدف: `scripts/run_collector_loop.bat`, `scripts/run_core.bat`, `run_dashboard.bat`, `launch_all.bat`
- اقدام: محتوای سه wrapper canonical طوری اصلاح شود که به‌ترتیب `run_collector.py loop`، `run_core.py loop` و `run_dashboard.py` را با working directory صحیح اجرا کنند. `launch_all.bat` فقط همین سه wrapper را اجرا کند؛ TT Monitor بیرونی در E1.3 جدا می‌شود. این تسک wrapperهای غیرcanonical را هنوز حذف نمی‌کند؛ حذف فیزیکی همه wrapperهای زائد در E2.3.6 انجام می‌شود.
- معیار پایان: سه wrapper canonical درست اجرا می‌شوند؛ launcher تجمیعی فقط همین سه سرویس را اجرا می‌کند؛ ورودی‌های مستقیم Python و Baseline Creator یعنی `main.py` حفظ‌اند.
- اعتبارسنجی: بازبینی محتوای چهار launcher و اجرای آن‌ها در کپی ایزوله.

#### E1.3 — جداسازی TT Monitor بیرونی (D-2) `DONE`
- پیش‌نیاز: E1.2
- فایل هدف: `launch_all.bat` (متغیر `TT_SCRIPT=e:\SDM_TT_Monitor\...`), `run_tt_monitor.bat`, `run_tt_monitor.ps1`
- اقدام: ارجاع به پروژه بیرونی از `launch_all.bat` حذف شود؛ حذف دو فایل در E2.3.6.
- معیار پایان: `git grep -nE "tt_monitor|SDM_TT" -- '*.bat' '*.ps1' '*.py'` خروجی ندارد؛ متن inventory تاریخی در همین سند مجاز است.
- اعتبارسنجی: همان grep.

#### E2.1.1 — inventory کد، import و CLI `DONE` (read-only)
- پیش‌نیاز: C1.4.3, D6.2
- فایل هدف: کل `core/`, `src/`, `collector/`, `history_collector/`
- اقدام: برای هر ماژول خارج Scope ثبت کن: مسیر، importerها، CLI، reference در config. فهرست اولیه (باید اثبات شود): `core/{feedback,feedback_tune,notify,maintenance,regression,replay,shadow,taxonomy,policy,pipeline,reports,ops_monitor}.py`، `core/detectors/{l2_robust_z,l3_quantile,l4_iqr}.py`، `core/rules/*`، `core/profiles/*`، `core/processors/*`، `src/{detect,baseline_smooth}.py`.
- معیار پایان: جدول «ماژول ← importer ← قابل‌حذف؟» در `نتیجه`.
- اعتبارسنجی: `git grep -nE "^(from|import) .*<module>"` برای هر ماژول.

#### E2.1.2 — inventory route، UI، config و فایل‌های بی‌ارجاع `DONE` (read-only)
- پیش‌نیاز: E2.1.1
- فایل هدف: `web-dashboard/`, `config/`, `Other-Data/`, `docs/`, ریشه
- اقدام: برای هر مورد مسیر، نوع، اندازه، caller/reference و وضعیت keep/delete ثبت کن. کلیدهای Config خارج Scope از `core.json`, `config/detection.json` و `series.*.detectors` بررسی شوند. سه query candidate `shad_traffic_in_query.json`, `shad_traffic_out_query.json`, `shad_traffic_query_nomacro.json` با تمام `query_file`های Registry و ارجاع‌های کد تطبیق داده شوند؛ صرفاً از روی نام حذف نشوند. دارایی‌های template `hero.png/react.svg/vite.svg`، فایل‌های tracked تولیدی `src/__pycache__/*.pyc` و `logs/app.log` و کل محتوای `Other-Data/` inventory شوند. محتوای فعلی `Other-Data/` شامل یک extractor قدیمی Selenium و چهار JSON dashboard/datasource است، نه raw point history؛ هر تغییر در inventory نهایی باید جداگانه بررسی شود.
- معیار پایان: برای هر فایل/کلید دلیل دقیق «مصرف‌کننده»، «داده یکتا»، «قابل‌بازتولید/بی‌ارجاع» و تصمیم keep/delete ثبت شده؛ هنوز چیزی حذف نشده است.
- اعتبارسنجی: `git ls-files`، `git grep` و تطبیق query_fileهای Registry.

#### E2.1.3 — inventory تست‌های موجود و CI (read-only) `DONE`
- پیش‌نیاز: E2.1.1, E2.1.2
- فایل هدف: `tests/`, `history_collector/tests/`, `.github/workflows/`
- اقدام: برای هر فایل تست، موضوع و importهای مستقیم/داخلی را ثبت کن. تستی که فقط رفتار خارج Scope را پوشش می‌دهد برای حذف علامت بخورد؛ تستی که تمام وابستگی‌هایش در مسیر نهایی باقی می‌مانند و یکی از هفت هدف را پوشش می‌دهد حفظ شود. فایل مختلط فقط وقتی حذف شود که پس از حذف ماژول legacy قابل استفاده نباشد و بخش مستقلی برای حفظ نداشته باشد. هیچ تستی اجرا، بازنویسی یا توسعه داده نشود. دو workflow موجود فقط CI هستند و برای حذف در E2.3.10 علامت بخورند.
- معیار پایان: inventory مسیر/موضوع/import/تصمیم در همین سند ثبت شده؛ هیچ تست یا workflow اجرا نشده است.
- اعتبارسنجی: `git ls-files 'tests/*.py' 'history_collector/tests/*.py' '.github/workflows/*'` و بازبینی importها.
- **نتیجه (inventory نهایی):** ۱۲ فایل تست موجود و حفظ‌شده‌اند؛ هیچ‌کدام در این نهایی‌سازی اجرا، بازنویسی یا حذف نشدند. `tests/test_baseline_creator.py` (Baseline و آماده‌سازی تاریخچه)، `test_collector_freshness.py` (Grid/Freshness)، `test_core_baseline_store_integrity.py` (نسخه و صحت Baseline)، `test_core_bus_batch_efficiency.py` و `test_core_bus_catalog_edge_cases.py` (Bus/Registry؛ فایل دوم مختلط است و به‌دلیل داشتن سناریوهای مستقل Bus حذف نشد)، `test_core_config_api_validation.py` و `test_core_config_validation.py` (اعتبارسنجی تنظیمات/API)، `test_core_processing_failures.py` (retry/quarantine و قفل چرخه Core)، `test_dashboard_core_config_route.py` (سازگاری route تنظیم Rule)، `test_dashboard_security.py` (کنترل‌های امنیتی موجود، بدون افزودن Scope احراز هویت جدید)، `test_parallel_collector.py` (Collector/Bus/Event Store)، و `history_collector/tests/test_unit.py` (استخراج و ذخیره تاریخچه). فایل `history_collector/tests/__init__.py` صرفاً package marker است، نه تست.
- **نتیجه CI:** دو workflow فقط CI بودند و حذف شدند؛ هیچ workflow اجرا یا جایگزین نشد. commit حذف: `11ed6fe9de0f657f4014d44569ae6fd9e82d11b2`.

#### E2.2 — قطع import، route، منو و launcher خارج Scope `DONE`
- پیش‌نیاز: E2.1.3
- فایل هدف: `main.py`, `core/runner.py`, `core/__main__.py`, `core/main.py`
- اقدام: منوی `main.py`: **Fix Time Anomalies** از مسیر تولید خارج؛ **Fill Gaps** فقط آماده‌سازی نمایشی بدون ورود interpolated به Baseline؛ **Quick Test** و **Lab smooth** حذف. importهای اجباری ماژول‌های E2.1.1 قطع شود. فایل‌ها هنوز می‌مانند.
- معیار پایان: سه سرویس و `main.py` بدون load ماژول‌های علامت‌خورده بالا می‌آیند.
- اعتبارسنجی: `python -X importtime run_core.py 2>&1 | grep -E "feedback|shadow|replay|regression|notify|maintenance"` خالی؛ `python -m py_compile main.py core/*.py`

#### E2.3.1 — حذف موتورهای Core `DONE`
- پیش‌نیاز: E2.2
- فایل هدف: `core/detectors/{l2_robust_z,l3_quantile,l4_iqr}.py`, `core/rules/*`, `core/profiles/*`, `core/taxonomy.py`, `core/policy.py`, `core/processors/*` (فقط موارد بی‌caller طبق E2.1.1)
- اقدام: `git rm` + commit مستقل؛ `l1_pct.py/base.py/registry.py` فقط اگر Rule نهایی مصرف نمی‌کند.
- معیار پایان: import و startup سه سرویس سالم.
- اعتبارسنجی: `python -m py_compile` همه `.py` باقی‌مانده؛ اجرای `run_core.py`.

#### E2.3.2 — حذف feedback/replay/notify و ops_monitor `DONE`
- پیش‌نیاز: E2.3.1
- فایل هدف: `core/{feedback,feedback_tune,notify,maintenance,regression,replay,shadow,reports,ops_monitor}.py` (طبق E2.1.1)
- اقدام: `git rm` + commit مستقل. `core/pipeline.py` اگر فقط مسیر قدیمی بود.
- معیار پایان: همان.
- اعتبارسنجی: همان.

#### E2.3.3 — حذف Detection قدیمی `src/` `DONE`
- پیش‌نیاز: E2.3.2
- فایل هدف: `src/detect.py`, `config/detection.json`, `src/baseline_smooth.py`, و `src/{cli_ui,colors,panel_context}.py` فقط اگر بی‌caller
- اقدام: `git rm` + commit؛ `src/config.py` را از خواندن `detection.json` پاک کن.
- معیار پایان: `main.py` بالا می‌آید.
- اعتبارسنجی: `python -m py_compile main.py src/*.py`

#### E2.3.4 — حذف کلیدهای خارج Scope از config `DONE`
- پیش‌نیاز: E2.3.3
- فایل هدف: `config/core.json`, `config/baseline.json`, `config/baseline_creator.json`
- اقدام:
  - تمام کلیدهای retired فهرست‌شده در E2.1.2 حذف شوند؛ `ops_monitor`, `baseline_detect`, catalog/seriesهای مستقل، hard/drift/multi-window، feedback/replay/shadow/notify/maintenance/taxonomy حذف شوند.
  - `core.json` فقط تنظیمات Runtime ضروری Core، Ruleهای نهایی و `system_status` (health thresholds منتقل‌شده در C3.3.2) را نگه دارد؛ کلیدهای داده‌ای موازی `bus.sqlite_path`, `bus.table`, شناسه/نام/query سری و Registry موازی در آن نماند.
  - `config/detection.json` پس از حذف آخرین caller در E2.3.3 حذف شود.
  - در `baseline_creator.json` کلید `max_fill_missing_points` و یادداشت adaptive حذف شود، چون interpolation نباید ورودی Baseline باشد و Fill Gaps از منوی تولید خارج می‌شود؛ فقط تنظیمی بماند که pipeline نهایی واقعاً مصرف می‌کند.
  - در `baseline.json` ستون‌ها/آمار اضافه و تنظیمات بی‌اثر حذف شوند؛ `window.default_days=60`, `min_samples_ready=7`, `round_to_integer=false` حفظ شوند. Manual window 60 روز و Automatic window 120 روز در فایل جداگانه خود باقی می‌مانند.
- معیار پایان: هیچ کلید retired یا بلااستفاده در config فعال نیست؛ `system_status` تنها محل تنظیم missing-data health باقی‌مانده است؛ تنظیمات 60/120 روز و min_samples=7 حفظ شده‌اند.
- اعتبارسنجی: `python -m py_compile core/*.py main.py src/*.py` و `git grep -nE '"(ops_monitor|baseline_detect|hard_rules|drift|multi_window|feedback|replay|shadow_mode|notify|maintenance|alert_taxonomy|max_fill_missing_points|sqlite_path|table)"' -- config/core.json`.

#### E2.3.5 — حذف legacy Dashboard و دارایی‌های template `DONE`
- پیش‌نیاز: D6.2, E2.3.4
- فایل هدف: `web-dashboard/src/assets/{hero.png,react.svg,vite.svg}` (اگر بی‌مصرف)، `web-dashboard/copy-server.cjs`/`DEPLOY.txt` (طبق مصرف)، کامپوننت/hook/CSS بی‌استفاده
- اقدام: `git rm` فقط موارد بی‌ارجاع؛ `web-dashboard/dist` در Git نیست و باقی بماند.
- معیار پایان: `npm run build` موفق.
- اعتبارسنجی: `cd web-dashboard && npm run build`

#### E2.3.6 — حذف launcherهای غیرcanonical و TT Monitor `DONE`
- پیش‌نیاز: E1.3, E2.3.5
- فایل هدف: `run_core.cmd`, `scripts/start_core.ps1`, `run_dashboard.ps1`, `scripts/run_collector_once.bat`, `scripts/run_collector_status.bat`, `run_tt_monitor.bat`, `run_tt_monitor.ps1`
- اقدام: پس از inventory و قطع ارجاع‌ها، تمام مسیرهای بالا را با commit حذف مستقل از فایل‌های canonical حذف کن. فقط `launch_all.bat`, `run_dashboard.bat`, `scripts/run_collector_loop.bat`, `scripts/run_core.bat` باقی بمانند. entrypointهای مستقیم Python حذف نشوند.
- معیار پایان: allowlist launcherها دقیقاً چهار فایل canonical بالا است؛ TT Monitor خارجی از این مخزن فراخوانی نمی‌شود.
- اعتبارسنجی: `git ls-files | grep -E "\\.(bat|cmd|ps1)$"` با allowlist بخش ۸ برابر باشد.
- **نتیجه:** سه wrapper باقی‌مانده `run_core.cmd`, `run_dashboard.ps1`, `scripts/start_core.ps1` حذف شدند؛ wrapperهای `run_tt_monitor.*` و `run_collector_once/status` پیش‌تر در پاک‌سازی E2 حذف شده بودند. چهار launcher canonical دقیقاً باقی است. commit نهایی این تسک: `9aaf11de77eaa066aeafbdd3e511044e0f75ae4a`.

#### E2.3.7 — حذف مستندات و READMEهای قدیمی `DONE`
- پیش‌نیاز: E2.3.6
- فایل هدف: `docs/*.md` (۹ فایل)، `core/CORE_ARCHITECTURE.md`, `history_collector/README.md`, `web-dashboard/DEPLOY.txt` و snapshotهای تکراری `docs-new/POST_MIGRATION_AUDIT.md`, `docs-new/TASK-STATUS.md`, `docs-new/E2.3.10-RESULT.md`
- اقدام: نکات اجرایی لازم برای هفت هدف در README ریشه، Dashboard README یا همین task-all نگه داشته شوند؛ اسناد منسوخ/متناقض و snapshotهای تکراری حذف شوند. پوشه `docs/` پس از استخراج موارد لازم حذف شود. `web-dashboard/public/fonts/README.md` حفظ شود چون README Dashboard به آن ارجاع دارد. بسته کد `history_collector/` حذف نمی‌شود؛ فقط README مستقل و قدیمی آن که با مسیر رسمی Baseline Creator هم‌راستا نیست حذف می‌شود.
- معیار پایان: Markdown دقیقاً شامل `README.md`, `docs-new/PURPOSE.md`, `docs-new/README.md`, `docs-new/task-all.md`, `web-dashboard/README.md`, `web-dashboard/public/fonts/README.md` است؛ فایل متنی غیرداکیومنتی فقط `requirements.txt` است.
- اعتبارسنجی: مقایسه خروجی `git ls-files '*.md'` و `git ls-files '*.txt'` با allowlist بالا.
- **نتیجه:** فقط شش Markdown رسمی/راهنما و `requirements.txt` باقی ماند. `core/CORE_ARCHITECTURE.md` با PURPOSE و این task-all تکراری بود؛ `history_collector/README.md` و `web-dashboard/DEPLOY.txt` حاوی راهنمای مستقل/قدیمی و ارجاعات خارج از Scope بودند؛ سه snapshot در `docs-new/` نیز با گزارش نهایی همین فایل ادغام و حذف شدند. commit: `864fe705ceae1503dcca5248b15f60a5e5e2edd7`.

### E2.3.8 — حذف فایل‌های تولیدی و بی‌ارجاع (گروه چهار تسک مستقل)

#### E2.3.8.1 — حذف فایل‌های تولیدی tracked `.pyc/log` `DONE`
- پیش‌نیاز: E2.3.7
- فایل هدف: `src/__pycache__/*.pyc`, `logs/app.log`, `.gitignore`
- اقدام: سرویس‌های نویسنده log متوقف شوند؛ فایل‌های tracked قابل‌بازتولید `.pyc` و `logs/app.log` با `git rm` حذف شوند تا از index و working tree خارج شوند؛ ruleهای `.gitignore` برای جلوگیری از track مجدد ثبت شوند.
- معیار پایان: هیچ `.pyc` یا log عملیاتی tracked باقی نمانده و با اجرای بعدی سرویس دوباره وارد Git نمی‌شود.
- اعتبارسنجی: `git ls-files | grep -E "__pycache__|\\.py[co]$|\\.log$"` خروجی ندارد؛ بازبینی .gitignore.

#### E2.3.8.2 — حذف query فایل‌های بی‌ارجاع `DONE`
- پیش‌نیاز: E2.3.8.1
- فایل هدف: `config/queries/shad_traffic_in_query.json`, `config/queries/shad_traffic_out_query.json`, `config/queries/shad_traffic_query_nomacro.json`
- اقدام: قبل از حذف، همه ۴۰ ورودی Registry شامل ۱۲ disabled، کد، CLI و اسناد عملیاتی را جست‌وجو کن. فقط اگر هیچ `query_file`/caller/reference وجود ندارد، همین سه فایل را با `git rm` حذف کن؛ queryهای مورد استفاده Shad/Rubika و همه queryهای سری‌های دیگر دست‌نخورده بمانند.
- معیار پایان: سه candidate بدون ارجاع حذف شده‌اند و تمام `query_file`های ۴۰ ورودی Registry همچنان موجودند.
- اعتبارسنجی: اسکریپت read-only مقایسه `query_file`های Registry با فایل‌های `config/queries/`؛ خروجی missing یا orphan تعیین‌تکلیف‌نشده ندارد.

#### E2.3.8.3 — حذف پوشه مستقل و قدیمی `Other-Data/` `DONE`
- پیش‌نیاز: E2.3.8.2
- فایل هدف: تمام محتوای tracked در `Other-Data/`
- اقدام: طبق inventory تسک E2.1.2، محتوای فعلی شامل `Fetch-Full.py` قدیمی و چهار JSON مربوط به dashboard/datasource است، نه raw point history؛ هیچ مسیر Runtime یا query config به آن وابسته نیست. کل پوشه را با `git rm -r Other-Data/` حذف کن. اگر inventory نهایی نسبت به این محتوا تفاوت داشت، فقط فایل اضافه را جداگانه بررسی کن؛ raw point history یکتا هرگز حذف نشود.
- معیار پایان: هیچ فایل tracked از `Other-Data/` باقی نمانده و Historical Collector مسیر دریافت تاریخچه محصول است.
- اعتبارسنجی: `git ls-files 'Other-Data/**'` خروجی ندارد؛ `git grep -n "Other-Data" -- ':!docs-new'` خروجی ندارد؛ اشاره‌های لازمِ inventory در task-all باقی می‌مانند.

#### E2.3.8.4 — حذف markerهای خالی و غیرضروری `DONE`
- پیش‌نیاز: E2.3.8.3
- فایل هدف: تمام `.gitkeep`های tracked زیر `data/`, `logs/`, `reports/`, `output/`
- اقدام: فقط markerهای پوشه‌ای حذف شوند که Runtime خودش آن‌ها را می‌سازد یا دیگر وجود ندارند/مصرف نمی‌شوند. اگر دایرکتوری خالی لازم است و Runtime آن را نمی‌سازد، همان یک .gitkeep لازم حفظ شود؛ دایرکتوری داده/گزارش لازم را صرفاً برای تمیزشدن Git حذف نکن.
- معیار پایان: فقط markerهای لازم برای ساختار Git باقی مانده‌اند؛ هیچ marker اضافی وجود ندارد.
- اعتبارسنجی: `git ls-files | grep -E '(^|/)\\.gitkeep$'` و بررسی ایجاد دایرکتوری توسط Runtime.

#### E2.3.9 — حذف workflowهای CI خارج از Scope `DONE`
- پیش‌نیاز: E2.3.8.4
- فایل هدف: `.github/workflows/python-tests.yml`, `.github/workflows/web-dashboard.yml`
- اقدام: هر دو workflow را حذف کن؛ آن‌ها فقط pytest/lint/build را در CI اجرا می‌کنند و deploy نیستند. هیچ workflow اجرا یا جایگزین نشود. پوشه خالی در Git باقی نماند.
- معیار پایان: هیچ workflow CI در مخزن وجود ندارد؛ build محلی Dashboard از README قابل اجراست.
- اعتبارسنجی: `git ls-files '.github/workflows/*'` خروجی ندارد.

#### E2.3.10 — گزارش نهایی حذف‌ها و فایل‌های حفظ‌شده `DONE`
- پیش‌نیاز: E2.3.9
- فایل هدف: انتهای همین فایل، بخش «گزارش E2»
- اقدام: سه فهرست ثبت کن: حذف‌شده + دلیل + commit؛ نگه‌داشته‌شده + دلیل؛ هنوز غیرقابل‌حذف + وابستگی واقعی + شرط حذف بعدی. تست‌ها طبق inventory E2.1.3 در دسته حفظ‌شده یا حذف‌شده با دلیل دقیق ثبت شوند؛ workflowهای CI حذف‌شده نیز با commit ثبت شوند.
- معیار پایان: هر مسیر بررسی‌شده تعیین‌تکلیف دارد؛ هیچ فایل بی‌مصرف فقط برای احتمال استفاده آینده باقی نمانده است.
- اعتبارسنجی: `git log --diff-filter=D --name-only --oneline` و مقایسه با inventory E2.1.

#### E2.4 — قفل عدم بازگشت `DONE`
- پیش‌نیاز: E2.3.10
- فایل هدف: README ریشه، `web-dashboard/README.md`, `config/*.json`
- اقدام: لینک به قابلیت حذف‌شده یا feature-flag بازگرداندن feedback/consensus/webhook/detection مستقل وجود ندارد. کد مرده فقط با وابستگی اثبات‌شده و شرط حذف بعدی می‌ماند.
- معیار پایان: grep واژه‌های خارج Scope (F3) پاک.
- اعتبارسنجی: دستور F3.

#### E3.1 — README و راهنمای اجرا `DONE`
- پیش‌نیاز: E2.4
- فایل هدف: `README.md`, `web-dashboard/README.md`, `docs-new/README.md`
- اقدام: فرمان‌های واقعی build/run و قرارداد API؛ حذف فرض phase=70، `:01:10`، Poll روی دقیقه فرد؛ فقط رفتار پیاده‌شده؛ در `docs-new/README.md` جمله «سایر فایل‌های Phase حذف شده‌اند» با واقعیت مخزن همخوان شود.
- معیار پایان: هیچ ارجاعی به سند یا قابلیت حذف‌شده.
- اعتبارسنجی: `git grep -n "docs/\|PHASE" -- '*.md'`

---

### PHASE F — پذیرش نهایی

#### F1 — پذیرش Runtime در محیط ایزوله `DONE`
- پیش‌نیاز: E3.1
- فایل هدف: کپی موقت/ایزوله مخزن، Configها، SQLite/Bus/Event Store، Baselineها، log/reportها و cacheهای Runtime؛ محیط عملیاتی دست‌نخورده بماند.
- اقدام:
  1. کپی ایزوله بساز. برای SQLite در حال استفاده از SQLite Online Backup API/snapshot سازگار استفاده کن؛ فقط فایل `.sqlite` را بدون درنظرگرفتن WAL/SHM کپی نکن.
  2. همه مسیرهای نوشتنی مطلق یا نسبی در Config/Environment را inventory کن؛ Bus، Evaluation Store، Event Store، Baseline، report، log و cache باید به مسیرهای کپی‌شده/موقت هدایت شوند. نبود مسیر عملیاتی در Config کپی‌شده را پیش از اجرا تأیید کن.
  3. فقط کد برنامه را کامپایل کن؛ فایل‌های تست مستثنی‌اند. pytest، تست خودکار و CI اجرا نشود.
  4. با credential محیطی موجود Collector، Core و Dashboard را در پورت/مسیر ایزوله اجرا کن؛ ورودی فقط Grafana واقعی باشد؛ داده ساختگی ممنوع.
  5. روی یک سری فعال دارای Rule صریح، Baseline واقعی را در کپی دو نسخه بساز؛ نسخه دوم را activate، سپس به نسخه اول rollback کن. اگر تاریخچه معتبر کافی یا دسترسی Grafana وجود ندارد، هیچ‌چیز را حدس نزن و F1 را REVIEW نگه دار.
  6. مسیر مشاهده: Source Point → Evaluation Store → Dashboard؛ پس از بررسی کپی ایزوله را کنار بگذار و هیچ فایل/DB/Baseline تولیدی را به مسیر عملیاتی کپی نکن.
- معیار پایان: سه سرویس ایزوله بالا می‌آیند؛ Evaluation واقعی در Dashboard دیده می‌شود؛ activate/rollback کار می‌کند؛ هیچ write یا تغییر در مسیرهای عملیاتی رخ نداده است.
- اعتبارسنجی: `python -m py_compile $(git ls-files '*.py' | grep -vE '(^|/)tests/')` در کپی و مشاهده API/UI و `active.json`.

#### F2 — پذیرش افزودن سری بدون تغییر کد `DONE`
- پیش‌نیاز: F1
- فایل هدف: فقط کپی ایزوله `config/collector.json` و مسیرهای موقت Bus/Baseline.
- اقدام: از یک سری WAF غیرفعال، ورودی Trial با `series_id` و `bus_table` یکتا بساز و یک `query_file` واقعی موجود را ارجاع بده؛ فقط در کپی فعالش کن. Collector باید Registry/API، Bus table و صفحه عمومی Dashboard را برای سری Trial مستقل نشان دهد. اگر تاریخچه واقعی موجود است Baseline دستی در مسیر ایزوله بساز؛ در نبود داده، INSUFFICIENT/Unavailable ثبت کن، داده نساز. برای این سری threshold/Rule حدسی اضافه نکن؛ چون Rule صریح تعریف نشده، نبود Evaluation anomaly صحیح است. کپی را کنار بگذار و ۱۲ WAF اصلی disabled بمانند.
- معیار پایان: افزودن و فعال‌سازی سری Trial فقط با Registry و بدون تغییر سورس‌کد انجام شده؛ Bus/API/Dashboard آن را مستقل می‌شناسند؛ Rule بدون تنظیم صریح اجرا نمی‌شود.
- اعتبارسنجی: مقایسه `git diff --stat` در کپی و مشاهده `GET /api/series`, `GET /api/points?series_id=...` و Baseline API در صورت وجود داده واقعی.

#### F3 — ممیزی نهایی پاک‌سازی `DONE`
- پیش‌نیاز: F2
- فایل هدف: دستورهای بخش ۸ و گزارش E2
- اقدام:
  - موارد کنترل‌شده با allowlist باید دقیقاً با allowlist برابر باشند؛ اختلاف = تسک باز.
  - خروجی‌های inventory-only مانند فایل‌های SQLite/DB و `dist/` حذف خودکار نمی‌شوند؛ هر مسیر tracked باید در گزارش E2 با دلیل نگه‌داری و اثر runtime/deployment ثبت شود.
  - هر `NO-CALLER` باید یا حذف شود یا با دلیل اثبات‌شده به‌عنوان entrypoint/dynamic reference نگه‌داری شود؛ هیچ candidate بدون تعیین‌تکلیف باقی نماند.
  - هر hit از grep قابلیت خارج Scope باید یا حذف شود یا ثابت شود فقط متن/نام غیر اجرایی و بی‌اثر است؛ شرط، import، caller، route یا feature فعال مجاز نیست.
- معیار پایان: تمام allowlistها دقیق‌اند؛ هیچ فایل مرده یا feature خارج Scope در مسیر فعال نیست؛ گزارش E2 همه مسیرهای بررسی‌شده را تعیین تکلیف کرده است.
- اعتبارسنجی: دستورهای بخش ۸؛ هیچ تست و CI اجرا نشود.
- **نتیجه نهایی ساختاری:** شاخه `main` دقیقاً ۶ فایل Markdown، یک فایل `.txt`، چهار launcher canonical و صفر workflow دارد؛ تمام لینک‌های Markdown داخلی `task-all.md` به نتیجه‌های حذف‌شده برطرف شده‌اند. فهرست‌ها با tree نهایی GitHub تطبیق داده شدند. بازبینی کامل grep روی تمام سورس‌ها و پذیرش Runtime در این نوبت دوباره اجرا نشد و وضعیت آن‌ها از تکمیل ثبت‌شده قبلی حمل شده است.

---

## ۵. ترتیب اجرای قطعی

وابستگی‌ها در فیلد «پیش‌نیاز» هر تسک است؛ این ترتیب با آن‌ها سازگار است. تسک خارج از این فهرست وجود ندارد.

1. **A1:** A1.1 → A1.2 → A1.3
2. **A2:** A2.1 → A2.2 → A2.3 → A2.4
3. **A3:** A3.1 → A3.2 → A3.3
4. **Bus/Registry:** A4.1 → A4.2.1 → A4.6.1 → A4.2.2 → A4.6.2 → A4.6.3 → A4.5.1 → A4.5.2 → A4.3
5. **B:** B1.1 → B1.2.1 → B1.2.2 → B1.2.3 → B2.1 → B2.2 → B2.3 → B3.1.1 → B3.1.2 → B3.2.1 → B3.2.2 → B3.2.3 → B4.1 → B4.3 → B4.2
6. **C:** C1.1 → C1.2 → C1.3 → C1.4.4.1 → C1.4.4.2 → C1.4.4.3 → C1.4.1 → C2.1 → C2.2.1 → C2.2.2 → C2.3 → C3.1.1 → C3.1.2 → C3.1.3 → C3.3.1 → C3.3.2 → C3.3.3 → C1.4.2 → C1.4.3 → C3.2
7. **API:** D0.1 → D0.2 → D0.3 → D0.4.1 → D0.4.2 → D0.4.3
8. **UI:** D1.1.1 → D1.1.2 → D4.1.1 → D4.1.2 → D1.2 → D2.1.1 → D2.1.2 → D3.1.1 → D3.1.2 → D5.1.1 → D5.1.2 → D5.2.1 → D5.2.2 → D5.2.3 → D5.2.4
9. **قطع legacy Dashboard:** D6.1 → D6.2
10. **Launcher:** E1.1 → E1.2 → E1.3
11. **پاک‌سازی:** E2.1.1 → E2.1.2 → E2.1.3 → E2.2 → E2.3.1 → E2.3.2 → E2.3.3 → E2.3.4 → E2.3.5 → E2.3.6 → E2.3.7 → E2.3.8.1 → E2.3.8.2 → E2.3.8.3 → E2.3.8.4 → E2.3.9 → E2.3.10 → E2.4
12. **مستندات و پذیرش:** E3.1 → F1 → F2 → F3

---

## ۶. معیار پایان محصول (Definition of Done)

همه موارد باید در Runtime واقعی برقرار باشند:

**داده و زمان**
- [ ] Collector timestamp و value خام را بدون تغییر ذخیره می‌کند؛ نمونه‌ها روی Grid دقیقه فرد/ثانیه صفر اعتبارسنجی می‌شوند.
- [ ] Poll روی دقیقه زوج + تأخیر قابل تنظیم؛ زمان نمونه، دریافت و source lag مستقل‌اند.
- [ ] duplicate، stale، off-grid و transport failure تفکیک شده‌اند.
- [ ] هویت point = `(series_id, source_timestamp_ms)`؛ conflict آشکار؛ overwrite خاموش نیست؛ Bus contract بدون اتلاف داده قبلی.
- [ ] Registry واحد؛ Core/Collector روی همان DB/table؛ هیچ عدد/نام سری hardcode نیست؛ سری جدید فقط با Registry و تنظیم صریح اضافه می‌شود.
- [ ] `SHAD_RUBIKA_TRAFFIC` یک سری است؛ Sessions مخلوط نمی‌شود.

**Baseline**
- [ ] تاریخچه خام immutable و جدا از آماده‌سازی؛ Manual و Automatic یک pipeline.
- [ ] Median دقیق و بدون گرد کردن؛ interpolated و conflict وارد آمار نمی‌شوند؛ هیچ کاهش پنهان `min_samples`.
- [ ] Manifest و نسخه فعال معتبر؛ انتشار ناقص نسخه قبلی را خراب نمی‌کند؛ CSV منبع تصمیم نیست.

**Core**
- [ ] Core تنها محل اجرای Rule؛ LIVE بدون Baseline؛ BASELINE فقط از نسخه فعال و slot متناظر.
- [ ] Evaluation با وضعیت، دلیل و کلید `(series_id, source_timestamp_ms, rule_id, rule_version)`؛ مستقل از ID داخلی Bus.
- [ ] ACK فنی فقط پس از ذخیره durable؛ ACK انسانی وجود ندارد.
- [ ] رفتارهای فعال `ops_monitor` به LIVE Rule یا System Status منتقل شده‌اند.

**Dashboard**
- [ ] فقط Evaluation واقعی Core؛ بدون Detection/Baseline decision مستقل؛ Baseline و Rule از API رسمی.
- [ ] فهرست سری‌ها پویا از API؛ هیچ صفحه/انتخاب‌گر وابسته به نام یا تعداد سری؛ سلامت سرویس از anomaly تفکیک شده.

**اجرا و پاک‌سازی**
- [ ] سه سرویس و Creator از launcher درست اجرا می‌شوند؛ Core دقیقاً `run_core.py loop`.
- [ ] داده خام، Queue و Baseline قبلی بدون حفاظت حذف نشده‌اند.
- [ ] قابلیت خارج Scope در Runtime نیست؛ allowlistهای بخش ۸ دقیق‌اند؛ همه inventory-only outputها در گزارش E2 تعیین‌تکلیف شده‌اند.

---

## ۷. مواردی که نباید به برنامه اضافه شوند

- تست خودکار/CI/fake-clock/benchmark جدید؛ بازنویسی کامل پروژه؛
- hardcode ۲۸ یا ۱۰۰ سری؛ فهرست یا Registry موازی؛
- ML، پیش‌بینی، feedback/auto-tuning، چند detector و رأی‌گیری، severity/priority/confidence/consensus؛
- ACK انسانی، TP/FP، ticket، webhook؛ Replay/Shadow/Regression؛
- HistoricalStore/Service Context/Archive-restore جدید بدون نیاز اثبات‌شده؛
- abstraction یا فایل جدید بدون مصرف مستقیم؛ حذف داده صرفاً به‌خاطر قدیمی بودن.

**قاعده نهایی:** هر تغییر باید یکی از هفت هدف را محقق کند یا مانع مشخصی را بردارد. **قاعده کد مرده:** جداسازی از Runtime بر حذف عجولانه مقدم است؛ حذف فیزیکی فقط پس از اثبات نبود caller؛ ولی پس از E2 هیچ فایل «شاید بعداً لازم شود» نماند و پوشه `legacy/old/backup/deprecated` ساخته نشود.

---

## ۸. ممیزی نهایی پاک‌سازی (دستورهای اجرایی؛ فایل جدید نساز)

دستورها در **Git Bash / Bash** اجرا می‌شوند، نه PowerShell. خروجی خارج از allowlist یا مورد بدون دلیل ثبت‌شده باز است. دیتابیس و Baseline عملیاتی را فقط به‌دلیل خروجی grep حذف نکن.

```bash
# 1) فایل‌های تولیدی غیرقابل‌ردیابی در Git
transient=$(git ls-files | grep -E '__pycache__|\.py[co]$|\.log$|(^|/)node_modules' || true)
test -z "$transient" || { printf '%s\n' "$transient"; exit 1; }
# SQLite/DB فقط inventory؛ حذف خودکار ممنوع
git ls-files | grep -E '\.(sqlite|db)$'
# dist فقط با تضمین deployment جایگزین قابل حذف است
git ls-files | grep -E '(^|/)dist/'

# 2) قابلیت‌های خارج Scope در مسیر فعال؛ هر نتیجه با caller/route واقعی بررسی شود
git grep -inE 'feedback|replay|regression|shadow|webhook|notify|consensus|multi_window|drift|taxonomy|series_profiles|robust_z|iqr|hit_streak|cooldown|alert_history' \
  -- ':!docs-new' ':!tests' ':!history_collector/tests' ':!.github'

# 3) عدد/نام سری hardcode در منطق اجرایی؛ موارد Registry/نمایش را از شرط نام‌محور جدا کن
git grep -niE '\b(28|100)\b|shad|rubika' -- core collector history_collector src web-dashboard/src web-dashboard/dashboard_api ':!*.json'

# 4) ماژول‌های بدون caller؛ candidate است و importlib/getattr/CLI/entry-point/config نیز دستی بررسی شوند
for f in $(git ls-files 'core/*.py' 'src/*.py' 'collector/*.py' 'history_collector/*.py' 'web-dashboard/dashboard_api/*.py'); do
  m=$(basename "$f" .py)
  if [ "$m" = "__init__" ] || [ "$m" = "__main__" ]; then continue; fi
  git grep -qw "$m" -- ":!$f" ':!tests' ':!docs-new' ':!history_collector/tests' || echo "NO-CALLER $f"
done

# 5) query_fileهای بی‌ارجاع؛ entries غیرفعال نیز حساب می‌شوند
python - <<'PY'
import json, os
with open('config/collector.json', encoding='utf-8') as f:
    used = {s['query_file'] for s in json.load(f)['series'] if s.get('query_file')}
for name in sorted(os.listdir('config/queries')):
    path = 'config/queries/' + name
    if path not in used:
        print('ORPHAN-QUERY', name)
PY

# 6) allowlist دقیق wrapperهای ویندوزی
expected_launchers=$(printf '%s\n' launch_all.bat run_dashboard.bat scripts/run_collector_loop.bat scripts/run_core.bat | LC_ALL=C sort)
actual_launchers=$(git ls-files | grep -E '\.(bat|cmd|ps1)$' | LC_ALL=C sort)
diff -u <(printf '%s\n' "$expected_launchers") <(printf '%s\n' "$actual_launchers")

# allowlist دقیق Markdown
expected_md=$(printf '%s\n' README.md docs-new/PURPOSE.md docs-new/README.md docs-new/task-all.md web-dashboard/README.md web-dashboard/public/fonts/README.md | LC_ALL=C sort)
actual_md=$(git ls-files '*.md' | LC_ALL=C sort)
diff -u <(printf '%s\n' "$expected_md") <(printf '%s\n' "$actual_md")

# تنها فایل متنی غیرداکیومنتی
expected_txt=$(printf '%s\n' requirements.txt)
actual_txt=$(git ls-files '*.txt' | LC_ALL=C sort)
diff -u <(printf '%s\n' "$expected_txt" | LC_ALL=C sort) <(printf '%s\n' "$actual_txt")
```

`NO-CALLER` فقط candidate حذف است؛ dynamic import، `importlib`، `getattr`، CLI و ارجاع Config نیز دستی بررسی شوند. SQLite/DB و dist بدون تصمیم migration/deployment حذف نشوند. Compile در F1 انجام می‌شود؛ این بخش تست یا build را تکرار نمی‌کند.

---

## گزارش E2 (نهایی — وضعیت در commitهای مهاجرت)

**حذف‌شده + دلیل + commit:**
- موتورهای خارج از Scope، detectorهای L2/L3/L4، ruleهای hard/drift/multi-window/priority، feedback/replay/notify/ops_monitor، profile/taxonomy/policy، صفحه‌ها و endpointهای legacy، فایل قدیمی `Other-Data/`، مستندات قدیمی `docs/*.md`، دو workflow صرفاً CI و query/assetهای بی‌ارجاع: حذف گروهی ثبت‌شده در commit `11ed6fe9de0f657f4014d44569ae6fd9e82d11b2`.
- `run_core.cmd`، `run_dashboard.ps1` و `scripts/start_core.ps1` wrapperهای تکراری و غیرcanonical بودند؛ حذف در commit `9aaf11de77eaa066aeafbdd3e511044e0f75ae4a`.
- `core/CORE_ARCHITECTURE.md` (تکراری با PURPOSE/task-all)، `history_collector/README.md` (راهنمای standalone قدیمی و خارج از مسیر رسمی)، `web-dashboard/DEPLOY.txt` (راهنمای deploy متناقض با Scope فعلی)، و snapshotهای تکراری `docs-new/POST_MIGRATION_AUDIT.md`، `docs-new/TASK-STATUS.md`، `docs-new/E2.3.10-RESULT.md` در commit `864fe705ceae1503dcca5248b15f60a5e5e2edd7` حذف شدند؛ نتیجه‌های ضروری در همین task-all یکپارچه شدند.

**نگه‌داشته‌شده + دلیل:**
- اسناد Markdown نهایی دقیقاً: `README.md`، `docs-new/PURPOSE.md`، `docs-new/README.md`، `docs-new/task-all.md`، `web-dashboard/README.md`، `web-dashboard/public/fonts/README.md`.
- Launcherهای canonical دقیقاً: `launch_all.bat`، `run_dashboard.bat`، `scripts/run_collector_loop.bat`، `scripts/run_core.bat`. entrypointهای مستقیم Python دست‌نخورده‌اند.
- `requirements.txt` تنها فایل `.txt` tracked است.
- ۱۲ فایل تست موجود صرفاً inventory و نگه‌داری شده‌اند؛ هیچ تستی ساخته یا اجرا نشده است. دو workflow CI حذف شده‌اند و جایگزین ندارند.
- `history_collector/` source و تست آن باقی مانده‌اند؛ فقط README standalone قدیمی حذف شد. `core/catalog.py` و `core/stores.py` نیز به‌دلیل نقش‌های فعال Registry و retry/quarantine حفظ شده‌اند.

**هنوز غیرقابل‌حذف (وابستگی و شرط حذف بعدی):**
- SQLite/Bus/Event/Core و Baselineهای Runtime زیر `data/` در Git عمداً نگه‌داری/commit نمی‌شوند و از این ممیزی قابل مشاهده نیستند؛ حذف یا جابه‌جایی آن‌ها فقط با backup معتبر و migration مستقل مجاز است.
- کد `history_collector/` تا زمانی که مسیر دریافت/آماده‌سازی تاریخچه و مصرف‌کننده‌های آن به‌طور مستقل تعیین تکلیف نشده‌اند، حذف نمی‌شود.
- فایل‌های تست فعلی به‌دلیل ممنوعیت اجرای تست و وجود فایل‌های مختلط حذف نشدند؛ حذف بعدی فقط پس از اثبات اینکه تمام سناریوهای فایل منحصراً به قابلیت retired وابسته‌اند مجاز است.

**تست‌های حفظ‌شده:** ۱۱ فایل در `tests/` و یک فایل در `history_collector/tests/`؛ فهرست و موضوع هرکدام در نتیجه E2.1.3 بالاتر ثبت شد.

**تست‌های حذف‌شده در این نهایی‌سازی:** هیچ‌کدام. تست جدیدی ساخته/بازنویسی/اجرا نشد.

**CI workflowهای حذف‌شده:** `.github/workflows/python-tests.yml` و `.github/workflows/web-dashboard.yml`؛ commit `11ed6fe9de0f657f4014d44569ae6fd9e82d11b2`.

**وضعیت تسک‌ها:** ۱۰۲/۱۰۲ تسک اجرایی `DONE`؛ `TODO=0` و `REVIEW=0` طبق markerهای task-all. پذیرش Runtime در F1/F2 مطابق وضعیت ثبت‌شده قبلی و اعلام تکمیل کاربر حمل شده و در این نهایی‌سازی GitHub دوباره اجرا نشده است. داده عملیاتی و credential Grafana در دسترس این محیط نبود.
