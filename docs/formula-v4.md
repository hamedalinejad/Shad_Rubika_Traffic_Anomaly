# Formula V4 — مرجع نهایی طراحی فرمول، تشخیص، Forecast و Validation

**نسخه:** 2.0 — بازنگری بر اساس شبیه‌سازی‌ها و بازخورد 2026-11-30  
**Metricهای شروع:** SHAD_RUBIKA_TRAFFIC و SHAD_RUBIKA_SESSIONS  
**هدف:** ساخت و ارزیابی یک Baseline چندمقیاسی که روی داده‌ی Live و Replay قابل مشاهده، قابل توضیح، علّی و قابل مقایسه باشد؛ ابتدا کیفیت محاسبات اثبات شود و سپس درباره‌ی استفاده عملیاتی تصمیم بگیریم.

> محدوده‌ی این سند فقط فرمول، محاسبات، نمودار، Detector و Diagnostics آزمایشی است. Baseline/Alarm فعلی، معماری کلان، API عمومی، Storage redesign، RBAC/Audit، SLA، Deployment و Event Lifecycle کامل نباید در این مرحله تغییر کنند.

## اصول غیرقابل مذاکره

1. **Causality:** هیچ Target با داده‌ی آینده، حتی غیرمستقیم، محاسبه یا کالیبره نشود.
2. **Slot-first comparison:** مقایسه‌ی اصلی Seasonal بر اساس Slot زمانی متناظر و سابقه‌ی همان ساعت/بازه‌ی روز انجام شود؛ نه بر اساس دسته‌بندی روز هفته.
3. **Multi-timescale:** Near، Middle و Reference سه حافظه‌ی مستقل‌اند؛ هیچ‌کدام به‌تنهایی نماینده‌ی تمام انواع تغییر نیست.
4. **Raw truth:** Timestamp و مقدار خام حفظ شوند؛ نقطه‌ی مصنوعی، interpolation برای داده‌ی Actual یا پرکردن Gap ممنوع است.
5. **No silent readiness:** کمبود داده یا Calibration نامعتبر هرگز READY نمایش داده نشود.
6. **Measure before tuning:** پارامترها ابتدا روی داده‌ی واقعی اندازه‌گیری و سپس با جداسازی Calibration/Validation تنظیم شوند.
7. **Experimental isolation:** هیچ خروجی آزمایشی به Alarm/Core فعلی متصل نشود.

## 1) خروجی بصری موردنیاز

### نمودار اصلی هر Metric
- Actual خام
- Near Expected و Near Warning Band (نمایش پیش‌فرض)
- Middle Expected و Band (Toggle؛ در شروع می‌تواند خاموش باشد)
- Reference Expected (خط نقطه‌چین؛ Band با Toggle)
- Forecast و Band کوتاه‌مدت، فقط در صورت معتبر بودن و Lead مثبت
- Markerهای Detector به همراه Detector، Severity و Reason Code

برای جلوگیری از شلوغی، پیش‌فرض فقط Actual، Near و Near Warning نمایش داده شود. Middle و Reference از طریق Toggle فعال شوند؛ خاموش بودن یک لایه به معنی غیرفعال بودن محاسبات آن نیست.

### نمودارهای تشخیصی مستقل
- Walk-Forward Z قبلی (بدون ادغام با Zهای V4)
- Z Near، Z Middle و Z Reference
- Residual و درصد انحراف هر مسیر
- فاصله‌ی Near–Middle، Middle–Reference و Near–Reference
- Sigma هر مسیر و نسبت Sigmaها
- Floor Hit Ratio، Calibration Coverage و Effective Sample Size
- Data Age، کیفیت داده و وضعیت READY/WARMUP/DEGRADED

Tooltip باید Source Timestamp، Receive Timestamp، مقدار خام، Transform، Expected هر مسیر، Error، Bias، Sigma، Z خام، Bounds، Age، کیفیت، Calibration Version و وضعیت مدل را نشان دهد. Zها و Bandها باید نام و Legend مستقل داشته باشند.

## 2) داده، زمان و کیفیت

فیلدهای پایه: Series ID، Source Timestamp، Receive Timestamp، مقدار خام، Unit/Semantics، Quality و Transform Version.

Age = ReceiveTime - SourceTime

Cadence مورد انتظار شروع حدود 120s و Phase مورد انتظار 60s است؛ این فرض باید از Timestamp واقعی هر Series تأیید شود. برای Grid مورد انتظار:
- فاصله‌ی نمونه‌ها با Timestamp واقعی کنترل شود.
- Phase باقیمانده‌ی Timestamp نسبت به 120000ms بررسی شود؛ مقدار مورد انتظار 60000ms است، نه گرد کردن به نزدیک‌ترین Slot.
- Source Timestamp اصلی هرگز جایگزین Timestamp گرد‌شده نشود.
- نمونه‌ی Off-grid حذف یا به Slot دیگر منتقل نشود؛ جداگانه Quality بگیرد.
- برای Actual هیچ نقطه‌ی مصنوعی یا interpolation ساخته نشود.
- Missing/Stale به صفر یا Normal تبدیل نشود.

