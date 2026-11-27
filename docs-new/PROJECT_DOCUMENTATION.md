# مستند فنی و عملکرد پروژه Shad / Rubika Traffic Anomaly

> مرجع توصیف معماری و رفتار پیاده‌سازی‌شده پروژه. این سند درباره «چه چیزی وجود دارد و چگونه کار می‌کند» است؛ اصول الزام‌آور محصول در `PROJECT_RULES.md` نگهداری می‌شوند.

## 1. معرفی و محدوده محصول

این پروژه یک سامانه مانیتورینگ ترافیک و شاخص‌های عملیاتی مبتنی بر داده‌های Grafana است. مسیر اصلی آن:

```text
Grafana Live
  → Collector
  → SQLite Point Bus
  → Core Worker
  → Canonical Rule Evaluator
  → Evaluation Store
  → Dashboard API / UI

Grafana History
  → Historical Collector
  → Raw History
  → Historical Preparation
  → Baseline Builder
  → Versioned Baseline Store
  → Core (Baseline Rule)
```

سه سرویس پیوسته محصول Collector، Core و Dashboard هستند. ابزار تاریخی و ساخت Baseline با اجرای دستی/درخواستی استفاده می‌شود و سرویس دائمی چهارم نیست.

نسخه فعلی Rule-based و قابل توضیح است. مدل یادگیری ماشین، پیش‌بینی، auto-tuning و تشخیص مستقل در Dashboard جزو قابلیت‌های این نسخه نیستند.

## 2. اجزای اصلی و مسئولیت هرکدام

| جزء | مسیرهای مهم | مسئولیت |
|---|---|---|
| Collector | `collector/runner.py`، `collector/grafana_client.py`، `collector/extract.py` | خواندن داده زنده از endpoint و query تعریف‌شده، زمان‌بندی، کنترل خطا و freshness، اعتبارسنجی نقطه و نوشتن در Bus |
| RawPoint / Schema | `collector/schema.py` | قرارداد مشترک نقطه خام و نام‌های canonical فیلدها |
| Point Bus | `collector/bus.py`، `core/bus_consumer.py` | صف پایدار SQLite بین Collector و Core؛ جداسازی جدول هر سری و ثبت وضعیت پردازش |
| Event Store | `collector/events.py` | ثبت رویدادهای عملیاتی و داده‌های ردشده/تشخیصی Collector؛ از Point Bus جداست |
| Registry | `config/collector.json`، `collector/config_loader.py` | تنها مرجع هویت سری، endpoint، query، زمان‌بندی، جدول Bus و پوشه Baseline |
| Core | `core/worker.py`، `core/pipeline.py` | خواندن نقاط، کنترل ترتیب و Grid، اجرای Ruleها، ذخیره Evaluation و مدیریت retry/ack |
| Rule Engine | `core/rules/canonical.py`، `core/rules/config_rules.py` | تعریف، اعتبارسنجی، merge تنظیمات عمومی و per-series و اجرای سه Rule نهایی |
| Baseline | `src/prepare_historical.py`، `src/baseline.py`، `core/baseline_store.py`، `core/baseline_versions.py` | آماده‌سازی تاریخچه معتبر، محاسبه آمار slotها، انتشار نسخه و بارگذاری نسخه فعال |
| Persistence | `core/stores.py` | Evaluation Store، state و ledger پردازش؛ Evaluation منبع حقیقت نتیجه Rule است |
| Dashboard | `web-dashboard/server.py`، `web-dashboard/dashboard_api/`، `web-dashboard/src/` | API و رابط React برای مشاهده سری‌ها، نقاط، Ruleها، Baseline، Evaluation و سلامت |
| Entrypoints | `run_collector.py`، `run_core.py`، `run_dashboard.py`، `main.py` | نقطه ورود اجرای سرویس‌ها و ابزار Baseline |

### مرزبندی مهم

- Collector داده را دریافت و اعتبارسنجی می‌کند؛ تصمیم anomaly نمی‌گیرد.
- Core تنها محل اجرای Ruleهای محصول است.
- Baseline Builder فقط مرجع تاریخی می‌سازد؛ روی داده زنده anomaly تشخیص نمی‌دهد.
- Dashboard داده و نتیجه ذخیره‌شده را می‌خواند و تنظیمات مجاز را مدیریت می‌کند؛ موتور تشخیص دوم ندارد.

