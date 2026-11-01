# Phase 0 — Sign-off و شروط شروع Phase 1

**وضعیت:** Phase 0 نهایی شد. قرارداد زمان و جداسازی sample/collection تأیید مالک را دارد. CI خارج از گیت است. Phase 1 با تأیید مالک شروع شد.

## ۱. وضعیت کلی

| بخش | وضعیت |
|---|---|
| ممیزی ایستای کد و کانفیگ (۲۴۵ فایل tracked) | ✅ انجام شد |
| تثبیت قرارداد زمان (`:01:00، :03:00، ...`، فاصله ۱۲۰ ثانیه، تأخیر ۳۰۰ ثانیه) | ✅ تأیید مالک |
| تفکیک sample / collected_at / source_lag | ✅ تأیید مالک |
| Findings و Architecture contracts | ✅ نوشته و هماهنگ شد |
| اثبات خام Grafana (timestamp با ثانیه و منطقه زمانی) | ✅ تأیید مالک (مشاهده عملیاتی: ۰۰:۱۰→۰۰:۰۵، ۰۰:۱۲→۰۰:۰۷، نقاط هر ۲ دقیقه روی :01:00، :03:00، ...). اعتبارسنجی read-only صف اولین گام Phase 1 است |
| بازرسی read-only SQLite تولید | ⏳ اولین گام Phase 1 (کوئری‌های بخش ۲.۲) |
| بازرسی read-only Baselineهای واقعی و report | ⏳ اولین گام Phase 1 (بخش ۲.۳) |
| تأیید رسمی شش قرارداد (بخش ۳) | ✅ تأیید مالک |
| CI | ⏸ به درخواست مالک خارج از گیت Phase 0 |

## ۲. اثبات‌های عملیاتی باز

### ۲.۱ خروجی خام Grafana (مالک)
حداقل ۲ تا ۳ روز داده زنده سری `SHAD_RUBIKA_TRAFFIC` با timestamp کامل (ثانیه، میلی‌ثانیه و منطقه زمانی). بررسی باید تأیید کند:
- همه نمونه‌ها دقیقه فرد و ثانیه صفر دارند؛
- فاصله متوالی دقیقاً ۱۲۰٬۰۰۰ میلی‌ثانیه است؛
- در ساعت `:10` آخرین نمونه `:05` و در `:12` آخرین نمونه `:07` است.

### ۲.۲ بررسی read-only صف (`data/bus/points.sqlite`)
فقط خواندن؛ هیچ UPDATE/DELETE اجرا نشود.

```sql
-- تعداد نمونه‌های خارج از grid (باید صفر باشد)
SELECT COUNT(*) FROM points
WHERE series_id = 'SHAD_RUBIKA_TRAFFIC' AND timestamp_ms % 120000 != 60000;

-- تعداد فاصله‌های غیر ۱۲۰ ثانیه‌ای بین نمونه‌های متوالی
WITH o AS (
  SELECT timestamp_ms AS t,
         LAG(timestamp_ms) OVER (ORDER BY timestamp_ms) AS p
  FROM points WHERE series_id = 'SHAD_RUBIKA_TRAFFIC'
)
SELECT COUNT(*) FROM o WHERE p IS NOT NULL AND t - p != 120000;

-- بازه، تعداد کل و وضعیت پردازش
SELECT MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*), SUM(processed = 0)
FROM points WHERE series_id = 'SHAD_RUBIKA_TRAFFIC';
```

نکته: مبدأ Epoch برای Asia/Tehran (offset مضرب ۱۲۰ ثانیه) همان `timestamp_ms % 120000 == 60000` است.

### ۲.۳ Baselineها و گزارش‌ها (read-only)
- فهرست `data/baseline/*/` و `data/reports/*/` با اندازه و تاریخ اصلاح.
- از فایل گزارش هر Baseline: `min_samples_used`، تعداد READY و INSUFFICIENT، بازه تاریخی.
- بررسی اینکه CSV و Parquet یک نسخه‌اند (مقایسه تعداد ردیف و تاریخ).
- بررسی اینکه `data/reports/core/baseline_runtime_status.json` چه نسخه‌ای را گزارش می‌کند.

