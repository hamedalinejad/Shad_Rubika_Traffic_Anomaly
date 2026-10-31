# Phase 0 — Data Flow Audit

## 1. Live collection path

### Observed path

1. `collector.runner` loads `config/collector.json`.
2. `collector.runner` builds Collector jobs from enabled series.
3. `collector.schedule` calculates next collection time using Iran local wall clock, `phase_minute_mod` and `collect_delay_seconds`.
4. Grafana response is parsed into timestamp/value pairs.
5. `collector.runner` reads `time_grid.phase_sec` (default 70) and calls `normalize_timestamp_ms`.
6. A `TrafficPoint` is created and published to `collector.bus.PointBus`.
7. Core Worker reads pending records through `BusConsumer`, routes by table/series, evaluates operational monitoring and optional Baseline detection, then persists state and decisions.

### Live data contract as implemented

`collector.schema.TrafficPoint` contains:
- `series_id`
- `timestamp_ms`
- `value`
- `source`
- `collected_at_utc`
- `original_timestamp_ms` (optional)
- `snapped`

But `collector.bus.PointBus._create_table` persists only:
- `id`
- `series_id`
- `timestamp_ms`
- `value`
- `source`
- `collected_at_utc`
- `processed`
- `created_at_utc`

Therefore `original_timestamp_ms` and `snapped` are lost at the SQLite boundary. The schema advertises more provenance than the queue actually stores.

The Bus uses `UNIQUE(series_id, timestamp_ms)`; duplicate timestamp with same value is idempotent, while a different value is surfaced as a conflict and the first value remains authoritative.

## 2. Time handling path

Three different operations exist:
- Schedule: minute parity in Iran local time (`phase_minute_mod=1`) plus collection delay.
- Normalize: snap to a 120-second epoch grid with configured `phase_sec=70`.
- Feature extraction: `core.features.features_from_timestamp_ms` computes `slot_index=(hour*60+minute)//2`, discarding seconds and not checking whether the timestamp lies on the expected grid.

The baseline slot key is therefore a wall-clock two-minute bucket, not an explicit validated sample-grid index. A point at :01:10 and a point at :01:00 map to the same minute bucket, while their timestamps differ by ten seconds.

No single canonical contract currently proves that source timestamp, normalized timestamp, scheduled collection and historical timestamp all represent the same sample.

## 3. Historical collection path

1. `history_collector/config.json` selects 28 query files and defines Asia/Tehran plus a configured historical range.
2. `history_collector.query_loader` loads query JSON, validates a read-only SELECT and injects epoch-second time bounds.
3. `history_collector.runner` calls Grafana and writes CSV plus metadata.
4. `src.baseline_creator` creates a temporary config, maps each selected query to `series_id` and `panel_folder`, and invokes History Collector.
5. `src.prepare_historical.HistoricalDataPreparer` builds prepared historical output in per-panel context directories.
6. `src.baseline.BaselineBuilder` groups values by `series_id, weekday_index, slot_index` and computes count, median, MAD, mean, standard deviation, quantiles, IQR, min, max and READY/INSUFFICIENT status.
7. The output is written under `data/baseline/<panel_folder>/` according to the current multi-panel workflow.
8. Core BaselineStore discovers panel files through explicit `panel_map`, auto-discovery and legacy root fallbacks.

## 4. Dashboard read path (critical divergence)

For the dedicated Shad/Rubika page:
1. `dashboard_api.shad_rubika._read_shad_rubika_dashboard_impl` reads live points directly from the SQLite bus.
2. It calls `_load_baseline_csv()` rather than querying the Core BaselineStore.
3. It loads `config/core.json` and `config/baseline.json` independently.
4. It computes weekday/slot and invokes `_live_detection(value, reference, core_config)`.
5. It separately reads persisted Core alerts and collector events.

This creates two different notions of “decision” in one page:
- persisted alert records produced by Core;
- display decisions recalculated by Dashboard from CSV and its own code.

The page can therefore display a dashboard-generated anomaly even when Core has no corresponding persisted decision, or disagree with Core after policy/config changes.

The historical helper `dashboard_api.historical._historical_data_path` searches root-level paths such as `data/historical/<name>`, `data/raw/<name>`, and project root. The Baseline Creator uses per-panel subdirectories. These are different storage contracts.

## 5. Operational freshness

The live path tracks both sample timestamp and collection timestamp in the TrafficPoint model, but the Bus schema persists only collected_at_utc in addition to sample timestamp. The expected source lag is configured as 300 seconds for the main Shad series; this is not a collection delay and must not be interpreted as such.

A correct dashboard must distinguish:
- latest sample timestamp from Grafana;
- time the collector received/stored the sample;
- sample age against wall clock;
- configured expected source lag;
- last successful collector cycle;
- last Core processing cycle.

Current API returns age/freshness-related fields, but the same Dashboard response also derives anomaly labels independently. Freshness and anomaly should remain separate concepts.

## 6. Data preservation / deletion

The Bus is a work queue with processed state, not a proven historical archive. Core maintenance and retention features exist, but no verified end-to-end archive-before-purge contract was established in this read-only audit.

**Safety rule:** do not enable queue purging or reduce retention until historical archival is proven complete, idempotent, and recoverable.

## 7. Required target flow

- Grafana live → Collector → durable live queue → Core evaluation.
- Grafana history → Historical Collector → durable historical archive → one Baseline Builder.
- Baseline Builder → validate → versioned immutable Baseline → atomic active version pointer.
- Core reads active Baseline and executes configured Rules.
- Core persists Evaluation Records and state.
- Dashboard reads those records and does not calculate anomaly decisions itself.
