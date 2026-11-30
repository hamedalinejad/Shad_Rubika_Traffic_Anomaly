# Formula V4 — محاسبات Baseline، تشخیص و نمایش

**نسخه:** 1.2 آزمایشی | **تاریخ:** 2026-11-30  
**Metricهای شروع:** SHAD_RUBIKA_TRAFFIC و SHAD_RUBIKA_SESSIONS  
**هدف:** روی داده Live و Replay بفهمیم فرمول‌ها چه خروجی می‌دهند و آیا Baseline و نمایش به چیزی که می‌خواهیم نزدیک است.

> تمرکز فعلی فقط روی فرمول، محاسبات، نمودار و Diagnostics است. امنیت/معماری سازمانی، API، ذخیره‌سازی کلان، Role/Audit، SLA، Deployment و Event Lifecycle کامل فعلاً خارج از محدوده‌اند. Baseline و Alarm فعلی نباید تغییر کنند.

## 1) خروجی بصری موردنیاز

نمودار اصلی هر Metric:
- Actual
- Near و Band آن
- Reference (خط نقطه‌چین؛ Band با Toggle)
- Forecast و Band کوتاه‌مدت، فقط اگر معتبر و واقعاً آینده باشد
- Anomaly Marker و Reason

نمودارهای تشخیصی مستقل:
- Walk-Forward Z (قابلیت قبلی حفظ شود)
- Z Near (D1/D2)
- Z Reference (D3)
- Residual/درصد انحراف، فاصله Near-Reference، Data Age و کیفیت

Tooltip باید مقدار خام/Transform، Expected، Near، Reference، Error، درصد اختلاف، Z خام، Bands، Age و کیفیت را نشان دهد. Zهای مختلف Legend/Tooltip مستقل دارند.

## 2) داده، زمان و کیفیت

فیلدهای پایه: شناسه سری، Source Timestamp، Receive Timestamp، مقدار خام، Unit/Semantics و Quality.

Age = ReceiveTime - SourceTime

Cadence شروع حدود 120s و Phase حدود 60s است؛ با Timestamp واقعی تأیید شود. Timestamp اصلی حفظ شود، نقطه مصنوعی ساخته نشود و داده گمشده interpolate نشود. فقط منحنی Seasonal مدل‌شده می‌تواند بین Slotهای خودش interpolate شود.

Gap، Stale، Duplicate، Off-grid، Invalid، Collector Error و Counter Reset از افت واقعی Metric جدا باشند. نقطه نامعتبر وارد محاسبه نشود و روی نمودار Gap/علامت کیفیت داشته باشد.

## 3) تبدیل Metric

Semantics واقعی Item (Gauge یا Counter)، Unit و preprocessing تأیید شود؛ از نوع دیتابیس به‌تنهایی حدس نزنیم.

Gauge غیرمنفی:
y = log1p(x) = ln(1+x)

Counter:
delta = C[t] - C[t-1]  (در دامنه Integer)
rate = delta / elapsed_seconds

Counter Reset/کاهش نامعتبر، Rate منفی تلقی نشود. مقدار خام، semantic (Gauge یا Rate)، Transform‌شده و Transform Version جدا نگهداری شوند. تا semantics تأیید نشده Transform نهایی فعال نشود.

## 4) Seasonal Base

Residual = y - B(t)

B(t) شکل طبیعی درون‌روزی را در Timestamp واقعی حذف می‌کند. تنظیم شروع:
- Timezone: Asia/Tehran
- تاریخچه حداکثر 6 هفته، فقط قبل از Target
- روز جاری و آینده در مرجع Seasonal نباشند
- Slotهای معتبر هر روز جدا خلاصه شوند و Coverage روز ثبت شود
- سطح روز از شکل روز جدا شود؛ شکل مشترک با Median مقاوم/Median Polish ساخته شود
- وزن روز تابع تازگی و کیفیت باشد؛ روز پرت شکل را کنترل نکند

تاریخچه ناکافی => Warmup/Degraded، نه READY ساختگی.

## 5) Near (خط کوتاه‌حافظه)

Expected_Near[t] = B(t) + F[t-1]

Update پس از محاسبه Error/Detector:

alpha = 1 - exp(-elapsed/tau)
u = clip(residual[t]-F[t-1], -c*sigma_near, +c*sigma_near)
F[t] = F[t-1] + alpha*u

پارامترهای شروع: tau=6 دقیقه، c=2.5، cadence=120s، Warmup از Median مقاوم Residual معتبر. در 120 ثانیه alpha≈0.2835.

State قبل از Target برای Expected استفاده شود؛ Update بعد از Error. Clip فقط روی Update. Gap/Stale/Invalid/Reset در Update وارد نشود. Near به‌دلیل هشدار آماری Freeze نشود. F_before و F_after قابل inspect باشند.

