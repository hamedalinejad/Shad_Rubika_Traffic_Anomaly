# وضعیت کامل task-all

**به‌روزرسانی:** 2026-11-02
**جمع:** 82 | **DONE:** 28 | **TODO:** 54 | **REVIEW:** 0

## DONE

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

## TODO (باقی‌مانده)

| ID | عنوان |
|----|--------|
| B3.2.1 | ساخت نسخه در مسیر مستقل و موقت |
| B3.2.2 | اعتبارسنجی Artifact و Manifest قبل از انتشار |
| B3.2.3 | فعال‌سازی اتمیک و rollback |
| B4.1 | Core فقط از BaselineStore فعال |
| B4.3 | تازه‌سازی نسخه فعال در Core |
| B4.2 | حذف CSV/legacy از مسیر تصمیم |
| D0.1 | نقشه routeها و callerها |
| D0.2 | API سری و نقاط خام |
| D0.3 | API Evaluation و System Status |
| D0.4.1 | API خواندن Baseline فعال |
| D0.4.2 | API ساخت و فعال‌سازی Baseline |
| D0.4.3 | API خواندن/نوشتن Rule Config |
| D1.1.1 | اتصال صفحه به API نقاط خام |
| D1.1.2 | نمایش زمان دریافت و سلامت Collector |
| D1.2 | حذف Detection مستقل از Live |
| D2.1.1 | نمایش نسخه و کیفیت Baseline |
| D2.1.2 | کنترل ساخت، activate و rollback |
| D3.1.1 | نمایش Rule و Effective Config |
| D3.1.2 | ویرایش امن Rule Config |
| D4.1.1 | فهرست Evaluationهای ذخیره‌شده |
| D4.1.2 | جزئیات و توضیح Evaluation |
| D5.1.1 | سلامت سرویس‌ها و Storeها |
| D5.1.2 | سلامت هر سری و freshness |
| D5.2.1 | صفحه عمومی سری‌ها |
| D5.2.2 | ساده‌سازی Navigation |
| D5.2.3 | کاهش صفحه Rule به سه Rule نهایی |
| D5.2.4 | حذف fallback و endpointهای قدیمی از client |
| D6.1 | قطع mount endpointهای قدیمی |
| D6.2 | حذف handlerهای بلااستفاده |
| E1.1 | اصلاح launcher Core |
| E1.2 | تثبیت launcherهای canonical |
| E1.3 | جداسازی TT Monitor بیرونی (D-2) |
| E2.1.1 | inventory کد، import و CLI |
| E2.1.2 | inventory route، UI، config و فایل‌های بی‌ارجاع |
| E2.1.3 | inventory تست‌های موجود و CI (read-only) |
| E2.2 | قطع import، route، منو و launcher خارج Scope |
| E2.3.1 | حذف موتورهای Core |
| E2.3.2 | حذف feedback/replay/notify و ops_monitor |
| E2.3.3 | حذف Detection قدیمی `src/` |
| E2.3.4 | حذف کلیدهای خارج Scope از config |
| E2.3.5 | حذف legacy Dashboard و دارایی‌های template |
| E2.3.6 | حذف launcherهای غیرcanonical و TT Monitor |
| E2.3.7 | حذف مستندات و READMEهای قدیمی |
| E2.3.8.1 | حذف فایل‌های تولیدی tracked `.pyc/log` |
| E2.3.8.2 | حذف query فایل‌های بی‌ارجاع |
| E2.3.8.3 | حذف پوشه مستقل و قدیمی `Other-Data/` |
| E2.3.8.4 | حذف markerهای خالی و غیرضروری |
| E2.3.9 | حذف workflowهای CI خارج از Scope |
| E2.3.10 | گزارش نهایی حذف‌ها و فایل‌های حفظ‌شده |
| E2.4 | قفل عدم بازگشت |
| E3.1 | README و راهنمای اجرا |
| F1 | پذیرش Runtime در محیط ایزوله |
| F2 | پذیرش افزودن سری بدون تغییر کد |
| F3 | ممیزی نهایی پاک‌سازی |

## بعدی پیشنهادی
- B3.2.1 ساخت نسخه در مسیر موقت
- B3.2.2 اعتبارسنجی Artifact قبل از انتشار
- B3.2.3 فعال‌سازی اتمیک و rollback
