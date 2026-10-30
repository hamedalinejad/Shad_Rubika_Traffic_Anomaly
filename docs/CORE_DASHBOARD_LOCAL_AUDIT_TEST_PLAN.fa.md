# ممیزی جامع Core و داشبورد SHAD/RUBIKA — برنامه تست محلی و معیار پذیرش

> **نوع سند:** سند مرجع یکپارچه برای ممیزی، رفع نقص، تست رگرسیون و پذیرش محلی  
> **دامنه:** Core، موتورهای تشخیص، Baseline، چرخه هشدار، ذخیره‌سازی، API داشبورد و رابط React  
> **شاخه مرجع:** `main`  
> **Commit مبنای تهیه سند:** `4ef0a345cf58bb210d723a1a6ef5a5bd469210af`  
> **تاریخ ممیزی اولیه:** 2026-10-30  
> **وضعیت:** برنامه اجرایی؛ مواردی که نیاز به اجرای محلی/داده واقعی دارند تا زمان ارائه خروجی تست، تأییدشده محسوب نمی‌شوند.

---

## 0. هدف و قواعد استفاده از این سند

این سند باید تنها مرجع تجمیعی برای بررسی و تست محلی Core و داشبورد SHAD/RUBIKA باشد. هدف، صرفاً سبزشدن تست‌ها یا نمایش صحیح صفحه نیست؛ هدف اثبات این موارد است:

1. هیچ Observation معتبر و پذیرفته‌شده‌ای در مسیر Bus → Core → Store گم نشود.
2. هیچ داده تکراری، خارج از ترتیب، ناقص، مصنوعی یا غیرقابل‌اعتماد باعث تصمیم اشتباه نشود.
3. تصمیم تشخیص با داده، Baseline، آستانه، نسخه الگوریتم و شواهد قابل بازتولید باشد.
4. یک رخداد واحد به‌دلیل چند Detector یا چند مسیر پردازش به چند هشدار مستقل و تکراری تبدیل نشود.
5. هشدار فقط در زمان و با شواهد درست باز، تشدید، کاهش یا رفع شود.
6. داشبورد دقیقاً وضعیت ذخیره‌شده و معتبر Core را نمایش دهد و محاسبه مستقل و متناقضی نسازد.
7. خرابی یک Series، فایل Baseline، API یا بخش UI، سلامت سایر Seriesها و بخش‌های مستقل را از بین نبرد.
8. تست‌ها روی دیتای مصنوعی و دیتای تاریخی قابل تکرار باشند و برای تست پایه به Grafana زنده وابسته نباشند.

### قواعد قطعی دامنه

- **فعلاً خارج از دامنه:** Login، ثبت‌نام، احراز هویت کاربر، مدیریت حساب و طراحی سیستم هویت.
- تغییرات این مرحله نباید کنترل‌های امنیتی فعلی API را حذف یا تضعیف کنند.
- این مرحله روی صحت Core، تشخیص، داده، Alert lifecycle، API و Dashboard متمرکز است.
- Collector فقط در حد تأمین داده معتبر برای تست انتها‌به‌انتها بررسی می‌شود؛ توسعه مستقل Collector موضوع این سند نیست.
- هیچ تغییر در منطق تولیدی صرفاً به‌دلیل عبور از یک تست ساده پذیرفته نیست؛ باید تست منفی، مرزی، رگرسیون و سناریوی واقعی نیز وجود داشته باشد.
- هیچ تستی نباید به دیتابیس عملیاتی یا اطلاعات واقعی تولیدی دست بزند. تست‌ها باید از دیتابیس موقت و Fixture مستقل استفاده کنند.

---

## 1. وضعیت فعلی مخزن و اجزای مورد بررسی

### 1.1 مسیرهای اصلی Core

| مسیر | مسئولیت |
|---|---|
| `core/worker.py` | حلقه اصلی، مصرف Bus، هماهنگی Monitor و Detectorها، Retry و Acknowledge |
| `core/bus_consumer.py` | خواندن و توزیع منصفانه داده از جدول‌های Bus |
| `core/catalog.py` | کشف و ساخت فهرست Seriesهای فعال |
| `core/ops_monitor.py` | پایش مستقل از Baseline: تغییر نقطه‌ای، Missing و Flatline |
| `core/pipeline.py` | مسیر تحلیل Baseline و اجرای Detectorها و Policy |
| `core/baseline_store.py` | بارگذاری چند Baseline و Lookup با کلید Series/Weekday/Slot |
| `core/detectors/` | Detectorهای L1 تا L4 |
| `core/rules/hard.py` | قواعد HARD مانند صفرشدن یا Clip |
| `core/rules/drift.py` | تشخیص Drift با EWMA/CUSUM |
| `core/rules/multi_window.py` | کنترل شواهد در چند پنجره |
| `core/rules/priority.py` | اولویت و ترکیب سیگنال‌ها |
| `core/policy.py` | تصمیم‌گیری بر اساس خروجی Detectorها |
| `core/stores.py` | ذخیره Detection، Alert و تاریخچه |
| `core/feedback.py` | ثبت بازخورد اپراتور |
| `core/feedback_tune.py` | پیشنهاد/اعمال تنظیم آستانه بر اساس Feedback |
| `core/replay.py` | بازپخش داده |
| `core/regression.py` | Snapshot و مقایسه رگرسیون |
| `core/shadow.py` | ثبت تصمیم Shadow |
| `core/maintenance.py` | نگهداری و پاک‌سازی دوره‌ای |
| `core/notify.py` | ارسال اعلان و Webhook |
| `core/reports.py` | گزارش چرخه و خروجی‌های ممیزی |
| `core/config.py` | بارگذاری و اعتبارسنجی تنظیمات |

### 1.2 مسیرهای اصلی Dashboard و API

| مسیر | مسئولیت |
|---|---|
| `web-dashboard/server.py` | HTTP server، سازگاری مسیرهای قدیمی و اتصال سرویس‌ها |
| `web-dashboard/dashboard_api/core.py` | Routeهای API هسته |
| `web-dashboard/dashboard_api/core_services.py` | سرویس‌های داده و تنظیمات Core |
| `web-dashboard/dashboard_api/monitor.py` | داده‌های وضعیت و سلامت مانیتورینگ |
| `web-dashboard/dashboard_api/historical.py` | خواندن و مقایسه داده تاریخی |
| `web-dashboard/dashboard_api/shad_rubika.py` | سرویس صفحه اختصاصی SHAD/RUBIKA |
| `web-dashboard/dashboard_api/validation.py` | اعتبارسنجی ورودی API |
| `web-dashboard/dashboard_api/security.py` | کنترل‌های امنیتی فعلی؛ تغییر آن در این فاز هدف نیست |
| `web-dashboard/src/ShadRubikaDashboard.tsx` | صفحه اختصاصی ترافیک SHAD/RUBIKA |
| `web-dashboard/src/CoreConfigPage.tsx` | تنظیمات Core |
| `web-dashboard/src/api/client.ts` | کلاینت API و مدیریت خطا |
| `web-dashboard/src/components/SimpleLineChart.tsx` | نمودار |
| `web-dashboard/src/App.tsx` | Shell و Navigation داشبورد |

### 1.3 تست‌های موجود و مهم

- `tests/test_ops_monitor.py`
- `tests/test_core_detectors.py`
- `tests/test_core_action_routing_and_bus_fairness.py`
- `tests/test_core_baseline_store_integrity.py`
- `tests/test_core_bus_batch_efficiency.py`
- `tests/test_core_bus_catalog_edge_cases.py`
- `tests/test_core_config_validation.py`
- `tests/test_core_config_api_validation.py`
- `tests/test_core_feedback_maintenance_edges.py`
- `tests/test_core_processing_failures.py`
- `tests/test_feedback_tune.py`
- `tests/test_dashboard_core_config_route.py`
- `tests/test_dashboard_server.py`
- `tests/test_shad_rubika_dashboard.py`
- `tests/test_ops_monitor.py`
- `tests/test_detection.py`

این فهرست، نقطه شروع است؛ وجود تست به‌تنهایی اثبات نمی‌کند که تمام حالت‌های یک قابلیت پوشش داده شده‌اند.

---

## 2. قراردادهای داده و زمان — مبنای تمام تست‌ها

### 2.1 قرارداد نمونه ترافیک