## 6) Reference (خط تاریخی کند)

Expected_Reference[t] = B(t) + A[t]

پنجره شروع: [t-26h, t-2h] (24 ساعت مؤثر، با 2 ساعت فاصله از انتها).

A[t] = WeightedMedian(residual در پنجره فوق، فقط نقاط معتبر)

وزن‌ها بر اساس تازگی/کیفیت؛ حداقل Coverage، تعداد نمونه و Gap مجاز با داده واقعی تعیین شوند. Target جاری/آینده، Invalid و Collector Fault وارد نشوند. Reference Degraded در پوشش ناکافی. Rebase خودکار نداشته باشیم.

## 7) Error، Bias، Sigma، Z و Calibration

error_near = y - Expected_Near
error_reference = y - Expected_Reference

Expected یک‌قدم قبل از مشاهده Target تولید شود (causal).

Bias: mu = median(error)

MAD = median(abs(error - median(error)))
sigma_MAD = 1.4826 * MAD

Z_near = (error_near - mu_near)/sigma_near
Z_reference = (error_reference - mu_reference)/sigma_reference

Near و Reference Calibration مستقل دارند. Sigma یا Sample ناکافی => Z=null (نه صفر/Infinity) و Calibration Insufficient.

Calibration شروع: 14 روز خطاهای one-step بالغ‌شده؛ فقط Targetهایی که تا cutoff رسیده‌اند. تعداد نمونه، Bias، Sigma خام/نهایی، Coverage و وضعیت نمایش داده شود. پرت خودکار حذف نشود. Shrinkage فقط اگر بررسی داده نشان داد لازم است، ساده و قابل مقایسه اضافه شود.

## 8) Bands

Bands از خطاهای causal و برای Near/Reference جدا ساخته شوند. سطوح نمایشی: Inner (توصیفی)، Warning و Critical. Quantile بالا و پایین مستقل برای Band نامتقارن. نمایش: Bounds، Coverage، Tail/Sample Count، Width، Sigma و Calibration Status. Inner Alarm نیست؛ اتصال به Alarm اصلی ممنوع در این مرحله.

Sigma Floor بی‌دلیل بزرگ نشود؛ Floor value، Hit Count و Hit Ratio نشان داده شود.

## 9) Walk-Forward Z (قابلیت قبلی)

این شاخص مستقل حفظ شود و با Z Near/Reference ادغام نشود. Expected و Calibration هر Target فقط از گذشته باشند. نمودار Z حول صفر با Thresholdهای افقی.

Clip صرفاً نمایشی به [-8,+8]؛ Z خام Clip نشود و Tooltip/API مقدار کامل را داشته باشند. Warmup/Gaps/Stale/Calibration نامعتبر Null/Gap باشند، نه صفر.

Tooltip: Actual، Expected، Error، Bias، Sigma، Z خام، Calibration Version و Age. فرمول قبلی از کد واقعی ردیابی شود؛ اگر Fixture/فرمول دقیق نیست، حدس نزنیم. خروجی قدیم و V4 روی Timestamp یکسان مقایسه شود. نام فیلد walk_forward_z.

## 10) Forecast کوتاه‌مدت

g[t] = F[t] - A[t]
Forecast[t+h] = B(t+h) + A[t] + phi[h]*g[t]

افق شروع: 1 تا 10 گام (2 تا 20 دقیقه). phi با داده causal تخمین زده شود؛ Target پس از رسیدن وارد Calibration شود. Error و Band هر افق مستقل. از sqrt(h) برای باند استفاده نکنیم. Age و Lead واقعی؛ Lead مثبت شرط نمایش به‌عنوان آینده. Warmup/Stale/Gap/Calibration ناکافی => Forecast null/degraded با علت.

## 11) Detectorهای آزمایشی (بدون Event Engine)

فعلاً Marker و جدول ساده؛ SLA، ACK، Escalation، Event State Machine کامل لازم نیست.

- D1 Spike/Drop: Z Near، Threshold بالا/پایین مستقل، حداقل اثر خام؛ یک نقطه شدید می‌تواند trigger باشد.
- D2 Persistent: 2 از 3 نمونه معتبر هم‌جهت بیرون Threshold؛ Missing/Stale Normal حساب نشود.
- D3 Level Shift/Drift: Z Reference؛ شروع 8 از 10 نمونه معتبر هم‌جهت. Gap در شمارش نباشد. Shiftهای 1/2/3/5% در Replay سنجیده شوند.
- D4 Oscillation: Residual؛ در 6 اختلاف، حداقل 3 اختلاف بزرگ و 2 تغییر جهت؛ یک Spike/برگشت کافی نیست.