## 3. Registry و هویت سری‌ها

مرجع واحد سری‌ها `config/collector.json -> series[]` است. فقط رکوردهای `enabled=true` وارد مسیر زنده می‌شوند. در snapshot فعلی Registry شامل ۱۶۲ سری است که ۱۶۲ مورد فعال‌اند؛ این تعداد وضعیت پیکربندی فعلی است، نه سقف معماری.

هر سری فعال حداقل به این مشخصات نیاز دارد:

- `series_id` پایدار و یکتا
- `endpoint` و `source`
- `query_file` معتبر در `config/queries/`
- نام فیلدهای زمان و مقدار در پاسخ Grafana
- `schedule` و `bus_table`
- در صورت نیاز، `baseline_folder`

هویت منطقی یک نقطه برابر `(series_id, source_timestamp_ms)` است. شناسه عددی ردیف SQLite صرفاً شناسه فیزیکی همان جدول است.

ترافیک Shad و Rubika یک جریان مشترک با شناسه `SHAD_RUBIKA_TRAFFIC` است. شاخص `SHAD_RUBIKA_SESSIONS` مستقل است و نباید با ترافیک ادغام شود. جدول Bus هر سری از Registry می‌آید؛ جدول یا mapping موازی در Core و Dashboard نباید ساخته شود.

## 4. قرارداد RawPoint و زمان

### 4.1 فیلدهای نقطه

نام‌های canonical:

- `series_id`
- `source_timestamp_ms`: زمان واقعی نمونه Grafana به‌صورت Unix epoch milliseconds
- `value_raw`: مقدار خام عددی منبع
- `collected_at_utc`: زمان دریافت موفق توسط Collector
- `source_lag_seconds`: اختلاف زمان دریافت و زمان نمونه، محاسبه‌شده هنگام دریافت
- `query_identity` و `query_hash`
- `grid_status` و `schema_version`

نام‌های سازگاری قدیمی `timestamp_ms` و `value` به‌ترتیب alias همان `source_timestamp_ms` و `value_raw` هستند؛ نباید معنای متفاوتی پیدا کنند.

مقدار خام و زمان منبع نباید به خاطر نمایش، تأخیر منبع، محاسبات یا آماده‌سازی Baseline تغییر کنند. واحد یا scale داده نیز بدون سند معتبر منبع تغییر نمی‌کند.

### 4.2 Grid زمانی

| ویژگی | قرارداد |
|---|---|
| Timezone برچسب محلی | `Asia/Tehran` |
| فاصله نمونه | ۱۲۰ ثانیه |
| برچسب محلی نمونه | دقیقه فرد، ثانیه صفر: `:01:00`, `:03:00`, `:05:00`, ... |
| فاز epoch | `timestamp_ms % 120000 == 60000` |
| weekday | شنبه=۰ تا جمعه=۶ |
| slot روز | ۰ تا ۷۱۹ |

تبدیل epoch به زمان محلی فقط برای اعتبارسنجی برچسب، weekday، slot و نمایش است. مقایسه زمان و lag در UTC انجام می‌شود.

Timestamp خارج Grid نباید snap، round، shift یا وارد Bus قابل پردازش شود. Collector باید علت رد و اطلاعات خام تشخیصی را در Event Store ثبت کند. Core نیز پیش از محاسبه slot اعتبار Grid را بررسی می‌کند.

### 4.3 زمان نمونه، Poll و freshness

زمان نمونه با زمان Poll یکی نیست. در پیکربندی فعلی Grafana معمولاً حدود ۳۰۰ ثانیه بعد از برچسب نمونه آن را منتشر می‌کند. Scheduler بر اساس زمان دسترس‌پذیری نمونه Poll می‌کند؛ Poll یا تأخیر دریافت نباید timestamp نمونه را جابه‌جا کند.

سه مفهوم مستقل‌اند:

1. `source_timestamp_ms`: زمان نمونه در منبع
2. `collected_at_utc`: زمان دریافت موفق
3. `source_lag_seconds`: lag ثبت‌شده در لحظه دریافت

