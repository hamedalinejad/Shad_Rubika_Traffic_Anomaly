# Formula V4 — Baseline، محاسبات، تشخیص و نمایش

**نسخه سند:** 1.1 (تمرکز آزمایشی)  
**تاریخ:** 2026-11-30  
**هدف:** فقط بررسی اینکه فرمول‌ها و نمایش مورد انتظار ما واقعاً روی داده Live/Replay نتیجه می‌دهند یا نه.  
**دامنه شروع:** `SHAD_RUBIKA_TRAFFIC` و `SHAD_RUBIKA_SESSIONS`  
**حالت:** آزمایشی و جدا از Baseline و Alarm فعلی

> این سند عمداً وارد معماری سازمانی، امنیت کلان، API، ذخیره‌سازی بلندمدت، نقش‌ها، Audit سازمانی، Rollback پیچیده و جزئیات استقرار نمی‌شود. فعلاً یک موتور محاسباتی کوچک، خروجی قابل مشاهده و امکان مقایسه با داده واقعی می‌خواهیم.

---

## 1. دقیقاً چه چیزی می‌خواهیم ببینیم؟

برای هر سری زمانی، در یک نمودار قابل بررسی:

- مقدار واقعی (Actual)
- خط مورد انتظار کوتاه‌مدت (Near)
- خط مرجع کندتر (Reference)
- باندهای هر خط
- Forecast کوتاه‌مدت، اگر کیفیت و داده کافی باشد
- زمان/نقاطی که مدل از Actual فاصله می‌گیرد
- نمودار Walk-Forward Z مستقل، با رفتار نسخه قبلی حفظ‌شده
- اطلاعات ساده‌ای که نشان دهد هر خط و Z چگونه محاسبه شده است

اولویت اول **درستی و قابل مشاهده بودن محاسبات** است؛ نه ساختن سامانه Alarm/NOC کامل. فعلاً دو Metric، نمودارها و Diagnostics کافی‌اند. هر قابلیت فقط وقتی اضافه شود که برای ارزیابی فرمول لازم باشد.

## 2. داده ورودی و زمان

برای هر نقطه فقط این اطلاعات پایه را نگه می‌داریم:

- `series_id`
- Source Timestamp
- Receive Timestamp
- مقدار خام
- واحد و نوع Metric (Gauge یا Counter، پس از بررسی واقعی)
- وضعیت کیفیت

### 2.1 Age

[
Age_t=received_time_t-source_time_t
]

Age واقعی هر نقطه استفاده شود؛ تأخیر منبع را ثابت یا صفر فرض نکنیم.

### 2.2 Grid

تنظیم شروع برای دو سری: cadence حدود 120 ثانیه و phase حدود 60 ثانیه؛ این تنظیم باید با Timestamp واقعی تأیید شود. Timestamp اصلی حفظ شود. نقطه گمشده ساخته یا interpolate نشود. فقط منحنی Seasonal مدل‌شده می‌تواند در زمان بین Slotهای مدل interpolate شود.

### 2.3 کیفیت داده

Gap، Stale، Duplicate، Off-grid، مقدار نامعتبر و Collector Error باید از افت واقعی Metric جدا باشند. نقطه نامعتبر در محاسبات مدل وارد نشود و در نمودار/Diagnostics به‌صورت Gap یا علامت کیفیت مشخص شود.

## 3. تبدیل مقدار

ابتدا نوع Metric را از تنظیمات/Item واقعی تأیید کنیم؛ صرفاً نوع دیتابیس برای تعیین semantics کافی نیست.

### Gauge

برای مقدار غیرمنفی:

[
y_t=log(1+x_t)=log1p(x_t)
]

Log1p برای صفر هم معتبر است. مقدار خام همواره برای Tooltip و مقایسه حفظ شود.

### Counter

ابتدا تفاضل در دامنه Integer و سپس Rate با elapsed واقعی:

[
Delta C_t=C_t-C_{t-1}
]