هر Observation باید حداقل این اطلاعات را داشته باشد:

| فیلد | انتظار |
|---|---|
| `series_id` | شناسه پایدار Series؛ نه صرفاً عنوان نمایشی پنل |
| `timestamp_ms` | زمان منبع بر حسب Unix epoch milliseconds |
| `value` | مقدار عددی خام و معتبر |
| `source` | منبع/مسیر تولید داده |
| `id` یا شناسه رکورد Bus | شناسه یکتا در صف ورودی |
| `collected_at_utc` | زمان جمع‌آوری، در صورت موجود بودن |
| `unit` | واحد واقعی شاخص، در صورت معلوم بودن |
| `quality` | وضعیت کیفیت داده یا دلایل رد/هشدار، در صورت موجود بودن |

مقادیر `NaN`، مثبت/منفی بی‌نهایت، رشته غیرعددی، Timestamp نامعتبر و مقادیر خارج از دامنه قابل ذخیره SQLite باید به‌صورت کنترل‌شده رد یا قرنطینه شوند؛ نباید به‌عنوان مقدار سالم وارد Detector شوند.

### 2.2 قرارداد زمان پروژه

- فاصله نمونه‌برداری مورد انتظار: **120 ثانیه**.
- منطقه زمانی نمایش و ویژگی‌های تاریخی: **Asia/Tehran**.
- روز هفته: شنبه = 0 تا جمعه = 6.
- Slot دو دقیقه‌ای: `(hour * 60 + minute) // 2`.
- فاز مشاهده‌شده Timestamp در تنظیم Collector: `phase_sec = 70` بر مبنای epoch modulo 120؛ برچسب محلی مشاهده‌شده در داده‌های فعلی حدود `:01:10`، `:03:10` و ... است.
- فاز Timestamp را از روی ظاهر ساعت یا برای گردکردن برچسب‌ها تغییر ندهید؛ فقط با مقایسه Timestamp خام منبع و داده ذخیره‌شده.
- زمان دریافت، زمان جمع‌آوری، زمان آخرین نمونه منبع و زمان فعلی سیستم چهار مفهوم متفاوت‌اند و نباید در UI یا محاسبات با یکدیگر اشتباه شوند.

### 2.3 تأخیر منبع

منبع Grafana/Zabbix ممکن است چند دقیقه عقب‌تر از زمان جاری داده منتشر کند. در تنظیمات فعلی پروژه، بودجه تأخیر منبع حدود 300 ثانیه و Retry tolerance جداگانه تعریف شده است.

الزامات:

- آخرین Timestamp موجود را با «زمان واقعی اکنون» یکی فرض نکنید.
- تأخیر منبع نباید به‌عنوان Missing یا قطعی سرویس تفسیر شود، مگر پس از کسر بودجه تأخیر و Slack.
- تأخیر منبع و تأخیر Collector دو معیار مجزا هستند.
- تست باید ساعت را Freeze کند؛ استفاده از Sleep واقعی در تست‌های زمان‌محور ممنوع است.
- سناریوهای مرزی دقیقاً در آستانه، یک میلی‌ثانیه قبل و یک میلی‌ثانیه بعد از آستانه بررسی شوند.

### 2.4 مقادیر خام و Normalization

- مقدار خام ترافیک باید بدون تغییر در Store نگهداری شود.
- تغییر واحد، مقیاس‌کردن به 0 تا 1، تقسیم بر میلیون/میلیارد یا گردکردن نباید در لایه ذخیره‌سازی و بدون قرارداد واحد انجام شود.
- اگر نمایش خواناتر لازم است، تبدیل صرفاً در لایه Presentation انجام شود و مقدار خام نیز در API/Tooltip قابل دسترسی بماند.
- درصد انحراف یک شاخص مشتق‌شده است؛ جایگزین مقدار خام نیست.
- تست اعداد بسیار بزرگ، اعشاری، صفر، نزدیک صفر و مقادیر منفی (اگر برای آن Series مجاز نیستند، با سیاست رد صریح) الزامی است.

---

## 3. معماری و مرز مسئولیت‌ها

### 3.1 مسیر اصلی داده

```text
Collector / Source
      |
      v
Points SQLite + Bus
      |
      v
CoreWorker
      |
      +--> Catalog / Series configuration
      |
      +--> OpsMonitor (بدون نیاز به Baseline)
      |
      +--> Baseline Pipeline (در صورت فعال بودن)
      |       +--> L1 / L2 / L3 / L4
      |       +--> Policy / Multi-window
      |
      +--> HARD / DRIFT / سایر Ruleها
      |
      v
Atomic Store transaction
      +--> Detections
      +--> Alerts
      +--> Alert history
      +--> Stateful checkpoints
      |
      +--> Notification / Webhook بعد از Commit
      |
      v
Dashboard API
      |
      v
React UI
```

### 3.2 مرزهای غیرقابل نقض

1. Dashboard موتور تشخیص اصلی نیست.
2. Core نباید برای اجرای OpsMonitor به وجود Baseline وابسته باشد.
3. شکست Baseline نباید پایش Missing/Spike عملیاتی را متوقف کند.
4. خطای یک Series نباید پردازش سایر Seriesها را متوقف کند.
5. UI نباید یک هشدار را صرفاً از روی رنگ یا آستانه نمایشی خودش به‌عنوان Alert پایدار معرفی کند.
6. Webhook نباید قبل از Commit شدن Alert به‌عنوان رخداد موفق ارسال شود.
7. شکست Notification نباید Alert ذخیره‌شده را Rollback کند.
8. هیچ Bus row نباید پیش از ذخیره نتیجه و State لازم، ACK شود.
9. تنها یک Core worker مجاز است به‌عنوان مصرف‌کننده/نویسنده فعال برای همان Storeها کار کند؛ اجرای هم‌زمان چند Worker روی یک State مشترک باید کنترل یا صریحاً ممنوع شود.
10. API باید داده ذخیره‌شده را با Schema مشخص ارائه کند؛ UI نباید از روی فیلد گم‌شده مقدار صفر یا وضعیت سالم جعل کند.

---

## 4. فهرست یافته‌ها و ریسک‌های تاریخی که باید بسته شوند

این بخش عمداً بین «اصلاح ثبت‌شده در مخزن» و «اعتبارسنجی لازم» تفاوت می‌گذارد. اصلاح کد به‌معنای بسته‌شدن ریسک در محیط واقعی نیست.