در تنظیم فعلی SHAD، Collector از expected lag برابر ۳۰۰ ثانیه و slackهای freshness برای مرزهای warning/error استفاده می‌کند. Core System Status قرارداد جداگانه دارد: override سری‌های فعال فعلی expected lag برابر ۳۶۰ ثانیه، slack برابر ۱۲۰ ثانیه و آستانه missed-slot برابر ۲ برای warning و ۳ برای critical است. این دو قرارداد نباید با هم ادغام شوند.

duplicate یا نبود نمونه جدید، مقدار صفر جدید نیست. نقطه قبلی حفظ می‌شود و freshness جداگانه ارزیابی می‌شود. خطای ارتباط Grafana نیز از stale بودن داده مستقل است.

## 5. مسیر زنده Collector

1. Registry بارگذاری و ساختار آن اعتبارسنجی می‌شود.
2. برای هر سری فعال، endpoint و فایل query از Registry resolve می‌شود.
3. Scheduler زمان Poll را از schedule همان سری تعیین می‌کند.
4. GrafanaClient درخواست را با timeout و سیاست retry/resilience اجرا می‌کند.
5. Extractor فیلد زمان و مقدار را از پاسخ انتخاب می‌کند.
6. زمان و مقدار اعتبارسنجی می‌شوند؛ داده off-grid یا نامعتبر وارد Point Bus نمی‌شود.
7. نقطه معتبر با هویت سری، timestamp، value خام، زمان دریافت و query identity در جدول همان سری نوشته می‌شود.
8. رویدادهای transport، duplicate، stale، off-grid و خطاهای تشخیصی در Event Store ثبت می‌شوند.
9. heartbeat و status برای مشاهده وضعیت اجرای Collector منتشر می‌شود.

مسیر اصلی Bus در پیکربندی فعلی `data/bus/points.sqlite` است. نام جدول هر سری از `series[].bus_table` خوانده می‌شود.

### 5.1 شاخص‌ها و آمار افزایشی SQLite

- هر جدول Bus علاوه بر کلید یکتای نقطه و Index صف Pending، یک Index ترکیبی روی `(series_id, COALESCE(source_timestamp_ms, timestamp_ms) DESC)` دارد تا آخرین timestamp هر سری بدون مرتب‌سازی تاریخچه پیدا شود.
- جدول‌های `collector_bus_stats` و `collector_bus_stats_state` شمارنده دقیق total و pending را به تفکیک جدول/سری نگه می‌دارند. Triggerهای SQLite هنگام INSERT، تغییر وضعیت processed و DELETE، شمارنده‌ها را در همان transaction تغییر می‌دهند.
- در اولین راه‌اندازی نسخه جدید، آمار هر جدول موجود یک‌بار از رکوردهای فعلی ساخته و marker آن ثبت می‌شود؛ اجرای بعدی از شمارنده‌ها استفاده می‌کند و نیازی به GROUP BY تاریخچه در هر refresh داشبورد نیست.
- Dashboard برای دیتابیس‌هایی که هنوز شمارنده‌ها را ایجاد نکرده‌اند مسیر سازگاری مبتنی بر aggregate قدیمی را حفظ می‌کند؛ با راه‌اندازی Collector و ایجاد schema جدید، مسیر افزایشی فعال می‌شود.
- Event Store برای فیلتر severity بر اساس `lower(level)` و زمان، و برای گروه‌بندی level، Indexهای متناسب دارد. Core processing ledger نیز Index سازگار با `upper(status)` و زمان دارد. فهرست اجراهای History با `os.scandir` خوانده می‌شود و فقط فهرست مسیرهای endpoint مرور تاریخچه تا ۵ ثانیه cache می‌شود؛ تشخیص اجرای فعال و قفل شروع همیشه از مسیر بدون cache استفاده می‌کنند.
- شمارنده‌ها داده خام را جایگزین نمی‌کنند و تاریخچه را حذف نمی‌کنند؛ آن‌ها فقط نمای آماری قابل به‌روزرسانی از همان رکوردهای Bus هستند.

### 5.2 آرشیو دوره‌ای داده خام Bus

