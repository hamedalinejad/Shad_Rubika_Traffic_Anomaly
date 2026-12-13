# راهنمای فنی عملکرد Collector V4، ساخت و به‌روزرسانی Baseline و داشبورد Shad/Rubika

نسخه مستند: HOTFIX4 Remediated V4 / Formula V4 Algorithm 4.3.8  
تاریخ: ۱۳ دسامبر ۲۰۲۶  
دامنه: Shad Traffic و Shad Sessions

---

## یادداشت اصلاحات HOTFIX5 — صحت Calibration و سرعت Live

در نسخه Formula V4 `4.3.8`، محاسبه کلید Primary Calibration با تبدیل روز هفته به `int16` قبل از ضرب اصلاح شده است. در نسخه قبلی، ضرب آرایه `int8` در ۴۸ می‌توانست روزهای مختلف را در یک Bucket ادغام کند. این خطا مستقیماً روی تعداد نمونه‌های کالیبراسیون و Quantileهای باند اثر می‌گذاشت.

پس از نصب این نسخه، Baseline باید یک‌بار از تاریخچه موجود دوباره ساخته شود؛ Artifactهای قدیمی با Revision `4.3.7` و Live Checkpointهای قدیمی دیگر معتبر تلقی نمی‌شوند. هیچ نیازی به حذف یا دانلود مجدد Raw SQLite نیست.

برای سرعت، Checkpoint در نبود Arrow با Typed NumPy Arrays + zlib ذخیره می‌شود، Append فقط State لازم را می‌خواند، و در صورت اثبات Append-only بودن Revision فقط Tail پردازش می‌شود. در صورت هرگونه ابهام، Full Replay معتبر قبلی اجرا خواهد شد.

در داشبورد نیز Observed و Formula V4 اکنون از Timestamp یکسانِ Canonical دو دقیقه‌ای استفاده می‌کنند. این اصلاح فقط هم‌ترازی محور زمان است و مقدار Observed یا باندها را دستکاری نمی‌کند.

جزئیات باگ، آزمون‌ها و روش نصب در `HOTFIX5_REMEDIATION_REPORT_FA.md` آمده است.

---

## ۱. معماری کلی سیستم

مسیر اصلی داده در این پروژه:

```text
Grafana
  │  Query با Item ID مشخص
  ▼
Collector V4
  │  دریافت، اعتبارسنجی Timestamp/Value، Retry و Recovery
  ▼
Hot SQLite  ◄────►  Cold SQLite
  │                     │
  └──────────┬──────────┘
             │  Snapshot + Source Revision
             ▼
      Formula V4 Shadow
             │
             ├── Seasonal Base
             ├── Adaptive Level
             ├── Adaptive Expected
             ├── Empirical Bands (50/80/95)
             └── S95 / diagnostics
             │
             ▼
       Dashboard API
             │
             ▼
       NOC Dashboard
       ├── Shad Sessions
       └── Shad Traffic
```

دو مسیر Baseline در مخزن از هم جدا هستند:

1. **Core Active Baseline:** مسیر قدیمی و سازگار با Core.
2. **Formula V4 Shadow:** مدل جدیدتر برای محاسبه و نمایش زمان‌محور؛ این مسیر در این نسخه جایگزین Core Active نمی‌شود.

بنابراین مشاهده Formula V4 در داشبورد به معنی انتشار یا فعال‌شدن آن به‌عنوان Core Active Baseline نیست.

## ۲. مشخصات دو سیگنال

| مشخصه | Traffic | Sessions |
|---|---:|---:|
| Series ID | `SHAD_RUBIKA_TRAFFIC` | `SHAD_RUBIKA_SESSIONS` |
| Grafana Item ID | `771910` | `771818` |
| Alias | `Shad-Traffic` | `Shad-Sessions` |
| واحد | `bps` | `count` |
| Transform | `none` | `none` |
| فاصله نمونه‌برداری مورد انتظار | ۱۲۰ ثانیه | ۱۲۰ ثانیه |

داده خام در Collector با مقدار و Timestamp اصلی ذخیره می‌شود. Slot دو دقیقه‌ای برای ممیزی پوشش، تطبیق زمانی و محاسبات مدل استفاده می‌شود؛ Timestamp خام در SQLite به‌خاطر Slot تغییر داده نمی‌شود.

### Slot زمانی

فاز زمانی پروژه هر ۱۲۰ ثانیه است و نقاط مرجع روی ثانیه ۰۰ دقیقه‌های فرد قرار می‌گیرند:

```text
00:01:00
00:03:00
00:05:00
00:07:00
...
```

Timestamp واقعی ممکن است چند ثانیه جلوتر یا عقب‌تر برسد. برای مدل، هر مشاهده به نزدیک‌ترین Slot canonical با فاز ۶۰ ثانیه نگاشت می‌شود. اگر چند Observation در یک Slot قرار بگیرند، در مسیر مدل آخرین Observation آن Slot ملاک است.

## ۳. تنظیمات دریافت و ذخیره‌سازی

تنظیمات اصلی از `collector_v4/registry.json` خوانده می‌شوند:

| پارامتر | مقدار | معنی |
|---|---:|---|
| `initial_history_days` | ۱۰۰ روز | تاریخچه اولیه موردنیاز |
| `hot_days` | ۱۰۰ روز | پنجره Hot |
| `chunk_days` | ۵ روز | اندازه معمول Chunk تاریخی |
| `collection_interval_seconds` | ۱۲۰ ثانیه | فاصله چرخه دریافت |
| `incremental_overlap_seconds` | ۹۰۰ ثانیه | هم‌پوشانی ۱۵ دقیقه‌ای برای دریافت انتهای سری |
| `max_recovery_chunks_per_cycle` | ۲ | حداکثر Chunk تاریخی برای تلاش Recovery در هر چرخه و هر Graph |
| `max_concurrent_grafana_requests` | ۴ | سقف درخواست هم‌زمان مشترک |
| `max_concurrent_graphs` | ۴ | سقف تنظیم‌شده Graph Worker؛ با دو Graph فعلی، دو Worker فعال می‌شوند |
| `chunk_retries` | ۳ | Retry داخلی درخواست Chunk |
| `max_source_lag_seconds` | ۱۸۰۰ ثانیه | حد تأخیر منبع در کنترل پذیرش داده |
| `future_timestamp_tolerance_seconds` | ۱۲۰ ثانیه | تحمل Timestamp آینده |
| `minimum_initial_history_coverage_ratio` | ۰٫۹۸ | حداقل پوشش تاریخچه اولیه |

### ۳.۱ Initial Backfill

در اولین اجرا:

1. محدوده ۱۰۰ روزه از زمان شروع محاسبه می‌شود.
2. محدوده به Chunkهای پنج‌روزه تقسیم می‌شود.
3. Chunkها از Grafana دریافت می‌شوند.
4. نقاط استخراج و اعتبارسنجی می‌شوند.
5. تعداد Slotهای مورد انتظار، Slotهای دریافت‌شده، Missing و Off-grid محاسبه می‌شود.
6. وضعیت هر Chunk در `collection_chunks` ثبت می‌شود.
7. وضعیت کلی Initial Backfill فقط پس از تکمیل شرایط لازم موفق تلقی می‌شود.

حداقل پوشش ذخیره‌سازی اولیه ۹۸٪ است. این معیار، کامل‌بودن دریافت تاریخچه را می‌سنجد؛ با پوشش آماری باند ۹۵٪ Baseline یکی نیست.

### ۳.۲ Live Collection

پس از Initial Backfill، در هر چرخه:

1. آخرین Timestamp ذخیره‌شده خوانده می‌شود.
2. بازه جاری با ۱۵ دقیقه هم‌پوشانی ساخته می‌شود.
3. نقاط جدید و اصلاحات احتمالی انتهای سری از Grafana دریافت می‌شوند.
4. داده تکراری یا Conflict کنترل می‌شود.
5. Revision دیتابیس به‌روز می‌شود.
6. Metadata و آخرین Timestamp ذخیره می‌شوند.

هم‌پوشانی ۱۵ دقیقه‌ای عمدی است؛ به‌خاطر تأخیر منبع و اصلاح احتمالی نقاط انتهایی. تکرار دریافت به معنی تکرار داده ذخیره‌شده نیست؛ Insert/Conflict در Storage کنترل می‌شود.

### ۳.۳ Recovery و اولویت Live

اگر Chunk تاریخی ناقص یا ناموفق باشد، در صف Recovery قرار می‌گیرد.

در V2:
- بازه جاری پیش از بازه‌های تاریخی ارسال می‌شود.
- ظرفیت درخواست تاریخی محدود است تا Recovery تمام ظرفیت Grafana را اشغال نکند.
- با تنظیم پیش‌فرض چهار درخواست کلی و دو Graph هم‌زمان، دو ظرفیت برای درخواست جاری رزرو می‌شود.
- در Initial Backfill، چون کل درخواست‌ها تاریخچه اولیه‌اند، این رزرو اعمال نمی‌شود تا Backfill بی‌دلیل کند نشود.