Age = ReceiveTime - SourceTime؛ تأخیر ساختاری جمع‌آوری (از جمله تأخیر متعارف حدود 300s در صورت تأیید داده) از Stale واقعی جدا باشد. تأخیر ثابت و شناخته‌شده نباید به‌تنهایی هشدار کیفیت ایجاد کند.

Gap، Stale، Duplicate، Out-of-order، Off-grid، Invalid، Collector Error و Counter Reset از افت واقعی Metric جدا باشند. نمونه‌ی نامعتبر وارد Expected، Error، Calibration یا Update نشود و روی نمودار به‌صورت Gap/نشان کیفیت دیده شود.

## 3) Semantics و تبدیل Metric

Semantics واقعی Item (Gauge یا Counter)، Unit و preprocessing از منبع واقعی تأیید شود؛ از نام یا نوع دیتابیس به‌تنهایی حدس نزنیم.

برای Gauge غیرمنفی و مناسب:
y = log1p(x) = ln(1+x)

برای Counter:
delta = C[t] - C[t-1]
rate = delta / elapsed_seconds

Counter Reset/کاهش نامعتبر باید تشخیص داده شود و Rate منفی تولید نکند. برای تأیید Counter بودن، شواهدی مانند غیرکاهشی بودن سری و تعریف Item بررسی شود؛ آزمون کمکی series.diff().min() >= 0 به‌تنهایی اثبات قطعی نیست. اگر Metric شب‌ها کاهش دارد، احتمال Gauge یا Rate بودن آن بررسی شود.

مقدار خام، Semantic، Transform‌شده و Transform Version جدا نگهداری شوند. Log1p فقط برای داده‌ی معتبر با دامنه‌ی مجاز (x > -1) و Metric مناسب فعال شود. اگر Metric معنای دیگری دارد، تبدیل مناسب همان Metric انتخاب شود. خروجی Expected/Bands در صورت نیاز با expm1 به مقیاس خام برگردد.

## 4) Seasonal Base — مرجع Slotمحور

هدف Seasonal Base حذف شکل طبیعی درون‌روزی از سری است تا حافظه‌های کوتاه/بلند روی Residual کار کنند.

Residual = y - B(t)

### روش پایه
- Timezone: Asia/Tehran.
- تاریخچه‌ی مرجع تا 6 هفته‌ی گذشته، فقط داده‌ی قبل از Target.
- هر Target با Slotهای متناظر همان ساعت/بازه‌ی روز در تاریخچه‌ی گذشته مقایسه شود.
- پنجره‌ی همسایگی شروع: Slot متناظر به‌علاوه/منهای حداکثر 3 Slot معتبر (برای cadence دو دقیقه‌ای، حدود ±6 دقیقه). وزن Slot مرکزی از همسایه‌ها بیشتر باشد.
- آمار مقاوم (Median / Weighted Median) و در صورت بهبود قابل اندازه‌گیری Median Polish برای استخراج شکل مشترک استفاده شود.
- روز/بازه‌ی دارای داده‌ی ناکافی یا کیفیت ضعیف وزن کمتر بگیرد یا کنار گذاشته شود؛ تعداد نمونه و پوشش هر Target ثبت شود.
- روز پرت نباید شکل Seasonal را جابه‌جا کند.
- شکل درون‌روزی و سطح روزانه از هم تفکیک شوند؛ تغییر سطح روز نباید بی‌دلیل به Seasonal Shape منتقل شود.
- Benchmark جداگانه‌ی Last-Week: مقدار خام Slot متناظر هفته‌ی قبل، فقط برای مقایسه‌ی بصری/تحلیلی؛ این مقدار به‌طور خودکار جایگزین Base نشود.

### نقش تقویم و روز هفته
تقویم ایران و Day-of-Week **عامل اصلی وزن‌دهی یا گروه‌بندی Seasonal نیستند**؛ چون مقایسه‌ی اصلی Slot با سابقه‌ی همان ساعت و Slotهای متناظر انجام می‌شود، نه مقایسه‌ی شنبه با شنبه یا جمعه با جمعه.

در صورت نیاز فقط به‌عنوان Metadata/Diagnostic ثبت شوند: روز هفته، تعطیل رسمی و مجاورت تعطیلی. فقط اگر Validation روی داده‌ی واقعی نشان داد این اطلاعات به‌طور پایدار خطا یا False Alarm را کاهش می‌دهند، یک اصلاح محدود و قابل خاموش‌کردن برایشان آزمایش شود. هیچ دسته‌بندی روزی نباید بدون شواهد، داده‌ی مؤثر Seasonal را تکه‌تکه یا Coverage را کم کند.