- Collector هر ۱۲ ساعت یک‌بار داده‌های خام تأییدشده و پردازش‌شده را از جدول‌های Registry به دیتابیس تجمیعی `data/history/collector/collector_history.sqlite` منتقل می‌کند.
- در دیتابیس زنده فقط داده‌های ۶ ساعت اخیر بر اساس `created_at_utc` (زمان ورود به سیستم) نگهداری می‌شوند؛ timestamp منبع برای تعیین مرز آرشیو استفاده نمی‌شود، چون ممکن است داده با تأخیر دریافت شده باشد.
- فقط ردیف‌های `processed=1` واجد انتقال هستند. ردیف‌های `processed=0` حتی اگر قدیمی باشند در Bus زنده می‌مانند تا Core آن‌ها را دریافت و تأیید کند.
- انتقال به شکل batch انجام می‌شود: ابتدا ردیف‌ها با شناسه و تمام ستون‌های اصلی در دیتابیس آرشیو درج و مقداربه‌مقدار بررسی می‌شوند؛ سپس همان ردیف‌ها از Bus زنده حذف می‌شوند. اجرای مجدد پس از توقف ناگهانی idempotent است و ردیف‌های قبلاً کپی‌شده را دوباره تکثیر نمی‌کند.
- دیتابیس آرشیو در اولین اجرا و در صورت نبود فایل ساخته می‌شود؛ اجرای بعدی همان فایل و همان جدول‌های هر سری را ادامه می‌دهد. Schema جدول‌ها از Bus اصلی گرفته می‌شود و داده خام با شناسه‌ها و timestampهای اصلی حفظ می‌شود.
- این مکانیزم فقط داده خام Point Bus را جابه‌جا می‌کند. Evaluationها، رویدادهای Collector، وضعیت آلارم‌ها، Core state و ledgerها دست‌نخورده باقی می‌مانند.
- وضعیت اجرا، آخرین اجرای موفق، cutoff، تعداد ردیف‌های کپی/حذف‌شده و خطاها در جدول‌های metadata همان دیتابیس آرشیو نگهداری می‌شود. خطای آرشیو مانع ادامه چرخه جمع‌آوری زنده نمی‌شود و در چرخه بعدی دوباره تلاش خواهد شد.

## 6. مسیر Core و قرارداد Rule

Core با Registry مشترک، فهرست سری‌های فعال و جدول هر سری را resolve می‌کند. نقاط pending را از Bus می‌خواند، series/table را با Registry تطبیق می‌دهد، مقدار عددی و Grid را اعتبارسنجی می‌کند و سپس Pipeline canonical را اجرا می‌کند.

**اجرای Ruleهای LIVE به وجود یا آماده بودن Baseline وابسته نیست.** اگر Baseline موجود نباشد یا slot آن READY نباشد، فقط Rule خانواده BASELINE باید SKIPPED شود؛ Ruleهای LIVE باید همچنان ارزیابی و ذخیره شوند.

سه شناسه قطعی Rule:

| Rule ID | خانواده | عملکرد |
|---|---|---|
| `live.value_threshold` | LIVE | مقایسه مقدار با threshold صریح؛ comparatorهای مجاز gt/gte/lt/lte/between |
| `live.change_pct_from_previous` | LIVE | درصد تغییر نسبت به آخرین نقطه معتبر و پذیرفته‌شده همان سری؛ کنترل فاصله زمانی مقایسه |
| `baseline.median_deviation` | BASELINE | درصد انحراف مقدار از median همان weekday/slot در Baseline فعال و READY |

پارامترها از `config/core.json -> rules` می‌آیند. هر Rule می‌تواند default و overrideهای `by_series` داشته باشد. تنظیمات مؤثر با merge فیلدبه‌فیلد ساخته می‌شوند. `rule_version` بخشی از کلید idempotency است.

وضعیت‌های مجاز Evaluation:

- `MATCH`: شرط Rule برقرار است.
- `NO_MATCH`: Rule اجرا شده و شرط برقرار نیست.
- `SKIPPED`: Rule به دلیل مشخصی قابل اجرا نبوده است؛ reason الزامی است.
- `ERROR`: خطای اجرای Rule.

Evaluationها در جدول `evaluations` در SQLite تنظیم‌شده با `stores.evaluations_sqlite` ذخیره می‌شوند. کلید یکتای منطقی:
`(series_id, source_timestamp_ms, rule_id, rule_version)`.
ذخیره نتایج یک نقطه به‌صورت batch و transaction انجام می‌شود. تا وقتی Evaluationها پایدار نشده‌اند، نقطه نباید ACK شود؛ خطا باید retry شود و پس از سقف تلاش به مسیر quarantine برود، نه اینکه بی‌صدا گم شود.