### ۳.۴ Retry و خطای دائمی

- درخواست‌های قابل Retry تا سقف تنظیم‌شده تلاش می‌شوند.
- Chunkهای دائماً ناموفق یا مسدودشده از صف خودکار خارج می‌شوند تا هر دو دقیقه بی‌نهایت تکرار نشوند.
- با این حال، چنین Chunkهایی همچنان در وضعیت تاریخچه ناقص باقی می‌مانند؛ Baseline نباید آن‌ها را موفق فرض کند.
- پس از اصلاح علت خطا، Retry دستی با دستور زیر انجام می‌شود:

```bat
python run_collector_v4.py --retry-exhausted --graph shad_rubika_traffic
```

برای Sessions:

```bat
python run_collector_v4.py --retry-exhausted --graph shad_rubika_sessions
```

### ۳.۵ Hot و Cold SQLite

Hot و Cold دو بخش از یک تاریخچه منطقی هستند:
- داده‌های داخل پنجره Hot در دیتابیس Hot قرار می‌گیرند.
- داده‌های قدیمی‌تر طبق سیاست نگهداری به Cold منتقل می‌شوند.
- انتقال بین Hot و Cold نباید به‌عنوان تغییر محتوای خام تفسیر شود.
- Revision خام برای تشخیص تغییر واقعی داده استفاده می‌شود.
- Dashboard و Baseline Source باید تاریخچه را از هر دو بخش بخوانند.

هیچ‌یک از مراحل Stop/Restart نباید باعث حذف Raw Data یا Checkpoint شود.

## ۴. آماده‌سازی اولیه Baseline

Baseline به‌صورت یک محاسبه روی تاریخچه مرتب‌شده ساخته می‌شود؛ فقط گرفتن یک میانگین یا رسم یک خط ثابت نیست.

پیش از آماده‌سازی Formula V4، Worker داشبورد بررسی می‌کند:
- Initial Backfill برای هر دو Graph کامل باشد.
- بازه تاریخی و پوشش لازم موجود باشد.
- Chunk تاریخی unresolved باقی نمانده باشد.
- Snapshot Hot/Cold قابل خواندن باشد.

سپس Formula V4 روی تاریخچه زمینه‌ای ۱۰۰روزه اجرا می‌شود و Checkpoint و داده‌های موردنیاز نمایش آماده می‌شوند.

اگر تاریخچه ناقص باشد:
- Observed ممکن است قابل نمایش باشد.
- اما Baseline/Expected تا آماده‌شدن داده معتبر نباید به‌عنوان READY معرفی شوند.
- در صورت Retry Exhausted یا Chunk مسدودشده، Dashboard علت و دستور Retry را نشان می‌دهد.

## ۵. فرمول Formula V4

### ۵.۱ تبدیل داده به فضای لگاریتمی

برای مقدار خام \(y_t\):

\[
x_t = \ln(1+y_t)
\]

این تبدیل:
- مقیاس‌های بسیار بزرگ Traffic را قابل‌مدیریت می‌کند.
- تغییرات نسبی را بهتر از اختلاف خام نشان می‌دهد.
- از نظر ریاضی برای داده‌های بزرگ مثبت پایدارتر است.

تمام محاسبات Base، Level و خطای پیش‌بینی در فضای `log1p` انجام می‌شوند. خروجی Expected و باندها برای نمایش به مقیاس خام برمی‌گردند.

### ۵.۲ Seasonal Reference و Seasonal Base

برای هر نقطه، مرجع از تکرارهای هفتگی گذشته در همان روز هفته و همان موقعیت زمانی ساخته می‌شود.

پارامترهای اصلی:
- شش هفته گذشته (`history_weeks = 6`)
- شعاع سه Slot در اطراف Slot متناظر (`window_radius_slots = 3`)
- حداکثر ۷ نمونه از هر هفته و حداکثر ۴۲ نمونه مرجع
- حداقل ۱۸ نمونه معتبر
- حداقل چهار هفته دارای داده معتبر

مرجع شش‌هفته‌ای در فضای log1p با Median ساخته می‌شود:

\[
Base_t = \operatorname{median}(Reference_t)
\]

اگر برای همان نقطه یک Core Baseline معتبر و READY در دسترس باشد، آن مرجع فعال اولویت دارد؛ در غیر این صورت مرجع شش‌هفته‌ای Formula استفاده می‌شود.

