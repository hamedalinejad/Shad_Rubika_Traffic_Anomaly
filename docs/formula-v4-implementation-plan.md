# Formula V4 — برنامه فنی و مرحله‌به‌مرحله پیاده‌سازی

> **یادداشت وضعیت اجرا — 2026-12-04:** این فایل «برنامه/طرح معماری» است و نباید همه موارد آن را وضعیت جاری Repository تلقی کرد. پیاده‌سازی فعلی Formula V4 برای هر Graph از SQLite مستقل Hot و Cold استفاده می‌کند؛ Cold Parquet توصیف‌شده در بخش‌های پایین‌تر، طرح پیشنهادی تاریخی این سند است و در مسیر اجرایی فعلی فعال نیست. برای وضعیت واقعی و آخرین اصلاحات، ابتدا [ممیزی جاری](./formula-v4-current-implementation-audit.md) را بخوانید. برای توضیح مدیریتی ساده‌تر نیز [گزارش مدیریتی Formula V4](../docs-new/MANAGER_BRIEF_FORMULA_V4.md) مرجع است.

**Branch هدف:** `baseline-v4`  
**سند مرجع فرمول:** [docs/formula-v4.md](./formula-v4.md)  
**وضعیت:** Implementation Plan — مبنای اجرای توسعه  
**دامنه شروع:** `SHAD_RUBIKA_TRAFFIC` و `SHAD_RUBIKA_SESSIONS`  
**هدف مقیاس:** طراحی Registry و Storage برای حداقل ۲۰۰ Series با رفتار و Cadence متفاوت  
**اصل اجرا:** کمترین تغییر لازم برای نمایش صحیح Formula V4 روی نمودار Live

---

## 1. هدف و تعریف خروجی نسخه اول

هدف این مرحله ساخت یک موتور Baseline مستقل و قابل مشاهده است؛ نه ساخت سامانه کامل تشخیص رخداد یا بازطراحی کل پروژه.

نسخه اول باید برای هر Series انتخاب‌شده این خروجی‌ها را روی Timestamp واقعی نشان دهد:

1. Actual خام
2. Seasonal Base
3. Near Expected
4. Middle Expected
5. Reference Expected
6. Band اولیه هر مسیر، فقط وقتی محاسبه و Calibration آن معتبر است
7. Diagnostics لازم برای فهمیدن اینکه هر نقطه چگونه محاسبه شده است

در شروع فقط دو Series شاد/روبیکا فعال می‌شوند. اما هیچ فرمول یا مسیر کدی نباید نام این دو Series را Hard-code کند. اضافه کردن Series جدید باید با ثبت مشخصات آن در Registry و انتخاب آن در Dashboard انجام شود.

**فعلاً خارج از محدوده:** Detectorهای D1 تا D5، Forecast، Alarm/Core، Event Lifecycle، AI/مدل‌های متعدد، RBAC، API عمومی، Deployment redesign و ابزارهای جانبی. این موارد تا وقتی خطوط V4 روی Live درست و قابل ارزیابی نشده‌اند توسعه داده نمی‌شوند.

## 2. قواعد غیرقابل مذاکره

- تمام توسعه روی همین Branch یعنی `baseline-v4` انجام شود. Branch دیگری برای جایگزینی یا انتقال کار ساخته نشود.
- `docs/formula-v4.md` مرجع ریاضی و رفتاری است؛ این سند فقط ترتیب و قرارداد پیاده‌سازی را تعیین می‌کند.
- Actual همیشه از Raw Source می‌آید؛ هیچ Interpolation، Zero-fill یا Snap کردن Timestamp مجاز نیست.
- مقایسه Seasonal بر اساس Slot زمانی متناظر است. Day-of-Week نباید کلید اصلی مرجع باشد.
- Expected هر Target باید پیش از استفاده از مقدار همان Target محاسبه شود.
- Replay و Live باید از یک تابع/مسیر محاسباتی مشترک استفاده کنند.
- هر Series تنظیمات و وضعیت مستقل دارد؛ خطای یک Series نباید محاسبه بقیه را متوقف کند.
- ماژول جدید فقط وقتی ساخته شود که مسئولیت مستقلی داشته باشد. لایه‌بندی عمومی، Framework اختصاصی یا Abstraction بدون مصرف واقعی ممنوع است.
- خروجی ناقص باید با Status و Reason مشخص نمایش داده شود؛ READY ساختگی ممنوع است.
- داده خام و تاریخچه تا وقتی نسخه جایگزین به‌طور کامل Verify نشده، حذف نشود.

