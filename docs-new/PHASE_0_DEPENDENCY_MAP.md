# Phase 0 — Dependency Map

## 1. نمای کلان فعلی

```text
Grafana (live query)
    |
    v
collector.runner
    |-- collector.grafana_client / extract
    |-- collector.schedule
    |-- collector.time_normalize
    |-- collector.schema.TrafficPoint
    v
collector.bus (SQLite queue)
    |
    v
core.worker
    |-- core.bus_consumer
    |-- core.catalog
    |-- core.features
    |-- core.baseline_store
    |-- core.ops_monitor
    |-- core.pipeline
    |     |-- core.detectors
    |     |-- core.policy
    |     |-- core.stores
    |     |-- core.rules / multi-window
    v
Detection / Alert / State stores
    |
    v
Dashboard API / UI

Grafana historical query
    |
    v
history_collector
    |
    v
data/raw/<panel>/*
    |
    v
src.prepare_historical
    |
    v
data/historical/<panel>/*
    |
    v
src.baseline / src.baseline_creator
    |
    v
data/baseline/<panel>/baseline_current.*
    |
    +-----------------------> core.baseline_store

Dashboard SHAD/RUBIKA:
    SQLite points + CSV baseline + config/core.json
          |
          +--> dashboard_api.shad_rubika._live_detection (parallel decision path)
```

## 2. ماژول‌ها و وابستگی‌ها

### Collector → Core

- `collector.runner` وابسته به `collector.config_loader`, `grafana_client`, `extract`, `schedule`, `time_normalize`, `schema`, `bus` و event store است.
- `collector.config_loader.resolve_bus_path` مسیر DB را از `config/collector.json:bus.sqlite_path` می‌گیرد.
- `core.worker.Worker` مسیر DB را از `config/core.json:bus.sqlite_path` می‌گیرد.
- `core.worker` جدول‌ها را با catalog سری‌ها route می‌کند؛ `core.catalog.build_series_catalog` برای سری‌های فعال Collector به `config/collector.json` تکیه می‌کند و metadata را با Core ادغام می‌کند.
- قرارداد بین دو process عملاً `series_id, timestamp_ms, value, source, collected_at_utc` است. مدل `TrafficPoint` فیلدهای provenance بیشتری دارد که در schema فعلی Bus persist نمی‌شوند.

### Historical Collector → Baseline Builder

- `history_collector` query definitions را از `config/queries` می‌خواند و مستقل از Collector زنده تعریف شده است.
- `history_collector/config.json` فهرست `panel_files` و `series_catalog` را جداگانه نگه می‌دارد.
- `src.baseline_creator._build_panel_specs` این catalog را با `config/core.json:baseline.panel_map` join می‌کند.
- `src.panel_context.PanelContext` مسیرهای raw, historical, baseline و reports را per-panel می‌سازد.
- `src.prepare_historical` داده خام را به داده تاریخی قابل استفاده تبدیل می‌کند.
- `src.baseline.BaselineBuilder` statistics را برای `series_id + weekday_index + slot_index` محاسبه می‌کند.
- `core.baseline_store.BaselineStore` فایل‌های خروجی را با panel_map/auto-discovery/legacy fallback می‌خواند.

### Core → Dashboard

- `core.worker` تصمیم‌ها را در DetectionStore و AlertStore پایدار می‌کند.
- Dashboard API مسیرهای Core را از `dashboard_api.core_services` و `dashboard_api.core` ارائه می‌دهد.
- اما `dashboard_api.shad_rubika` علاوه بر خواندن داده، خودش Baseline CSV را بار می‌کند و تصمیم تشخیص را محاسبه می‌کند.
- `dashboard_api.historical` نیز مستقل از Historical Collector مسیرهای root-level را جست‌وجو می‌کند.
- در نتیجه Dashboard اختصاصی SHAD/RUBIKA یک consumer صرفِ Evaluation Recordهای Core نیست.

## 3. چندمنبعی بودن قراردادها

| مفهوم | منبع فعلی | مصرف‌کننده/نسخه موازی |
|---|---|---|
| فهرست سری‌ها | collector.json | core.json, history_collector/config.json, baseline.panel_map, query files |
| مسیر Bus DB | collector.json | core.json |
| نام جدول Bus | collector series.bus_table + default | core catalog و Dashboard |
| Time Grid | collector.json time_grid | collector schedule، normalize، core.features، history config، historical dashboard |
| Baseline path | baseline.json output، core.json baseline، panel_map، PanelContext | BaselineStore و Dashboard CSV reader |
| حداقل نمونه READY | baseline.json + src.config import-time | core.baseline_store import-time constant و Dashboard local fallback |
| تشخیص | Core pipeline/detectors/policy | Dashboard _live_detection |
| داده تاریخی | history_collector output و PanelContext | dashboard historical root-level search |

## 4. گره‌های پرریسک

1. **Dual decision engine:** Core و Dashboard دو منطق تصمیم دارند؛ حتی اگر امروز شبیه باشند، با تغییر config یا detector drift می‌کنند.
2. **Config registry duplication:** فهرست سری‌ها در چند فایل دستی تکثیر شده؛ فعلاً countها برابرند اما قرارداد تضمین‌شده نیست.
3. **Time semantics duplication:** phase در normalize بر حسب ثانیه است، schedule بر حسب دقیقه، feature extraction فقط minute را لحاظ می‌کند.
4. **Baseline path ambiguity:** per-panel output و root-level legacy files هم‌زمان پشتیبانی می‌شوند.
5. **Import-time config:** مقادیر readiness در زمان import خوانده می‌شوند؛ این با hot reload فایل‌های دیگر همگام نیست.
6. **Dynamic service injection:** dashboard serviceها از طریق `globals().update` تزریق می‌شوند؛ وابستگی‌ها از امضای تابع قابل تشخیص نیستند.

## 5. معماری مقصد پیشنهادی برای مراحل بعد

```text
Canonical Series Registry
    |                         |
    v                         v
Live Collector          Historical Collector
    |                         |
    v                         v
Raw Live Queue           Historical Store
    |                         |
    v                         v
Core Evaluation <--- Versioned Baseline Store <--- One Baseline Builder
    |
    v
Evaluation Records + Rule State
    |
    v
Read-only Dashboard API
    |
    v
Dashboard UI
```

اصل وابستگی مقصد:
- تنها Core مجاز به ارزیابی Rule و تولید نتیجه است.
- Dashboard فقط Evaluation، Rule config، Baseline metadata و وضعیت سیستم را می‌خواند/تنظیم می‌کند.
- هر دو Baseline دستی و خودکار باید به یک Builder و یک publication contract برسند.
- Registry و Time Grid باید یک مرجع canonical داشته باشند.
- Storage queue از historical archive جدا باشد؛ هیچ purge قبل از تضمین archive مجاز نیست.

## 6. موارد نیازمند اثبات عملیاتی

- اینکه دو process زنده واقعاً از یک فایل SQLite باز می‌کنند یا نه؛ config فعلی برابر است ولی مسیرهای جداگانه دارند.
- تأیید خام Grafana: مالک قرارداد :01:00/:03:00 را تأیید کرده است (Findings بخش ۶)؛ export خام timestamp برای اثبات نهایی هنوز لازم است.
- اینکه baseline CSV مورد استفاده Dashboard در محیط اجرا وجود دارد یا fallback قدیمی است.
- اینکه تمام 28 سری در محیط production داده زنده دارند؛ config فعال به‌تنهایی اثبات سلامت endpoint نیست.
