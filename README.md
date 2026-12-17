# Shad / Rubika Traffic Anomaly (NOC)

سامانه دریافت داده Grafana، ارزیابی Rule-based در Core و نمایش در Dashboard.

**مسیر محصول (canonical):** فقط سه Rule در Core اجرا می‌شوند:
- `live.value_threshold` (intentionally disabled until explicit per-series thresholds are configured)
- `live.change_pct_from_previous`
- `baseline.median_deviation`

L1–L4 detectors و Alert lifecycle قدیمی از مسیر محصول حذف شده‌اند (`config/core.json` نسخه 3.1).

## اجرای سرویس‌ها (Windows)

اجرای هر سه سرویس:

```bat
launch_all.bat
```

یا در سه پنجره جدا:

```bat
scripts\run_collector_loop.bat
scripts\run_core.bat
run_dashboard.bat
```

ورودی مستقیم:

```bat
python run_collector.py loop
python run_core.py loop
python run_dashboard.py --host 127.0.0.1 --port 8765
```

ساخت frontend:

```bat
cd web-dashboard
npm ci
npm run build
cd ..
```

دسترسی شبکه‌ای به Dashboard عمداً fail-closed است. برای اتصال از بیرون، فقط پشت HTTPS reverse proxy و با تنظیم هر دو مقدار زیر اجرا کنید:

```bat
set DASHBOARD_HOST=0.0.0.0
set DASHBOARD_API_TOKEN=<random-secret-at-least-32-characters>
set DASHBOARD_ALLOWED_ORIGINS=https://dashboard.example.com
python run_dashboard.py --host 0.0.0.0 --port 8765
```

برای دسترسی محلی روی همان سرور، مقدار پیش‌فرض `127.0.0.1` مناسب است. مقدار Token را در Git یا فایل عمومی قرار ندهید.

ساخت تاریخچه و Baseline ابزار درخواستی است، نه سرویس دائمی:

```bat
python main.py
```


## History Collector (interactive)

The standalone Python History Collector supports a duration-based run. With no `--days` argument, the CLI asks how many days to collect; the end timestamp is captured once at run start. By default, all valid configured queries are then collected automatically. Use `--confirm-panels` to opt into per-panel approval. The configured query registry is used, and each query is downloaded independently. Available data is saved even when the source does not contain the full requested window.

CLI examples:

```bat
python history_collector\run.py
python history_collector\run.py --days 90
python history_collector\run.py --confirm-panels
```

The web dashboard includes **History collector** in the left navigation. It can start a run, poll live progress, request a graceful stop between panels, show per-query coverage and errors, and browse earlier collection reports.

Each execution is stored in a unique dated folder to avoid overwriting another run on the same day:

```text
raw_collector/
  YYYY-MM-DD/
    HHMMSS_<run-id>/
      collection_manifest.json
      progress.json
      collector.log
      *.csv
      *.metadata.json
      DCN/                 (for query files mapped to the DCN subfolder)
```

`collection_manifest.json` records the requested interval, exact run timestamps, timezone, source/configuration details, every selected query and its hash, per-panel status, row count, actual first/last data timestamps, output paths, SHA-256 checksums, durations, and errors. It is updated atomically throughout the run. `progress.json` is a compact live status snapshot. For remote access, authentication is handled centrally by the Dashboard server; the History Collector page does not expose or store a separate API-token field. The server still validates the configured token and HTTPS Origin.


## Baseline Studio — Formula V4 (branch \`newbaseline-v3.2\`)

