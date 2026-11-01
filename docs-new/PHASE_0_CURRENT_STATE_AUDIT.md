# فاز صفر — ممیزی نهایی وضعیت موجود Core و Dashboard

**وضعیت:** تکمیل‌شده از نظر ممیزی معماری و تثبیت قراردادها  
**شاخه مبنا:** main  
**Snapshot ممیزی عمیق:** `21d2d52c2aa8aab3c575a1ca8c7208895debc4a6`  
**آخرین به‌روزرسانی:** 2026-11-01  
**دامنه:** Collector، Historical Collector، Baseline Builder/Store، Core، Dashboard، تنظیمات و جریان داده.

> **به‌روزرسانی وضعیت (Phase 1، commit `70a4754`):** مغایرت‌های زمان در §2.2 در کد اصلاح شدند: فاز ۶۰ ثانیه، حذف snap، و Poll روی مرز دقیقه زوج. متن §2.2 وضعیت Snapshot ممیزی را توصیف می‌کند. بقیه یافته‌های §4 هنوز باز هستند.

> این سند وضعیت مشاهده‌شده در کد را از معماری هدف جدا می‌کند. سابقه موفق دریافت داده و کارکرد قبلی پروژه طبق تأیید مالک ثبت شده است؛ هدف این بازطراحی، بازگرداندن محصول به مأموریت اصلی و حذف انحرافات معماری است، نه ساخت Collector از صفر.

## 1. جمع‌بندی مدیریتی

پروژه در گذشته دریافت داده Grafana را انجام داده و عملیاتی بوده است. در ادامه توسعه، قابلیت‌های متعددی به Core و Dashboard افزوده شده‌اند که مرز مسئولیت‌ها را پیچیده و محصول را از هدف اصلی دور کرده‌اند.

هسته موردنیاز فقط این چرخه است:

1. دریافت نقطه‌های زنده و تاریخچه از Grafana.
2. حفظ مقدار و زمان خام منبع همراه با زمان دریافت.
3. آماده‌سازی داده تاریخی و ساخت Baseline دستی یا خودکار.
4. تعریف و اجرای Ruleهای مستقل LIVE و BASELINE.
5. ثبت Evaluation واقعی و قابل توضیح در Core.
6. نمایش همان داده و Evaluation در Dashboard.
7. نمایش سلامت Collector، Core، صف و Baseline به‌صورت جدا از نتیجه Rule.

موارد زیر خارج از Scope پایه‌اند: ML و Prediction، Feedback و TP/FP، تأیید انسانی و ACK، Ticketing، Replay/Regression/Shadow، Profile classification، Auto-tuning، Webhook و Taxonomy پیچیده اولویت/شدت.

## 2. قرارداد قطعی داده Grafana

این قرارداد بر اساس توضیح صریح مالک و رفتار عملیاتی شناخته‌شده منبع تثبیت شده است:

| ویژگی | قرارداد |
|---|---|
| فاصله نقاط | دقیقاً ۱۲۰ ثانیه |
| زمان برچسب نمونه | دقیقه فرد، ثانیه صفر |
| نمونه‌های معتبر | `:01:00، :03:00، :05:00، :07:00، ...` |
| تأخیر ساختاری Grafana | ۳۰۰ ثانیه |
| تأخیر اضافه دریافت | ممکن است چند ثانیه باشد |
| مثال اول | ساعت 00:10، آخرین نقطه قابل مشاهده 00:05:00 |
| مثال دوم | ساعت 00:12، آخرین نقطه قابل مشاهده 00:07:00 |

### 2.1 سه زمان مستقل

- **source_timestamp_ms:** timestamp واقعی ثبت‌شده روی نقطه Grafana؛ تغییرناپذیر.
- **collected_at_utc:** زمانی که Collector همان نقطه را دریافت و ذخیره کرده است.
- **source_lag_seconds:** اختلاف زمان دریافت با زمان خام منبع؛ تقریباً ۳۰۰ ثانیه به‌علاوه تأخیر چندثانیه‌ای دریافت.

تأخیر پنج‌دقیقه‌ای Grafana هرگز نباید با کم یا زیاد کردن timestamp نقطه جبران شود. تأخیر شبکه/استخراج نیز نباید باعث انتقال نقطه به Slot دیگری شود. نبود نقطه جدید به معنی مقدار صفر نیست.

### 2.2 مغایرت موجود در کد

در Snapshot بررسی‌شده:
- `collector/time_normalize.py` مقدار `DEFAULT_PHASE_SEC = 70` دارد و Grid را به شکل :01:10، :03:10 توصیف می‌کند.
- `config/collector.json` مقدار `time_grid.phase_sec = 70` دارد.
- `tests/test_collector_freshness.py` فرض :01:10 و phase=70 را تثبیت کرده است.
- زمان‌بندی Collector در `collector/schedule.py` از parity دقیقه فرد استفاده می‌کند؛ این با زمان دسترسی به نمونه که پنج دقیقه بعد و روی مرز دقیقه زوج است یکی نیست.
- Core و Historical slot را عمدتاً از weekday/hour/minute می‌سازند، بدون اعتبارسنجی کامل دقیقه فرد و ثانیه صفر.

