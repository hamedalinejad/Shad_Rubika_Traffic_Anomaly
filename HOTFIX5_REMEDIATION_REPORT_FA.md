# گزارش اصلاحات HOTFIX5 — سرعت Baseline، هم‌ترازی Live و صحت باندها

**پایه:** `Shad_Rubika_Traffic_Anomaly32-5_HOTFIX4_REMEDIATED_V3_1_BUILD_FIX`  
**نسخه الگوریتم پس از اصلاح:** Formula V4 / `4.3.8`  
**دامنه:** Shad Traffic و Shad Sessions  
**رویکرد:** اصلاح محدود، حفظ معماری، عدم تغییر داده خام و عدم افزودن قابلیت غیرضروری.

---

## ۱. مهم‌ترین کشف: خطای واقعی در کلید کالیبراسیون روز هفته

در `src/baseline_v3_model.py` متغیر روز هفته با نوع `int8` ساخته می‌شد و سپس این محاسبه انجام می‌شد:

```python
primary_bucket = weekday * 48 + half_hour_bin
```

ضرب `weekday` در ۴۸ پیش از تبدیل نوع، برای روزهای هفته ۳ تا ۶ می‌توانست در محدوده `int8` سرریز کند. در نتیجه بعضی ترکیب‌های متفاوت «روز هفته + نیم‌ساعت» به یک کلید یکسان تبدیل می‌شدند.

پیامد فنی:

- نمونه‌های دو روز متفاوت ممکن بود وارد یک Primary Calibration Pool شوند.
- تعداد نمونه‌های Primary برای بعضی بازه‌ها اشتباه محاسبه می‌شد.
- Quantileهای کالیبراسیون و در نتیجه پهنای باندهای ۵۰/۸۰/۹۵ درصد می‌توانستند نادرست باشند.
- مسیر Full Build و مسیر Incremental که کلید را با نوع بزرگ‌تر می‌ساخت، در بعضی نقاط خروجی یکسانی نداشتند.

**اصلاح حداقلی:** تبدیل روز هفته به `int16` قبل از ضرب:

```python
primary_bucket = weekday.astype(np.int16) * 48 + half_hour_bin
```

هیچ پارامتر آماری یا فرمول دیگری برای پنهان‌کردن خروج از باند تغییر نکرده است.

### آزمون بازگشت این باگ

یک آزمون اختصاصی اضافه شد که ترکیب زمانی مستعد برخورد کلید را می‌سازد و تعداد نمونه‌های Primary گزارش‌شده توسط مدل را با شمارش مستقل همان روز/نیم‌ساعت مقایسه می‌کند.

نتیجه: **PASS**.

همچنین آزمون ۱۸ نقطه Append اضافه شد تا این فیلدها بین Incremental و Full Build برابر باشند:

- `calibration_primary_count`
- `calibration_secondary_count`
- `calibration_sample_count`
- `calibration_q025` و `calibration_q975`
- `band_volatility_multiplier`
- `lower_95` و `upper_95`
- `s95`

نتیجه: **PASS؛ اختلاف عددی در محدوده تلورانس آزمون صفر بود.**

---

## ۲. چرا ممکن بود Live از باندها خارج دیده شود؟

سه مسئله مستقل وجود داشت که باید از هم تفکیک شوند:

1. **اشکال کالیبراسیون:** سرریز کلید روز هفته می‌توانست نمونه‌های روزهای مختلف را مخلوط کند. این باگ اصلاح شد.
2. **ناهم‌ترازی زمانی نمایش:** نقطه Observed با Timestamp خام رسم می‌شد، درحالی‌که Formula V4 روی Slot استاندارد دو دقیقه‌ای قرار داشت. اکنون Observed نیز با همان Canonical Slot رسم می‌شود.
3. **انحراف واقعی شبکه یا پوشش ناکافی:** اگر پس از اصلاح و Build مجدد، مقدار واقعی هنوز خارج باند باشد، نباید Expected را به Observed بچسبانیم یا باند را کورکورانه بزرگ کنیم. ابتدا باید پوشش تجربی ۹۵٪ و نوع تغییر واقعی روی داده عملیاتی اندازه‌گیری شود.

بنابراین این نسخه دو خطای فنی اول را اصلاح می‌کند، اما **داخل باند بودن همه نقاط Live را تضمین مصنوعی نمی‌کند**؛ چنین تضمینی می‌تواند رخداد واقعی شبکه را پنهان کند.

---

## ۳. سریع‌تر شدن آماده‌سازی و نمایش Baseline

### ۳.۱ Checkpoint با آرایه‌های فشرده و امن

در نبود PyArrow، Checkpoint قبلاً به‌صورت JSON فشرده ذخیره می‌شد. بازسازی DataFrame از JSON حجیم هزینه CPU و حافظه زیادی داشت.