نسخه V4 در شاخه مستقل \`newbaseline-v3.2\` پیاده‌سازی شده و بخش تاریخی Formula V3 در ادامه این README فقط برای ثبت رفتار نسخه قبلی باقی می‌ماند. مرجع معتبر این نسخه:

- [مرجع فنی Formula V4](docs-new/FORMULA_V4_TECHNICAL_REFERENCE.md)
- [اسکریپت Replay و انتخاب پروفایل Level](scripts/replay_formula_v4.py)

معماری V4 سه مرجع مستقل دارد: Seasonal Reference شش‌هفته‌ای، Adaptive Expected با Level مقاوم و کنترل‌شده، و Seasonal Calibration سلسله‌مراتبی. ReferenceSigma دیگر کف ۰٫۰۷ ندارد و در تعیین باندها مصرف نمی‌شود. باندهای نامتقارن ۵۰/۸۰/۹۵ از خطاهای واقعی پیش‌بینی در فضای log1p ساخته می‌شوند و پایین نمودار Normalized 95% Band Score (S95) است، نه Z-Score.

پروفایل‌های فعلی Traffic و Sessions فقط مقادیر انتقال‌یافته از کنترل‌های V3 هستند و عمداً \`pending_replay\` محسوب می‌شوند. پیش از تغییر آن‌ها باید Replay واقعی ۲۸روزه و Holdout هفت‌روزه روی SQLite Collector V4 اجرا شود. اجرای عادی Replay فقط گزارش می‌سازد؛ ذخیره پروفایل تنها با \`--apply\` و پس از بررسی گزارش انجام می‌شود.

Formula V4 همچنان Preview/Shadow-only است و هیچ Active Baseline، Active Pointer، Core Rule یا داده خام Collector را تغییر نمی‌دهد. پذیرش نهایی نیازمند اجرای Replay روی داده واقعی، تأیید CI/Production Build و بررسی UI در محیط Preview است.

### Formula V3 — تاریخچه نسخه قبلی



در شاخه `new-baseline-3`، Baseline Studio از موتور causal فرمولی جدید استفاده می‌کند. روش‌های قبلی و Baseline v2 در مسیر محاسباتی این شاخه استفاده نمی‌شوند و توسعه مستقل آن‌ها در شاخه `new-baseline` انجام می‌شود.

فرمول فعلی:
- تبدیل: `x = ln(1+y)`
- مرجع: شش هفته گذشته، پنجره ±۳ اسلات دو دقیقه‌ای؛ حداکثر ۴۲ نمونه
- مرکز و مقیاس: `Base = median(R)` و `sigma = max(1.4826 × MAD(R), 0.07)`
- Level: میانه residualهای واقعی در پنجره علّی یک‌ساعته `[t-1.1h, t-0.1h]`؛ برای Sessions و Traffic هیچ فیلتر سخت ۲-sigma اعمال نمی‌شود. Winsorization مقاوم فقط اثر تک‌نقطه‌های بسیار دور را محدود می‌کند؛ Level برای تغییرات پایدار سریع‌تر به‌روزرسانی می‌شود.
- Expected و Z: `Expected = Base + Level` و `z = (x-Expected)/sigma`
- Calibration: کوانتایل‌های ۵۰٪ و ۸۰٪ از `abs(z)` در ۱۴ روز گذشته، بدون استفاده از نقطه جاری
- Expected در محاسبات داخلی در فضای `log1p` است؛ ستون `expected` در Artifact با `expm1` به مقیاس خام بازگردانده می‌شود تا با Observed و باندهای ۵۰/۸۰٪ هم‌مقیاس باشد. ستون `expected_log1p` مقدار داخلی را برای ممیزی نگه می‌دارد.

Baseline Studio از Prepared History موجود استفاده می‌کند و CSV مستقل Walk-Forward و JSON گزارش می‌سازد. خروجی فعلاً فقط Offline Preview است؛ Active Baseline، Active Pointer و تصمیم‌های Core تغییر نمی‌کنند. برای READY شدن کالیبراسیون، حداقل ۹۵٪ نمونه‌های مورد انتظار ۱۴ روزه لازم است.

پنجره پیش‌فرض History در این شاخه ۸۴ روز است. با تاریخچه کمتر، ردیف‌ها به‌درستی در وضعیت warm-up یا insufficient باقی می‌مانند؛ معیار READY پنهانی کاهش داده نمی‌شود.

### انتخاب چندپنلی، پردازش موازی و نمایش Shadow

- در Baseline Studio می‌توان یک، چند یا تمام پنل‌های واجد شرایط یک History collection را انتخاب کرد. پنل‌های انتخاب‌نشده پردازش نمی‌شوند.
- پنل‌های انتخاب‌شده با سقف هم‌زمانی `config/baseline_creator.json → max_parallel_panels` اجرا می‌شوند؛ مقدار فعلی ۴ است. محاسبات داخلی هر پنل از `config/baseline.json → algorithm.formula_v3.reference_workers` استفاده می‌کنند؛ مقدار فعلی ۵ است.
- cadence فعلی Formula v3 همچنان ۱۲۰ ثانیه است؛ پنل‌های با cadence متفاوت در UI غیرفعال و در API رد می‌شوند.
- پس از تکمیل Run، **View curve** نمودار تا ۶۰۰ نقطه آخر را از CSV واقعی باز می‌کند: Observed، Expected، باندهای ۵۰٪ و ۸۰٪ و Z-score.
- داشبوردهای DCN، MCI-WAN، Keyhan و Shad/Rubika علاوه بر Baseline فعال فعلی، خروجی Formula v3 را در لایه مستقل **Shadow** نمایش می‌دهند: Observed در برابر Expected، باندهای کالیبره ۵۰/۸۰٪، Z-score و تعداد نقاط خارج از باند ۸۰٪. Expected در خروجی و نمودار در مقیاس خام است؛ Artifactهای قدیمی نیز هنگام خواندن به‌صورت سازگار تبدیل می‌شوند.
- Shadow از آخرین Artifact تکمیل‌شده هر Series استفاده می‌کند؛ نقاط READY دارای تطبیق دقیق از CSV حفظ می‌شوند و برای timestampهای جدیدتر یا نقاط تاریخی غیر READY، ادامه همان Formula v3 با Raw History ذخیره‌شده + Collector Bus محاسبه می‌شود. در نتیجه هم‌پوشانی جزئی دیگر باعث حذف نمونه‌های جدید Live نمی‌شود؛ در هر refresh حداکثر ۱۸۰ نقطه اخیر هر Series درخواست می‌شود.
- Run manifestها در `data/reports/baseline_builder/<date>/<run_id>/` هستند، اما CSV هر Series در `data/reports/<baseline_folder>/` ذخیره می‌شود. Live evaluator این دو ریشه را مستقل می‌خواند و CSV را فقط داخل `data/reports` و پس از بررسی SHA-256 می‌پذیرد.
- برای تست فوری Artifact تاریخی روی داده Live، گزینه مستقل **Frozen V3 test** اضافه شده است. این حالت Base/Sigma هر نقطه را از مرجع فصلی Raw History داخل Artifact می‌سازد و Level و m50/m80 را از آخرین timestamp تاریخی READY ثابت نگه می‌دارد؛ بنابراین لازم نیست برای دیدن یک مقایسه اولیه منتظر ۱۴ روز Warm-up آنلاین بمانید.
- در این حالت Expected، باندهای ۵۰/۸۰٪ و Z روی timestampهای فعلی Live رسم می‌شوند؛ نقاط با وضعیت `FROZEN_TEST` هستند و عمداً READY عملیاتی محسوب نمی‌شوند. اگر Artifact آخرین ردیف READY یا مرجع فصلی مناسب نداشته باشد، گزینه غیرفعال می‌ماند و دلیل آن نمایش داده می‌شود.
- وقتی Rolling V3 هنوز READY نشده و Frozen reference معتبر باشد، داشبورد آن را به‌عنوان منبع پیش‌فرض مقایسه انتخاب می‌کند؛ می‌توان بین `Formula v3 Live`، `Frozen V3 test` و `Core Active` جابه‌جا شد.
- Shadow و Frozen test فقط خواندنی‌اند؛ Active Baseline، Active Pointer، Ruleها، هشدارها، Core و Collector را تغییر نمی‌دهند.
- این بهینه‌سازی برای افزایش توان پردازش طراحی شده است؛ ضریب سرعت واقعی هنوز benchmark نشده و ۵ برابر بودن ادعا نمی‌شود.
- Build فرانت‌اند، اجرای محیطی و پذیرش روی داده واقعی جداگانه باقی مانده‌اند.



## Formula V4 chart controls

The Formula V4 main chart and S95 chart use the same complete timestamp domain and synchronize by visible timestamps rather than chart-specific logical indices. Missing S95 values remain gaps and are never synthesized. The chart toolbar supports time/value-axis zoom, Fit X/Fit Y, previous range, range selection, logarithmic display, and expanded chart height. TradingView Lightweight Charts attribution remains as a linked footer credit; it is not a build-time dependency or packaging gate. The production server serves `web-dashboard/dist`, so run `npm ci` and `npm run build` in `web-dashboard` after frontend source updates; see `CHART_REPAIR_NOTES.md` for offline deployment instructions and validation status.

## اسناد رسمی پروژه

- [مستند فنی و عملکرد پروژه](docs-new/PROJECT_DOCUMENTATION.md)
- [قوانین و اهداف قطعی پروژه](docs-new/PROJECT_RULES.md)
- [هدف معماری موتور نسل بعد](docs-new/ANOMALY_ENGINE_IMPLEMENTATION_TARGET.md)
- [نقشه راه مرحله‌ای Baseline v3 و پروتکل Deploy سرور](docs-new/BASELINE_V3_STEPWISE_ROADMAP.md)
- [مرجع فنی تاریخی Formula V3.1](docs-new/FORMULA_V3_1_TECHNICAL_REFERENCE.md)
- [مرجع فنی Formula V4 و قرارداد پذیرش](docs-new/FORMULA_V4_TECHNICAL_REFERENCE.md)

## پیکربندی

- `config/collector.json`: تنها Registry سری‌ها، endpointها، queryها، schedule و جدول‌های Bus.
- `config/core.json`: Ruleهای canonical، تنظیمات Core و System Status.
- `config/baseline.json`: سیاست ساخت Baseline (مرجع median برای Rule خانواده BASELINE).

Core تنها محل اجرای Rule است؛ Dashboard موتور تشخیص مستقل ندارد.


## آرشیو داده خام Collector

Collector هر ۱۲ ساعت داده‌های خام پردازش‌شده قدیمی‌تر از ۶ ساعت را به دیتابیس تجمیعی `data/history/collector/collector_history.sqlite` منتقل می‌کند. انتقال فقط پس از کپی و تأیید کامل انجام می‌شود؛ داده‌های Pending و تمام Evaluationها، رویدادها و وضعیت‌های Core در محل فعلی باقی می‌مانند. فایل آرشیو در صورت نبود به‌صورت خودکار ساخته می‌شود و در اجراهای بعدی به همان دیتابیس اضافه خواهد شد.

## HOTFIX5 — Formula V4 calibration and live alignment

See:
- `HOTFIX5_REMEDIATION_REPORT_FA.md` — confirmed root cause, performance changes, tests and safe installation.
- `HOTFIX5_CHANGELOG_FA.md` — concise change list.
- `BASELINE_OPERATION_GUIDE_FA.md` — updated Collector/Baseline/Dashboard operation guide.

Formula V4 algorithm revision is `4.3.9`; rebuild the 91-day Baseline once after installation to publish the revised historical artifact and seed the Live checkpoint. Subsequent dashboard startup loads only the latest six hours and reuses the durable checkpoint. Keep existing Raw/Hot/Cold SQLite data.

## Initial Backfill readiness diagnostics

If Baseline snapshot creation reports that Initial Backfill is incomplete, do not bypass the guard or mark chunks successful manually. Run the read-only diagnostic from the project root:

```powershell
python diagnose_collector_v4_initial_backfill.py
```

It reports per-series metadata status, exact historical chunk-ledger counts, blocked/retry-exhausted ranges and their last errors without printing raw metric values or credentials.



## HOTFIX15 deployment note (Formula V4 Replay)

The Baseline Worker now launches `scripts/replay_formula_v4.py` by absolute path and writes explicit diagnostics if that file is missing. Deploy the project code into the same root from which the dashboard is actually running. In the reported environment this is `C:\Users\ext.h.alinejad\H\Grafana-Monitoring32`, not the separate `D:\My-Dev\Grafana-Project1\Shad_Rubika_Traffic_Anomaly` checkout used for an earlier build. The ZIP does not contain `data/`; preserve the existing runtime data directory. Build the dashboard from the active root after copying the code.


## HOTFIX16 deployment (Windows)

The active runtime path reported by Baseline Studio is `C:\Users\ext.h.alinejad\H\Grafana-Monitoring32`. Extract this package, stop all project services (Dashboard, Baseline Worker, Collector V4, Core and History Collector), then run PowerShell from the extracted HOTFIX16 folder:

```powershell
.\deploy_hotfix16.ps1 -ProjectRoot "C:\Users\ext.h.alinejad\H\Grafana-Monitoring32"
```

The installer backs up the replaced source files under `_hotfix_backups`, installs the coordinated Replay/Worker/diagnostic files, and runs `scripts\verify_formula_v4_replay_deployment.py` with the project's embedded Python interpreter. It deliberately preserves `run_dashboard.bat` (including a custom port such as 8566), configuration, runtime data, SQLite, Parquet, Baseline artifacts, checkpoints, and live caches.

To run the read-only verification manually after deployment:

```powershell
cd "C:\Users\ext.h.alinejad\H\Grafana-Monitoring32"
.\bin\Python\python.exe .\scripts\verify_formula_v4_replay_deployment.py
```

A successful verification reports 9 passed checks and 0 failed checks. Each new Baseline run also writes `formula_v4_replay\formula_v4_replay_launcher_diagnostics.json` with the exact active project root, Python executable, launch strategy, and SHA-256 hashes of the Worker and Replay entrypoint.


## HOTFIX17 deployment (Formula V4 performance and runtime coordination)

Stop Dashboard, Baseline Worker, Collector V4, Core and History Collector, extract HOTFIX17, then run from the extracted folder:

```powershell
.\deploy_hotfix17.ps1 -ProjectRoot "C:\Users\ext.h.alinejad\H\Grafana-Monitoring32"
```

The installer backs up only the coordinated changed Python files, runs the 16-check deployment verifier with the active project's Python interpreter, and preserves `run_dashboard.py`, `run_dashboard.bat` (including a custom port such as 8566), runtime SQLite/Parquet/Baseline/Checkpoint/Cache data and configuration. No npm build is required because the frontend is unchanged. See `HOTFIX17_NOTES.txt` for the performance changes, safety boundaries and validation scope. After installation, run the read-only SQLite probe with ` .\bin\Python\python.exe .\scripts\diagnose_v4_runtime.py ` before starting a new Baseline run.


### Formula V4 synchronization revision 4.3.9

- Initial Shad/Rubika dashboard view is six hours; the 90-day history navigator loads only when requested.
- Delayed/stale observations remain valid historical measurements; feed freshness is reported separately. Conflicts, future timestamps, synthetic/interpolated and invalid values remain excluded.
- Sessions no longer has the extra 2-sigma Level admission filter. Empirical calibration includes all finite past-only errors with valid reference and fresh Level; robust Winsorization remains.
- Level step limit is 0.05 log1p per canonical sample to follow genuine changes faster.
- Baseline publication skips the expensive automatic profile-selection Replay and uses the existing configured Level profile.
- The published historical artifact is passed to the Live engine as a provenance-verified checkpoint seed. Cache hits are accepted only when the matching durable checkpoint is also valid.
- Historical artifact points can fill missing visual values only after seed/provenance verification; they are never counted as Live READY or used for alerts.