اگر Slotهای هم‌زمان کافی نیستند، مدل باید Warmup/Degraded شود یا به روش Fallback مستندشده برود؛ نباید با گروه روز هفته‌ی کم‌نمونه READY مصنوعی بسازد.

## 5) Near — حافظه‌ی سریع

Expected_Near[t] = B(t) + F_near[t-1]

پس از محاسبه‌ی Error و Detector:
alpha = 1 - exp(-elapsed/tau_near)
u = clip(residual[t] - F_near[t-1], -c_near*sigma_near, +c_near*sigma_near)
F_near[t] = F_near[t-1] + alpha*u

پارامتر شروع:
- tau_near = 6 دقیقه
- c_near = 2.5
- cadence مرجع = 120s
- alpha در 120s حدود 0.2835

Warmup اولیه با Median مقاوم Residual معتبر انجام شود. State پیش از Target برای Expected استفاده شود؛ Update فقط پس از محاسبه‌ی Error/Detector انجام شود. Clip فقط روی Update است، نه روی Actual، Error یا Z.

Near برای هشدار آماری Freeze نشود؛ Freeze باعث می‌شود خطای طبیعی یا رفتار واقعی به‌طور مصنوعی در حافظه بماند و False Alarm بالا برود. Gap/Stale/Invalid/Reset در Update وارد نشود. F_before و F_after قابل inspect باشند.

### Cadence-neutral State Initialization

Near/Middle initial seeds باید از 30 median در سطل‌های دو‌دقیقه‌ای (حدود یک ساعت) ساخته شوند، نه از 30 Raw sample؛ در غیر این صورت seed در cadence ده‌ثانیه‌ای پس از 5 دقیقه و در cadence دو‌دقیقه‌ای پس از یک ساعت آماده می‌شود. Reference نیز باید یک residual median به‌ازای هر سطل دو‌دقیقه‌ای دریافت کند تا حداقل 8 نمونه‌ی Reference مستقل از نرخ دریافت خام باشد. Raw observations حفظ می‌شوند و این aggregation فقط در State/Reference محاسباتی اعمال می‌شود.

## 6) Middle — حافظه‌ی میانی برای Ramp و Drift

هدف Middle پوشش نقطه‌ی کور بین Near سریع و Reference کند است؛ به‌خصوص تغییر تدریجی که Near جذب می‌کند و Reference به‌علت پهن بودن باند آن را نمی‌بیند.

Expected_Middle[t] = B(t) + F_middle[t-1]

از همان ساختار Update علّی Near استفاده شود، اما با حافظه‌ی کندتر:
- tau_middle شروع آزمایش: حدود 24 دقیقه
- c_middle و Sigma مستقل و قابل تنظیم
- Warmup، Quality و Update rules مشابه Near
- State و Calibration کاملاً مستقل از Near و Reference

Middle در ابتدا Experimental/Diagnostic است و نباید به‌صورت پیش‌فرض Alarm تولید کند. آن را با tauهای اطراف مقدار شروع نیز مقایسه کنید؛ 24 دقیقه مقدار قطعی یا تضمین‌شده نیست. هدف انتخاب بهترین حافظه با داده‌ی واقعی و Injection Lab است، نه تثبیت عدد شبیه‌سازی.

Middle فقط وقتی وارد Detector اصلی شود که نسبت به ترکیب Near+Reference، نرخ کشف Ramp را بهبود دهد بدون آنکه بودجه‌ی False Event را نقض کند.

## 7) Reference — حافظه‌ی بلند و پایدار

Expected_Reference[t] = B(t) + A_reference[t]

نسخه‌ی پایه:
A_reference[t] = WeightedMedian(residual در [t-26h, t-2h])

پنجره‌ی مؤثر 24 ساعت با فاصله‌ی 2 ساعت از Target دارد. وزن‌ها بر اساس تازگی و کیفیت باشند. Target جاری/آینده، Invalid و Collector Fault وارد نشوند. حداقل Coverage، حداقل نمونه، Gap مجاز و Warmup از داده‌ی واقعی تعیین شوند. Rebase خودکار ممنوع است.

### مقایسه‌ی Referenceهای جایگزین
این گزینه‌ها موازی و بدون جایگزین کردن نسخه‌ی پایه آزمایش شوند:
1. Reference-24h: پنجره‌ی فعلی [t-26h, t-2h].
2. Reference-8h: پنجره‌ی [t-9h, t-1h]، برای بررسی حساسیت بیشتر به سطح جدید.
3. Reference-EWMA: حافظه‌ی EWMA با tau شروع 3 تا 6 ساعت، با Update کاملاً علّی و مستقل.

برای هر گزینه Sigma، Bias، False Events، Step Detection، Ramp Detection و پایداری سطح مقایسه شود. انتخاب نهایی بر اساس داده‌ی واقعی است؛ σ بزرگ Reference به‌تنهایی دلیل حذف آن نیست.

## 8) Error، Bias، Sigma، Z و Calibration