[
Rate_t=rac{Delta C_t}{elapsed_seconds}
]

Reset یا کاهش Counter Rate منفی فرض نشود؛ به‌عنوان Reset/نامعتبر ثبت و State دوباره مقداردهی شود.

خروجی تبدیل باید بتواند مقدار خام، مقدار معنایی (Gauge یا Rate)، مقدار Transform‌شده و نام Transform را جدا نشان دهد. اگر semantics هنوز تأیید نشده، Transform نهایی را فعال نکنیم و این مورد را واضح نمایش دهیم.

## 4. Seasonal Base — شکل طبیعی روز

هدف Seasonal Base، حذف شکل طبیعی شبانه‌روزی است؛ تا بالا و پایین معمول ساعت‌ها به‌اشتباه Anomaly نشود.

[
r_t=y_t-B(t)
]

- (y_t): مقدار Transform‌شده
- (B(t)): Seasonal Base در Timestamp واقعی
- (r_t): Residual

### روش اولیه

- Timezone: `Asia/Tehran`
- Slotهای درون روز و Day Type به‌صورت مشخص
- مرجع حداکثر 6 هفته گذشته و فقط اطلاعات قبل از زمان هدف
- روز جاری و داده آینده وارد مرجع نشوند
- برای هر روز، نمونه‌های معتبر Slot نمایندگی شوند؛ روز ناقص با Coverage مشخص شود
- سطح روز از شکل روزانه جدا شود تا روزی با سطح بالاتر شکل مشترک را منحرف نکند
- شکل مشترک با Median مقاوم/Median Polish ساخته شود
- وزن روز بر اساس تازگی و کیفیت؛ روز پرت نباید کنترل‌کننده شکل باشد

اگر تاریخچه کافی نیست، وضعیت Seasonal Warmup/Degraded نشان داده شود؛ مدل با چند نمونه به‌زور READY نشود.

## 5. Near Line — خط نزدیک و واکنش‌پذیر

Near باید رفتار جاری را دنبال کند، اما Spike منفرد را فوراً جذب نکند.

[
E_{near,t}=B(t)+F_{t-1}
]

قبل از دیدن Actual همان نقطه، مقدار (F_{t-1}) استفاده شود. سپس پس از محاسبه خطا و تشخیص:

[
alpha_t=1-e^{-elapsed_t/	au}
]

[
u_t=clip(r_t-F_{t-1},-csigma_{near},+csigma_{near})
]

[
F_t=F_{t-1}+alpha_tu_t
]

پارامترهای شروع:

- (	au=6) دقیقه
- (c=2.5)
- cadence شروع 120 ثانیه
- Warmup از Median مقاوم Residual معتبر

برای گام 120 ثانیه:

[
alpha=1-e^{-2/6}approx0.2835
]

قواعد مهم:

- Expected و Error با State قبل از Target محاسبه شوند.
- Update بعد از ثبت خطا انجام شود.
- Gap، Stale، Invalid و Counter Reset در Update وارد نشوند.
- Clip فقط روی Update است، نه روی Error یا Z.
- Near را به دلیل یک هشدار آماری Freeze نکنیم.
- State قبل/بعد هر نقطه برای بررسی قابل دسترس باشد.

## 6. Reference Line — مرجع کند و تاریخی

Reference برای نگه‌داشتن سطح تاریخی و دیدن تغییر سطح یا Drift است. نباید با سرعت Near تغییر کند.

[
E_{ref,t}=B(t)+A_t
]

پنجره شروع برای ساخت سطح مرجع:

[
[t-26h, t-2h]
]

یعنی 24 ساعت داده مؤثر با فاصله 2 ساعت از انتهای پنجره برای جلوگیری از جذب تغییر تازه.

[
A_t=WeightedMedian{r_i:iin[t-26h,t-2h],valid}
]

وزن‌ها بر اساس تازگی و کیفیت باشند. حداقل Coverage، تعداد نمونه و Gap مجاز برای هر Metric از داده واقعی تعیین شود.