چرخه عمر Alert، severity ladder و تأیید انسانی در مسیر محصول پایه نیستند. `alerts.sqlite` هنوز برای state و ledger عملیاتی/پردازش استفاده می‌شود؛ وجود این فایل به معنی فعال بودن سیستم Alert قدیمی نیست.

## 7. History و موتور فرمول‌محور v3

### 7.1 ورودی و کیفیت داده

History Collector تنها مؤلفه مجاز برای دریافت تاریخچه از Grafana است. Baseline Studio فقط از Prepared Historical Data معتبر یا snapshot نسخه‌دار همان History استفاده می‌کند. فایل خام immutable می‌ماند.

قواعد کیفیت داده:
- timestamp و value خام تغییر نمی‌کنند.
- duplicate یکسان فقط در Artifact مشتق و مطابق قرارداد آماده‌سازی قابل collapse است.
- timestamp تکراری با مقدار متفاوت conflict است و نباید با میانگین‌گیری یا انتخاب تصادفی پنهان شود.
- off-grid، مقدار نامعتبر و gap نباید وارد آمار شوند.
- interpolation یا forward-fill نباید به‌عنوان مشاهده واقعی وارد موتور فرمولی شود.

### 7.2 موتور فعال این شاخه

در شاخه `new-baseline-3` روش مرجع، فرمول causal جدید است؛ روش‌های قدیمی از مسیر محاسباتی این شاخه کنار گذاشته شده‌اند و فقط در شاخه مستقل خودشان توسعه/بررسی می‌شوند.

برای cadence دو دقیقه:

[
x_t=\ln(1+y_t)
]

[
R_t=\{x_{t-k\cdot7d+j\cdot2m}:k=1..6, j=-3..3\}
]

[
Base_t=median(R_t),\qquad
\sigma_t=max(1.4826\cdot MAD(R_t),0.07)
]

[
r_t=x_t-Base_t
]

[
Level_t=median\{r_i:t-26h\le i\le t-2h,\ |r_i/\sigma_i|<3\}
]

[
Expected_t=Base_t+Level_t,\qquad
z_t=(x_t-Expected_t)/\sigma_t
]

m50 و m80 از quantileهای ۵۰٪ و ۸۰٪ قدرمطلق z در پنجره گذشته ۱۴ روزه `[t-14d,t)` به دست می‌آیند. باندها پس از محاسبه در فضای لگاریتمی با `exp(.)-1` به مقیاس خام بازمی‌گردند.

### 7.3 خروجی و فعال‌سازی

- ورودی همان Prepared Historical Data معتبر موجود در Baseline Studio است؛ این موتور به Grafana متصل نمی‌شود.
- خروجی یک CSV Walk-Forward با یک ردیف به‌ازای timestamp و یک JSON گزارش است.
- وضعیت‌های Artifact شامل `INSUFFICIENT_REFERENCE`، `INSUFFICIENT_LEVEL`، `CALIBRATION_WARMUP`، `INVALID_BAND_RANGE` و `READY` هستند.
- برای کالیبراسیون ۱۴ روزه cadence دو دقیقه، حداقل ۹۵٪ از ۱۰٬۰۸۰ نمونه مورد انتظار لازم است.
- خروجی فعلی Offline Preview است؛ Active Pointer و Baseline Store عملیاتی تغییر نمی‌کنند.
- Baseline Studio در هر Run یک، چند یا تمام پنل‌های واجد شرایط از History collection را می‌پذیرد؛ انتخاب‌ها در API اعتبارسنجی می‌شوند و پنل‌های انتخاب‌نشده دست‌نخورده می‌مانند.
- در فضای محاسباتی، Expected در log1p است؛ Artifact ستون `expected` را در مقیاس خام (هم‌مقیاس با Observed و باندها) و `expected_log1p` را برای ممیزی نگه می‌دارد.
- اجرای پنل‌ها با سقف هم‌زمانی ۴ و محاسبات داخلی Formula v3 با پنج Worker تنظیم شده است؛ benchmark واقعی هنوز انجام نشده است.
- API و UI نمودار Observed، Expected، باندهای ۵۰/۸۰ درصد و Z را از CSV مستقل هر پنل نمایش می‌دهند (تا ۶۰۰ نقطه آخر).
- داشبوردهای DCN، MCI-WAN، Keyhan و Shad/Rubika لایه مستقل Shadow دارند که آخرین Artifact تکمیل‌شده را با timestampهای زنده تطبیق می‌دهد؛ حداکثر ۱۸۰ نقطه اخیر هر Series استفاده می‌شود.
- Shadow فقط نقاط READY را در نمودار Expected/Bands نمایش می‌دهد، Z-score و تعداد نقاط خارج از باند ۸۰٪ را نشان می‌دهد و به Core، Collector، Ruleها یا Active Baseline دست نمی‌زند.
- ضریب سرعت واقعی هنوز benchmark نشده؛ پنج Worker به‌معنای پنج برابر شدن تأییدشده نیست.
- Build و پذیرش روی سرور و بررسی Artifact واقعی باقی مانده‌اند؛ اتصال تصمیم‌گیری به Core مرحله‌ای جدا و نیازمند تأیید صریح است.