**Seasonal Base الگوی تاریخی است.** این مقدار نباید با تطبیق کوتاه‌مدت Level جابه‌جا شود.

### ۵.۳ Reference Sigma

پراکندگی مقاوم مرجع از MAD محاسبه می‌شود:

\[
MAD_t = \operatorname{median}(|r_i-\operatorname{median}(r)|)
\]

\[
ReferenceSigma_t = 1.4826 \times MAD_t
\]

اگر مرجع از Core Baseline معتبر آمده باشد، Sigma همان مرجع فعال استفاده می‌شود.

نکته مهم: Reference Sigma معیار پراکندگی مرجع و بخشی از کنترل‌های پذیرش/تحلیل است؛ پهنای باند تجربی ۵۰/۸۰/۹۵ مستقیماً از آن ساخته نمی‌شود.

### ۵.۴ Adaptive Level

Level یک اصلاح تطبیقی در فضای log1p است که از Residualهای گذشته استفاده می‌کند.

برای هر دو سری:
- پنجره Level: یک ساعت
- تأخیر یادگیری: ۱۵ دقیقه
- حداقل نمونه Level: ۲۰
- حداکثر تغییر Level در هر نمونه: `0.003` واحد log
- سقف سخت قدرمطلق تنظیم‌شده: `0.8` واحد log؛ سقف مؤثر علاوه بر آن با صدک ۹۹ نامزدهای قبلی تا ۸۴ روز نیز محدود می‌شود.

پنجره یک‌ساعته با تأخیر ۱۵ دقیقه، به‌صورت مفهومی چنین است:

\[
[t-75\text{ min},\;t-15\text{ min}]
\]

بنابراین داده نزدیک به لحظه اکنون بلافاصله وارد یادگیری Level نمی‌شود.

#### تفاوت Traffic و Sessions

| پارامتر | Traffic | Sessions |
|---|---|---|
| Winsorization | دو مرحله | یک مرحله |
| Admission Sigma Gate | فعال نیست | `2σ` |
| کف log برای Gate | — | `0.07` |
| پنجره Level | ۱ ساعت | ۱ ساعت |
| تأخیر | ۱۵ دقیقه | ۱۵ دقیقه |

این تفاوت در کد عمدی است و در این Patch تغییر نکرده است.

### ۵.۵ Adaptive Expected

Level فقط وقتی تازه و دارای نمونه کافی باشد اعمال می‌شود. اگر Level پشتیبانی کافی نداشته باشد، مقدار اعمال‌شده صفر است و Expected موقتاً روی Base می‌ماند.

\[
ExpectedLog_t = \max(0,\;Base_t+LevelApplied_t)
\]

تبدیل به مقیاس خام:

\[
Expected_t = \exp(ExpectedLog_t)-1
\]

پس:
- Base = الگوی تاریخی
- Level = اصلاح تطبیقی
- Expected = مقدار مورد انتظار پس از اصلاح تطبیقی

این سه مفهوم در نمودار جداگانه نمایش داده می‌شوند.

برای نمایش قابل‌فهم Level:

\[
Level_{\%}=100\times(\exp(LevelApplied)-1)
\]

مثلاً Level مثبت حدود `+10%` یعنی Expected نسبت به Seasonal Base تقریباً ۱۰ درصد بالاتر تنظیم شده است.

### ۵.۶ Winsorization و محافظت از یادگیری

Residualهای گذشته پیش از ورود به Level با مقیاس مقاوم و Prior Level کنترل می‌شوند تا یک Spike منفرد، Level را به‌سرعت جابه‌جا نکند.

مقیاس تطبیق اصلی از Median قدرمطلق Residual پس از حذف روند محلی به دست می‌آید:
- روند محلی: Median متحرک یک‌ساعته
- پنجره مقیاس تطبیق: شش ساعت
- کف مقیاس: `0.01`
- شعاع Winsorization: حداقل کف تنظیم‌شده یا `4 × adaptation_scale`

این کنترل به معنی حذف داده خام نیست؛ فقط در پذیرش Residual برای یادگیری مدل اثر دارد.

### ۵.۷ Local Volatility و پهنای باند

برای واکنش کنترل‌شده به تغییر نوسان محلی:

1. نوسان کوتاه‌مدت از Robust MAD یک‌ساعته Residualهای بدون روند محاسبه می‌شود.
2. مرجع آن، Median همین مقیاس در ۱۴ روز کاملاً گذشته و در همان نیم‌ساعت روز تهران است.
3. حداقل ۳۰ نمونه مرجع لازم است.
4. نسبت نوسان کوتاه‌مدت به مرجع محلی ساخته می‌شود.
5. Multiplier بین `0.7` و `3.0` محدود می‌شود.

این Multiplier روی Quantileهای تجربی اعمال می‌شود؛ روی Seasonal Base یا مقدار Observed اعمال نمی‌شود.

### ۵.۸ Calibration و باندهای تجربی

خطای پیش‌بینی گذشته در فضای log1p و با علامت حفظ می‌شود. کالیبراسیون به‌صورت سلسله‌مراتبی انجام می‌شود:

| سطح مرجع | بازه | گروه‌بندی |
|---|---:|---|
| Primary | ۵۶ روز | همان روز هفته و همان نیم‌ساعت |
| Secondary | ۱۴ روز | همان نیم‌ساعت روز |
| Global | ۱۴ روز | کل خطاهای معتبر |

حداقل نمونه‌های تنظیم‌شده:
- Primary: چهار نمونه
- Secondary: هفت نمونه
- Global: پانصد نمونه
- حداقل Effective Sample Size: پنج

توزیع خطا با وزن‌دهی سلسله‌مراتبی ساخته می‌شود؛ سپس Quantileهای زیر استخراج می‌شوند:
- 2.5%
- 10%
- 25%
- 75%
- 90%
- 97.5%

برای جلوگیری از باند با عرض صفر، کف عرض در فضای log برابر `0.01` است.

به‌صورت مفهومی:

\[
Lower95_t=\max(0,\exp(ExpectedLog_t+q_{2.5,t})-1)
\]

\[
Upper95_t=\exp(ExpectedLog_t+q_{97.5,t})-1
\]

برای باندهای ۵۰ و ۸۰ درصد نیز Quantileهای متناظر استفاده می‌شوند.

**وجود نام 95% تضمین نمی‌کند که پوشش واقعی دقیقاً ۹۵٪ باشد.** این موضوع فقط با Walk-forward Replay و Holdout واقعی قابل تأیید است.

### ۵.۹ S95

S95 یک امتیاز نرمال‌شده و علامت‌دار است:
- خطای مثبت با پهنای سمت بالای باند ۹۵٪ نرمال می‌شود.
- خطای منفی با پهنای سمت پایین باند ۹۵٪ نرمال می‌شود.

S95 شاخص تشخیصی است؛ در این Patch هیچ سیستم Alert یا آلارم جدیدی اضافه نشده است.

### ۵.۱۰ انتخاب خودکار پنجره Level

تنظیمات موجود برای انتخاب پروفایل:
- پنجره‌های نامزد: ۳۰ دقیقه، ۱، ۲، ۴ و ۶ ساعت
- حداقل تاریخچه: ۹۸ روز
- ارزیابی Walk-forward: ۲۸ روز
- Holdout: هفت روز
- حداقل بهبود نسبی برای تغییر پروفایل: ۵٪
- حداقل فاصله بین تغییر پروفایل: هفت روز

در نسخه فعلی، وضعیت انتخاب پروفایل هر دو سری هنوز Pending Replay و `validation_score` برابر null است. بنابراین پنجره یک‌ساعته را نباید بهترین پنجره اثبات‌شده معرفی کرد.

## ۶. Checkpoint و به‌روزرسانی Baseline

Checkpoint نتیجه محاسبات علّی قبلی را نگه می‌دارد تا برای هر نقطه جدید لازم نباشد کل تاریخچه دوباره پردازش شود.

### ۶.۱ Append-only

اگر:
- Prefix تاریخی تغییر نکرده باشد،
- Revision منبع با Append جدید سازگار باشد،
- Timestamp جدید بعد از آخرین Slot قبلی باشد،
- الگوریتم، تنظیمات و Checkpoint معتبر باشند،

محاسبه از Checkpoint ادامه پیدا می‌کند.

در V2، Appendهای بزرگ در Batchهای حداکثر ۱۲۰ نقطه‌ای پردازش می‌شوند. این عدد اندازه دسته پردازش است، نه سقف تعداد نقاطی که Incremental می‌تواند قبول کند.

### ۶.۲ Historical Correction

در شرایط زیر Incremental ساده کافی نیست:
- اصلاح مقدار تاریخی
- حذف Observation
- ورود دیرهنگام Observation در Slot قدیمی
- تغییر الگوریتم یا تنظیمات
- ناسازگاری Checkpoint
- Revision منبع که با Append انتهای سری توضیح داده نشود