- هیچ Target جاری یا آینده وارد Reference نشود.
- داده Invalid/Collector Fault حذف شود.
- تغییر سطح جدید به‌صورت خودکار به معنی سالم بودن یا Rebase نباشد.
- اگر پوشش کافی نیست، Reference Degraded نشان داده شود و Z معتبر ادعا نشود.
- در نسخه آزمایشی Rebase خودکار نداشته باشیم؛ اگر لازم شد، فقط یک اقدام دستی و قابل مشاهده برای آزمایش.

## 7. Error، Bias، Sigma و Z

برای هر خط جداگانه:

[
e_{near,t}=y_t-E_{near,t}
]

[
e_{ref,t}=y_t-E_{ref,t}
]

خطا باید one-step و causal باشد: Expected قبل از مشاهده Target تولید شده باشد.

### Bias

[
mu=median(e)
]

### Scale مقاوم (MAD)

[
MAD=median(|e-median(e)|)
]

[
sigma_{MAD}=1.4826	imes MAD
]

### Z-Score

[
Z_{near,t}=rac{e_{near,t}-mu_{near}}{sigma_{near}}
]

[
Z_{ref,t}=rac{e_{ref,t}-mu_{ref}}{sigma_{ref}}
]

Near و Reference، Bias و Sigma و Z مستقل داشته باشند. اگر Calibration کافی یا Sigma معتبر نیست، Z=null و وضعیت Calibration Insufficient باشد؛ صفر یا Infinity تولید نکنیم.

### Calibration اولیه

- پنجره شروع 14 روز خطاهای one-step بالغ‌شده
- فقط Targetهایی که در زمان Calibration واقعاً رسیده‌اند
- تعداد نمونه، Bias، Sigma خام، Sigma نهایی و Coverage نمایش داده شوند
- نمونه پرت به‌طور خودکار حذف نشود؛ حذف فقط به دلیل کیفیت داده یا Incident مشخص و تأییدشده
- در صورت نیاز، Sigma محلی با Sigma کلی همان Metric Shrink شود؛ این بخش ابتدا ساده و قابل مقایسه پیاده شود و پیچیدگی فقط اگر نتیجه آزمایش نشان داد لازم است اضافه شود

## 8. Bands

باندها از خطاهای تاریخی causal ساخته شوند؛ برای Near و Reference جدا و در صورت نیاز برای Forecast هر افق جدا.

حداقل:

- Inner (رفتار معمول، صرفاً نمایشی)
- Warning
- Critical

Quantile بالا و پایین جدا محاسبه شوند تا باند نامتقارن باشد. در نمودار و Diagnostics این موارد را نشان دهیم:

- حد پایین و بالای باند
- Coverage واقعی
- تعداد نمونه/Tail
- عرض باند
- Sigma و Calibration status

Inner به‌خودی‌خود Alarm نیست. Threshold عملیاتی را فعلاً فقط برای بررسی بصری/Replay به کار می‌بریم و به سیستم هشدار اصلی متصل نمی‌کنیم.

Sigma Floor را بی‌دلیل بزرگ نکنیم. اگر Floor باعث بازشدن بیش از حد باند شده، مقدار Floor، تعداد دفعات اعمال و نسبت نقاط Floor-hit قابل مشاهده باشد.

## 9. Walk-Forward Z — حفظ نمودار مستقل قبلی

این نمودار قابلیت مستقل است و نباید با Z Near یا Z Reference ادغام یا حذف شود.

قرارداد:

- برای هر نقطه، Expected و Calibration فقط از اطلاعات پیش از Target ساخته شده باشد.
- Z به‌صورت سری زمانی حول صفر نمایش داده شود.
- خط صفر و Threshold/حدهای Calibration افقی داشته باشد.
- نمودار نمایشی در بازه ([-8,+8]) Clip شود؛ مقدار خام Z در API/Tooltip/ذخیره خروجی Clip نشود.
- Warmup، Gap، Stale یا Calibration نامعتبر به Null/Gap تبدیل شود؛ صفر نشود.
- Tooltip: Actual، Expected، Error، Bias، Sigma، Z کامل، Calibration Version و Age.
- Walk-Forward Z شاخص مستقل تشخیصی است؛ تا زمانی که جداگانه ارزیابی نشده، Detectorهای جدید را کنترل نکند.

**مهم:** فرمول و رفتار قبلی Walk-Forward Z باید از کد واقعی ردیابی شود. اگر فرمول دقیق یا Fixture مرجع در دسترس نیست، حدس نزنیم. خروجی قبلی و V4 را روی Timestampهای یکسان مقایسه کنیم و برابری زمانی/عددی را بررسی کنیم. نام خروجی جدید: `walk_forward_z`.

## 10. Forecast کوتاه‌مدت

Forecast آزمایشی است؛ تنها در صورت داده و Calibration کافی نمایش داده شود.

[
g_t=F_t-A_t
]

[
hat y_{t+h|t}=B(t+h)+A_t+phi_hg_t
]

- (phi_h): ماندگاری فاصله Near و Reference در افق h
- افق اولیه: 1 تا 10 گام (2 تا 20 دقیقه با cadence دو دقیقه)
- (phi_h) با داده تاریخی causal تخمین زده شود؛ Target فقط پس از رسیدن وارد fit/calibration شود
- برای هر افق Error و Band جدا باشد
- از فرض ساده (sqrt h) برای پهن‌کردن باند استفاده نکنیم
- Age و Lead واقعی محاسبه شود؛ Forecastی که Target آن از زمان دریافت گذشته، به‌عنوان آینده نشان داده نشود

در Warmup، Stale، Gap بزرگ، Calibration ناکافی یا Reset، Forecast null/degraded و دلیل آن مشخص باشد.

## 11. Anomaly — فقط Detectorهای لازم برای آزمایش

فعلاً Event Engine کامل، SLA، ACK، Escalation، Role و Workflow لازم نیست. خروجی Detectorها را روی نمودار به‌صورت Marker و جدول ساده نشان دهیم.

### D1 — Spike / Drop

- ورودی: Z Near و اختلاف خام با Near
- یک نقطه می‌تواند به‌تنهایی Spike/Drop شدید باشد
- Threshold بالا و پایین مستقل
- حداقل اثر خام لازم

### D2 — انحراف کوتاه‌مدت پایدار

- ورودی Z Near
- شروع آزمایشی: 2 از 3 نمونه معتبر در یک جهت
- Missing/Stale Normal حساب نشود
- حداقل اثر خام اعمال شود

### D3 — تغییر سطح / Drift

- ورودی Z Reference و اختلاف خام از Reference
- شروع آزمایشی: 8 از 10 نمونه معتبر هم‌جهت
- Gap در شمارش نمونه‌ها لحاظ نشود
- Shiftهای 1، 2، 3 و 5 درصد با مدت‌های مختلف در Replay بررسی شوند

### D4 — Oscillation

- Residual فصلی: (r_t=y_t-B(t))
- در 6 اختلاف اخیر حداقل 3 اختلاف بزرگ و دست‌کم 2 تغییر جهت
- Spike/برگشت تنها به‌تنهایی Oscillation پایدار نباشد

### حداقل اثر خام

عبور از Z به‌تنهایی کافی نیست:

[
|Actual-ExpectedRaw|geqmax(absolute_min,relative_min	imes|ExpectedRaw|)
]

مقادیر absolute/relative برای Traffic و Sessions جداگانه تعیین و در Diagnostics نشان داده شوند. فعلاً Severity ساده (Info/Warning/Major/Critical) و Reason Code کافی است؛ Event Lifecycle پیچیده را پیاده نکنیم.

## 12. ترتیب محاسبه هر نقطه