مستند دقیق فرمول و rollout در:
`docs-new/ANOMALY_ENGINE_IMPLEMENTATION_TARGET.md` و
`docs-new/BASELINE_V3_STEPWISE_ROADMAP.md`.

## 8. Dashboard و API

Dashboard از Python HTTP server و React/TypeScript/Vite تشکیل شده است. سرور API داده را از Registry، Bus، Evaluation Store و Baseline Store می‌خواند. در شاخه `new-baseline-3`، لایه Formula v3 Shadow صرفاً Artifactهای آفلاین تکمیل‌شده را می‌خواند و با timestampهای live تطبیق می‌دهد؛ این لایه مستقل از Ruleها و Core است و تصمیم عملیاتی اجرا نمی‌کند.

مسیرهای رسمی:

- `GET /api/series`
- `GET /api/points?series_id=...`
- `GET /api/core/evaluations`
- `GET /api/core/baselines`
- `POST /api/core/baselines/activate`
- `GET/POST /api/core/rules-config`
- `GET /api/core/monitor-status`

صفحه‌های اصلی: Series، Baseline، Rules، Evaluations و System Status.

ساخت Baseline از مسیر رسمی CLI و با `python main.py` انجام می‌شود. مسیر HTTP با عنوان `POST /api/core/baselines/build` در حال حاضر worker پس‌زمینه اجرا نمی‌کند و عمداً پاسخ `501 build_not_available_via_api` می‌دهد؛ بنابراین نباید به‌عنوان شروع موفق ساخت Baseline تفسیر شود. فعال‌سازی نسخه از API پشتیبانی می‌شود.

ذخیره Rule Config باید با `expected_revision` و SHA-256 revision کنترل شود تا تغییر هم‌زمان بی‌صدا overwrite نشود. اعتبارسنجی سمت API و Core باید یکسان و سخت‌گیرانه باشد.

## 9. پیکربندی و مسیرهای داده

| فایل/مسیر | کاربرد |
|---|---|
| `config/collector.json` | Registry، endpointها، schedule، Bus و تعریف سری‌ها |
| `config/queries/*.json` | payloadهای query مربوط به Grafana |
| `config/core.json` | Ruleها، worker، مسیر Storeها و تنظیمات سلامت |
| `config/baseline.json` | پنجره تاریخچه و حداقل نمونه Baseline |
| `config/secrets.example.json` | الگوی نمونه تنظیمات محرمانه؛ مقادیر واقعی نباید commit شوند |
| `data/bus/points.sqlite` | Point Bus مشترک |
| `data/events/` | Event Store و رخدادهای Collector |
| `data/core/` | Evaluation و state/ledger عملیاتی Core |
| `data/raw/` | تاریخچه خام دریافت‌شده |
| `data/historical/` | خروجی آماده‌سازی‌شده و مشتق |
| `data/baseline/` | نسخه‌ها و pointerهای Baseline |
| `data/reports/` | گزارش‌های ساخت و وضعیت |

فایل‌های SQLite، تاریخچه خام، Baseline و گزارش‌های Runtime داده عملیاتی‌اند؛ ممکن است در Git نباشند. نبودن آن‌ها در مخزن به معنی خالی بودن محیط اجرا نیست.