برای هر مسیر مستقل:
error_path[t] = y[t] - Expected_path[t]
bias_path = median(error_path)
MAD_path = median(abs(error_path - median(error_path)))
sigma_MAD = 1.4826 * MAD_path

Z_path[t] = (error_path[t] - bias_path) / sigma_path

مسیرها: Near، Middle و Reference. Calibration هر مسیر مستقل است. Expected هر Target قبل از مشاهده‌ی همان Target تولید شود. خطای Target پس از بالغ‌شدن و رسیدن به cutoff مجاز Calibration شود؛ هیچ خطای آینده یا Target جاری وارد Calibration خودش نشود.

### پنجره و کفایت Calibration
- هدف اصلی: 28 روز خطای causal بالغ‌شده.
- 14 روز فقط می‌تواند حالت موقت/مقایسه‌ای باشد و به‌صورت خودکار READY کامل تلقی نشود.
- تعداد خام، Coverage، Gap، Effective Sample Size، Bias، Sigma خام و نهایی و وضعیت Calibration ثبت شود.
- خودهمبستگی باعث می‌شود تعداد نمونه‌ی مؤثر کمتر از تعداد خام باشد؛ Effective Sample Size باید محاسبه یا با روش محافظه‌کارانه تخمین زده شود.
- برای گروه/Slot کم‌نمونه، Shrinkage به برآورد عمومی‌تر فقط در صورت نیاز و با وزن قابل inspect آزمایش شود؛ وزن ثابت و بی‌پشتوانه Hard-code نشود.
- Sigma Floor، مقدار Floor، Hit Count و Floor Hit Ratio نمایش داده شود.
- Z در نبود Sigma/نمونه‌ی معتبر null باشد؛ هرگز صفر، Infinity یا مقدار ساختگی نباشد.

### Seasonal eligibility for Calibration

برای اینکه Calibration 28 روزه با Seasonal warmup کوتاه آلوده نشود، Live Replay باید حداقل 42 روز Seasonal training به‌علاوه 28 روز independent holdout و maturity margin دو‌ساعته+edge را در اختیار داشته باشد (حدود 70.1 روز Raw). خطای Target فقط وقتی وارد Calibration شود که causal Seasonal profile آن Target از حداقل 28 روز محلیِ کامل‌شده (حداقل 360 Slot در روز) و حداقل 8 نمونه‌ی مستقل همان Slot عبور کرده باشد. Seasonal provisional برای نمایش می‌تواند بعد از 8 روز کامل و 8 نمونه‌ی همان Slot ظاهر شود، اما خطاهای آن تا رسیدن به شرط 28 روز وارد Calibration نمی‌شوند. این شرط از آماده‌بودن Seasonal برای نمایش جداست.

### Robustness و Outlier
- داده‌ی خام تاریخی خودکار حذف نشود.
- Calibration اصلی با Robust MAD انجام شود.
- یک مسیر مقایسه‌ای با فیلتر مقاوم Outlier فقط برای Diagnostics اجرا شود؛ تعداد/درصد نقاط فیلترشده و تأثیر بر Sigma/Bands نشان داده شود.
- رخداد واقعی شبکه نباید بی‌صدا از تاریخچه پاک شود.
- آستانه‌ی فیلتر، اگر استفاده شد، فقط از گذشته و با نسخه‌ی مشخص تعیین شود.

## 9) Bands و Empirical Calibration

Bandها برای هر مسیر مستقل باشند و از خطاهای causal همان مسیر ساخته شوند. از توزیع Z بالغ‌شده، حدود تجربی و نامتقارن بالا/پایین محاسبه شود؛ فرض تقارن اجباری نیست.

سطوح:
- Inner: توصیفی، بدون Alarm
- Warning: هشدار آماری
- Critical: انحراف شدیدتر

برای هر سطح نمایش داده شود:
- Upper/Lower Bound در مقیاس Transform و Raw
- Coverage تجربی و Tail Count
- Sample Count و Effective Sample Size
- Width، Sigma، Bias و Calibration Status
- Floor Hit Ratio

Quantileها و حدود نهایی صرفاً با یک عدد ثابت عمومی تعیین نشوند؛ در Calibration/Validation و با Event Budget ارزیابی شوند. Bands به‌تنهایی معادل Detector یا Alarm عملیاتی نیستند.

### کفایت آماری باندها (Review Gate)

در پیاده‌سازی Review، باندهای empirical هر مسیر به‌صورت مستقل از یکدیگر مجاز می‌شوند؛ عبور از gate عمومی Calibration به‌تنهایی مجوز انتشار همه‌ی tailها نیست:
- Inner (25–75%): حداقل ESS = 30
- Warning (5–95%): حداقل ESS = 100
- Critical (1–99%): حداقل ESS = 1,000

