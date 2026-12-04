# قرارداد داده Grafana / Zabbix (Live + History)

این سند قرارداد عملیاتی منبع است و در `docs-new/PROJECT_RULES.md` §4 نیز الزام‌آور است.

## ساعت و تقویم

- همه برچسب‌های زمانی عملیاتی بر اساس **Asia/Tehran** هستند.
- سرور، Collector، و نمایش ایران یکسان فرض می‌شوند؛ **تبدیل timezone در مسیر Collector انجام نمی‌شود**.
- `source_timestamp_ms` همیشه Unix epoch milliseconds همان نمونهٔ Grafana/Zabbix است (نه زمان Poll).

## شبکه نمونه‌برداری (Grid)

- فاصله نمونه‌ها دقیقاً **۱۲۰ ثانیه**.
- برچسب نمونه روی **دقیقه فرد و ثانیه صفر**: `:01:00`, `:03:00`, `:05:00`, …
- فاز epoch: `timestamp_ms % 120000 == 60000`.

## تأخیر ساختاری انتشار (حدود ۵ دقیقه)

در هر لحظهٔ دیوار، جدیدترین نقطهٔ پایدار حدود **۵ دقیقه** عقب‌تر از ساعت دیوار است:

| ساعت دیوار (ایران) | نقطهٔ مورد انتظار |
|--------------------|-------------------|
| 00:10              | 00:05             |
| 00:12              | 00:07             |
| 00:14              | 00:09             |

یعنی `expected_lag_seconds ≈ 300`.

## زمان Poll (Live Collector)

- Poll روی **مرز دقیقه زوج** + `collect_delay_seconds` (پیش‌فرض **۲۵ ثانیه**) اجرا می‌شود.
- نمونه معمولاً **۱۵ تا ۳۰ ثانیه** پس از این fire در Grafana دیده می‌شود.
- در بدترین حالت ممکن است تا نزدیک **۲ دقیقه** (تا collect بعدی) طول بکشد تا نقطه جدید ظاهر شود.
- تا قبل از deadline انتشار بعدی، برگشت همان timestamp قبلی **duplicate عادی** است، نه outage منبع.

## History vs Live

- Live: آخرین نقطهٔ on-grid در پنجره کوتاه (`now-15m` / مشابه).
- History: بازهٔ پیکربندی‌شده؛ اگر retention کوتاه باشد Collector با adaptive range هرچه در `history_uint` باشد را می‌گیرد.
- دادهٔ قدیمی‌تر از retention خام در جداول **trends / trends_uint** می‌ماند (میانگین/حداقل/حداکثر ساعتی) و Housekeeper Zabbix تاریخچهٔ خام را حذف می‌کند.

## جداول Zabbix

- سری‌های این پروژه (sessions / edge / ASR / SHAD) در Grafana با `zabbix.history_uint` تعریف شده‌اند.
- Collector جدول را بی‌صدا عوض نمی‌کند؛ فقط فیلتر `clock` را اعمال می‌کند.

## قرارداد Metricهای شاد/روبیکا

بر اساس Export داشبورد `Other-Data/grafana-rubika.json`:

| Series | Zabbix Item ID | پنل Grafana | واحد نمایشی Grafana | Semantic ثبت‌شده در Registry |
|---|---:|---|---|---|
| SHAD_RUBIKA_TRAFFIC | 771910 | SHAD-Traffic | `bps` | `traffic_rate` |
| SHAD_RUBIKA_SESSIONS | 771818 | SHAD-Sessions | `short` (قالب عددی، نه واحد فیزیکی) | `session_count` با واحد `count` |

- برای Traffic، `bps` به معنی bit per second است؛ هیچ تبدیل یا مقیاس‌گذاری روی مقدار خام انجام نمی‌شود.
- برای Sessions، `short` فقط قالب نمایش Grafana است؛ مقدار به‌عنوان شمارش نشست‌ها و بدون تبدیل نمایش داده می‌شود.
- این قرارداد از تنظیمات پنل Grafana استخراج شده است. پیش از استفاده عملیاتی، Unit و نوع Item باید با تعریف واقعی آیتم‌های Zabbix یا تأیید مالک Metric تطبیق داده شود.
- اگر تعریف Zabbix با Export پنل مغایرت داشت، تعریف منبع Zabbix مرجع است و Registry باید اصلاح شود؛ مقدار Raw نباید برای سازگار شدن با برچسب پنل دستکاری شود.