این فرض‌های قدیمی با قرارداد قطعی مالک ناسازگارند. فاز صحیح Epoch برای Grid دو دقیقه‌ای در منطقه زمانی فعلی تهران، ۶۰ ثانیه modulo ۱۲۰ ثانیه است؛ محاسبه باید timezone-aware باشد و برچسب محلی مرجع نهایی باقی بماند.

### 2.3 نتیجه برای Collector

فاز نمونه‌برداری و زمان Poll دو مفهوم مستقل‌اند:
- نمونه روی دقیقه فرد و ثانیه صفر قرار می‌گیرد.
- نمونه حدود پنج دقیقه بعد، در مرز دقیقه زوج قابل دریافت می‌شود.
- Poll باید پس از مرز دسترسی مورد انتظار اجرا شود؛ نه روی فاز دقیقه فرد.
- چند ثانیه تأخیر دریافت مجاز است، بدون تغییر timestamp منبع.

## 3. معماری اجرایی مشاهده‌شده

### 3.1 مسیر اصلی داده زنده

```
Grafana
  -> collector/runner.py
  -> collector/grafana_client.py + extract.py
  -> timestamp normalization / freshness
  -> collector/bus.py (SQLite)
  -> core/bus_consumer.py
  -> core/worker.py
  -> Core rules / Baseline pipeline
  -> Detection and Alert stores
  -> Dashboard API
  -> React Dashboard
```

Collector مسئول دریافت و انتشار نقطه است. Core صف را مصرف و تصمیم‌گیری می‌کند. Dashboard باید نتیجه ذخیره‌شده Core را بخواند.

### 3.2 مسیر تاریخچه و Baseline

```
Grafana Historical Query
  -> history_collector/
  -> raw CSV + metadata
  -> src/prepare_historical.py
  -> src/baseline.py / src/baseline_creator.py
  -> CSV / Parquet / Report
  -> core/baseline_store.py
```

Manual و Automatic Baseline باید در نهایت از قرارداد، Builder و نسخه‌بندی یکسان استفاده کنند.

## 4. یافته‌های معماری مهم

### P0 — Dashboard مسیر تشخیص مستقل دارد

`web-dashboard/dashboard_api/shad_rubika.py` تابع `_live_detection` دارد. Dashboard بخشی از منطق تشخیص را مستقل از Core اجرا می‌کند و آن را با مسیر Core هم‌معنا تضمین نمی‌کند. نتیجه ممکن است با Evaluation واقعی Core اختلاف داشته باشد.

**جهت اصلاح:** حذف محاسبه Detection از Dashboard؛ نمایش صرفاً Evaluation/Alertهای ثبت‌شده Core.

### P0 — Baseline دو مرجع دارد

Core از BaselineStore و عمدتاً Parquet استفاده می‌کند، در حالی که Dashboard مسیر CSV fallback دارد. این دو مسیر ممکن است نسخه‌های متفاوتی ببینند.

**جهت اصلاح:** یک Baseline Repository/Store و یک نسخه فعال مشخص؛ CSV فقط Export باشد، نه مرجع تصمیم.

### P0 — حداقل نمونه Builder و Core یکسان نیست

Creator می‌تواند در بعضی شرایط min_samples مؤثر را کاهش دهد، در حالی که Core مقدار سراسری جداگانه را اعمال می‌کند. نتیجه READY در Creator ممکن است در Core به INSUFFICIENT تبدیل شود.

**جهت اصلاح:** مقدار مؤثر min_samples و سیاست کیفیت در Manifest همان Baseline نسخه‌دار ثبت شود و Core همان را بخواند.

### P0 — TimeGrid در چند بخش متناقض است

فرض ۷۰ ثانیه و نمونه :01:10 در کد/تنظیمات/مستندات قدیمی وجود دارد، در حالی که قرارداد واقعی :01:00، :03:00 و ... است. Scheduler نیز باید از Grid نمونه مستقل شود.

**جهت اصلاح:** قرارداد واحد Grid، timestamp خام تغییرناپذیر و Poll بر مبنای زمان دسترسی.

### P1 — انتشار Baseline اتمیکِ مجموعه‌ای نیست

CSV، Parquet و Report به‌صورت فایل‌های جداگانه جایگزین می‌شوند. قطع عملیات می‌تواند نسخه‌های ناهمسان باقی بگذارد.

**جهت اصلاح:** پوشه immutable برای هر نسخه، Manifest و checksum، سپس جابه‌جایی اتمیک active pointer.

### P1 — تنظیمات Baseline چند مرجع دارد

پنجره، حداقل نمونه، سری‌ها، مسیر Bus و panel mapping در چند فایل تعریف شده‌اند. تعداد سری‌های فعال در ممیزی اولیه با تعداد Core و panel_map هم‌خوان بود، اما تکرار مرجع‌ها خطر drift پیکربندی دارد.

**جهت اصلاح:** Canonical Series Registry و مرجع واحد برای مسیر Bus، Rule Config و Baseline mapping.