ESS از خطاهای causal بلوک‌شده در سطل‌های دو‌دقیقه‌ای تخمین زده می‌شود. این کف‌ها فقط حداقل حمایت نمونه‌ای برای نمایش Review هستند، نه Threshold عملیاتی یا تضمین Coverage. در صورت کمبود ESS، همان سطح Band باید Null/Gap باشد و UI وضعیت «Band support pending» را جدا از Warmup مدل نشان دهد. این اعداد باید در Injection Lab و Validation مستقل بازبینی شوند؛ برای باریک‌تر کردن Band هیچ Shrinkage یا clipping ساختگی اعمال نشود.

## 10) Walk-Forward Z — قابلیت قبلی

این شاخص مستقل حفظ شود و با Z Near/Middle/Reference ادغام نشود. Expected و Calibration هر Target فقط از گذشته باشند.

- نمودار Z حول صفر با Thresholdهای افقی.
- Clip صرفاً نمایشی به [-8,+8]؛ Z خام Clip نشود و Tooltip/API مقدار کامل را داشته باشند.
- Warmup/Gaps/Stale/Calibration نامعتبر Null/Gap باشند، نه صفر.
- Tooltip: Actual، Expected، Error، Bias، Sigma، Z خام، Calibration Version و Age.
- فرمول قبلی از کد واقعی ردیابی شود؛ اگر Fixture/فرمول دقیق نیست، حدس نزنیم.
- خروجی قدیم و V4 روی Timestamp یکسان مقایسه شود.
- نام فیلد walk_forward_z حفظ شود.

## 11) Forecast کوتاه‌مدت

g[t] = F_near[t] - A_reference[t]
Forecast[t+h] = B(t+h) + A_reference[t] + phi[h] * g[t]

افق شروع: 1 تا 10 گام (2 تا 20 دقیقه). phi فقط از داده‌ی causal تخمین زده شود؛ Target پس از رسیدن وارد Calibration شود. Error و Band هر افق مستقل باشند؛ از sqrt(h) برای Band استفاده نشود مگر Validation مستقل آن را تأیید کند. Age و Lead واقعی محاسبه شود؛ Lead مثبت شرط نمایش به‌عنوان آینده است. Warmup/Stale/Gap/Calibration ناکافی => Forecast null/degraded همراه علت.

### Benchmark اجباری Forecast
مدل V4 با دو رقیب ساده روی Timestamp و Horizon یکسان مقایسه شود:
- Persistence: ادامه‌ی مقدار/مسیر فعلی (معادل ادامه‌ی Near، با تعریف دقیق ثابت)
- Reversion: برگشت به Reference (phi=0)
- V4 Forecast: phi[h] تخمین‌زده‌شده

MAE، RMSE، Bias و خطای نسبی به تفکیک افق و وضعیت عادی/Step/Ramp گزارش شود. مدل پیچیده‌تر فقط وقتی پذیرفته شود که از Baseline ساده بهتر باشد. با تأخیر دریافت حدود 300s، افق‌های 1 و 2 گام ممکن است در زمان نمایش گذشته باشند؛ Lead واقعی ملاک است، نه شماره‌ی Horizon.

## 12) Detectorهای آزمایشی و Event Budget

فعلاً Marker و جدول ساده؛ SLA، ACK، Escalation، Event State Machine کامل لازم نیست.

- D1 Spike/Drop: Z Near و/یا Middle، Threshold بالا/پایین مستقل، حداقل اثر خام؛ یک نقطه‌ی شدید می‌تواند Trigger باشد.
- D2 Persistent: 2 از 3 نمونه‌ی معتبر هم‌جهت بیرون Threshold؛ Missing/Stale Normal حساب نشود.
- D3 Level Shift/Drift: Z Reference؛ شروع 8 از 10 نمونه‌ی معتبر هم‌جهت. Gap در شمارش نباشد.
- D4 Oscillation: Residual؛ در 6 اختلاف، حداقل 3 اختلاف بزرگ و 2 تغییر جهت؛ یک Spike/برگشت کافی نیست.
- D5 Slope (Experimental): تغییر چندگامی Residual، برای مثال r[t]-r[t-5]؛ Threshold و حداقل اثر مستقل داشته باشد. ابتدا فقط Diagnostic/Marker آزمایشی باشد؛ حساسیت به نویز و False Event سنجیده شود.

حداقل اثر خام:
abs(Actual - ExpectedRaw) >= max(absolute_min, relative_min * abs(ExpectedRaw))

absolute_min و relative_min برای Traffic و Sessions جدا و در Diagnostics نمایش داده شوند.