| شناسه | موضوع | وضعیت مبنا | معیار بستن |
|---|---|---|---|
| AUD-01 | ناسازگاری نام Action بین Worker و Store/Downstream | اصلاحات Routing در PR #7 ثبت شده | تست همه Actionها در مسیر Atomic و Fallback |
| AUD-02 | ناعادلانه بودن مصرف چند جدول Bus | Round-robin quota در PR #7 ثبت شده | تست تعداد جدول بیشتر از batch و اثبات عدم Starvation |
| AUD-03 | عدم ارسال Notification برای Detectionهای Baseline | اصلاح در PR #7 ثبت شده | تست Commit، ارسال و شکست Webhook |
| AUD-04 | تداخل Fingerprint هشدار Ruleهای متفاوت | Rule-aware fingerprint در PR #7 ثبت شده | تست استقلال چرخه هر Rule و مهاجرت Legacy |
| AUD-05 | پیشروی State در Duplicate/Out-of-order یا قبل از Persist | اصلاح checkpoint/retry در PR #7 ثبت شده | Crash/retry و اثبات عدم دوباره‌شماری |
| AUD-06 | Hot reload فایل Baseline نامعتبر | حفظ آخرین Index سالم در PR #7 ثبت شده | تعویض فایل سالم با فایل خراب و بازگشت فایل سالم |
| AUD-07 | وابستگی Replay به محیط جاری | محدودیت در PR #7 تصریح شده | ثبت Config/Baseline snapshot برای Replay کاملاً بازتولیدپذیر |
| AUD-08 | Idempotency و محدودیت یکتایی Feedback | اصلاح ثبت و Migration در PR #7 ثبت شده | درخواست تکراری، کلید خالی، کلید یکسان و Migration |
| AUD-09 | منطق تشدید Ops | اصلاح semantics در PR #7 ثبت شده | تست فوری Critical و تشدید چندمرحله‌ای |
| AUD-10 | تکرار منطق Detector در Dashboard | ریسک معماری قابل بررسی | اثبات Parity با Core یا انتقال تصمیم به Core |
| AUD-11 | ورود داده Interpolated به Baseline | ریسک تاریخی گزارش‌شده؛ نیازمند اثبات با داده و کد تولید Baseline | حذف/علامت‌گذاری داده مصنوعی و تست عدم آلودگی |
| AUD-12 | رفتار MAD صفر و بسیار کوچک | سیاست SKIP برای MAD صفر در تست‌ها دیده می‌شود | تست صفر، epsilon، مقدار بسیار کوچک و داده ثابت |
| AUD-13 | Quick Testهای غیرمستقل | ریسک تاریخی گزارش‌شده | جداکردن Train/Validation/Test و جلوگیری از نشت داده |
| AUD-14 | درصدهای Stress گمراه‌کننده | ریسک تاریخی گزارش‌شده | تعریف دقیق مخرج، تعداد نمونه و پنجره و تطبیق با شمارش خام |
| AUD-15 | منطق همسایه‌های ±3 ضعیف | ریسک تاریخی گزارش‌شده | تست لبه روز/هفته، کمبود داده، فاصله زمانی و هم‌پوشانی |
| AUD-16 | وضعیت PASS در Data Quality بیش از حد خوش‌بینانه | ریسک تاریخی گزارش‌شده | PASS فقط با عبور همه کنترل‌های اجباری و گزارش دلیل هر کنترل |
| AUD-17 | هویت/Mapping و Merge داده Baseline | ریسک تاریخی گزارش‌شده | یکتایی کلید، precedence، عدم برخورد Series و گزارش منبع انتخابی |
| AUD-18 | تست زنده Grafana و تأخیر واقعی | هنوز نیازمند اجرای محیطی | مقایسه Timestamp خام Grafana، Collector و SQLite |
| AUD-19 | Webhook واقعی و خطاهای شبکه | هنوز نیازمند اجرای محیطی | تست endpoint واقعی یا Mock کنترل‌شده و ثبت نتیجه |
| AUD-20 | اجرای طولانی و بازیابی Crash/Disk full | هنوز نیازمند تست عملیاتی | Soak، قطع اجباری، پرشدن دیسک و Restart بدون فساد |

### 4.1 اقدام لازم برای AUD-10: جلوگیری از دو منبع حقیقت

در سرویس `dashboard_api/shad_rubika.py` تابع `_live_detection` منطق L1/L2/L3 و Policy را برای نمایش صفحه SHAD/RUBIKA بازتاب می‌دهد. این الگو خطر Divergence دارد؛ چون تغییر آستانه یا فرمول در Core ممکن است در Dashboard هم‌زمان اعمال نشود.

الزامات:

- تست پاریتی باید ورودی یکسان را به Detectorهای Core و تابع نمایش Dashboard بدهد.
- برای تمام حالت‌های HIGH، LOW، OK، SKIP، MAD صفر، Median صفر، Missing Quantile، Disabled detector و Insufficient votes خروجی‌ها مقایسه شوند.
- در معماری مطلوب، API خروجی Core را ارائه کند و Dashboard فقط آن را Render کند.
- تا قبل از Refactor، تست پاریتی اجباری و شکست آن Blocker است.
- محاسبه Historical comparison با Baseline detector یکی نیست؛ این دو باید با نام، داده و توضیح جداگانه باقی بمانند.

### 4.2 اقدام لازم برای AUD-11: جلوگیری از آلودگی Baseline

داده‌های Interpolated/filled ممکن است برای نمایش Gap یا تحلیل کیفیت مفید باشند، اما نباید بدون تصمیم صریح وارد توزیع مرجع و آمار Baseline شوند.

الزامات:

- هر نقطه تاریخی باید provenance داشته باشد: observed، interpolated، repaired یا unknown.
- Baseline production باید فقط از نمونه‌های مجاز و معتبر ساخته شود.
- تعداد نمونه حذف‌شده به تفکیک علت در Metadata ثبت شود.
- اگر فایل تاریخی provenance ندارد، وضعیت آن باید صریحاً UNKNOWN باشد؛ نباید به‌صورت خودکار observed فرض شود.
- تست بسازید که چند Spike و Gap مصنوعی را وارد تاریخچه کند و ثابت کند Median/Quantile/MAD مرجع با ورود داده مصنوعی ناخواسته تغییر نمی‌کند.
- خروجی Baseline باید شامل بازه زمانی، تعداد رکورد خام، تعداد رکورد معتبر، تعداد حذف‌شده، تعداد Duplicate، تعداد Interpolated و نسخه الگوریتم باشد.

### 4.3 اقدام لازم برای AUD-12: سیاست پراکندگی صفر

- MAD صفر به‌تنهایی اثبات ناهنجاری نیست.
- Detector مبتنی بر MAD باید در حالت غیرقابل محاسبه، SKIP با reason مشخص برگرداند؛ نه عدد بی‌نهایت، صفر ساختگی یا وضعیت OK.
- اگر روش جایگزین مثل IQR یا Quantile فعال است، تصمیم آن مستقل و با توضیح خودش ثبت شود.
- epsilon باید فقط برای جلوگیری از تقسیم عددی نامعتبر و با معنای آماری مستند استفاده شود؛ افزودن epsilon نباید به‌طور پنهانی حساسیت Detector را تغییر دهد.
- داده ثابت و واقعی ممکن است برای بعضی Series طبیعی باشد؛ Flatline باید تنظیم‌پذیر و Series-aware باشد.

### 4.4 اقدام لازم برای AUD-13 تا AUD-16: اعتبار تست تاریخی و کیفیت داده

- هیچ داده‌ای که در ساخت Baseline استفاده شده نباید به‌عنوان Test مستقل برای سنجش همان Baseline معرفی شود.
- تقسیم زمانی باید Chronological و بدون Shuffle تصادفی باشد.
- پنجره‌های آموزش/مرجع و ارزیابی باید مرز زمانی روشن داشته باشند.
- نتیجه باید حداقل شامل Precision، Recall، False Positive Rate، False Alerts per day، Detection delay و تعداد نمونه قابل ارزیابی باشد.
- در نبود Ground Truth، از عنوان‌هایی مانند «Accuracy قطعی» استفاده نشود؛ نتیجه باید با عنوان Proxy/Unlabeled evaluation گزارش شود.
- Stress test باید تعداد واقعی نمونه‌های Inject شده و تعداد Alertهای واقعی را نشان دهد؛ درصد بدون مخرج روشن قابل قبول نیست.
- همسایه‌های ±3 باید بر اساس Timestamp/Slot واقعی و کلید Series انتخاب شوند؛ صرفاً سه ردیف قبل و بعد کافی نیست.
- عبور از کنترل Timestamp، Coverage، Duplicate، Missing، Non-finite، Gap، Provenance و حداقل Sample count باید در گزارش کیفیت مشخص باشد.

---

## 5. Baseline و Detectorها — ماتریس تست

### 5.1 کلید و انتخاب Baseline

کلید منطقی مورد انتظار:

`(series_id, weekday_index, slot_index)`

تست‌ها:

- [ ] هر Series فقط Baseline متعلق به خودش را دریافت کند.
- [ ] Mapping صریح `panel_map` بر حدس نام پوشه اولویت داشته باشد.
- [ ] دو پوشه با نام مشابه یا Case متفاوت موجب ادغام ناخواسته نشوند.
- [ ] دو فایل که یک کلید یکسان تولید می‌کنند، طبق precedence مستند رفتار کنند؛ انتخاب منبع در Metadata مشخص باشد.
- [ ] کلید تکراری بی‌صدا Overwrite نشود.
- [ ] فایل Parquet خراب، ناقص یا دارای Schema ناسازگار باعث حذف آخرین Index سالم نشود.
- [ ] CSV fallback فقط طبق سیاست مشخص استفاده شود.
- [ ] نبود Baseline یک Series، سایر Seriesها را از کار نیندازد.
- [ ] Baseline خالی، کم‌نمونه و ناقص از READY تفکیک شود.
- [ ] Hot reload با فایل معتبر، فایل نامعتبر و فایل حذف‌شده تست شود.

### 5.2 اعتبارسنجی ردیف Baseline

فیلدهای عددی شامل median، mad، mean، std، p10، p25، p75، p90، iqr، min، max و count هستند.

