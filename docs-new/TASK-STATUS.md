# وضعیت task-all

**DONE:** 39 | **TODO:** 63

## PHASE A+B: DONE (+ QC)

## PHASE C پیشرفت
DONE: C1.1, C1.2, C1.3, C1.4.4.1, C1.4.4.2

## پنج/چند تسک بعدی قابل اجرا
- `C1.4.4.3` — versioning و پیش‌فرض امن
- `C1.4.1` — ممیزی وابستگی detectorهای قدیمی
- `C2.1` — چهار وضعیت نتیجه
- `C2.2.1` — schema حداقلی Evaluation
- `C2.2.2` — کلید منطقی و idempotency
- `C2.3` — قواعد SKIPPED و دامنه اجرا
- `C3.1.1` — Evaluation Store مقصد
- `C3.1.2` — ذخیره اتمیک نتایج یک Point
- `C3.1.3` — ترتیب ACK، retry و quarantine
- `C3.3.1` — نگاشت point_change به Rule LIVE
- `C3.3.2` — انتقال missing_data به System Status با حفظ lag فعلی
- `C3.3.3` — حذف callerهای ops_monitor و flatline

### وابستگی پیشنهادی
1. C1.4.4.3 versioning امن
2. C1.4.1 ممیزی detectorهای قدیمی (read-only)
3. C2.1 چهار وضعیت نتیجه (تا حدی در canonical پیاده شده)
4. C2.2.1 schema Evaluation
5. C2.2.2 کلید منطقی idempotency