### P1 — خطاهای Rule و تکمیل صف semantics یکنواخت ندارند

برخی خطاها وارد retry می‌شوند و برخی خطاهای داخلی ممکن است ثبت ناقص داشته باشند و پردازش به ACK برسد.

**جهت اصلاح:** نتیجه صریح MATCH / NO_MATCH / SKIPPED / ERROR؛ خطای Rule ضروری نباید به‌عنوان موفقیت پردازش تلقی شود.

### P1 — fallback سری و تبدیل داده در Dashboard خطرناک است

مسیرهای fallback گسترده ممکن است داده سری دیگری را به‌عنوان SHAD نشان دهند؛ تبدیل مقدار نامعتبر به صفر نیز می‌تواند داده خراب را شبیه اندازه‌گیری معتبر کند.

**جهت اصلاح:** lookup دقیق series_id؛ حفظ invalidity؛ صفر فقط وقتی صفر واقعی منبع باشد.

## 5. مرز مسئولیت هدف

| جزء | مسئولیت مجاز |
|---|---|
| Live Collector | دریافت، استخراج، حفظ timestamp/value خام، ثبت زمان دریافت و انتشار |
| Historical Collector | دریافت تاریخچه خام و metadata |
| Historical Preparation | Grid validation، پاک‌سازی محدود، provenance |
| Baseline Builder | ساخت و انتشار نسخه Baseline |
| Core | اجرای Ruleهای LIVE و BASELINE و ثبت Evaluation |
| Dashboard API | خواندن داده و Evaluation و مدیریت تنظیمات مجاز |
| React Dashboard | نمایش و دریافت ورودی کاربر؛ بدون تصمیم تشخیصی مستقل |

## 6. داده، صف و ذخیره‌سازی

- Bus فعلی هم نقش صف پردازش و هم نگهداری نقطه‌های زنده را دارد.
- Queue و History باید از نظر مسئولیت تفکیک مفهومی داشته باشند.
- تا وقتی سیاست Archive و بازیابی روشن نشده، حذف یا Purge رکوردهای Bus مجاز نیست.
- کلید یکتای فعلی بر مبنای `(series_id, timestamp_ms)` است؛ رفتار اصلاح مقدار یک timestamp توسط منبع باید سیاست revision مشخص داشته باشد.
- SQLiteهای Bus، Detection و Alert تراکنش توزیع‌شده مشترک ندارند؛ idempotency و recovery باید در قرارداد پردازش لحاظ شوند.
- واحد مقدار خام نباید بدون شناخت واحد Grafana/Zabbix تغییر کند.

## 7. Dashboard هدف

پنج بخش کافی است:

1. **Live Data:** مقدار خام، زمان نمونه، زمان دریافت، lag و وضعیت دریافت.
2. **Baseline:** تاریخچه، کیفیت، ساخت، نسخه فعال و بازگشت نسخه.
3. **Rules:** Ruleهای LIVE و BASELINE، فعال‌سازی و پارامترها.
4. **Evaluations:** نتیجه و دلیل واقعی ثبت‌شده در Core.
5. **System Status:** Collector، Core، Bus، Baseline و Storage.

## 8. سابقه و حدود این ممیزی

- مالک تأیید کرده پروژه قبلاً داده دریافت می‌کرده و عملیاتی بوده است.
- این مأموریت، بازگرداندن Scope و اصلاح معماری است؛ نه بازنویسی Collector از صفر.
- ممیزی کد در GitHub به‌صورت ایستا انجام شده است؛ در این مرحله به Grafana زنده یا SQLite تولید متصل نشده‌ایم.
- CI بنا به درخواست مالک از محدوده این بازطراحی خارج است.
- در Phase 0 هیچ کد اجرایی، تنظیمات، دیتابیس یا Baseline تغییر نکرد. اولین تغییر کد در Phase 1 انجام شد (`70a4754`: قرارداد زمان و Poll).

## 9. خروجی و مرجع ادامه

این سند همراه با اسناد زیر مرجع تصمیم‌های معماری است:
- `PHASE_0_ARCHITECTURE_CONTRACTS_TO_FREEZE.md`
- `PHASE_0_DEEP_TECHNICAL_REVIEW.md`
- `PHASE_0_FINDINGS_AND_GAPS.md`
- `PHASE_0_CONFIG_AND_DATABASE_MAP.md`
- `PHASE_0_DATA_FLOW.md`
- `PHASE_0_SIGN_OFF.md`
- `task-all.md` (برنامه اجرایی با اولویت‌بندی بر اساس هدف)

Phase 0 از نظر کشف معماری و تثبیت قراردادها بسته است؛ قرارداد زمان با مشاهده عملیاتی مالک تأیید شده است؛ بازرسی read-only از SQLite و Baselineهای واقعی روی سیستم مالک هنوز باز است. Phase 1 باید Scope را مطابق این سند پاک‌سازی کند؛ Phase 2 نیازمندی‌های دقیق اصلاح Core، Baseline و Dashboard را اجراپذیر می‌کند.