- [ ] مقدار غیرعددی رد شود.
- [ ] NaN و Infinity رد شوند.
- [ ] MAD، STD، IQR و Count منفی رد شوند.
- [ ] Count اعشاری رد شود.
- [ ] ترتیب آماری ناسازگار مانند min > median یا p10 > p90 رد شود.
- [ ] Null برای آمار اختیاری Null بماند و به صفر تبدیل نشود.
- [ ] خطای یک ردیف، در صورت امکان، فقط همان ردیف را حذف کند و تعداد `invalid_values` ثبت شود.
- [ ] ردیف نامعتبر در گزارش Source metadata قابل مشاهده باشد.

### 5.3 ماتریس Detector

| Detector | ورودی مورد نیاز | تست مثبت | تست منفی/مرزی |
|---|---|---|---|
| L1 Percent | Median معتبر و غیرصفر | انحراف بالاتر/پایین‌تر از حد | Median صفر، Median Null، مرز دقیق، ورودی غیرمتناهی |
| L2 Robust Z | Median و MAD | Z بالاتر از حد | MAD صفر/خیلی کوچک، Null، منفی، Infinity |
| L3 Quantile | P10/P90 یا حدود تنظیم‌شده | خروج از باند | Quantile معکوس، Null، مساوی بودن دو حد |
| L4 IQR | Q1/Q3/IQR | خروج از Fence | IQR صفر، داده ثابت، Q1/Q3 ناقص |
| HARD | قواعد مستقل مانند zero/clip | عبور از شرط سخت | مقدار نزدیک حد، خاموش بودن Rule، مقدار صفر واقعی مجاز |
| DRIFT | دنباله زمانی | Drift تدریجی | Noise کوتاه، Reset، Gap، Duplicate |
| Multi-window | مشاهده‌های یکتای زمانی | تکرار تخلف در پنجره | Poll تکراری، نمونه غیرتخلف، پنجره ناقص |
| Policy | رأی Detectorها | توافق کافی | SKIP، اختلاف رأی، رأی ناکافی |

### 5.4 Policy و Consensus

- [ ] حداقل تعداد رأی از تعداد Detectorهای فعال بیشتر نباشد یا Config در این حالت با خطای روشن رد شود.
- [ ] Detector غیرفعال در مخرج رأی‌گیری لحاظ نشود.
- [ ] SKIP رأی OK محسوب نشود.
- [ ] اگر شواهد کافی نیست، برچسب INSUFFICIENT یا INCONCLUSIVE برگردد؛ نه NORMAL.
- [ ] یک Detector غیرعادی و بقیه OK/SKIP نباید بدون سیاست صریح به Alert قطعی تبدیل شود.
- [ ] کمبود شواهد نباید Alert باز را به‌اشتباه Resolve کند.
- [ ] خروجی Policy باید agree، required، enabled detectors، skipped detectors و reason را برگرداند.

---

## 6. Ops Monitor و چرخه هشدار

### 6.1 Point Change

فرمول درصد تغییر:

`(current - previous) / abs(previous) * 100`

برای مقدار قبلی صفر یا نزدیک صفر، درصد معمولی نباید جعل شود؛ باید مسیر zero-transition با Rule و آستانه مشخص استفاده شود.

- [ ] افزایش و کاهش جداگانه.
- [ ] مرز دقیق high_pct و low_pct.
- [ ] critical_pct فوری در صورت فعال بودن سیاست.
- [ ] تشدید بر اساس consecutive hits.
- [ ] تغییر جهت: Resolve هشدار قبلی و سپس Open جهت جدید طبق ترتیب اتمیک.
- [ ] Gap بزرگ‌تر از max_comparison_gap_slots، streak را قطع کند.
- [ ] Duplicate و Out-of-order هیچ State یا Alert را تغییر ندهند.
- [ ] Resolve فقط با نمونه جدید و معتبر و مطابق سیاست hysteresis انجام شود.
- [ ] نمونه عادی قدیمی نباید Alert جدیدتر را Resolve کند.
- [ ] تنظیمات Global و Per-series override دقیقاً Merge شوند.

### 6.2 Missing Data

فرمول مفهومی:

`effective_age = max(0, now - last_point_ts - expected_lag - lag_slack)`

`missed_slots = floor(effective_age / interval_seconds)`

- [ ] expected_lag از تنظیم Series درست خوانده شود.
- [ ] Slack فقط یک‌بار اعمال شود.
- [ ] مرز صفر، یک Slot، آستانه Warning و Critical تست شود.
- [ ] Series که هنوز هیچ داده‌ای نگرفته است، پس از Grace period قابل مشاهده شود.
- [ ] دریافت نقطه جدید Alert مربوط به Missing را با reason دقیق Resolve کند.
- [ ] زمان سیستم و Timestamp منبع با یکدیگر اشتباه نشوند.
- [ ] نبود یک جدول یا خرابی DB به‌عنوان Missing یک Series تفسیر نشود؛ Store error جداست.

### 6.3 Flatline

- [ ] خاموش بودن Flatline واقعاً مانع ساخت Alert شود.
- [ ] مقدار ثابت طبیعی برای Seriesهای مجاز هشدار نسازد.
- [ ] تعداد Hit، بازه زمانی و epsilon روشن باشد.
- [ ] تغییر کوچک واقعی با مقدار نویز شناور اشتباه نشود.
- [ ] بازگشت تغییر، Alert را طبق سیاست Resolve کند.

### 6.4 Alert lifecycle

وضعیت‌های مورد انتظار باید در Store و API یکسان باشند.

- [ ] OPENED فقط یک بار برای یک Fingerprint.
- [ ] تکرار همان رخداد به‌جای Alert جدید، Update/Touch شود.
- [ ] ESCALATED و DEESCALATED فقط هنگام تغییر Severity ثبت شوند.
- [ ] RESOLVED فقط برای همان Rule/Fingerprint ثبت شود.
- [ ] Ruleهای متفاوت روی یک Series و Direction چرخه مستقل داشته باشند.
- [ ] Alert قدیمی Legacy فقط با شرط تطبیق Rule مهاجرت کند.
- [ ] تاریخچه Transitionها با جزئیات قبل/بعد و reason حفظ شود.
- [ ] Alert و State مربوطه در یک تراکنش یا پروتکل اتمیک سازگار ذخیره شوند.
- [ ] خطای Persist نباید Bus row را ACK کند.
- [ ] خطای Webhook پس از Commit نباید Alert را از بین ببرد.

### 6.5 Action routing

Actionهای استاندارد:

- `open`
- `open_or_touch`
- `touch`
- `resolve`

برای هر Action، مسیرهای Atomic و Fallback باید تست شوند. Action ناشناخته یا خالی باید خطای صریح ایجاد کند؛ نادیده‌گرفتن بی‌صدای آن مجاز نیست.

---

## 7. Worker، Bus، Retry و بازیابی

### 7.1 Fairness و Batch

- [ ] وقتی تعداد جدول‌ها بیشتر از Batch size است، هر جدول طبق سهم منصفانه فرصت پردازش داشته باشد.
- [ ] جدول پرترافیک، جدول کم‌ترافیک را برای همیشه عقب نیندازد.
- [ ] Batch size صفر، منفی یا نامعتبر با Validation کنترل شود.
- [ ] ترتیب Timestamp و شناسه رکورد برای داده‌های هم‌زمان Deterministic باشد.
- [ ] Limit صفر در Replay واقعاً صفر رکورد برگرداند.
- [ ] ترتیب tie در Timestamp یکسان ثابت باشد.

### 7.2 At-least-once و Idempotency

- [ ] یک Bus row در صورت Retry، Alert تکراری نسازد.
- [ ] Detectorهای Stateful در Retry از Checkpoint معتبر Restore شوند.
- [ ] یک Timestamp دوبار Streak را جلو نبرد.
- [ ] پس از Crash پیش از Commit، Row دوباره قابل پردازش باشد.
- [ ] پس از Commit و پیش از ACK، Retry نتیجه تکراری نسازد.
- [ ] خطای موقت با خطای دائمی تفکیک شود.
- [ ] بعد از max_processing_attempts، رکورد با علت مشخص Quarantine شود.
- [ ] Quarantine به‌صورت خودکار و بدون بررسی اپراتور وارد چرخه نشود.
- [ ] شکست Ledger خطا نباید باعث ACK و از دست‌رفتن داده شود.