## 3. وضعیت فعلی Repository و شکاف‌های مهم

در Branch فعلی اجزای زیر وجود دارند و باید تا حد امکان استفاده مجدد شوند:

| جزء فعلی | مسیر | نقش فعلی / تصمیم |
|---|---|---|
| Collector Registry | `config/collector.json` | منبع هویت Series، Query، Bus Table و Dashboard؛ حفظ شود |
| Live Point Bus | `data/bus/points.sqlite` از طریق `collector/bus.py` | دریافت و صف عملیاتی داده؛ حفظ شود |
| RawPoint Contract | `collector/schema.py` | Source Timestamp، Raw Value، Receive Time، Query Identity و Grid Quality؛ مبنای V4 |
| Live Grid Validation | `collector/time_normalize.py` | Off-grid را بدون جابه‌جایی Timestamp تشخیص می‌دهد؛ استفاده شود |
| Hot-to-Cold Archive فعلی | `collector/raw_archive.py` | اکنون داده‌های Processed قدیمی را به SQLite آرشیو منتقل می‌کند؛ برای حجم بلندمدت باید اصلاح شود |
| Historical Downloader | `history_collector/` | دانلود History از Grafana و ساخت Run Manifest؛ حفظ و تکمیل شود |
| Historical Raw Writer فعلی | `history_collector/storage.py` | اکنون CSV و Metadata می‌نویسد؛ مقصد بلندمدت باید Parquet باشد |
| Historical Merge/Preparation | `history_collector/merge.py` و مسیرهای Baseline فعلی | قبل از استفاده مجدد، وابستگی‌های CSV و Parquet آن بررسی شود |
| V3 Live Shadow | `web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py` | نمونه کد قابل استفاده برای اتصال Live است، نه موتور V4 |

### شکاف‌های قطعی که باید رفع شوند

1. Live Shadow فعلی فقط فایل SQLite مربوط به Bus را می‌خواند؛ داده‌ای که توسط `collector/raw_archive.py` به آرشیو سرد منتقل شده، در Query آن دیده نمی‌شود. پس پنجره واقعی محاسبه به تاریخچه Hot محدود می‌ماند.
2. Live Shadow فعلی پنجره ۵۶ روزه دارد؛ برای نیاز V4 کافی نیست.
3. تابع Slot در Live Shadow فعلی Timestamp را به نزدیک‌ترین Slot نگاشت می‌کند. V4 باید Timestamp اصلی را نگه دارد و فقط نقاط دقیقاً On-grid را وارد Seasonal Reference کند؛ Off-grid باید Quality مستقل داشته باشد.
4. آرشیو فعلی SQLite است و History Downloader خروجی CSV دارد؛ مسیر واحد و کم‌هزینه‌ای برای خواندن ۱۰۰ روز داده در موتور V4 تعریف نشده است.
5. تنظیمات فعلی Baseline قدیمی هنوز `weekday_index + slot_index` را کلید می‌کند. این ساختار نباید به‌عنوان Seasonal Key در V4 استفاده شود.

## 4. تصمیم Storage برای ۲۰۰ Series و حداقل ۱۰۰ روز

### 4.1 برآورد حجم داده

حجم بر اساس Cadence واقعی هر Series محاسبه می‌شود، نه یک عدد ثابت برای همه:

`points_100d = 100 × Σ(86400 / source_interval_seconds_i)`

نمونه برای ۲۰۰ Series:

| Cadence فرضی همه Seriesها | نقاط در روز | نقاط در ۱۰۰ روز |
|---|---:|---:|
| ۱۲۰ ثانیه | ۱۴۴٬۰۰۰ | ۱۴٬۴۰۰٬۰۰۰ |
| ۳۰۰ ثانیه | ۵۷٬۶۰۰ | ۵٬۷۶۰٬۰۰۰ |
| ۶۰ ثانیه | ۲۸۸٬۰۰۰ | ۲۸٬۸۰۰٬۰۰۰ |