### Event Counting و Threshold
- واحد سنجش False Alarm، رویداد (Event) است، نه تعداد نقاط قرمز؛ نقاط پیوسته‌ی یک رخداد با قاعده‌ی Merge/Separation مشخص یک Event حساب شوند.
- آستانه‌ها با Event Budget انتخاب شوند، نه صرفاً Quantile ثابت.
- روش: کوچک‌ترین Thresholdی انتخاب شود که نرخ False Event روی بخش Calibration از بودجه‌ی تعیین‌شده تجاوز نکند؛ سپس روی بازه‌ی Validation مستقل ارزیابی شود.
- بودجه‌ی شروع آزمایش: حداکثر 0.5 False Event به‌ازای هر Series در روز؛ مقدار 0.3 نیز به‌عنوان سناریوی سخت‌گیرانه مقایسه شود. این اعداد هدف آزمایش‌اند، نه تضمین عملکرد یا مقدار نهایی Production.
- Thresholdهای بالا/پایین و Detectorها مستقل کالیبره شوند.
- حداقل اثر خام مانع حساسیت به تغییرات ناچیز شود؛ ولی نباید جایگزین Z/Threshold شود.
- Severity و Reason Code ساده و قابل توضیح باشند.

## 13) Injection Lab و Validation

مهم‌ترین Validation، تزریق کنترل‌شده روی نسخه‌ای از تاریخچه‌ی واقعی است. داده‌ی اصلی دست‌نخورده بماند؛ هر Injection نسخه‌ی مشتق‌شده و قابل بازتولید داشته باشد. تزریق نباید وارد Baseline/Calibration پیش از زمان شروع رخداد شود.

### ماتریس Injection
- Step Up/Down: اندازه‌های 1، 2، 3، 5، 8، 12 درصد؛ دوام 1، 2، 3، 5، 10 نمونه.
- Ramp Up/Down: اندازه‌های 3، 5، 8، 12 درصد؛ مدت 5، 15، 30، 60 نمونه.
- Spike: اندازه‌های 5، 10، 20، 50 درصد؛ دوام 1، 2، 3 نمونه.
- Oscillation: دامنه‌های 2، 5، 10 درصد؛ مدت 5، 15، 30 نمونه.
- Recovery: بازگشت به سطح قبل در 5، 15، 30 نمونه.
- سناریوهای واقعی کیفیت: Gap، Stale، Duplicate، Out-of-order، تأخیر دریافت و افت/افزایش طبیعی روزانه.

برای هر Injection ثبت شود: Series، Metric، Seed، زمان شروع، Slot، نوع، اندازه، مدت، شکل تزریق، نسخه‌ی فرمول، پارامترها و محدوده‌ی Validation.

### معیارهای خروجی
- Detection Rate / Recall به تفکیک نوع، اندازه و مدت
- Detection Delay بر حسب نمونه و ثانیه
- False Events per Series per Day
- Precision، F1 در صورت داشتن برچسب رخداد معتبر
- Minimum Detectable Change (MDC) تحت Event Budget
- Recovery Time و مدت باقی‌ماندن Marker پس از پایان رخداد
- Band Coverage و Width
- MAE/MedAE/RMSE/WAPE/Bias
- نتایج جداگانه‌ی Traffic و Sessions
- مقایسه‌ی Near، Middle، Reference و ترکیب‌ها
- مقایسه‌ی نسخه‌ی قبل/بعد با همان Injectionها و Seedها

حداقل 20 تا 30 رخداد واقعی با زمان شروع/پایان و شدت تقریبی، در مرحله‌ی بعد توسط کارشناس شبکه برچسب‌گذاری شود تا Recall واقعی از Recall تزریقی تفکیک شود. نبود برچسب واقعی باید صریحاً در گزارش ذکر شود.

### جلوگیری از نتیجه‌ی خوش‌بینانه
- آستانه‌ها روی Calibration انتخاب و روی Validation جداگانه سنجیده شوند.
- تزریق‌ها در چند Slot و چند وضعیت طبیعی تکرار شوند.
- Seedها ثابت و تعداد تکرارها گزارش شود.
- تعداد کم Injection و عدم قطعیت آماری در کنار درصدها نمایش داده شود.
- اگر یک خانه تعداد تست کافی ندارد، نتیجه‌ی آن قطعی اعلام نشود.
- شبیه‌ساز ساختگی فقط برای بررسی رفتار اولیه است؛ معیار پذیرش نهایی داده‌ی واقعی Replay است.

## 14) معیارهای عددی موفقیت V4

موفقیت با «قابل فهم» یا «False Marker کم» به‌تنهایی تأیید نمی‌شود. هر Metric باید گزارش عددی مستقل داشته باشد.

