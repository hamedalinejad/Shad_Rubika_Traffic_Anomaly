# اصلاح خطای TypeScript در Build فرانت‌اند — V3.1

## علت خطا

در `web-dashboard/src/FormulaV3AnalysisChart.tsx` نوع `GapAwareLinePoint` یک Union از دو نوع است:

- نقطه واقعی: `{ time, value }`
- نشانگر شکاف نمودار: `{ time }`

نشانگر Gap عمداً `value` ندارد تا خط نمودار در محل داده مفقود قطع شود. دسترسی مستقیم به `point.value` در محاسبه `chartYValues` برای TypeScript ایمن نبود و شش خطای TS2339 تولید می‌کرد.

## اصلاح حداقلی

یک Type Guard به نام `isFiniteGapAwarePoint` اضافه شد. این تابع فقط نقاطی را تأیید می‌کند که هم فیلد `value` دارند و هم مقدارشان عدد متناهی است.

سه آرایه `base`، `expected` و `observed` در محاسبه محدوده محور Y با همین Type Guard فیلتر می‌شوند. پس از Narrow شدن نوع، `value` بدون Cast اجباری خوانده می‌شود.

## اثر رفتاری

- Gap markerها همچنان در داده سری نمودار باقی می‌مانند؛ بنابراین شکست خط در محل Missing Slot حفظ می‌شود.
- Gap markerها وارد محاسبه محور Y نمی‌شوند؛ چون مقدار عددی ندارند.
- فرمول Baseline، Seasonal Base، Adaptive Expected، باندها، داده SQLite و Checkpointها تغییر نکرده‌اند.
- هیچ dependency یا قابلیت جدیدی اضافه نشده است.

## اعتبارسنجی

- Type Guard و سه فراخوانی `filter(...).map(...)` با TypeScript strict در یک آزمون مستقل بررسی شدند: موفق.
- این آزمون مستقل جایگزین `npm run build` کامل پروژه نیست.
- پس از جایگزینی فایل، در محیط پروژه اجرا شود:

```bat
npm run build
```

اگر خطای TypeScript دیگری ظاهر شد، باید بر اساس خروجی واقعی و بدون تغییرات گسترده بررسی شود.