این جدول ظرفیت را نشان می‌دهد، نه اینکه همه Seriesها الزاماً همین Cadence را دارند. برای تخمین نهایی باید Cadence از Registry و داده واقعی استخراج شود. اندازه نهایی فایل باید با Pilot واقعی اندازه‌گیری شود؛ عدد ثابت برای Bytes/Row فرض نشود.

### 4.2 معماری دو لایه ذخیره‌سازی

**الف) Hot / Live — SQLite**

- فایل موجود `data/bus/points.sqlite` حفظ شود.
- Collector همچنان تنها Writer این Bus باشد.
- داده خام، Source Timestamp، Receive/Collected Time، Source Lag، Query Identity/Hash، Grid Status و Schema Version حفظ شوند.
- SQLite برای صف کوتاه‌مدت، دریافت Live و هماهنگی Collector/Core مناسب است؛ منبع اصلی خواندن ۱۰۰ روز تاریخچه برای محاسبات تحلیلی نباشد.
- جدول‌ها همچنان از `bus_table` موجود در Registry پیروی کنند؛ برای هر Series دیتابیس مستقل ساخته نشود.

**ب) Cold / Historical — Parquet + Zstandard**

- تاریخچه بلندمدت V4 در یک Dataset از فایل‌های Parquet فشرده با Codec برابر ZSTD ذخیره شود.
- مسیر پیشنهادی: `data/history/points/date=YYYY-MM-DD/part-<run_id>.parquet`
- هر فایل می‌تواند داده همه Seriesها را داشته باشد؛ برای هر Series فایل/DB جداگانه نسازید.
- هر فایل بر اساس `series_id, source_timestamp_ms` مرتب شود تا Filter و Row Group Pruning مؤثر باشد.
- Partition بر اساس تاریخ Source Timestamp باشد، نه زمان اجرای Download یا زمان دریافت.
- حداقل ستون‌ها: `series_id`, `source_timestamp_ms`, `value_raw`, `collected_at_utc`, `source_lag_seconds`, `query_identity`, `query_hash`, `grid_status`, `schema_version`.
- ستون‌های Semantic/Transform فقط پس از تأیید نوع Metric اضافه شوند؛ مقدار خام هرگز جایگزین نشود.
- PyArrow در وابستگی‌های فعلی پروژه وجود دارد؛ برای این مرحله DuckDB یا موتور دیتابیس جدید اضافه نشود.

**چرا Parquet برای Cold History؟**

- برای خواندن تحلیلی ۱۰۰ روز، فقط ستون‌های لازم خوانده می‌شوند.
- فشرده‌سازی ستونی برای Timestamp/Series و داده عددی مناسب است.
- Partition روزانه اجازه می‌دهد فقط بازه موردنیاز باز شود.
- فایل‌ها Immutable و قابل Verify هستند.
- SQLite موجود برای Hot Queue باقی می‌ماند و مسئولیتش با فایل تحلیلی Cold مخلوط نمی‌شود.

### 4.3 نقش SQLite Archive فعلی

مسیر فعلی `data/history/collector/collector_history.sqlite` در `collector/raw_archive.py` یک مرحله انتقال دارد: داده‌های Processed قدیمی‌تر از Cutoff را با Batch کپی و Verify می‌کند و سپس از Bus حذف می‌کند. اجرای فعلی هر ۱۲ ساعت و Cutoff فعلی ۶ ساعت است؛ بنابراین Bus در عمل الزاماً فقط ۶ ساعت داده ندارد و زمان واقعی تخلیه به فاصله اجرای Archive وابسته است.

در V4، SQLite Archive نباید مقصد نهایی رشد نامحدود داده باشد. مسیر تغییر:

1. در اولین مرحله، SQLite Archive فعلی فقط Read-Only و منبع Migration/Backfill باشد.
2. Writer آرشیو به‌جای کپی دائمی به SQLite، Batchهای تأییدشده را در Parquet Dataset بنویسد.
3. قبل از حذف هر Batch از Bus، تعداد ردیف، Min/Max Timestamp، تعداد Series، کلیدهای منطقی و checksum/manifest مقصد Verify شود.
4. اگر Write یا Verify شکست خورد، ردیف‌های Bus حذف نشوند و Batch در اجرای بعدی دوباره قابل پردازش باشد.
5. داده موجود در `collector_history.sqlite` پس از تبدیل به Parquet با تعداد ردیف، بازه زمانی و کلیدهای منطقی تطبیق داده شود. تا پایان تطبیق، فایل SQLite حذف یا خالی نشود.
6. پس از تأیید Migration، آرشیو SQLite قدیمی Read-Only/Legacy بماند و Writer جدید فقط Parquet را به‌روزرسانی کند.