### 7.3 Isolation

- [ ] خطای یک Series پردازش Series دیگر را متوقف نکند.
- [ ] خرابی Baseline فقط مسیر Baseline را محدود کند؛ Ops Monitor ادامه یابد.
- [ ] خطای Notification فقط Notification را محدود کند.
- [ ] خطای گزارش‌سازی مانع Persist اصلی نشود، مگر گزارش بخشی از قرارداد اتمیک باشد.
- [ ] خطای خواندن یک جدول Bus در صورت امکان به خطای همان منبع محدود شود.

### 7.4 Graceful shutdown و عملیات طولانی

- [ ] Ctrl+C موجب خروج کنترل‌شده شود.
- [ ] وسط Batch، State ناقص ACK نشود.
- [ ] اجرای مجدد از داده Pending ادامه دهد.
- [ ] دو Worker هم‌زمان برای یک Store به‌صورت صریح شناسایی/ممنوع شوند.
- [ ] Lock باقی‌مانده پس از Crash، امکان بازیابی امن داشته باشد.
- [ ] حافظه، تعداد Connectionها و حجم Log در اجرای 24 تا 72 ساعته رشد کنترل‌نشده نداشته باشد.

---

## 8. Dashboard API — قرارداد و تست

### 8.1 Routeهای مهم

Routeهای موجود را از کد و OpenAPI/Route dispatch نهایی استخراج و در زمان تست با پاسخ واقعی تطبیق دهید. مسیرهای شناخته‌شده شامل:

- `GET /api/core/monitor-status`
- `GET /api/core/alerts`
- `GET /api/core/alert-history`
- `GET /api/core/detections`
- `GET /api/core/config`
- `GET /api/core/feedback`
- `GET /api/core/notify-log`
- `GET /api/shad-rubika/dashboard` (مسیر دقیق باید با Route فعلی تطبیق داده شود)
- Routeهای عمومی Health، Points، Events و Collector status طبق پیاده‌سازی جاری.

### 8.2 اعتبار ورودی و پاسخ

- [ ] پارامتر limit غیرعددی → HTTP 400.
- [ ] limit منفی، صفر و بسیار بزرگ طبق سیاست ثابت Clamp یا Reject شود.
- [ ] offset منفی رد یا Clamp شود.
- [ ] فیلترهای تاریخ نامعتبر، تاریخ شروع بعد از پایان و Timezone نامعتبر کنترل شوند.
- [ ] شناسه Series و نام جدول فقط از الگوی مجاز عبور کنند.
- [ ] ورودی JSON که Object نیست برای Config POST رد شود.
- [ ] فیلدهای ناشناخته طبق سیاست سازگار و مستند مدیریت شوند.
- [ ] خطای DB با HTTP status مناسب و پیام قابل فهم برگردد.
- [ ] Stack trace، مسیرهای محرمانه و اطلاعات حساس در پاسخ عمومی افشا نشود.
- [ ] JSON پاسخ در همه حالت‌ها Schema پایدار داشته باشد.
- [ ] فیلد ناموجود با صفر، آرایه خالی یا وضعیت Healthy جایگزین نشود مگر معنای قرارداد همین باشد.

### 8.3 Config API

- [ ] Config نامعتبر قبل از Backup یا Replace رد شود.
- [ ] عدد NaN/Infinity و مقادیر خارج از Range رد شوند.
- [ ] Boolean رشته‌ای مانند `"false"` به‌اشتباه True نشود.
- [ ] Revision قدیمی با HTTP 409 رد شود.
- [ ] Save هم‌زمان دو اپراتور باعث Lost update نشود.
- [ ] ذخیره فایل اتمیک باشد.
- [ ] فایل قبلی در خطای Write حفظ شود.
- [ ] Worker پس از Hot reload، Config معتبر جدید را بارگذاری کند.
- [ ] Config نامعتبر جدید، Config معتبر قبلی را از بین نبرد.
- [ ] Per-series override فقط در محل canonical خود ذخیره شود و دو منبع حقیقت ساخته نشود.

### 8.4 API امنیتی در این فاز

Login و احراز هویت کاربر توسعه داده نمی‌شود. با این حال، کنترل فعلی API را حذف نکنید:

- Bind پیش‌فرض Loopback حفظ شود.
- اگر Token/Origin protection فعلی فعال است، تست رگرسیون آن باقی بماند.
- POSTها باید Content-Type و Origin مورد انتظار را کنترل کنند.
- هیچ Token یا Secret در React bundle، Log یا Git قرار نگیرد.
- این موارد در این سند فقط برای جلوگیری از Regression هستند، نه توسعه قابلیت Login.

---

## 9. داشبورد React — تست نمایش و تعامل

### 9.1 صفحه SHAD/RUBIKA

- [ ] آخرین مقدار، Timestamp منبع و زمان تولید پاسخ جدا و واضح باشند.
- [ ] سن داده و وضعیت Freshness با بودجه تأخیر منبع محاسبه شود.
- [ ] نمودار با داده خالی، یک نقطه، نقاط زیاد، Gap و Timestamp نامرتب خراب نشود.
- [ ] مقادیر خام در Tooltip قابل مشاهده باشند.
- [ ] درصد انحراف و اختلاف عددی با Baseline جدا نمایش داده شوند.
- [ ] Baseline unavailable با صفر یا نمودار سالم اشتباه نشود.
- [ ] خط Historical reference از خط Baseline detector جدا باشد.
- [ ] مرجع تاریخی از داده آینده نسبت به نقطه جاری استفاده نکند.
- [ ] مرجع همان روز جاری نباید به‌عنوان تاریخچه مستقل همان نقطه استفاده شود.
- [ ] روز هفته و Slot بر اساس Asia/Tehran و قرارداد شنبه‌محور باشد.
- [ ] هشدارهای Persist شده Core با تشخیص لحظه‌ای/نمایشی اشتباه نشوند.
- [ ] رخداد Collector، Detection و Alert از نظر منبع و نوع جدا باشند.
- [ ] تعداد هشدارها در Summary با فیلتر و داده جدول سازگار باشد.
- [ ] CSV export فیلتر/محدوده مورد انتظار را صادر کند و ستون‌های خام را نگه دارد.
- [ ] Refresh هم‌زمان و پاسخ دیررس، داده جدیدتر را با پاسخ قدیمی جایگزین نکند.
- [ ] خطای یک Endpoint باعث پاک‌شدن آخرین داده سالم بخش‌های مستقل نشود.
- [ ] حالت Loading، Empty، Error، Stale و Partial data از هم متمایز باشند.

### 9.2 صفحه Core Config

- [ ] مقدار اولیه UI از Config واقعی خوانده شود.
- [ ] Null یا فیلد غایب به Default مستند تبدیل شود، نه مقدار گمراه‌کننده.
- [ ] تغییر هر فیلد فقط همان فیلد/بخش را تغییر دهد.
- [ ] Global و Per-series override در UI قابل تشخیص باشند.
- [ ] Save، Loading، Success، Conflict و Error حالت مستقل داشته باشند.
- [ ] پس از Save، Reload از سرور همان مقادیر را نشان دهد.
- [ ] Config revision در درخواست ذخیره لحاظ شود.
- [ ] فیلدهای Advanced، Feedback، Notify و Maintenance در رفت‌وبرگشت JSON حذف نشوند.
- [ ] تغییر Tab یا Refresh، Draft ذخیره‌نشده را بی‌صدا از بین نبرد؛ رفتار مشخص باشد.

### 9.3 API Client و Polling

- [ ] پاسخ HTML به‌جای JSON پیام خطای قابل فهم بدهد.
- [ ] AbortError به‌عنوان خطای عملیاتی گزارش نشود.
- [ ] درخواست قبلی پس از تغییر صفحه/فیلتر Cancel شود.
- [ ] Polling پس از Unmount متوقف شود.
- [ ] Polling باعث انباشته‌شدن درخواست‌های هم‌زمان نشود.
- [ ] خطای موقت آخرین داده سالم را پاک نکند.
- [ ] نمایش خطای API از پیام موفقیت جعلی جلوگیری کند.

---

## 10. Replay، Feedback، Shadow و Tuning

### 10.1 Replay و Regression