در این وضعیت محدوده متأثر یا در صورت نیاز کل تاریخچه دوباره ارزیابی می‌شود. اگر Revision منبع با نقاط جدید tail توضیح داده نشود، داشبورد یک بار کل محدوده قابل مشاهده را از SQLite دوباره می‌خواند تا حذف یا اصلاح تاریخی در State مرورگر باقی نماند.

### ۶.۳ Stop و Restart

- Stop، داده خام یا Checkpoint را حذف نمی‌کند.
- قفل Process با پایان Process آزاد می‌شود.
- اجرای مجدد فقط یک حلقه V4 را مجاز می‌کند.
- Collector آخرین Timestamp و وضعیت Chunkها را از Storage می‌خواند.
- اگر داده جدید فقط به انتهای سری اضافه شده باشد، مسیر Incremental ادامه پیدا می‌کند.
- اگر داده تاریخی تغییر کرده یا Checkpoint نامعتبر باشد، Full Replay برای حفظ صحت اجرا می‌شود.

تأیید نهایی این رفتار در توقف‌های واقعی یک، هشت و ۲۴ساعته هنوز باید روی دیتابیس عملیاتی انجام شود.

## ۷. نحوه نمایش در داشبورد

برای Shad/Rubika هدف، دو نمودار مستقل است:

1. Shad Sessions
2. Shad Traffic

هر نمودار شامل این لایه‌هاست:
- **Observed:** مقدار واقعی دریافت‌شده
- **Seasonal Base:** الگوی تاریخی در واحد خام
- **Adaptive Expected:** مقدار مورد انتظار پس از Level
- **50% / 80% / 95% Normal Bands:** باندهای تجربی
- **S95:** شاخص تشخیصی جداگانه

### ۷.۱ نمایش Base در واحد درست

Base در فضای log1p ذخیره می‌شود؛ برای رسم کنار Observed و Expected باید تبدیل شود:

\[
SeasonalBase_{raw}=\exp(Base)-1
\]

در V2 این تبدیل در لایه نمایش انجام می‌شود. مقدار ذخیره‌شده مدل تغییر نمی‌کند.

### ۷.۲ Slot و شکاف داده

- نقاط Shad/Rubika در State بر اساس Slot دو دقیقه‌ای ادغام می‌شوند.
- آخرین Observation همان Slot انتخاب می‌شود.
- در صورت مفقودبودن Slot، خط Observed/Expected/Base از روی شکاف عبور نمی‌کند.
- ناحیه باند نیز در شکاف زمانی به Segmentهای جدا تقسیم می‌شود.

### ۷.۳ Freshness

Freshness از سن جدیدترین Timestamp واقعی محاسبه می‌شود؛ تعداد نقاط قدیمی برگشتی از یک Query هم‌پوشان، Feed را Fresh نمی‌کند.

آستانه فعلی نمای Shad/Rubika در UI هفت دقیقه است. این آستانه برای cadence دو دقیقه‌ای حدود سه چرخه و نیم را پوشش می‌دهد.

### ۷.۴ محور Y

برای سیگنال‌های غیرمنفی:
- Traffic و Sessions در مقیاس خطی از صفر پایین‌تر نمی‌روند.
- در Log Scale کران پایین مثبت حفظ می‌شود.

### ۷.۵ حفظ تعامل کارشناس

- Poll سراسری وضعیت Collector هر ۱۵ ثانیه به‌تنهایی صفحه Shad/Rubika را بازسازی نمی‌کند.
- به‌روزرسانی داده‌های اصلی هر ۱۲۰ ثانیه انجام می‌شود.
- Zoom و محدوده دید نمودار تا حد امکان حفظ می‌شوند.
- Crosshair روی نقطه معتبر انتخاب‌شده باقی می‌ماند؛ اگر آن نقطه دیگر در داده موجود نباشد، انتخاب به آخرین نقطه معتبر برمی‌گردد.

### ۷.۶ وضعیت آماده‌سازی

اگر Observed موجود باشد ولی Formula V4 هنوز Warmup/Partial باشد:
- خط Observed نمایش داده می‌شود.
- Base/Expected/Bands فقط در صورت داشتن داده معتبر نمایش داده می‌شوند.
- وضعیت مدل باید به‌صورت Warmup، Partial Ready یا Fully Ready خوانده شود؛ نباید Warmup به‌عنوان Baseline کامل تفسیر شود.

