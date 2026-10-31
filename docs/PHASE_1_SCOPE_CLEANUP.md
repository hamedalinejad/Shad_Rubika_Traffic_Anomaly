# فاز یک — پاک‌سازی Scope، حذف اضافات و ساده‌سازی Core/Dashboard

**وضعیت سند:** تصمیم پاک‌سازی معماری؛ اجرای حذف‌ها منوط به تکمیل قراردادهای فاز دو  
**تاریخ:** 2026-10-31  
**مبنای بررسی:** Commit 8a470c8ecda1dae7cdb78a38ac7593cb224798c8 در main  
**سند مرجع وضعیت فعلی:** PHASE_0_CURRENT_STATE_AUDIT.md

> این سند فهرست حذف و نگهداری را مشخص می‌کند. حذف فایل‌های عملیاتی پیش از تکمیل فاز دو ممنوع است؛ زیرا ممکن است وابستگی‌های پنهان یا مسیرهای ذخیره‌سازی را قطع کند.

---

## 1. اصل پاک‌سازی

پاک‌سازی به معنی حذف هر چیزی که پیچیده است نیست. هر جزء باید بر اساس ارتباط مستقیم با مأموریت زیر تصمیم‌گیری شود:

- دریافت داده زنده و تاریخی
- ذخیره داده خام و تاریخچه
- ساخت Baseline دستی/خودکار
- تعریف و اجرای شروط زنده
- تعریف و اجرای شروط مبتنی بر Baseline
- ثبت نتیجه واقعی شرط
- نمایش داده و نتیجه در Dashboard
- نمایش سلامت Collector/Core و خطاهای واقعی

هر چیزی که این مسیر را تقویت نکند، باید حذف، ادغام یا خارج از Core نگهداری شود.

**هیچ قابلیتی صرفاً به دلیل هزینه توسعه قبلی، حق ماندن در Core ندارد.**

---

## 2. مواردی که باید حتماً حفظ شوند

| جزء | مسیر | تصمیم | دلیل |
|---|---|---|---|
| Live Collector | collector/ | KEEP | منبع داده زنده |
| Grafana Client | collector/grafana_client.py | KEEP | ارتباط منبع |
| Extractor | collector/extract.py | KEEP | استخراج نقطه معتبر |
| Timestamp Normalizer | collector/time_normalize.py | KEEP، پس از تثبیت Grid | قرارداد زمانی |
| Schedule | collector/schedule.py | KEEP | چرخه جمع‌آوری |
| Point Bus | collector/bus.py | KEEP | انتقال مطمئن داده به Core |
| Collector Events | collector/events.py | KEEP، ساده | خطا و سلامت دریافت |
| Circuit Breaker | collector/resilience.py | KEEP | جلوگیری از فشار و خطای تکراری منبع |
| Historical Collector | history_collector/ | KEEP | دریافت تاریخچه |
| Historical Extractor | history_collector/extract.py | KEEP | استخراج داده تاریخی |
| Historical Storage | history_collector/storage.py | KEEP | ذخیره خام و Metadata |
| Historical Preparation | src/prepare_historical.py | KEEP | پاک‌سازی و آماده‌سازی |
| Panel Context | src/panel_context.py | KEEP | جداسازی فایل‌های هر سری |
| Baseline Builder | src/baseline.py | KEEP | محاسبه Baseline |
| Automatic Baseline Creator | src/baseline_creator.py | KEEP | ساخت خودکار چندپنلی |
| Baseline Contract/Store | core/baseline_contract.py و core/baseline_store.py | KEEP و اصلاح | مرجع معتبر Baseline در Core |
| Core Worker | core/worker.py | KEEP و ساده‌سازی | پردازش داده جدید |
| Bus Consumer | core/bus_consumer.py | KEEP | مصرف صف |
| Catalog | core/catalog.py | KEEP و یکپارچه‌سازی تنظیمات | تعیین سری‌ها و جدول‌ها |
| Detection/Condition Store | core/stores.py | KEEP با Schema ساده | ثبت نتیجه ارزیابی |
| Logging | core/logging_util.py | KEEP | عیب‌یابی |
| Health | core/health.py | KEEP، فقط سلامت ضروری | سلامت سرویس و ذخیره‌سازی |
| Dashboard API | web-dashboard/dashboard_api/ | KEEP و ساده‌سازی | API داده و تنظیمات |
| React UI | web-dashboard/src/ | KEEP و بازطراحی صفحات | مشاهده و کنترل |
| Root Launchers | run_collector.py، run_core.py، run_dashboard.py | KEEP | اجرای سه سرویس اصلی |