- [ ] ورودی Snapshot شامل شناسه، Timestamp، Value و ترتیب واقعی نقاط باشد.
- [ ] Replay همان Snapshot دوباره همان خروجی را تولید کند.
- [ ] Fingerprint و شناسه رخدادهای تکراری ثابت باشند.
- [ ] Config و Baseline مورد استفاده Replay نسخه‌گذاری شوند.
- [ ] اگر Config/Baseline از محیط فعلی خوانده می‌شوند، گزارش صریحاً بگوید Replay کاملاً Hermetic نیست.
- [ ] تفاوت خروجی دو نسخه با Series، Timestamp، Rule، Severity و reason گزارش شود.
- [ ] تغییر تعداد Alert بدون تغییر داده/Config باید قابل ریشه‌یابی باشد.

### 10.2 Feedback

- [ ] TP، FP، FN و Expected با تعریف دقیق و قابل توضیح ذخیره شوند.
- [ ] Feedback به Alert/Detection درست متصل شود.
- [ ] کلید Idempotency یک درخواست تکراری را خنثی کند.
- [ ] کلید خالی به یک Unique key مشترک تبدیل نشود.
- [ ] Feedback append-only یا با Audit trail تغییر کند.
- [ ] آمار UI با Query مستقیم Store تطبیق داشته باشد.
- [ ] حذف/Retention داده Feedback، گزارش تاریخی را بی‌صدا خراب نکند.

### 10.3 Threshold tuning

- [ ] Plan و Apply دو مرحله مجزا باشند.
- [ ] Plan شامل مقدار فعلی، مقدار پیشنهادی، دلیل و تعداد نمونه باشد.
- [ ] اعمال Plan قدیمی پس از تغییر Config رد شود.
- [ ] Series غیرفعال یا Detector خاموش در Tune نادیده گرفته شود.
- [ ] حدود بالا/پایین، نرخ تغییر و Range اعتبارسنجی شوند.
- [ ] Tune روی داده کم یا Feedback ناکافی پیشنهاد خطرناک تولید نکند.
- [ ] پیشنهادها خودکار و بی‌اجازه وارد Production Config نشوند.
- [ ] تغییر Config بعد از Apply قابل Audit و Rollback باشد.

### 10.4 Shadow mode

- [ ] تصمیم Shadow با تصمیم Live قاطی نشود.
- [ ] عدم وجود داده Shadow به‌عنوان عملکرد صحیح مدل تفسیر نشود.
- [ ] نسخه Rule/Config در هر رکورد ذخیره شود.
- [ ] مقایسه Shadow و Live روی Timestampهای یکسان انجام شود.

---

## 11. Notification، Maintenance و گزارش‌ها

### 11.1 Webhook

- [ ] Notification فقط پس از Commit Alert ارسال شود.
- [ ] Timeout و HTTP error کنترل شود.
- [ ] پاسخ غیر 2xx در Log/Notify store ثبت شود.
- [ ] شکست Webhook باعث Rollback Alert نشود.
- [ ] تکرار Notification قابل تشخیص باشد.
- [ ] تست با Mock server و endpoint محلی انجام شود.
- [ ] Secret در Log و خروجی تست نمایش داده نشود.
- [ ] رفتار retry و احتمال ارسال تکراری مستند باشد؛ Outbox پایدار در صورت نیاز به‌عنوان ارتقای بعدی بررسی شود.

### 11.2 Maintenance و Retention

- [ ] اجرای Maintenance با فاصله مثبت تنظیم شود.
- [ ] مقدار Retention صفر به‌معنای عدم حذف باشد، نه حذف همه داده‌ها.
- [ ] اجرای مجدد Maintenance امن و Idempotent باشد.
- [ ] عملیات روی DB فعال باعث حذف WAL/SHM یا خرابی نشود.
- [ ] تعداد رکورد قبل و بعد و تعداد حذف‌شده گزارش شود.
- [ ] خطای Maintenance مانع کار Core نشود.
- [ ] Maintenance هم‌زمان با Query/Write تست شود.

### 11.3 گزارش‌ها

- [ ] گزارش هر Cycle تعداد دریافت، پردازش، رد، Retry و Quarantine را نشان دهد.
- [ ] خطاهای هر Series تفکیک شوند.
- [ ] شمارش Detectorها با تعداد ورودی واقعی سازگار باشد.
- [ ] گزارش‌های CSV/JSON دارای Header و Encoding پایدار باشند.
- [ ] زمان تولید گزارش و Timezone مشخص باشد.
- [ ] گزارش قدیمی با فایل جدید بی‌صدا Overwrite نشود مگر رفتار مستند باشد.

---

## 12. تست‌های خودکار اجباری

### 12.1 اجرای Python

در ریشه پروژه:

```powershell
python --version
python -m pip install -r requirements.txt
python -m pip install pytest
python -m pytest -q
```

برای تست‌های هدفمند:

```powershell
python -m pytest tests/test_core_detectors.py -q
python -m pytest tests/test_ops_monitor.py -q
python -m pytest tests/test_core_action_routing_and_bus_fairness.py -q
python -m pytest tests/test_core_baseline_store_integrity.py -q
python -m pytest tests/test_core_processing_failures.py -q
python -m pytest tests/test_core_feedback_maintenance_edges.py -q
python -m pytest tests/test_shad_rubika_dashboard.py -q
python -m pytest tests/test_dashboard_core_config_route.py -q
python -m pytest tests/test_dashboard_server.py -q
```

تست‌های زمانی باید Clock قابل تزریق/Mock داشته باشند. تستی که برای رسیدن به آستانه واقعی چند دقیقه Sleep کند قابل قبول نیست.

### 12.2 اجرای Frontend

```powershell
cd web-dashboard
npm ci
npm run lint
npm run build
```

خروجی Build باید شامل `dist/index.html`، Assetهای تولیدی و فایل‌های Python/API لازم طبق اسکریپت Build فعلی باشد.

### 12.3 CI

برای Commit فعلی، وضعیت Checkها باید از GitHub Actions دوباره خوانده شود. گزارش موفق PR #7، جایگزین CI آخرین Commit نیست. اگر Check برای HEAD وجود ندارد، وضعیت را **Not verified** ثبت کنید، نه Passed.

### 12.4 حداقل کیفیت تست

- هر باگ اصلاح‌شده یک Regression test مستقل داشته باشد.
- تست‌ها از ترتیب اجرا و وضعیت تست دیگر مستقل باشند.
- دیتابیس تست در `tmp_path` یا پوشه موقت ساخته شود.
- از داده تولیدی، Secret یا Endpoint واقعی در CI استفاده نشود.
- تست API هم پاسخ موفق و هم پاسخ خطا را پوشش دهد.
- تست UI/Integration باید علاوه بر Lint و Build، رفتارهای کلیدی را هم بررسی کند.
- تست‌ها باید با Seed/Fixture ثابت قابل تکرار باشند.

---

## 13. اجرای محلی End-to-End در Windows

### 13.1 پیش‌نیاز

- Python 3.10 یا بالاتر؛ نسخه مورد استفاده را در گزارش ثبت کنید.
- وابستگی‌های `requirements.txt`.
- Node.js/npm فقط برای Build یا اجرای Dev UI.
- فایل‌های Config معتبر.
- Baseline تاریخی در مسیرهای تعریف‌شده در `config/core.json`.
- SQLiteهای تست یا کپی امن و غیرعملیاتی از داده.
- فضای کافی برای DB، WAL، گزارش و Snapshot.

### 13.2 آماده‌سازی نسخه تست

1. مخزن را در یک پوشه تست جداگانه Clone/Checkout کنید.
2. از دیتابیس عملیاتی استفاده نکنید.
3. `config/collector.json` و `config/core.json` را برای مسیرهای محلی تست بازبینی کنید.
4. مسیر Bus، Alerts، Detections، Events، Baseline و Reports را به پوشه تست هدایت کنید.
5. برای تست Core بدون Grafana از Fixtureهای ثابت استفاده کنید.
6. ساعت سیستم و Timezone را ثبت کنید.
7. قبل از اجرای هر تست، وضعیت DB و فایل‌های Baseline را ثبت کنید.

نمونه مسیرهای پیشنهادی تست:

```text
.local-test/
  data/
    bus/
    core/
    events/
    baseline/
    reports/
    runtime/
  logs/
  snapshots/
```

این مسیرها نمونه‌اند؛ نام و محل نهایی باید با Config واقعی پروژه هماهنگ شود.