اکنون مسیر جایگزین با فرمت Typed NumPy Arrays + zlib انجام می‌شود:

- هیچ `pickle`ای استفاده نمی‌شود.
- داده‌های عددی، Boolean و رشته‌ای با نوع مشخص ذخیره می‌شوند.
- فرمت قدیمی JSON همچنان برای خواندن Checkpointهای قدیمی پشتیبانی می‌شود.
- در صورت خرابی یا ناسازگاری، Checkpoint فقط Cache Miss محسوب می‌شود و مسیر معتبر بازسازی از Collector V4 باقی می‌ماند.

### ۳.۲ Append سریع‌تر

در `src/formula_v4_incremental.py`:

- فقط ستون‌هایی که واقعاً برای ادامه محاسبه لازم‌اند به حافظه Python منتقل می‌شوند.
- کپی و مرتب‌سازی غیرضروری کل DataFrame تاریخچه حذف شده است.
- محاسبات آماری، ترتیب زمانی و فرمول‌ها تغییر نکرده‌اند.

### ۳.۳ Fast Append با کنترل سخت‌گیرانه Revision

در Live Engine:

- خلاصه تعداد Raw Pointها و Revisionهای Hot/Cold بررسی می‌شود.
- فقط وقتی افزایش Revision دقیقاً با تعداد Raw Rowهای جدید برابر باشد و تغییر تاریخی/Conflict وجود نداشته باشد، Tail جدید پردازش می‌شود.
- داده‌های جدید از Slot بعد از آخرین Checkpoint خوانده می‌شوند.
- اگر حذف، اصلاح تاریخی، Conflict، اختلاف Hot/Cold، تغییر تعداد نامعتبر یا ابهام در Revision دیده شود، Fast Path رد می‌شود و مسیر کامل و معتبر قبلی اجرا خواهد شد.
- برای بازه تاریخی که انتهای آن Live نیست، Fast Append جاری استفاده نمی‌شود.

این بهینه‌سازی قرار نیست صحت را فدای سرعت کند؛ هرجا اثبات Append-only ممکن نباشد، Full Replay حفظ شده است.

### ۳.۴ استفاده از Baseline Artifact برای آماده‌سازی Live

پس از ساخت Baseline، Live Engine می‌تواند از Artifact معتبر همان Build به‌عنوان Checkpoint اولیه استفاده کند. در نتیجه نباید دوباره همان ۱۰۰ روز را از ابتدا محاسبه کند.

شرایط پذیرش Artifact همچنان سخت‌گیرانه است: Hash فایل، Series ID، Formula Config Hash، Algorithm Revision، Artifact Schema، Source Data Version، پوشش تاریخچه و برابری Prefix داده خام بررسی می‌شوند.

هر ابهامی باعث رد Artifact و برگشت به Full Build می‌شود.

---

## ۴. کاهش زمان Replay پروفایل‌ها

در ارزیابی پروفایل، برای خروجی Quantile فقط بازه‌ای محاسبه می‌شود که برای Selection/Holdout و سناریوی مورد آزمون لازم است؛ اما تاریخچه علّی از ابتدای ورودی همچنان پردازش می‌شود.

- Candidate Profile: Quantile output از `selection_start - calibration_fallback_days`.
- سناریوی Anomaly: Quantile output از `event_start - calibration_fallback_days`.
- سناریوهای Data Quality: Quantile output از قبل از شروع همان رخداد.

این کار داده تاریخی لازم برای Seasonal Base، Level و Calibration History را حذف نمی‌کند؛ فقط تولید خروجی Quantile برای بخش‌هایی که در ارزیابی استفاده نمی‌شوند کنار گذاشته می‌شود.

### آزمون برابری

روی داده مصنوعی ۳۰روزه، خروجی Full و Deferred در بازه ارزیابی مقایسه شد. موارد زیر کاملاً برابر بودند:

- Expected، Base و Level
- Quantileهای ۲٫۵ و ۹۷٫۵ درصد
- ضریب Local Volatility
- باندهای ۵۰، ۸۰ و ۹۵ درصد
- S95، Coverage و Confidence
- وضعیت READY

نتیجه: **PASS؛ Max Difference برای تمام فیلدهای بررسی‌شده صفر بود.**

برای جلوگیری از انباشته‌شدن آرایه‌های بزرگ در Replay طولانی، پس از هر سناریو Garbage Collection اجرا و پس از پایان بررسی پروفایل‌های رقیب، DataFrameهای پروفایل‌های انتخاب‌نشده آزاد می‌شوند.

---

## ۵. هم‌ترازی زمانی نمودار

در `FormulaV3AnalysisChart.tsx`، Observed قبلاً با Timestamp خام منبع رسم می‌شد، ولی Base/Expected/Bands روی Slot استاندارد دو دقیقه‌ای بودند.