### نکته درباره قابلیت‌های پایداری

Retry، Idempotency، جلوگیری از پردازش تکراری، جلوگیری از Out-of-order، Lock چرخه Core، کنترل هم‌زمانی Collector، اعتبارسنجی فایل Baseline و Atomic Config Save اضافات محصولی نیستند؛ این‌ها اجزای پایداری زیرساخت‌اند و باید حفظ شوند.

---

## 3. حذف قطعی Feedback و تأیید انسانی

### 3.1 فایل‌های حذف‌شونده

- core/feedback.py
- core/feedback_tune.py

### 3.2 بخش‌های حذف‌شونده از UI و API

- تب Feedback در CoreConfigPage.tsx
- ثبت true_positive
- ثبت false_positive
- ثبت expected
- ثبت unknown
- درخواست یادداشت برای false_positive
- آمار Precision و FP Rate
- Auto-tune Threshold از Feedback
- دکمه‌های Feedback روی Alertها
- Endpointهای feedback و feedback-stats
- Endpoint tune-feedback
- ذخیره‌سازی SQLite مربوط به alert_feedback

### 3.3 نکته مهم درباره Resolve

دکمه و API مربوط به Resolve دستی اپراتور باید حذف شود؛ اما منطق داخلی پاک‌سازی وضعیت شرط هنگام بازگشت داده به حالت عادی باید حفظ شود.

تفاوت:
- **حذف:** اپراتور Alert را به‌صورت دستی تأیید یا رد کند.
- **حفظ:** وقتی شرط دیگر برقرار نیست، وضعیت رخداد همان شرط به‌صورت خودکار به حالت غیرفعال/Resolved برگردد.

هیچ‌گونه برچسب‌گذاری انسانی TP/FP در معماری هدف وجود ندارد.

---

## 4. حذف موتورهای جانبی و ادغام منطق ضروری

### 4.1 موارد حذف یا ادغام

| مسیر فعلی | تصمیم | توضیح |
|---|---|---|
| core/profiles/engine.py | DELETE | طبقه‌بندی خودکار رفتار سری‌ها |
| core/profiles/thresholds.py | DELETE | پیشنهاد Threshold بر اساس Profile |
| core/profiles/apply.py | DELETE | اعمال پیشنهادهای Profile |
| core/profiles/__init__.py | DELETE | بسته Profile |
| core/replay.py | DELETE | Replay داده تاریخی برای ارزیابی |
| core/regression.py | DELETE | Snapshot و Regression |
| core/shadow.py | DELETE | Shadow decision store |
| core/rules/multi_window.py | DELETE به‌عنوان موتور مستقل | تأیید پنجره‌ای جداگانه |
| core/rules/priority.py | DELETE | اولویت‌بندی پیچیده Alert |
| core/rules/drift.py | DELETE به‌عنوان موتور مستقل | EWMA/CUSUM در فاز پایه لازم نیست |
| core/rules/hard.py | ادغام یا حذف | ZERO/CLIP فقط در صورت نیاز به‌عنوان Rule ساده |
| core/processors/base.py | DELETE | Extension framework بدون نیاز فعلی |
| core/processors/__init__.py | DELETE | Extension framework بدون نیاز فعلی |
| core/taxonomy.py | SIMPLIFY/DELETE | جایگزینی Taxonomy پیچیده با شناسه Rule و نتیجه ساده |
| core/policy.py | REWRITE | حذف consensus چندموتوره و تبدیل به ارزیابی مستقیم شروط |
| core/constants.py | SIMPLIFY | فقط ثابت‌های لازم باقی بماند |

### 4.2 چه چیزی از منطق فعلی باقی بماند؟

منطق مفید حذف نمی‌شود؛ در صورت نیاز به شکل Rule ساده و قابل تنظیم منتقل می‌شود.

نمونه:
- تغییر شدید نسبت به نقطه قبلی
- مقدار صفر یا نزدیک صفر در شرایط تعریف‌شده
- نبود داده یا تأخیر دریافت
- انحراف درصدی از Baseline
- انحراف Robust Z از Baseline
- عبور از Quantileهای Baseline
- شرط IQR در صورت نیاز واقعی

این موارد نباید در چند موتور مستقل با State، Priority و Severity جداگانه پیاده‌سازی شوند. هر شرط باید یک تعریف مشخص، تنظیمات روشن، فعال/غیرفعال و نتیجه قابل توضیح داشته باشد.

### 4.3 Multi-window