### 13.3 اجرای Core بدون Collector زنده

در Terminal اول:

```powershell
python run_core.py status
python run_core.py once
```

برای اجرای پیوسته:

```powershell
python run_core.py loop
```

در Terminal دوم، با Fixture یا Script تستی چند نقطه معتبر، Duplicate، Out-of-order، Gap و مقدار غیرمعتبر به Bus تست وارد کنید. Core باید بدون وابستگی به صفحه Dashboard آن‌ها را پردازش کند.

### 13.4 اجرای Dashboard

در Terminal جداگانه، از ریشه پروژه:

```powershell
python .\\web-dashboard\\server.py
```

سپس:

```powershell
Invoke-RestMethod "http://127.0.0.1:8765/api/health" | ConvertTo-Json -Depth 8
Invoke-RestMethod "http://127.0.0.1:8765/api/core/monitor-status" | ConvertTo-Json -Depth 10
Invoke-RestMethod "http://127.0.0.1:8765/api/core/alerts?limit=50" | ConvertTo-Json -Depth 10
Invoke-RestMethod "http://127.0.0.1:8765/api/core/alert-history?limit=50" | ConvertTo-Json -Depth 10
Invoke-RestMethod "http://127.0.0.1:8765/api/core/detections?limit=50" | ConvertTo-Json -Depth 10
```

مسیر دقیق API صفحه SHAD/RUBIKA را از Route فعلی استخراج کنید؛ آن را از روی این سند حدس نزنید.

### 13.5 اجرای Dev UI (اختیاری)

```powershell
cd web-dashboard
npm ci
npm run dev
```

اگر Vite نیازمند Proxy به API است، تنظیم `vite.config.ts` را بررسی کنید. Dev UI و Python API باید به یک محیط تست و یک دیتابیس تست اشاره کنند.

### 13.6 تست دستی صفحه‌ها

- [ ] صفحه SHAD/RUBIKA باز شود.
- [ ] مقدار و زمان آخرین نقطه با SQLite تطبیق داده شود.
- [ ] Baseline availability و شمارش رکوردها با فایل واقعی تطبیق داده شود.
- [ ] Detector status و reason با خروجی Core یکسان باشد.
- [ ] Alert فعال و History با Store تطبیق داده شود.
- [ ] صفحه Core Config مقادیر واقعی Config را نشان دهد.
- [ ] تغییر تستی Config ذخیره و پس از Refresh بازیابی شود.
- [ ] Conflict با Revision قدیمی قابل مشاهده باشد.
- [ ] CSV خروجی قابل بازشدن و دارای مقادیر خام باشد.
- [ ] قطع موقت API، UI را از کار نیندازد و آخرین داده سالم را حفظ کند.
- [ ] پس از Restart Core، State و Alertهای قبلی حفظ شوند.

---

## 14. سناریوهای End-to-End اجباری

| سناریو | ورودی | نتیجه مورد انتظار |
|---|---|---|
| E2E-01 | یک نقطه سالم | ذخیره، پردازش، وضعیت NORMAL/بدون Alert |
| E2E-02 | افزایش بالاتر از حد | Detection/Alert مطابق Policy |
| E2E-03 | کاهش پایین‌تر از حد | جهت LOW صحیح |
| E2E-04 | دو افزایش متوالی | تشدید مطابق consecutive hits |
| E2E-05 | نقطه عادی بعد از Spike | Resolve مطابق hysteresis |
| E2E-06 | Timestamp تکراری با Value متفاوت | بدون تغییر State؛ Conflict قابل مشاهده |
| E2E-07 | Timestamp قدیمی‌تر | بدون Rewind و بدون Resolve |
| E2E-08 | Gap کوتاه داخل بودجه تأخیر | بدون Missing کاذب |
| E2E-09 | Gap فراتر از آستانه | Missing Warning/Critical مطابق Config |
| E2E-10 | بازیابی داده | Resolve Missing با دلیل بازیابی |
| E2E-11 | Baseline مفقود | Ops همچنان فعال؛ Baseline status واضح |
| E2E-12 | Baseline خراب و سپس سالم | حفظ آخرین Index سالم و Reload موفق |
| E2E-13 | دو Rule روی یک Series | Fingerprint و چرخه مستقل |
| E2E-14 | Webhook timeout | Alert باقی بماند؛ خطای Notification ثبت شود |
| E2E-15 | Crash بین Persist و ACK | Retry بدون Alert تکراری |
| E2E-16 | چند جدول Bus و Batch کوچک | Fairness و عدم Starvation |
| E2E-17 | Feedback تکراری | Idempotency رعایت شود |
| E2E-18 | Plan قدیمی Tune | Apply رد شود |
| E2E-19 | Refresh سریع Dashboard | پاسخ قدیمی داده جدید را نپوشاند |
| E2E-20 | قطع API و بازگشت آن | UI از Error به Healthy برگردد و داده قبلی را درست جایگزین کند |

---

## 15. تست دقت و کاهش False Alarm

این پروژه باید بر مبنای دقت عملیاتی و کاهش هشدار کاذب ارزیابی شود، نه صرفاً تعداد Detectorها یا پیچیدگی الگوریتم.

### معیارهای اجباری

| معیار | تعریف |
|---|---|
| TP | هشدار درست با Ground Truth تأییدشده |
| FP | هشدار بدون رخداد واقعی |
| FN | رخداد واقعی که سیستم هشدار نداده |
| Precision | TP / (TP + FP) |
| Recall | TP / (TP + FN) |
| FPR | FP / تعداد نمونه‌های واقعاً Normal |
| False Alerts/day | تعداد Alertهای کاذب در روز |
| Detection delay | فاصله شروع رخداد تا اولین هشدار درست |
| Alert duration | مدت بازماندن Alert تا Resolve |
| Duplicate alert rate | رخدادهای تکراری برای یک علت واحد |

اگر Ground Truth واقعی در دسترس نیست، نتایج باید با عنوان Unlabeled/Proxy evaluation گزارش شوند.

### روش ارزیابی

1. بازه زمانی را به‌صورت Chronological تقسیم کنید.
2. Baseline فقط از بازه مجاز پیش از ارزیابی ساخته شود.
3. داده ارزیابی در ساخت Baseline وارد نشود.
4. یک مجموعه Normal و یک مجموعه رخداد Inject شده با Seed ثابت ایجاد کنید.
5. Spike، Drop، Step change، Drift تدریجی، Zero transition، Flatline، Missing، Duplicate و Out-of-order را جداگانه تست کنید.
6. برای هر Detector و Policy، خروجی جدا ذخیره شود.
7. نتیجه ترکیب Detectorها با نتیجه هر Detector مقایسه شود.
8. تعداد Alert خام و تعداد Incident یکتا جدا گزارش شود.
9. آستانه‌ها بر اساس False alarm/day و Detection delay تنظیم شوند، نه صرفاً افزایش تعداد رأی موافق.
10. هر تغییر Threshold باید روی مجموعه Validation ارزیابی شود و Test نهایی تا پایان تنظیمات دست‌نخورده بماند.

### شرط پذیرش دقت

هیچ عدد هدفی برای Precision/Recall بدون Ground Truth و توافق عملیاتی تعیین نمی‌شود. قبل از پذیرش، مالک سیستم باید حد قابل قبول False Alerts/day، حداکثر Detection delay و اولویت False Positive در برابر False Negative را تعیین کند. تا آن زمان، سیستم فقط از نظر فنی و رفتاری قابل پذیرش است، نه از نظر دقت عملیاتی نهایی.

---

## 16. تست کارایی و پایداری

- [ ] Batchهای کوچک و بزرگ.
- [ ] تعداد Series کم و زیاد.
- [ ] Baseline بزرگ چندپنلی.
- [ ] API با limit حداکثر.
- [ ] Historical range بزرگ و Downsampling.
- [ ] تعداد زیاد Alert history.
- [ ] هم‌زمانی خواندن Dashboard و نوشتن Core.
- [ ] اجرای 24 ساعت و در صورت امکان 72 ساعت.
- [ ] رشد DB، WAL، RAM و Log اندازه‌گیری شود.
- [ ] Maintenance در زمان اجرای Worker.
- [ ] Disk full شبیه‌سازی شود.
- [ ] قطع برق/Process kill در نقاط مختلف چرخه شبیه‌سازی شود.
- [ ] Restore از Backup در محیط جداگانه تست شود.