## ۸. راه‌اندازی و کنترل پس از Build

در محیطی که Node dependencies نصب هستند:

```bat
cd web-dashboard
npm ci
npm run build
```

پس از Build، `dist` جدید توسط Dashboard Server سرو می‌شود. بدون Build، فایل‌های TSX جدید در مرورگر فعال نمی‌شوند.

پس از توقف نسخه‌های قبلی:
1. فقط یک `run_collector_v4_loop.bat` اجرا شود.
2. Legacy Collector همچنان برای سایر سری‌ها اجرا می‌شود، اما دو سری شاد/روبیکا را نباید دریافت کند.
3. در لاگ V4 باید پیام گرفتن Process Lock دیده شود.
4. در Status Legacy باید تعداد سری‌های واگذارشده به V4 برابر دو باشد.
5. `run_collector_v4.py --check` باید دو Graph را معتبر اعلام کند.
6. Dashboard باید دو نمودار Shad Sessions و Shad Traffic را نشان دهد.

## ۹. معیار پذیرش عملیاتی

| آزمون | نتیجه مورد انتظار |
|---|---|
| اجرای دو حلقه V4 | حلقه دوم وارد جمع‌آوری نشود |
| اجرای Legacy + V4 | Legacy دو سری Shad/Rubika را دریافت نکند |
| Recovery backlog | درخواست جاری پشت Recovery متوقف نشود |
| Stop/Restart | تاریخچه و Timestamp جابه‌جا یا حذف نشود |
| Append کوچک | فقط نقاط جدید به Formula ارسال شوند |
| Append بزرگ‌تر از ۱۲۰ | چند Batch Incremental؛ بدون Full Replay صرفاً به‌خاطر تعداد |
| اصلاح تاریخی | محدوده متأثر/Full Replay انجام شود |
| Poll وضعیت Collector | نمودار از نو ساخته نشود |
| ورود داده جدید | Zoom و Crosshair حفظ شوند |
| Missing Slot | خط نمودار از روی شکاف عبور نکند |
| افزایش تدریجی | Base تاریخی قابل مقایسه با Expected تطبیقی باشد |
| باند ۹۵٪ | پوشش واقعی با Replay/holdout اندازه‌گیری شود |

## ۱۰. محدودیت‌های فعلی

- Full TypeScript/Vite Build در محیط بررسی انجام نشده است.
- دیتابیس عملیاتی Hot/Cold و Grafana واقعی در دسترس نبودند.
- پوشش واقعی ۹۵٪ و بهترین پروفایل Level با Replay تازه اثبات نشده‌اند.
- آزمون Stop/Restart واقعی در توقف‌های ۱، ۸ و ۲۴ساعته هنوز لازم است.

بنابراین این سند رفتار مورد انتظار و منطق سورس را توضیح می‌دهد؛ موارد عملیاتی بالا باید روی سرور مقصد تأیید شوند.

---

## ۱۱. ملاحظات تکمیلی V3

### ۱۱.۱ Backfill اولیه و Live

در اولین Backfill، کالکتور ابتدا یک Tail کوتاه از داده جاری را دریافت می‌کند و سپس Chunkهای تاریخی را بازیابی می‌کند. Chunkهای تاریخچه همچنان با مرزهای اصلی و برچسب `historical_backfill` ثبت می‌شوند؛ Tail کوتاه، Chunk تاریخی محسوب نمی‌شود. ظرفیت درخواست‌های تاریخی محدود است تا درخواست Live پشت صف تاریخچه متوقف نشود.

برای حفظ این رفتار، `max_concurrent_grafana_requests` باید حداقل ۲ باشد. مقدار ۱ به‌صورت خطای تنظیمات رد می‌شود، زیرا با یک ظرفیت نمی‌توان هم‌زمان برای Live و Recovery ظرفیت مستقل تضمین کرد.

### ۱۱.۲ خرابی Metadata

اگر `metadata.json` خراب یا از نوع JSON نامعتبر باشد، مسیر خواندن Raw Telemetry نباید Crash کند. Snapshot می‌تواند داده‌ها را برای نمایش/ممیزی بخواند، اما `metadata_available=False` باقی می‌ماند و Baseline Startup Readiness نباید تاریخچه را کامل اعلام کند.

### ۱۱.۳ Freshness عملیاتی

وضعیت Feed شاد/روبیکا از سن آخرین Timestamp واقعی محاسبه می‌شود. این محاسبه در اولین Snapshot، بعد از Enrichment، بعد از Tail Refresh و در صورت شکست دریافت نیز انجام می‌شود. آستانه UI فعلی ۷ دقیقه است.