موتور MultiWindowGate حذف می‌شود. اگر یک Rule واقعاً نیاز به تکرار متوالی داشته باشد، تعداد نقاط موردنیاز باید یک پارامتر همان Rule باشد؛ نه یک موتور عمومی جدا که تمام Ruleها را دوباره پردازش کند.

---

## 5. حذف Notification و گزارش‌های جانبی

### مواردی که از Core پایه خارج می‌شوند

- core/notify.py
- تنظیمات notify در config/core.json
- تب Webhook در CoreConfigPage
- Webhook delivery log
- Webhook test endpoint
- CLI مربوط به webhook-test

### گزارش‌گیری

core/reports.py باید از نظر مصرف واقعی بررسی شود. اگر تنها برای Snapshotهای CSV، گزارش‌های دوره‌ای یا تکرار اطلاعاتی است که در Store و Dashboard موجود است، حذف شود.

گزارش‌های ضروری Baseline Creator و گزارش کیفیت Historical حفظ می‌شوند؛ چون برای صحت داده و ساخت Baseline لازم‌اند.

### Maintenance

core/maintenance.py را بدون طراحی جایگزین حذف نکنید. اگر Retention برای فایل‌های موقت یا Eventهای عملیاتی لازم باشد، فقط یک Maintenance کوچک و صریح نگه داشته شود. هیچ سیاستی نباید داده تاریخی یا Bus را بدون تصمیم مشخص حذف کند.

---

## 6. پاک‌سازی مسیر Baseline Creator و ابزارهای قدیمی

### 6.1 موارد حذف‌شونده

- src/detect.py
- src/baseline_smooth.py
- config/detection.json
- Quick Test (point methods)
- Quick Test (neighbors)
- Lab: Build smooth-5 baseline
- Lab: Quick Test smooth-5

این ابزارها مسیر تشخیص مستقل از Core یا آزمایش Baseline هموارشده هستند و در مأموریت اجرایی پایه جایگاهی ندارند.

### 6.2 اصلاح main.py

main.py نباید منوی Quick Test و Lab داشته باشد.

منوی دستی فقط عملیات ضروری Baseline را نگه دارد:
1. انتخاب سری/پنل
2. بررسی فایل‌های خام
3. آماده‌سازی Historical
4. تحلیل و اصلاح Grid
5. Gap Handling با سقف قابل تنظیم
6. Validation
7. تنظیم Window و Min Samples
8. Build Baseline
9. نمایش گزارش و نتیجه انتشار

گزینه Automatic Baseline Creator نیز باقی بماند.

### 6.3 حفظ داده خام

هیچ مرحله‌ای نباید داده خام Grafana را با مقدار هموارشده یا نرمال‌شده جایگزین کند. Interpolated باید با Provenance مشخص شود و سیاست ورود آن به Baseline صریح باشد.

---

## 7. حذف تمام فایل‌های تست

طبق تصمیم محصول، هیچ فایل تست در مخزن نهایی باقی نمی‌ماند. اعتبارسنجی محصول از اجرای واقعی روی داده واقعی انجام می‌شود.

### 7.1 فهرست 21 فایل زیر tests/

- tests/test_baseline_creator.py
- tests/test_collector_freshness.py
- tests/test_core_action_routing_and_bus_fairness.py
- tests/test_core_alert_quality.py
- tests/test_core_baseline_store_integrity.py
- tests/test_core_bus_batch_efficiency.py
- tests/test_core_bus_catalog_edge_cases.py
- tests/test_core_config_api_validation.py
- tests/test_core_config_validation.py
- tests/test_core_detectors.py
- tests/test_core_feedback_maintenance_edges.py
- tests/test_core_processing_failures.py
- tests/test_dashboard_core_config_route.py
- tests/test_dashboard_history_collector.py
- tests/test_dashboard_security.py
- tests/test_dashboard_server.py
- tests/test_detection.py
- tests/test_feedback_tune.py
- tests/test_ops_monitor.py
- tests/test_parallel_collector.py
- tests/test_shad_rubika_dashboard.py

### 7.2 فایل‌های تست Historical Collector

- history_collector/tests/test_unit.py
- history_collector/tests/__init__.py

کل پوشه history_collector/tests حذف می‌شود.

### 7.3 کدهای صرفاً مخصوص تست

- collector/resilience.py: تابع reset_endpoint_circuits_for_tests
- هر Helper یا Branch که فقط برای Unit Test و Mock ساخته شده و در Runtime کاربرد ندارد، پس از جست‌وجوی Reference حذف شود.

### 7.4 Workflow پس از حذف تست‌ها