برای هر تست باید Hardware، OS، Python version، Node version، حجم دیتابیس، تعداد Series، تعداد نقطه و مدت اجرا ثبت شود.

---

## 17. محدودیت‌ها و کارهای معماری بعدی

موارد زیر الزاماً باگ قطعی نیستند؛ به‌عنوان بدهی فنی یا مرز فعلی باید شفاف بمانند:

1. `web-dashboard/server.py` هنوز یک Compatibility entry point بزرگ است؛ استخراج کامل Service/Routeها باید جداگانه و با ماتریس رگرسیون انجام شود.
2. `core/processors/` قرارداد توسعه دارد، اما Worker فعلی الزاماً Processorها را به‌صورت Dynamic register نمی‌کند؛ نباید مستندات ادعای Plugin runtime کامل داشته باشند.
3. HARD zero/clip طبق سیاست فعلی می‌تواند مستقل از Multi-window عمل کند؛ این رفتار باید آگاهانه و با تست تأیید شود.
4. Replay فعلی Snapshot ورودی را تثبیت می‌کند، اما تا زمانی که Config و Baseline نیز Snapshot نشده‌اند، Replay کاملاً Hermetic نیست.
5. Notification در صورت نبود Outbox پایدار، ممکن است در برخی شکست‌های فرایندی نیازمند سیاست Retry/تحویل مجدد دقیق‌تر باشد.
6. تست‌های Lint/Build جای تست رفتار UI و API را نمی‌گیرند.
7. تست‌های Mock جای مقایسه واقعی با Grafana و Windows host را نمی‌گیرند.
8. وضعیت CI آخرین Commit باید جداگانه بررسی شود؛ نتیجه یک PR قدیمی برای HEAD فعلی کافی نیست.

---

## 18. قالب گزارش هر باگ

هر مورد جدید یا باز باید با این قالب ثبت شود:

```text
ID:
Title:
Severity: BLOCKER / CRITICAL / HIGH / MEDIUM / LOW
Component:
File(s):
Function/API:
Environment:
Commit:
Preconditions:
Exact reproduction steps:
Expected result:
Actual result:
Evidence (log/DB/API/screenshot):
Root cause:
Impact:
Fix proposal:
Regression test:
Negative/boundary tests:
Rollback:
Status: OPEN / IN_PROGRESS / FIXED_UNVERIFIED / VERIFIED / DEFERRED
Verified by:
Verification date:
```

### تعریف وضعیت

- **OPEN:** هنوز اصلاح نشده.
- **IN_PROGRESS:** در حال بررسی/اصلاح.
- **FIXED_UNVERIFIED:** کد تغییر کرده اما تست کافی اجرا نشده.
- **VERIFIED:** تست رگرسیون و سناریوی مربوطه موفق بوده.
- **DEFERRED:** آگاهانه به مرحله بعد منتقل شده و دلیل دارد.

هیچ موردی فقط به‌دلیل Commit شدن FIXED محسوب نمی‌شود.

---

## 19. معیار نهایی پذیرش محلی

این پروژه زمانی برای تحویل تست محلی Core و Dashboard آماده است که تمام موارد زیر شواهد داشته باشند:

### Core
- [ ] Python suite کامل Pass.
- [ ] تست مستقل Ops Monitor.
- [ ] تست Detectorها و Policy.
- [ ] تست Baseline integrity و mapping.
- [ ] تست Bus fairness و retry.
- [ ] تست Atomic alert/state و action routing.
- [ ] تست Feedback/Tuning/Replay.
- [ ] تست Crash/restart.
- [ ] نبود خطای حل‌نشده BLOCKER/CRITICAL.

### Dashboard/API
- [ ] API smoke tests موفق.
- [ ] پاسخ‌های خطا و ورودی نامعتبر تست شده.
- [ ] Config round-trip و revision conflict تست شده.
- [ ] صفحه SHAD/RUBIKA با Store و Baseline واقعی تست شده.
- [ ] صفحه Core Config با Config واقعی تست شده.
- [ ] Lint و Build موفق.
- [ ] رفتار Refresh، Partial failure و Stale data تست شده.
- [ ] هیچ اختلاف حل‌نشده بین Core و محاسبات نمایشی Dashboard وجود ندارد.

### داده و دقت
- [ ] قرارداد Timestamp و Timezone تأیید شده.
- [ ] تأخیر منبع در محاسبات لحاظ شده.
- [ ] داده مصنوعی/Interpolated بدون مجوز وارد Baseline نشده.
- [ ] تست تاریخی بدون Leakage اجرا شده.
- [ ] گزارش FP/FN و False alerts/day تولید شده.
- [ ] حداقل یک گزارش مقایسه Detectorها و Policy موجود است.

### گزارش نهایی تست
گزارش نهایی باید شامل این اطلاعات باشد:

- Commit دقیق تست‌شده.
- سیستم‌عامل و نسخه Python/Node.
- فرمان‌های اجراشده.
- تعداد تست Pass/Fail/Skip.
- خروجی Lint/Build.
- حجم و مشخصات داده تست.
- فهرست باگ‌های باز با Severity.
- فهرست اصلاحات با لینک Commit.
- نتیجه End-to-end.
- محدودیت‌هایی که فقط در محیط واقعی قابل بررسی هستند.

---

## 20. ترتیب اجرای پیشنهادی کار

| مرحله | کار | خروجی لازم |
|---|---|---|
| T0 | تثبیت Commit و محیط تست ایزوله | Snapshot و مشخصات محیط |
| T1 | اجرای تست‌های فعلی بدون تغییر کد | Baseline test report |
| T2 | ممیزی Core Worker/Bus/Store | فهرست نقص با Reproduction |
| T3 | ممیزی Baseline/Detector/Policy | ماتریس صحت آماری |
| T4 | ممیزی Alert lifecycle و Feedback | گزارش Idempotency و State |
| T5 | ممیزی API و Config | Route/Schema/Validation matrix |
| T6 | ممیزی React و صفحه SHAD/RUBIKA | UI/API parity report |
| T7 | تست E2E و Crash/Retry | گزارش یکپارچگی |
| T8 | تست تاریخی و False Alarm | گزارش ارزیابی دقت |
| T9 | رفع نقص و Regression | Commitهای کوچک و تست‌شده |
| T10 | اجرای مجدد کامل و پذیرش | گزارش نهایی PASS/FAIL |

---

## 21. منابع و فایل‌های مرجع موجود در مخزن

این سند جایگزین گزارش‌های پراکنده باگ است، نه جایگزین مستندات معماری و راهنمای استفاده. اسناد فنی معتبر موجود حفظ می‌شوند:

- `core/CORE_ARCHITECTURE.md`
- `docs/MASTER_ARCHITECTURE.md`
- `docs/IMPLEMENTATION_ROADMAP.md`
- `docs/CORE.md`
- `docs/ALERT_THRESHOLDS_AND_RESOLUTION.md`
- `docs/BASELINE_MULTI_PANEL.md`
- `docs/collector-engineering.md`
- `web-dashboard/README.md`

در بررسی فهرست Markdown شاخه `main`، فایل مستقلی با نام Bug Report/Issue Audit پیدا نشد. بنابراین هیچ‌یک از اسناد معماری/عملیاتی فوق صرفاً به‌دلیل داشتن نکته یا محدودیت حذف نمی‌شوند. اگر گزارش باگ قدیمی در Branch یا محل دیگری خارج از درخت فعلی `main` وجود داشته باشد، باید جداگانه شناسایی شود؛ حذف آن از تاریخچه Git هدف این کار نیست.

---

## 22. تصمیم نهایی

این فایل، مرجع اجرایی تست محلی Core و Dashboard است. مواردی که اصلاحشان در Commit/PR ثبت شده اما روی محیط واقعی تست نشده‌اند، همچنان نیازمند Verification هستند. هیچ ادعای «سیستم کاملاً سالم است» یا «همه باگ‌ها بسته شده‌اند» بدون گزارش تست متناظر مجاز نیست.

**اولویت مطلق:** صحت داده و محاسبه، جلوگیری از False Alarm، عدم گم‌شدن رخداد، چرخه صحیح Alert و تطابق کامل API و Dashboard.

**موارد خارج از اولویت این فاز:** Login، ثبت‌نام و توسعه احراز هویت کاربران.