### معیارهای پذیرش اولیه (قابل بازنگری پس از Baseline واقعی)
1. **Causality:** صفر نمونه‌ی آینده در Expected/Calibration؛ آزمون leakage باید پاس شود.
2. **Data Integrity:** صفر نقطه‌ی مصنوعی در Actual و صفر تبدیل Gap/Stale به مقدار عادی.
3. **Step Detection:** هدف اولیه کشف حداقل 95٪ Stepهای 5٪ یا بیشتر حداکثر تا 3 نمونه، با False Event حداکثر 0.5 در روز برای هر Series.
4. **Ramp Detection:** برای Rampهای 8٪ در 15 تا 30 نمونه، هدف اولیه Recall حداقل 80٪ با بودجه‌ی False Event یکسان؛ نتیجه‌ی Middle و D5 جداگانه گزارش شود.
5. **False Events:** حداکثر 0.5 رویداد کاذب در روز برای هر Series روی Validation عادی؛ نتیجه‌ی بودجه‌ی سخت‌گیرانه‌ی 0.3 نیز گزارش شود.
6. **Band Calibration:** Coverage واقعی Warning/Critical با سطح اسمی مورد انتظار مقایسه شود؛ اختلاف Coverage و نوسان Width گزارش شود.
7. **Forecast:** V4 باید در افق‌های قابل استفاده از Persistence و Reversion بهتر باشد یا دست‌کم پیچیدگی اضافه‌شده را توجیه کند؛ در غیر این صورت مدل ساده‌تر انتخاب شود.
8. **Replay/Live Parity:** ورودی و ترتیب یکسان باید خروجی عددی یکسان بدهد، با tolerance صرفاً برای تفاوت‌های عددی مستند.
9. **Readiness:** هر مدل فاقد حداقل Coverage/Effective Sample Size باید Warmup/Degraded باشد، نه READY.
10. **Visual Inspectability:** Actual، Expected، Bands، Z، Detector Reason و کیفیت داده روی Timestamp قابل تطبیق باشند.

این اهداف، معیارهای آزمایش‌اند. اگر داده‌ی واقعی نشان دهد یک تغییر کوچک با بودجه‌ی هشدار فعلی از نظر آماری قابل کشف نیست، نباید با دستکاری فرمول ادعای موفقیت کنیم؛ باید MDC و محدودیت عملیاتی را صریح گزارش کنیم.

## 15) Diagnostics اجباری هر Series

حداقل موارد زیر در خروجی قابل مشاهده باشند:
- Sigma Near / Middle / Reference
- Sigma Middle/Near و Reference/Near
- Bias هر مسیر
- Sigma خام، Sigma نهایی و Floor
- Floor Hit Count و Ratio
- Calibration Days، Sample Count، Effective Sample Size و Coverage
- Shrinkage Weight و Source، در صورت استفاده
- Seasonal Slot Count، Reference Count و کیفیت Slotهای مورد استفاده
- Reference variant و پنجره‌ی واقعی استفاده‌شده
- Outlier comparison: تعداد حذف/نگه‌داری و اثر بر Sigma
- Event Budget، Threshold و False Events/Day
- Detection Rate و Delay در Injection Lab
- Detector state و Reason Code
- Warmup/Ready/Degraded و علت دقیق
- Compute duration و تعداد نمونه‌ی پردازش‌شده

نسبت Sigmaها به‌عنوان Diagnostic تفسیر شود، نه قانون ثابت. نسبت Reference/Near بالاتر از حدود 3 می‌تواند هشدار بررسی باشد، اما تصمیم درباره‌ی ناکارآمدی Reference فقط با Step/Ramp Injection و False Event گرفته شود.

## 16) ترتیب محاسبه‌ی قطعی

1. دریافت Raw و Source/Receive Timestamp
2. کنترل Ordering، Duplicate، Age و Quality
3. تأیید Semantics و Transform
4. محاسبه‌ی Seasonal Base با داده‌ی گذشته‌ی مجاز
5. خواندن State و Calibration قبل از Target
6. تولید Expected Near/Middle/Reference
7. محاسبه‌ی Error، Bias، Sigma، Z و Bands
8. اجرای Detectorها و Event grouping
9. Update حافظه‌های Near و Middle پس از محاسبه‌ی Error/Detector
10. Update/محاسبه‌ی Reference فقط با پنجره‌ی مجاز گذشته
11. Forecast و Lead واقعی
12. Output و Diagnostics

Replay و Live باید منطق مشترک داشته باشند؛ ورودی و ترتیب یکسان => خروجی یکسان.

## 17) مراحل اجرای پروژه

1. تأیید Semantics، cadence/phase واقعی، Age و کیفیت دو Metric.
2. محاسبه‌ی Diagnostics واقعی اولیه: Sigma Near، Sigma Reference، نسبت‌ها، Floor Hit Ratio، Bias، Coverage و کیفیت Seasonal.
3. رسم Actual، Seasonal Base، Near و Reference؛ در این مرحله فقط خطوط و Diagnostics.
4. افزودن Middle به‌صورت آزمایشی و مقایسه‌ی tauهای اطراف 24 دقیقه.
5. افزودن Error/Bias/Sigma/Z/Bands و Calibration 28 روزه؛ فرمول‌ها قابل inspect.
6. مقایسه Reference-24h، Reference-8h و EWMA بدون حذف نسخه‌ی پایه.
7. افزودن Detectorهای D1-D4؛ D5 فقط Experimental.
8. انتخاب Threshold با Event Budget و Validation مستقل.
9. افزودن Forecast و رقابت با Persistence/Reversion.
10. اجرای Injection Lab روی Replay واقعی و تولید گزارش مقایسه‌ای.
11. بررسی برچسب رخدادهای واقعی در صورت فراهم شدن.
12. تصمیم نهایی درباره‌ی فرمول منتخب؛ تا پیش از آن هیچ تغییری به Baseline/Alarm فعلی منتقل نشود.