برای جلوگیری از Leakage، Replay و Live همین ترتیب واحد را داشته باشند:

1. دریافت Raw، Source Time و Receive Time.
2. محاسبه Age و کنترل کیفیت/ترتیب.
3. بررسی semantics و تبدیل Gauge/Counter.
4. ارزیابی Seasonal Base در Source Timestamp.
5. خواندن State و Calibration قبل از Target.
6. محاسبه Expected Near و Expected Reference.
7. محاسبه Error، Bias-adjusted Z و Bands.
8. اجرای Detectorهای آزمایشی و ثبت Marker.
9. Update کردن Near پس از ثبت خطا.
10. به‌روزرسانی Reference فقط از پنجره تاریخی مجاز.
11. تولید Forecast و Lead.
12. ذخیره/نمایش Point Output و Diagnostics.

Replay و Live باید از همین منطق محاسباتی استفاده کنند؛ با ورودی و ترتیب یکسان، خروجی یکسان باشد.

## 13. نمایش (اولویت اصلی UI)

### نمودار اصلی

- Actual
- Near و باند Near
- Forecast و Forecast Band، با زمان هدف مشخص
- Markerهای Anomaly و Reason
- Reference به‌صورت خط نقطه‌چین؛ Band Reference با Toggle

### نمودارهای تشخیصی جدا

1. **Walk-Forward Z مستقل** (±8 فقط در نمایش)
2. Z Near با Thresholdهای D1/D2
3. Z Reference با Thresholdهای D3
4. Residual/درصد انحراف
5. فاصله (g_t=F_t-A_t)
6. Data Age و کیفیت نقاط

نام، Legend و Tooltip هر Z مستقل باشد. هر سه Z روی یک مفهوم یا Legend مشترک قرار نگیرند.

### Tooltip نمودار اصلی

حداقل Actual خام و Transform‌شده، Near، Reference، Expected، خطا، درصد اختلاف، Zهای مربوط، باندها، Age و وضعیت کیفیت.

### صفحه/پنل Validation

برای بازه انتخابی:

- Actual/Expected/Bands
- تعداد نقاط معتبر و حذف‌شده با علت
- MAE، MedAE، RMSE، WAPE و Bias
- Coverage باندها (50/80 یا سطوح تعریف‌شده)
- خطای Near و Reference جدا
- خطای هر ساعت/Slot برای تشخیص شکل روزانه
- نمودار Walk-Forward Z مستقل
- مقایسه با نسخه قبلی، در صورت وجود خروجی قبلی

اعداد بدون Sample Count و بازه زمانی نمایش داده نشوند. کیفیت پایین داده با هشدار واضح همراه باشد.

## 14. معیارهای بررسی نتیجه

هدف این فاز «اثبات خوب بودن مدل» نیست؛ با داده واقعی ببینیم مدل درست رفتار می‌کند یا نه.

### Baseline

- MAE/MedAE و WAPE Near و Reference
- Bias
- فاصله Near و Reference در حالت عادی
- Near چقدر سریع به تغییر طبیعی واکنش می‌دهد
- آیا Spike را سریع جذب می‌کند یا نه
- آیا Reference تغییر تازه را زود جذب می‌کند؟
- آیا Seasonal Shape نرم و بدون پله مصنوعی است؟
- باند در حالت عادی بیش از حد باز یا تنگ است؟

### Anomaly

- تشخیص Spike/Drop
- تشخیص تغییر سطح کوچک و بزرگ
- Detection Delay
- False Event در بازه عادی
- حساسیت به 1%، 2%، 3%، 5%
- رفتار روی تغییر طبیعی شبانه‌روزی
- تفاوت Traffic و Sessions

### Forecast

- MAE/MedAE به تفکیک افق
- Coverage و Width باند به تفکیک افق
- تعداد Forecastهای واقعاً آینده (Lead مثبت)
- عملکرد در Ageهای متفاوت

### Walk-Forward Z