### ۲.۴ مسیرهای زنده
- تأیید اینکه `collector/bus` و `core/bus_consumer` از همان فایل و جدول می‌خوانند/می‌نویسند (`bus.sqlite_path` و `bus.table` در هر دو کانفیگ).

## ۳. شش قرارداد برای تأیید مالک

| # | قرارداد | تصمیم‌های لازم | پیشنهاد |
|---|---|---|---|
| 1 | TimeGrid | منطقه زمانی، فاصله، فاز، مرز پذیرش، سیاست نمونه خارج از grid | Asia/Tehran؛ ۱۲۰ ثانیه؛ فاز epoch ۶۰ mod ۱۲۰؛ بدون snap؛ خارج از grid = رد یا علامت‌گذاری کیفیت |
| 2 | RawPoint | فیلدهای نگه‌داشته‌شده در صف | source_timestamp_ms، value_raw، collected_at_utc، source_lag_seconds، query identity، grid_status، schema_version |
| 3 | Series Registry | منبع واحد شناسه سری | `collector.json` به‌عنوان منبع واحد؛ بقیه فایل‌ها از آن مشتق یا اعتبارسنجی شوند |
| 4 | Storage | جدا کردن صف از آرشیو، سیاست retention | صف فقط کار تحویل‌نشده؛ هیچ purge بدون آرشیو قابل بازیابی |
| 5 | Baseline | نسخه‌بندی، Manifest، فعال‌سازی | نسخه immutable با Manifest و checksum؛ تغییر active pointer فقط پس از اعتبارسنجی کامل؛ برای min_samples: ثابت (۷) یا نسخه‌دار، بدون کاهش پنهان |
| 6 | Rule/Evaluation | نتیجه، کلید یکتا، ذخیره | MATCH / NO_MATCH / SKIPPED / ERROR؛ کلید `(point_id, rule_id, rule_version)`؛ ERROR الزامی‌ها مانع acknowledge می‌شود |

**تصمیم مالک:** ✅ پذیرفته

### گزارش اجرای Phase 1 — گام ۱ (قرارداد زمان)
- `collector/time_normalize.py`: snap حذف شد؛ `check_grid_timestamp_ms` نمونه‌های روی grid را بدون تغییر می‌پذیرد و نمونه خارج از grid را گزارش می‌کند (بدون انتقال به slot دیگر). فاز epoch از ۷۰ به ۶۰ تغییر کرد.
- نمونه خارج از grid ذخیره نمی‌شود و رویداد `off_grid_sample` ثبت می‌شود.
- `collector/schedule.py` و `config/collector.json`: `phase_minute_mod` از ۱ به ۰ تغییر کرد؛ یعنی poll روی مرز دقیقه زوج + ۲۲ ثانیه اجرا می‌شود. دلیل: با poll روی دقیقه فرد، Collector همیشه نقطه قبلی را می‌گرفت.

**توجه:** در این بازطراحی هیچ تست خودکاری ساخته یا اجرا نمی‌شود. اطمینان از صحت فقط با بازبینی کد و اجرای عملی سرویس‌ها انجام می‌شود.

## ۴. شرط شروع Phase 1

Phase 1 زمانی شروع شود که:
1. بند ۲.۱ و ۲.۲ انجام و نتایج ثبت شده باشد؛ اگر نمونه‌ها با قرارداد نمی‌خوانند، قرارداد ۱ قبل از کد بازنگری شود.
2. بند ۲.۳ انجام شده باشد و وضعیت Baselineهای فعلی مشخص باشد.
3. مالک شش قرارداد بخش ۳ را تأیید کرده باشد.
4. مالک صریحاً شروع Phase 1 را اعلام کند.

## ۵. ترتیب کار پس از شروع Phase 1

از `task-all.md` به‌عنوان برنامه اجرایی اصلی پیروی شود. ترتیب فازها در آن سند مشخص است.

**قانون:** هیچ تست خودکاری، mock، fake-clock یا تغییر CI در این مأموریت انجام نمی‌شود.
