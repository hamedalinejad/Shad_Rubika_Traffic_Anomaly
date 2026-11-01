# وضعیت اجرای task-all

**آخرین به‌روزرسانی:** 2026-11-01

این فایل Status فازهای انجام‌شده را نگه می‌دارد تا بدون بازنویسی کل `task-all.md` قابل پیگیری باشد. بعد از هر تسک، همین جدول و Status داخل `task-all.md` هر دو باید هم‌تراز شوند.

| تسک | Status | فایل نتیجه |
|-----|--------|------------|
| **A1.1** ثبت schema و مسیر Bus | **DONE** | [A1.1-RESULT.md](A1.1-RESULT.md) |
| **A1.2** مقایسه مسیر DB Collector و Core | **DONE** | [A1.2-RESULT.md](A1.2-RESULT.md) |
| **A1.3** inventory Queue و Baseline | **DONE** | [A1.3-RESULT.md](A1.3-RESULT.md) |
| A2.1 بازبینی phase=60 و نبود snap | TODO | — |
| A2.2+ | TODO | — |

## خلاصه A1 (فاز inventory)

- مسیر Bus یکسان است: `data/bus/points.sqlite`
- Schema از کد مشخص است؛ فایل sqlite عملیاتی در Git نیست (gitignore)
- جداول از Registry (`series[].bus_table`)
- Baseline/Queue Runtime فقط روی ماشین عملیاتی قابل شمارش است
- **مانع مسدودکننده برای شروع A2 وجود ندارد**

## همگام‌سازی task-all.md

در `docs-new/task-all.md` این سه خط Status را به `DONE` و ارجاع RESULT تغییر دهید (اگر هنوز `TODO` هستند):

```markdown
#### A1.2 — ... `DONE` (read-only) — جزئیات: [A1.2-RESULT.md](A1.2-RESULT.md)
#### A1.3 — ... `DONE` (read-only) — جزئیات: [A1.3-RESULT.md](A1.3-RESULT.md)
```

A1.1 از قبل DONE است.