- تطابق Timestamp و مقادیر با پیاده‌سازی قبلی
- Z خام در Tooltip با Z نمایشی Clip‌شده متفاوت و درست
- Gap/Warmup صفر نشوند
- Thresholdها از Calibration/config بیایند، نه hard-code UI

## 15. مراحل پیاده‌سازی آزمایشی (بدون توسعه کل نرم‌افزار)

**مرحله 1 — داده واقعی:** تأیید semantics، cadence/phase، Age، Gap و کیفیت دو Metric.

**مرحله 2 — خطوط:** Seasonal Base، Near و Reference را محاسبه و هم‌زمان روی Actual نمایش بده؛ در ابتدا فقط خطوط و Diagnostics تا بتوانیم بصری بررسی کنیم.

**مرحله 3 — Calibration:** Error، Bias، Sigma، Zهای Near/Reference، Walk-Forward Z و Bands را اضافه کن؛ خروجی هر فرمول قابل inspect باشد.

**مرحله 4 — Forecast:** Forecast و Band افق‌های 2 تا 20 دقیقه را اضافه و به‌صورت خط آینده نمایش بده.

**مرحله 5 — Detector:** D1 تا D4 و حداقل اثر خام را با Marker و جدول ساده اضافه کن؛ فعلاً Alarm/Core را تغییر نده.

**مرحله 6 — Replay/Validation:** سناریوهای Spike، Drop، Shift، Drift، Oscillation، تغییر روزانه، Gap و Stale را روی تاریخچه واقعی بررسی کن. نتیجه را با اعداد و نمودار نشان بده.

در هر مرحله یک خروجی قابل دیدن تحویل بده؛ اگر یک فرمول به نتیجه نمی‌رسد، قبل از رفتن به مرحله بعد اصلاح و بررسی شود.

## 16. خارج از محدوده فعلی

فعلاً انجام نده:

- معماری امنیتی/سازمانی کلان
- RBAC، Audit سازمانی، SLA و Escalation
- Event State Machine کامل
- API عمومی یا سرویس مستقل
- دیتابیس/Retention/Storage redesign
- مهاجرت Baseline فعلی یا تغییر Alarmهای عملیاتی
- Rebase خودکار
- افزودن کتابخانه‌های متعدد یا مدل‌های AI پیچیده
- بهینه‌سازی برای صدها/هزاران Metric
- طراحی Production/Deployment

اگر در آینده لازم شد، بعد از دیدن نتایج فرمول و نمایش، برای آن مرحله تصمیم می‌گیریم.

## 17. تعریف موفقیت Formula V4 در این فاز

ما زمانی این آزمایش را موفق می‌دانیم که:

1. Actual و Near/Reference روی داده زنده هم‌زمان و قابل فهم نمایش داده شوند.
2. Near نزدیک رفتار طبیعی باشد ولی Spike را فوراً جذب نکند.
3. Reference کندتر و پایدارتر از Near باشد.
4. Seasonal Base شکل طبیعی روز را حذف کند و پله/اعوجاج غیرمنطقی نسازد.
5. Error، Bias، Sigma، Z و Bands قابل بررسی و با محاسبات قابل بازتولید باشند.
6. Walk-Forward Z قبلی حفظ و از نظر عددی بررسی شود.
7. Forecast فقط وقتی معتبر است نمایش داده شود که واقعاً آینده و دارای داده کافی باشد.
8. Detectorها تغییر مهم را روی گراف نشان دهند؛ با False Marker زیاد.
9. خروجی Replay و Live با ترتیب داده یکسان برابر باشد.
10. بتوانیم از نمودار و اعداد تصمیم بگیریم فرمول مناسب است یا باید تغییر کند.

**اصل نهایی: ساده، قابل مشاهده، قابل مقایسه و قابل اصلاح. اول نتیجه فرمول را ببینیم؛ بعد اگر جواب داد سراغ معماری و کلان‌سازی می‌رویم.**