حداقل اثر خام:
abs(Actual-ExpectedRaw) >= max(absolute_min, relative_min*abs(ExpectedRaw))

absolute_min و relative_min برای Traffic و Sessions جدا و در Diagnostics نمایش داده شوند. Severity ساده و Reason Code کافی.

## 12) ترتیب محاسبه

1. Raw و Source/Receive Time
2. Age و Quality/Ordering
3. Semantics و Transform
4. Seasonal Base
5. State/Calibration قبل از Target
6. Expected Near/Reference
7. Error، Z و Bands
8. Detector/Marker
9. Update Near پس از Error
10. Reference از پنجره مجاز
11. Forecast و Lead
12. Output/Diagnostics

Replay و Live یک منطق مشترک داشته باشند؛ ورودی و ترتیب یکسان => خروجی یکسان.

## 13) Validation و معیارهای بررسی

برای بازه انتخابی نشان بده:
- Actual/Expected/Bands و Walk-Forward Z
- تعداد Valid/Rejected و علت
- MAE، MedAE، RMSE، WAPE، Bias
- Band Coverage و Width، Sample Count
- Error Near/Reference جدا و به تفکیک ساعت/Slot
- مقایسه نسخه قبلی در صورت وجود

بررسی Baseline: خطا، Bias، فاصله Near/Reference در حالت عادی، واکنش Near به تغییر طبیعی، جذب Spike، سرعت Reference، Seasonal Shape (پله مصنوعی؟)، Band بیش‌ازحد باز/تنگ.

بررسی Anomaly: Spike/Drop/Shift، Detection Delay، False Marker، حساسیت Shiftهای 1/2/3/5%، رفتار در الگوی روزانه، تفاوت Traffic/Sessions.

بررسی Forecast: خطا و Coverage به تفکیک افق، Lead مثبت، عملکرد در Ageهای مختلف.

Walk-Forward Z: تطابق عددی/زمانی با نسخه قبلی، مقدار خام و Clip نمایشی جدا، Gap/Warmup صفر نشود، Threshold از Config/Calibration نه Hard-code UI.

## 14) اجرای مرحله‌ای آزمایش

1. تأیید Semantics، cadence/phase، Age و کیفیت داده دو Metric.
2. رسم Seasonal Base، Actual، Near و Reference؛ اول فقط خطوط و Diagnostics.
3. افزودن Error/Bias/Sigma، Z Near/Reference، Walk-Forward Z و Bands؛ فرمول‌ها قابل inspect.
4. افزودن Forecast افق 2–20 دقیقه و Band.
5. افزودن D1-D4 و حداقل اثر خام به‌صورت Marker/جدول؛ Alarm/Core را دست نزن.
6. Replay روی Spike، Drop، Shift، Drift، Oscillation، تغییر روزانه، Gap و Stale؛ گزارش عددی/نموداری.

در هر مرحله خروجی قابل مشاهده تحویل بده. اگر فرمول جواب نمی‌دهد، قبل از ادامه اصلاح/ارزیابی کن.

## 15) خارج از محدوده فعلی

امنیت و معماری کلان، RBAC/Audit سازمانی، SLA/Escalation، Event Lifecycle کامل، API عمومی، Storage/Retention redesign، تغییر Baseline/Alarm فعلی، Rebase خودکار، کتابخانه‌های متعدد/AI پیچیده، مقیاس صدها Metric و طراحی Production/Deployment. بعد از دیدن نتیجه فرمول درباره این موارد تصمیم می‌گیریم.

## 16) تعریف موفقیت

1. Actual و Near/Reference روی Live هم‌زمان و قابل فهم.
2. Near رفتار طبیعی را دنبال کند اما Spike را فوری جذب نکند.
3. Reference کندتر و پایدارتر باشد.
4. Seasonal Base شکل طبیعی روز را حذف کند بدون اعوجاج.
5. Error/Bias/Sigma/Z/Bands قابل inspect و بازتولید.
6. Walk-Forward Z حفظ و عددی بررسی شده باشد.
7. Forecast فقط وقتی آینده واقعی و داده کافی دارد نمایش داده شود.
8. Detector تغییر مهم را نشان دهد با False Marker کم.
9. Replay و Live با ورودی/ترتیب یکسان خروجی برابر.
10. نمودار/عدد برای تصمیم مناسب بودن فرمول کافی باشد.

**اصل: ساده، قابل مشاهده، قابل مقایسه و قابل اصلاح. اول نتیجه فرمول را ببینیم؛ بعد اگر جواب داد سراغ کلان‌سازی می‌رویم.**