برای کنترل رشد Hot Bus، Archive باید منظم‌تر از چرخه ۱۲ ساعته فعلی اجرا شود. مقدار شروع پیشنهادی یک ساعت است و Cutoff شش ساعت باقی می‌ماند؛ این تنظیم پس از اندازه‌گیری بار واقعی و زمان Archive تأیید شود.

### 4.4 Historical Downloader

- History Collector همچنان تنها مؤلفه‌ای باشد که Historical Query به Grafana می‌فرستد.
- `config/collector.json` تنها Registry هویت Series است؛ Catalog موازی برای Series ساخته نشود.
- دو Query شروع، یعنی `shad_traffic_query.json` و `shad_sessions_query.json`، در History selection باید موجود و قابل انتخاب باشند؛ حضور فایل در Registry به‌تنهایی به معنی دانلود شدن آن نیست.
- بازه اولیه حداقل ۱۰۰ روز برای هر دو Series درخواست شود.
- خروجی نهایی Historical باید همان RawPoint Contract را داشته باشد؛ نام Series و RefID/Query Identity از Registry و Metadata واقعی استخراج شود، نه حدس از نام فایل.
- Writer تاریخچه به Parquet تغییر کند؛ Metadata/Manifest فعلی شامل Query Hash، بازه درخواستی/واقعی، Row Count، Min/Max Timestamp، Status و Checksum حفظ شود.
- اگر تغییر مستقیم Writer در همان مرحله به Merge فعلی آسیب می‌زند، ابتدا CSV فعلی را بدون تغییر به‌عنوان ورودی بپذیرید و یک Import یک‌باره و Verifyشده به Parquet بسازید؛ پس از Parity، مسیر CSV از مسیر اجرایی V4 کنار گذاشته شود. دو فرمت نباید برای همیشه دو منبع مستقل و قابل تغییر باشند.

### 4.5 کلید یکتا و تعارض

هویت منطقی هر نمونه:

`(series_id, source_timestamp_ms)`

- تکرار دقیق همان مقدار، Duplicate است و نباید رکورد تحلیلی جدید بسازد.
- مقدار متفاوت برای همان کلید، Conflict است؛ مقدار قبلی بی‌صدا Overwrite نشود.
- Conflict باید در Metadata/Quality قابل گزارش باشد و هر دو مقدار خام برای بررسی حفظ شوند یا نمونه از محاسبه کنار گذاشته شود.
- Source Timestamp و Receive Timestamp دو مفهوم مستقل‌اند.
- `timestamp_ms` و `value` فقط Alias سازگاری‌اند و نباید معنای جداگانه پیدا کنند.

## 5. Reader واحد برای Live و Replay

یک Reader محدود و مشخص برای موتور V4 لازم است که تاریخچه را از دو Tier بخواند:

1. Cold Parquet برای تاریخچه قدیمی.
2. Hot SQLite Bus برای داده‌های جدید و هنوز آرشیونشده.

Reader باید:
- بر اساس Series انتخاب‌شده و بازه زمانی درخواست‌شده Filter کند.
- فقط ستون‌های لازم را بخواند.
- داده دو منبع را بر اساس کلید منطقی مرتب و Deduplicate کند.
- در صورت Conflict، Quality را حفظ کند؛ برنده تصادفی انتخاب نکند.
- Source Timestamp را بدون Snap نگه دارد.
- خروجی مرتب و یکسان برای Replay و Live تولید کند.
- هیچ‌گاه کل تاریخچه ۲۰۰ Series را بی‌دلیل در RAM بارگذاری نکند.

در زمان هم‌پوشانی Hot و Cold، Duplicate ناشی از تأخیر Archive باید با کلید منطقی حذف شود. Reader باید محدوده موردنیاز را دریافت کند؛ برای V4 پنجره عملیاتی فعلی ۵۶ روز کافی نیست و باید حداقل ۱۰۰ روز داده قابل خواندن باشد.

## 6. قرارداد Registry برای توسعه تا ۲۰۰ Series

هیچ منطق V4 نباید به نام دو Metric اول وابسته باشد. برای هر Series از Registry موجود استفاده شود و فقط مشخصات واقعاً لازم تکمیل گردد:

| مشخصه | الزام |
|---|---|
| `series_id` | شناسه یکتا و پایدار |
| `enabled` | امکان فعال/غیرفعال کردن |
| `query_file` و `source_query_key` | هویت منبع داده |
| `bus_table` | محل Hot Data |
| `source_interval_seconds` | Cadence واقعی یا تأییدشده |
| `grid_slot_seconds` و `grid_phase_seconds` | Grid مورد انتظار؛ در شروع ۱۲۰ و ۶۰ |
| `semantic` | Gauge / Counter / Rate / Unknown؛ فقط با شواهد |
| `transform` | none / log1p / counter_rate یا روش تأییدشده |
| `timezone` | در شروع Asia/Tehran |

پیش‌فرض امن برای Metric ناشناخته: `semantic=unknown` و `transform=none`. موتور نباید از روی اسم Series یا نوع جدول Zabbix، Gauge/Counter بودن را حدس بزند.

اضافه کردن Series جدید باید فقط شامل ثبت/تأیید این Metadata، Query و انتخاب Series در UI باشد؛ کپی کردن تابع محاسباتی یا ساخت فایل Python اختصاصی برای آن ممنوع است.

## 7. ساختار کد پیشنهادی — حداقل ماژول‌های لازم

ساختار نهایی باید کوچک بماند. نام‌ها در این جدول پیشنهاد مسئولیت‌اند؛ قبل از ایجاد فایل جدید، محل مناسب در ساختار فعلی بررسی و از فایل موجود استفاده شود.

| محل | مسئولیت |
|---|---|
| `collector/raw_archive.py` | انتقال امن داده Hot به Cold Parquet؛ جایگزین کردن مقصد SQLite برای Writeهای جدید |
| `history_collector/storage.py` | نوشتن Historical Raw در Parquet و Manifest |
| `web-dashboard/dashboard_api/web_dashboard_live_formula_v4.py` | اتصال API فعلی به Reader و موتور V4؛ فقط اگر الگوی فعلی Dashboard به ماژول مستقل نیاز دارد |
| ماژول مدل V4 در مسیر فعلی مدل‌ها | Seasonal، Near، Middle، Reference و محاسبات مشترک |
| فایل تنظیمات V4 در `config/` | پارامترهای واقعی و قابل تغییر؛ بدون کپی Registry |

از ایجاد لایه‌های Repository/Service/Factory عمومی، Cache چندمرحله‌ای، Message Broker، دیتابیس دوم برای هر Series، اسکریپت‌های یک‌بارمصرف دائمی و Framework اختصاصی خودداری شود.

## 8. ترتیب قطعی پیاده‌سازی

### گام 1 — تثبیت Data Contract دو Series

- Query واقعی هر دو Series را بررسی کنید.
- Source Timestamp، Receive Time، cadence و phase را از داده واقعی اندازه‌گیری کنید.
- مشخص کنید هر Metric Gauge، Counter یا Rate است؛ اگر مدرک کافی نیست Unknown بماند.
- Unit و مقدارهای نامعتبر، Duplicate، Off-grid و Gap را گزارش کنید.
- هیچ Transform را صرفاً به دلیل اینکه در سند مثال زده شده فعال نکنید.

**خروجی قابل قبول:** گزارش کوتاه و عددی از کیفیت و Semantics دو Series؛ Raw Pointها بدون تغییر.

### گام 2 — آماده‌سازی ۱۰۰ روز History

- History Collector را برای دو Query فعال کنید.
- دانلود ۱۰۰ روزه را با Manifest کامل انجام دهید.
- تعداد نقاط و بازه واقعی هر Series را کنترل کنید.
- داده خام را با کلید منطقی Deduplicate کنید؛ Conflict را گزارش کنید.
- Historical Dataset را در Parquet/ZSTD بسازید.
- برای هر Partition/File، Row Count، Min/Max Timestamp و Checksum ثبت کنید.

**خروجی قابل قبول:** حداقل ۱۰۰ روز قابل استفاده برای هر Series؛ کمبود بازه یا Gap پنهان نشود.

### گام 3 — اتصال Hot و Cold Storage