این آستانه با `max_source_lag_seconds` کالکتور یکی نیست: آن تنظیم برای طبقه‌بندی Observation هنگام ذخیره است؛ آستانه UI برای تشخیص کهنگی Feed زنده کارشناس است.

### ۱۱.۴ رفتار نمودار هنگام تعامل کارشناس

Wheel و Drag واقعی روی نمودار اصلی یا نمودار S95، حالت Fit خودکار را خاموش می‌کنند. ورود داده جدید نباید محدوده Zoom/Pan دستی را Reset کند. کلیک ساده برای حرکت Crosshair به‌تنهایی Zoom را تغییر نمی‌دهد.

### ۱۱.۵ آماده‌سازی اولیه Visual Checkpoint

پس از آماده بودن تاریخچه، آماده‌سازی Checkpoint حداکثر سه بار با فاصله‌های ۱۰ و ۲۰ ثانیه Retry می‌شود. Dashboard به این فرآیند وابسته نیست و در صورت شکست آماده‌سازی، HTTP Server فعال می‌ماند.

### ۱۱.۶ وضعیت تأیید

این اصلاحات منطق سورس را پوشش می‌دهند. تا زمان اجرای `npm run build`، نسخه `web-dashboard/dist` شامل تغییرات جدید UI نیست. پوشش واقعی باند ۹۵٪، Replay تاریخچه عملیاتی و آزمون Stop/Restart نیز باید روی دیتابیس مقصد انجام شوند.


### ۱۱.۷ نمای NOC شاد/روبیکا

در صفحه Formula-only، کارت‌های مدیریتی WAPE و شمارنده Core Active Baseline پنهان هستند تا نمای اصلی روی دو سیگنال، مقدار آخر، Fresh/Stale و نمودار Observed/Base/Expected/Bands متمرکز بماند. این کار هیچ تغییری در محاسبات یا ارزیابی‌های فنی Formula V4 ایجاد نمی‌کند.


---

## HOTFIX8 — Automatic Recovery and Rolling Baseline Readiness

Collector V4 now keeps recoverable `partial` and transient `failed` chunks in the automatic recovery queue after the previous 12-request threshold. Retries use exponential backoff (5 minutes for partially covered ranges, 30 minutes for near-empty ranges, up to 6 hours). Permanent `blocked` errors such as authentication or invalid query configuration still require operator correction.

The Integrity Reconciliation step no longer updates an unchanged partial chunk's timestamp every cycle. This is necessary so the backoff timer can expire and the next retry can actually run.

Baseline readiness is now checked against the exact current rolling 100-day model window. It still requires at least 98% model-eligible two-minute slot coverage and a valid first/last timestamp span. Old incomplete chunks outside the current model window no longer block a valid Baseline, but missing data inside the current window is not ignored.

If the current window is below the required coverage, Baseline Studio ends in `waiting_for_initial_backfill` with the current coverage and missing-slot diagnostics. It does not publish an incomplete snapshot and does not leave the run marked as calculating.

No SQLite schema, raw data, checkpoint, Formula V4 parameter or Grafana query changes are required.


---

## HOTFIX9 — Waiting State Auto Resume

The Baseline Studio Collector V4 worker no longer exits after a failed first readiness check. It remains active in `waiting_for_initial_backfill`, checks both graphs every 30 seconds, recalculates the rolling window bounds at each check, and resumes the same run automatically once both graphs meet the unchanged 98% coverage and source-span requirements. The wait is cancellable and holds no SQLite connection or file lock while sleeping.

The Live Formula V4 Shadow API also retains a lightweight waiting job with a calculation ID. The dashboard polls that ID every 30 seconds; the API rechecks readiness at most once every 25 seconds and submits the saved Formula request to the single background executor as soon as both graphs are ready. The UI distinguishes `WAITING FOR HISTORY` from `MODEL CALCULATING` and shows the reason.

A waiting Baseline worker remains an active process and can be stopped. If its process disappears, the Dashboard API closes the stale waiting manifest as failed rather than showing an orphaned wait forever.

A run that already exited in an older release cannot resume itself. After installing HOTFIX9, start one new Baseline build; it will remain active and resume automatically when Collector V4 reaches readiness.

No formula, calibration parameter, SQLite schema, raw telemetry, checkpoint, Grafana query, Item ID, or 98% threshold is changed.