در هر مرحله خروجی قابل مشاهده و عددی تحویل بده. اگر یک فرمول بهتر نبود، آن را حذف یا به‌عنوان Experimental نگه دار؛ صرفاً به‌دلیل پیچیده‌تر بودن حفظ نشود.

## 18) خارج از محدوده فعلی

امنیت و معماری کلان، RBAC/Audit سازمانی، SLA/Escalation، Event Lifecycle کامل، API عمومی، Storage/Retention redesign، تغییر Baseline/Alarm فعلی، Rebase خودکار، کتابخانه‌های متعدد/AI پیچیده، مقیاس صدها Metric و طراحی Production/Deployment.

## 19) تعریف نهایی موفقیت

V4 زمانی موفق است که:
- Actual و Expectedهای سه مقیاس روی Live هم‌زمان و قابل بررسی باشند.
- Near تغییر ناگهانی را سریع ببیند و بی‌دلیل آن را جذب نکند.
- Middle نقطه‌ی کور Ramp را واقعاً کاهش دهد، بدون نقض False Event Budget.
- Reference رفتار بلندمدت را با پهنای باند قابل توجیه نشان دهد.
- Seasonal Base با Slotهای زمانی متناظر مقایسه کند و وابستگی غالب به Day-of-Week نداشته باشد.
- Bias، Sigma، Z، Bands، Coverage و Effective Sample Size قابل inspect و بازتولید باشند.
- Calibration مقاوم و علّی باشد و رخدادهای خام بی‌صدا حذف نشوند.
- Detectorها با Event Budget و Injection Lab عددی ارزیابی شوند.
- Forecast در برابر مدل‌های ساده برتری اثبات‌شده داشته باشد یا کنار گذاشته شود.
- Walk-Forward Z حفظ و با نسخه‌ی قبلی مقایسه شود.
- Replay و Live با ورودی/ترتیب یکسان خروجی برابر بدهند.
- هیچ خروجی آزمایشی بدون تصمیم مستقل وارد Core/Alarm نشود.

**اصل نهایی: Slotمحور، چندمقیاسی، علّی، مقاوم، قابل مشاهده و قابل سنجش. هدف کوچک‌ترین تغییر قابل کشف تحت بودجه‌ی هشدار مشخص است، نه صرفاً باریک‌ترین Band یا پیچیده‌ترین فرمول.**


### Effective Sample Size (ESS)

ESS از ACF چند-لگ روی medianهای دو‌دقیقه‌ای محاسبه می‌شود، با Geyer initial-positive sequence و سقف 48 ساعت lag؛ تخمین AR(1) فقط از lag-1 دیگر استفاده نمی‌شود. تعداد lagهای استفاده‌شده برای هر مسیر در Diagnostics نمایش داده می‌شود. این ESS تخمینی است و به‌تنهایی Coverage را تضمین نمی‌کند؛ Band gates همچنان باید در Holdout با Coverage/Width و Event Budget validate شوند.


## 20) وضعیت پیاده‌سازی لایه‌های آزمایشی — 2026-12-02

این بخش وضعیت کد را از معیار پذیرش آماری جدا می‌کند:

- Reference-24h مسیر پایه باقی می‌ماند.
- Reference-8h با پنجره `[t-9h,t-1h]` و حداقل 8 سطل دو‌دقیقه‌ای و Reference-EWMA با `tau=4h) و maturity یک‌ساعته به‌صورت مسیرهای مستقل پیاده‌سازی شده‌اند.
- هر دو مسیر خطاهای causal خود را مستقل کالیبره می‌کنند و از gateهای ESS/coverage/28-day history و band-tail support عبور می‌کنند؛ در کمبود داده WARMUP می‌مانند.
- D1 تا D5، Event grouping و Forecast candidateهای Persistence/Mean-Reversion در لایه‌ی Review پیاده‌سازی شده‌اند. این خروجی‌ها صراحتاً `EXPERIMENTAL_UNCALIBRATED` و `CANDIDATE_NOT_VALIDATED` هستند.
- Injection helperها Step/Ramp/Spike/Oscillation/Recovery را روی کپی مشتق‌شده اجرا می‌کنند؛ هنوز اجرای کامل ماتریس روی داده واقعی و محاسبه‌ی معیارهای پذیرش انجام نشده است.
- هیچ‌یک از Detectorها به Alarm/Core وصل نیستند. انتخاب Reference برتر، Threshold عملیاتی، Forecast قابل اعتماد و ادعای Detection Rate فقط پس از Holdout و Event Budget مستقل مجاز است.