- Reader واحد را پیاده کنید.
- داده Cold Parquet و Hot SQLite را برای یک Series و بازه واحد بخوانید.
- هم‌پوشانی ناشی از Archive را Deduplicate کنید.
- ترتیب Timestamp و حفظ Raw Value را Verify کنید.
- Migration آرشیو SQLite موجود را بدون حذف منبع اولیه انجام دهید.
- Archive دوره‌ای را به Parquet تغییر دهید و فقط پس از Verify، ردیف‌های Hot را حذف کنید.

**خروجی قابل قبول:** یک Query واحد بتواند حداقل ۱۰۰ روز تاریخچه و آخرین نقاط Live را با ترتیب صحیح برگرداند.

### گام 4 — Seasonal Base

- فقط نمونه‌های معتبر و دقیقاً On-grid را وارد Seasonal Reference کنید.
- Slotهای متناظر در تاریخچه قبلی را انتخاب کنید.
- پنجره ۶ هفته و همسایگی Slot طبق سند فرمول اجرا شود.
- روز هفته کلید اصلی مقایسه نباشد.
- تعداد Reference و کیفیت هر Target ثبت شود.
- هیچ Target از داده آینده یا مقدار خودش در Seasonal Base استفاده نکند.

**خروجی قابل قبول:** Seasonal Base برای هر دو Series با Reference Count و Status قابل مشاهده.

### گام 5 — سه حافظه مستقل

- Near را مطابق سند V4 پیاده کنید.
- Middle را مستقل و با پارامترهای سند پیاده کنید.
- Reference را مستقل پیاده کنید؛ ابتدا Reference-24h.
- Expected هر سه مسیر قبل از دیدن Target محاسبه شود.
- Update حافظه‌ها بعد از محاسبه خطای Target انجام شود.
- پارامترها در Config باشند؛ منطق اختصاصی برای هر Series نوشته نشود.

**خروجی قابل قبول:** سه Expected مستقل و قابل مقایسه برای Timestampهای یکسان.

### گام 6 — Calibration و Bands اولیه

- خطای بالغ‌شده هر مسیر را مستقل نگه دارید.
- Bias، MAD، Sigma، Effective Sample Size و Coverage محاسبه شوند.
- ۲۸ روز Calibration هدف اصلی است؛ ۱۴ روز فقط Warmup/مقایسه است.
- تا زمانی که کفایت داده و Coverage تأیید نشده، READY ندهید.
- Band فقط از خطای causal همان مسیر محاسبه شود.
- در نبود Calibration معتبر، خط و Status قابل مشاهده بماند؛ Z و Band نامعتبر Null/Gap باشند.

**خروجی قابل قبول:** Actual، Expectedها و Bandهای معتبر بدون READY ساختگی.

### گام 7 — اتصال به نمودار Live

- از API و نمودار فعلی Dashboard استفاده کنید.
- Actual، Seasonal Base و Near به‌صورت پیش‌فرض نمایش داده شوند.
- Middle و Reference Toggle داشته باشند؛ خاموش بودن نمایش به معنی توقف محاسبه نیست.
- Tooltip حداقل Source Timestamp، Raw Value، Expectedها، Error، Bias، Sigma، Z، Bounds، Quality و Status را نشان دهد.
- چند Series بتوانند هم‌زمان انتخاب شوند؛ API نباید به یک Series محدود باشد.
- خطای یک Series نباید خروجی سایر Seriesها را حذف کند.

**خروجی قابل قبول:** دو نمودار هدف به‌صورت هم‌زمان Live و بدون Restart طولانی، Actual و Baseline را کنار هم نشان دهند.

### گام 8 — Parity و پذیرش

- یک بازه ثابت را از Reader به شکل Replay اجرا کنید.
- همان ورودی و ترتیب را از مسیر Live محاسبه کنید.
- Expected، Error، Sigma و Status باید با tolerance عددی مستند یکسان باشند.
- با Restart API، خروجی تاریخی باید از Cold/Hot بازسازی شود و به Cache موقت وابسته نباشد.
- اضافه کردن یک Series آزمایشی باید با Registry و بدون تغییر کد محاسباتی ممکن باشد.

**خروجی قابل قبول:** Replay/Live Parity، Restart Safety و امکان افزودن Series جدید.

## 9. قرارداد خروجی API و نمودار

برای هر Series و هر Timestamp یک Point با فیلدهای روشن تولید شود:

- `series_id`
- `source_timestamp_ms`
- `actual_raw`
- `seasonal_base`
- `near_expected`
- `middle_expected`
- `reference_expected`
- `near_lower`, `near_upper`
- `middle_lower`, `middle_upper`
- `reference_lower`, `reference_upper`
- `near_error`, `middle_error`, `reference_error`
- `near_z`, `middle_z`, `reference_z`
- `quality`, `status`, `reason`
- `reference_count`, `calibration_count`, `effective_sample_size`

مقادیر محاسبه‌نشده باید `null` باشند؛ صفر جایگزین Null نشود. نام فیلدها باید در API، Tooltip و Diagnostics یکسان بماند.

## 10. مدیریت حجم و کارایی

- Query همیشه با `series_id` و بازه زمانی محدود شود.
- Parquet فقط ستون‌های موردنیاز را بخواند؛ از خواندن کل Dataset در هر Refresh خودداری شود.
- خروجی محاسبه فقط برای Timestampهای درخواست‌شده ساخته شود؛ کل ۱۰۰ روز در هر Poll مجدداً به DataFrame بزرگ تبدیل نشود.
- برای شروع دو Series، ابتدا زمان Query، تعداد Row خوانده‌شده، حجم Parquet و حافظه مصرفی اندازه‌گیری شود.
- پس از تأیید، همان Reader و موتور بدون تغییر منطق برای Batch Seriesها استفاده شوند.
- Cache فقط در صورت اثبات نیاز عملکردی اضافه شود؛ منبع حقیقت همیشه Hot/Cold Raw Data و State قابل بازسازی باشد.
- Parquet فایل‌های کوچک متعدد نسازد؛ در صورت ایجاد فایل‌های کوچک، Compaction محدود و دوره‌ای روی Partitionهای قدیمی انجام شود. Compaction نباید فایل‌های اصلی را پیش از Verify حذف کند.

## 11. معیار پذیرش نسخه اول

نسخه اول فقط وقتی قابل قبول است که همه موارد زیر برقرار باشند:

1. حداقل ۱۰۰ روز تاریخچه برای هر دو Series موجود و قابل خواندن باشد.
2. Hot SQLite و Cold Parquet بدون Gap ناشی از Archive به هم متصل شوند.
3. تعداد نقاط و بازه زمانی قبل و بعد از انتقال Archive برابر باشد.
4. Timestamp خام تغییر نکرده باشد؛ Off-grid به Slot دیگر منتقل نشده باشد.
5. Seasonal بر اساس Slot متناظر و داده گذشته ساخته شود.
6. Near، Middle و Reference سه خروجی مستقل داشته باشند.
7. Actual و سه Expected روی نمودار Live قابل مشاهده باشند.
8. Warmup/Degraded/READY درست و همراه علت نمایش داده شوند.
9. Restart API باعث از دست رفتن Baseline یا نیاز به انتظار چند هفته‌ای نشود؛ داده تاریخی از Storage بازسازی شود.
10. افزودن Series جدید با Registry و بدون کپی منطق محاسباتی ممکن باشد.
11. خطای یک Series، سایر Seriesها را متوقف نکند.
12. هیچ تغییری به Baseline/Alarm عملیاتی فعلی وارد نشده باشد.

## 12. ترتیب توسعه و مواردی که فعلاً نباید انجام شوند

ترتیب اولویت:

1. Data Contract و کیفیت دو Series
2. ۱۰۰ روز History و Storage قابل اتکا
3. اتصال Hot/Cold و Reader واحد
4. Seasonal Base
5. Near / Middle / Reference
6. Calibration و Bands
7. نمایش Live
8. Replay/Live Parity

تا پیش از پذیرش این هشت گام، سراغ Detectorها، Forecast، Event Budget عملیاتی، Alarm، کتابخانه‌های AI، داشبوردهای مدیریتی جدید، بازطراحی عمومی API یا بهینه‌سازی زودهنگام برای ۲۰۰ Series نروید.

**قاعده توسعه:** ابتدا دو Series واقعی را کامل و قابل مشاهده کنید؛ اما تمام مسیرهای داده و محاسبه از روز اول Series-driven و قابل استفاده مجدد برای ۲۰۰ Series باشند. مقیاس‌پذیری از Registry، قرارداد داده و Batch/Storage حاصل شود، نه از پیچیده کردن معماری.