فایل .github/workflows/python-tests.yml در وضعیت فعلی pytest -q را اجرا می‌کند. اگر همه تست‌ها حذف شوند، pytest در نبود Test معمولاً با Exit Code 5 خارج می‌شود؛ بنابراین Workflow فعلی نمی‌تواند بدون تغییر باقی بماند.

تصمیم:
- Unit Test Workflow حذف شود یا به Static/Runtime Validation محدود تبدیل شود.
- compileall برای Syntax Python قابل نگهداری است.
- Dashboard lint و production build در Workflow جداگانه حفظ شود.
- هیچ فایل تست جایگزین ساخته نشود.
- هیچ داده مصنوعی به‌عنوان تست زنده وارد Bus یا Baseline نشود.

### 7.5 روش اعتبارسنجی جایگزین

- Backup از config و SQLite قبل از تغییر
- اجرای Collector روی منبع واقعی
- مشاهده چند چرخه واقعی و متوالی
- کنترل timestamp، duplicate، lag و تعداد سری‌ها
- اجرای Core و مشاهده تعداد نقطه‌های مصرف‌شده
- بررسی نتیجه Rule با مقدار واقعی و Baseline واقعی
- بررسی یکسان بودن نتیجه Core و Dashboard
- بررسی بازیابی پس از Restart
- بررسی عدم حذف داده تاریخی
- ثبت نتیجه در Runbook عملیاتی، نه فایل Test

---

## 8. پاک‌سازی Dashboard

### 8.1 صفحات هدف

Dashboard نهایی به این بخش‌ها محدود شود:

1. **Live Data:** آخرین نقطه‌ها، نمودار، زمان منبع، زمان دریافت و تاریخچه کوتاه.
2. **Baseline:** مشاهده Baselineهای موجود، وضعیت پوشش، ساخت دستی/خودکار، تنظیمات و نسخه.
3. **Rules:** تعریف، ویرایش، فعال/غیرفعال کردن و تنظیم شروط زنده و Baseline.
4. **Evaluations:** نمایش نتیجه واقعی اجرای Ruleها با دلیل و مقادیر مورد استفاده.
5. **System Status:** سلامت Collector، Core، Bus، Baseline و Dashboard.

### 8.2 صفحات/بخش‌های قابل حذف یا ادغام

- Feedback UI
- Webhook UI
- Reports & exports در شکل فعلی، مگر اینکه Export مستقیم داده واقعاً مورد استفاده باشد
- Operations intelligence و KPIهای تکراری
- Alert cardهای پیچیده با Evidenceهای چندلایه و Taxonomy
- تشخیص مستقل در ShadRubikaDashboard
- نمایش هم‌زمان Alertهای تخمینی و Alertهای Core
- Raw JSONهای تکراری در چند صفحه

### 8.3 اجزای ضروری Dashboard

- نمایش مقدار خام بدون تغییر واحد
- نمایش timestamp منبع و collected_at جداگانه
- نمایش تأخیر منبع
- انتخاب سری
- انتخاب بازه تاریخ
- نمایش Baseline فعال و نسخه آن
- نمایش Ruleهای فعال
- نمایش نتیجه هر Rule
- نمایش علت SKIP یا نبود Baseline
- نمایش وضعیت دریافت/پردازش مستقل از نتیجه تحلیل
- امکان ذخیره تنظیمات با Revision و Backup

---

## 9. فایل‌های خارج از Scope یا Runtime Artifact

### 9.1 حذف قطعی از Git

- logs/app.log
- src/__pycache__/prepare_historical.cpython-314.pyc
- src/__pycache__/utils.cpython-314.pyc

این موارد Runtime/Compiled artifact هستند و نباید tracked باشند.

### 9.2 Launcherهای مرتبط با پروژه دیگر

- launch_all.bat
- run_tt_monitor.bat
- run_tt_monitor.ps1

launch_all.bat سرویس خارجی TT Monitor را از مسیر ثابت E: اجرا می‌کند و جزو سه سرویس Collector/Core/Dashboard این مخزن نیست.

### 9.3 Launcher اشتباه

- scripts/run_core.bat

در وضعیت فعلی main.py را اجرا می‌کند؛ main.py Baseline Creator است. این فایل باید یا حذف شود یا صریحاً به run_core.py اصلاح شود. نام آن نباید کاربر را به اجرای Baseline Creator به‌جای Core هدایت کند.

### 9.4 Other-Data

این پوشه شامل موارد زیر است:
- Other-Data/Fetch-Full.py
- Other-Data/dashboard-mci-wan.json
- Other-Data/dashboard_legacy.json
- Other-Data/dashboard_v2.json
- Other-Data/datasources.json