اکنون Timestamp رسم Observed نیز با `canonicalGridSlot()` ساخته می‌شود. مقدار واقعی تغییر نمی‌کند؛ فقط مختصات زمانی آن با مدل یکسان می‌شود.

همچنین اصلاح TypeScript قبلی برای `GapAwareLinePoint` حفظ شده است؛ Gapهای نمودار حذف یا به مقدار صفر تبدیل نمی‌شوند.

---

## ۶. نسخه الگوریتم و بی‌اعتبارسازی خروجی‌های قدیمی

به‌دلیل اصلاح واقعی در محاسبه Calibration Bucket:

- `ALGORITHM_REVISION`: از `4.3.7` به `4.3.8`.
- `CACHE_MODEL_REVISION`: از `27` به `28`.

این تغییر باعث می‌شود Baseline Artifact و Live Checkpoint ساخته‌شده با کلید روز هفته معیوب، دوباره به‌عنوان خروجی معتبر استفاده نشوند.

**اقدام لازم:** پس از نصب این نسخه، Baseline را یک‌بار دیگر از همان تاریخچه موجود بسازید.

**مهم:** دیتابیس‌های Raw، Hot و Cold را حذف نکنید و تاریخچه را دوباره دانلود نکنید. Cache/Artifact قدیمی به‌صورت نسخه‌ای رد می‌شود؛ داده خام دست‌نخورده می‌ماند.

---

## ۷. مواردی که عمداً تغییر نکردند

- Item IDهای شاد Traffic و Sessions.
- Queryهای Grafana و Cadence دو دقیقه‌ای.
- ساختار Raw SQLite و Hot/Cold.
- پنجره شش‌هفته‌ای Seasonal Reference.
- MAD و ضریب 1.4826.
- منطق Adaptive Level و محدودیت نرخ تغییر آن.
- روش Empirical Quantile برای باندها.
- جداسازی Shadow از Core Active Baseline.
- منطق Alarm/Incident؛ در این مرحله توسعه داده نشده است.

هیچ ضریب پهن‌کردن مصنوعی باند، جابه‌جایی Expected به سمت Observed یا Zero-fill اضافه نشده است.

---

## ۸. آزمون‌های اجراشده

| آزمون | نتیجه |
|---|---|
| Baseline V4 Source | ۱۰ تست موفق |
| Formula V4 Build Pipeline | ۴ تست موفق |
| Artifact Schema / Background API / Shadow Status | ۸ تست موفق |
| Checkpoint persistence / invalidation / corruption / append rules | ۶ تست موفق |
| Primary weekday bucket overflow regression | موفق |
| ۱۸-point Incremental vs Full Calibration/Bands | موفق |
| Incremental Local Volatility vs Full Rebuild | موفق |
| Persistent regime remains visible | موفق |
| Append-only vs Full Walk-forward | موفق |
| Synthetic Data Quality: flatline, 5h gap, stale feed, duplicate timestamp, 60s shift | موفق |
| Deferred Quantile vs Full Output on selected window | برابر کامل |

### محدودیت تأیید

این آزمون‌ها روی سورس و داده مصنوعی/آزمون اجرا شده‌اند. دیتابیس عملیاتی ۱۰۰روزه و Grafana مقصد در این محیط در دسترس نبودند؛ بنابراین پوشش واقعی باند ۹۵٪، زمان نهایی روی سرور و رفتار Stop/Restart عملیاتی هنوز باید در مقصد تأیید شوند.

Build کامل Vite نیز در این محیط انجام نشده است؛ چون `node_modules` موجود نیست. پس از دریافت بسته، `npm run build` باید روی محیط توسعه شما اجرا شود.

---

## ۹. روش نصب و راه‌اندازی امن

1. از پوشه پروژه نسخه پشتیبان بگیرید؛ به‌خصوص `data/graphs` و `data/baseline`.
2. سورس نسخه جدید را جایگزین کنید.
3. در `web-dashboard` اجرا کنید:

```powershell
npm ci
npm run build
```

4. همه پنجره‌ها/پردازش‌های نسخه قبلی Collector و Dashboard را کامل Stop کنید.
5. سرویس‌ها را با روش معمول پروژه اجرا کنید.
6. Baseline را یک‌بار از تاریخچه موجود Rebuild کنید؛ Raw Data را دوباره دانلود نکنید.
7. پس از آماده‌شدن Baseline، داشبورد را باز کنید و وضعیت Live، Base، Expected و Bands را بررسی کنید.

اگر پس از پایان Build و آماده‌سازی Checkpoint هنوز `MODEL CALCULATING RUNNING` برای مدت غیرعادی باقی ماند، باید وضعیت `formula_v4_live_preparation` و لاگ همان اجرا بررسی شود؛ نیازی به پاک‌کردن دیتابیس یا شروع دانلود از صفر نیست.