## 10. اجرا و نگهداری

### Windows — اجرای سرویس‌ها

سه launcher canonical:

```bat
launch_all.bat
```

یا جداگانه در سه پنجره:

```bat
scripts\run_collector_loop.bat
scripts\run_core.bat
run_dashboard.bat
```

ورودی‌های مستقیم Python از ریشه مخزن:

```bat
python run_collector.py loop
python run_core.py loop
python run_dashboard.py --host 127.0.0.1 --port 8765
```

ساخت frontend:

```bat
cd web-dashboard
npm ci
npm run build
cd ..
```

ابزار تاریخچه/Baseline:

```bat
python main.py
```

قبل از اجرای Dashboard باید `web-dashboard/dist/index.html` وجود داشته باشد. اجرای `run_dashboard.py` بدون build frontend با خطای روشن متوقف می‌شود.

### دسترسی Dashboard از شبکه

- پیش‌فرض launcher فقط روی `127.0.0.1` گوش می‌دهد تا اجرای معمولی بدون پیکربندی شبکه‌ای امن و قابل شروع باشد.
- bind روی `0.0.0.0` فقط با `DASHBOARD_API_TOKEN` حداقل ۳۲ کاراکتری و `DASHBOARD_ALLOWED_ORIGINS` دقیقاً مطابق HTTPS origin reverse proxy مجاز است.
- برای دسترسی محلی روی خود سرور از `http://127.0.0.1:8765` استفاده کنید؛ برای دسترسی بیرونی، HTTPS reverse proxy و توکن لازم است.

### نکات نگهداری

- فقط یک Core writer برای دیتابیس state/ledger تعریف‌شده در `stores.alerts_sqlite` اجرا شود؛ Worker قفل سرویس/چرخه دارد.
- Core canonical از `CoreStateStore` استفاده می‌کند و فقط جدول‌های `core_processing_failures` و `core_engine_state` را ایجاد/به‌روزرسانی می‌کند. در نصب جدید جدول‌های Alert lifecycle ساخته نمی‌شوند؛ جدول‌ها و داده‌های قدیمی در نصب موجود حذف یا دست‌کاری نمی‌شوند.
- مسیر Bus و جدول‌های سری در Collector و Core باید از Registry واحد resolve شوند.
- تغییر فعال Baseline از pointer نسخه انجام می‌شود؛ فایل‌های نسخه‌ای را دستی جابه‌جا یا حذف نکنید.
- قبل از migration یا هر عملیات مخرب روی SQLite/Raw/Baseline نسخه پشتیبان و روش بازگشت لازم است.
- مقادیر محرمانه Grafana نباید در Git یا گزارش‌های عمومی قرار گیرند.

## 11. وضعیت و محدودیت‌های مستند

- در این نسخه Rule-based است؛ ML یا پیش‌بینی پیاده‌سازی نشده است.
- اجرای زنده به دسترسی شبکه، Grafana، queryهای معتبر و config عملیاتی نیاز دارد.
- فایل‌های داده عملیاتی و Baseline در Git نگهداری نمی‌شوند؛ وضعیت آن‌ها باید در خود محیط اجرا بررسی شود.
- این مستند ادعای تأیید مجدد اتصال زنده Grafana یا پذیرش عملیاتی در محیط تولید ندارد.
- تمام فایل‌ها و زیرساخت تست نرم‌افزاری از مخزن حذف شده‌اند و هیچ Test Suite، mock، fixture یا test harness در محصول نگهداری نمی‌شود. اعتبارسنجی رفتاری فقط با دادهٔ واقعی Grafana/SQLite و اجرای واقعی سرویس‌ها روی Windows Server انجام می‌شود. کنترل‌های compile و production build صرفاً کنترل ساخت هستند و Test Suite محسوب نمی‌شوند.
- بخش‌هایی از کد قدیمی به‌صورت stub غیرفعال باقی مانده‌اند؛ این‌ها نباید دوباره به مسیر Runtime متصل شوند. حذف کامل آن‌ها فقط پس از ردیابی همه callerها و وابستگی‌های واقعی انجام شود.

## 12. فایل مرجع اصول پروژه

برای هدف، Scope و قواعدی که باید در هر تغییر رعایت شوند، فقط `PROJECT_RULES.md` را ملاک قرار دهید.