Fetch-Full.py یک استخراج‌کننده Selenium مستقل و قدیمی است و در مسیر Collector HTTP فعلی ادغام نشده است. JSONهای Grafana نیز Runtime dependency شناخته‌شده‌ای برای Core/Dashboard ندارند.

تصمیم: این پوشه از مسیر اجرایی خارج و در صورت نیاز به‌عنوان Archive جداگانه نگهداری شود. قبل از حذف نهایی، Queryها و metadata موردنیاز باید با config/queries و collector.json تطبیق داده شوند.

### 9.5 فایل‌های Starter Dashboard

- web-dashboard/src/assets/react.svg
- web-dashboard/src/assets/vite.svg

اگر Reference واقعی ندارند حذف شوند. SimpleLineChart.tsx در ShadRubikaDashboard import شده و نباید به‌اشتباه حذف شود.

### 9.6 Queryهای غیرفعال

43 فایل Query در config/queries وجود دارد؛ Historical Collector در حال حاضر 28 فایل را انتخاب کرده است. فایل‌های خارج از panel_files و سری‌های غیرفعال، Candidate حذف/Archive هستند؛ اما قبل از حذف باید با enabled در collector.json، سری‌های Core و نیاز آینده تطبیق داده شوند.

---

## 10. اسناد قدیمی و هم‌پوشان

| فایل | تصمیم |
|---|---|
| docs/MASTER_ARCHITECTURE.md | جایگزینی؛ شامل Ticket lifecycle و توسعه فراتر از Scope |
| docs/IMPLEMENTATION_ROADMAP.md | Archive/Delete؛ Roadmap قدیمی شامل Ticket engine و ML |
| docs/ALERT_QUALITY_AND_CONFIG_PRECEDENCE.md | جایگزینی با سند Ruleهای ساده و Config precedence واحد |
| docs/ALERT_THRESHOLDS_AND_RESOLUTION.md | جایگزینی با سند رفتار Ruleها |
| docs/BASELINE_MULTI_PANEL.md | حفظ و بازنویسی بر اساس BaselineStore واحد |
| docs/CORE.md | حفظ و بازنویسی بر اساس Core ساده‌شده |
| docs/NOC_RUNBOOK.md | حفظ و بازنویسی برای سه سرویس و بررسی واقعی |
| docs/collector-engineering.md | حفظ و اصلاح قرارداد Grid/Lag |

core/CORE_ARCHITECTURE.md نیز باید با سند اصلی Core هم‌راستا شود یا به یک صفحه کوتاه ارجاع‌دهنده تبدیل شود؛ وجود چند سند معماری مستقل با جزئیات متفاوت مجاز نیست.

---

## 11. ترتیب اجرای پاک‌سازی

1. تکمیل و Merge/Commit اسناد فاز صفر تا دو.
2. تثبیت قرارداد داده، Grid و مسیرهای ذخیره‌سازی.
3. تعیین Schema نهایی Evaluation و Rule.
4. حذف Feedback و مسیرهای TP/FP و Manual Resolve.
5. حذف Replay/Regression/Shadow/Profile و CLIهای وابسته.
6. ادغام موتورهای مستقل در Rule Evaluator واحد.
7. یکپارچه‌سازی تنظیمات سری‌ها و Baseline.
8. اصلاح BaselineStore و Dashboard برای استفاده از یک مرجع.
9. ساده‌سازی Dashboard و API.
10. حذف 22 فایل تست و پوشه‌های آن‌ها.
11. حذف Python Test Workflow یا تبدیل آن به Static Validation.
12. حذف Runtime artifactها و Launcherهای نامرتبط.
13. اصلاح README، Runbook و اسناد باقی‌مانده.
14. اجرای Live Verification روی داده واقعی.

---

## 12. معیار پایان فاز یک

فاز یک فقط وقتی تمام است که:
- هیچ Feedback/TP/FP/ACK دستی در Core/API/UI وجود نداشته باشد.
- هیچ Replay/Regression/Shadow/Profile یا موتور مستقل غیرضروری در مسیر Runtime نباشد.
- هیچ تشخیص مستقل در Dashboard وجود نداشته باشد.
- هیچ فایل تست Python باقی نمانده باشد.
- Workflow Python به pytest خالی وابسته نباشد.
- Baseline Builder دستی و خودکار هر دو کار کنند.
- Collector/Core/Dashboard با یک قرارداد واحد داده و Baseline کار کنند.
- تمام فایل‌های حذف‌شده و علت حذف در Commit و همین سند قابل ردیابی باشند.
- هیچ فایل یا مسیر ذخیره‌سازی ضروری صرفاً به دلیل نام مشابه حذف نشده باشد.

