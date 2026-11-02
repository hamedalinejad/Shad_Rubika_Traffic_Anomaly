# وضعیت کامل task-all

**به‌روزرسانی:** 2026-11-02

**جمع:** 102 | **DONE:** 34 | **TODO:** 68

## PHASE B: کامل شد

## DONE (نمونه)

| ID | عنوان |
|----|--------|
| A1.1 | ثبت schema و مسیر واقعی Bus |
| A1.2 | مقایسه مسیر DB در Collector و Core |
| A1.3 | inventory فقط‌خواندنی Queue و Baseline |
| A2.1 | بازبینی phase=60 و نبود snap در Collector |
| A2.2 | جداسازی Poll از فاز نمونه |
| A2.3 | ثبت collected_at_utc و source_lag_seconds |
| A2.4 | تفکیک وضعیت‌های freshness |
| A3.1 | اعتبارسنجی Grid در Core قبل از slot |
| A3.2 | حذف اصلاح timestamp در آماده‌سازی تاریخی |
| A3.3 | یک helper مشترک weekday/slot |
| A4.1 | یک مسیر Bus برای Collector و Core |
| A4.2.1 | Registry واحد در collector.json |
| A4.6.1 | اعتبارسنجی Registry در startup |
| A4.2.2 | حذف catalog موازی از Core و History |
| A4.6.2 | حذف وابستگی به تعداد و نام سری |
| A4.6.3 | ایزوله‌سازی داده هر سری |
| A4.5.1 | mapping schema فعلی به RawPoint |
| A4.5.2 | مهاجرت بدون اتلاف مقدار خام |
| A4.3 | هویت نقطه و سیاست conflict |
| B1.1 | حفظ تاریخچه خام immutable |
| B1.2.1 | جداسازی خروجی مشتق‌شده از خام |
| B1.2.2 | duplicate و conflict |
| B1.2.3 | سیاست gap و interpolation |
| B2.1 | pipeline مشترک Manual و Automatic |
| B2.2 | حذف adaptive min_samples |
| B2.3 | آمار فقط فیلدهای مصرف‌شده |
| B3.1.1 | فیلدهای هویتی Manifest |
| B3.1.2 | فیلدهای کیفیت و Artifact Manifest |
| B3.2.1 | ساخت نسخه در مسیر مستقل و موقت |
| B3.2.2 | اعتبارسنجی Artifact و Manifest قبل از انتشار |
| B3.2.3 | فعال‌سازی اتمیک و rollback |
| B4.1 | Core فقط از BaselineStore فعال |
| B4.3 | تازه‌سازی نسخه فعال در Core |
| B4.2 | حذف CSV/legacy از مسیر تصمیم |

## TODO باقی‌مانده: 68 (PHASE C/D/E/F)

### هیچ تسک B باز نیست.
