# Shad/Rubika historical-data pipeline audit

## Scope

Reviewed the submitted RAR and the latest V3 source package across:

1. Grafana/Zabbix query construction and Collector V4 ingestion.
2. Initial backfill, incremental collection, recovery scheduling and chunk ledger.
3. Hot/Cold SQLite storage and the shared read-only source adapter.
4. Baseline Builder and Formula V4 live walk-forward history context.
5. Source Dashboard API windows, history overview and chart point selection.

## Confirmed defects and corrections

### 1. Existing V4 points could permanently bypass Initial Backfill

The collector previously selected `incremental` whenever `latest_timestamp` existed, even if the store had no durable `initial_collection.requested_from_ms/requested_to_ms` bounds. A store containing only a first live tail could therefore continue collecting from that timestamp forever and never request the configured 100-day history.

**Correction:** existing raw points are no longer treated as proof of completed history. If the durable initial-history bounds are absent, the collector starts the configured Initial Backfill even when raw points already exist. Existing timestamps are idempotent and are not overwritten.

### 2. Previously collected legacy history was isolated from V4

The legacy Collector Bus is configured at `data/bus/points.sqlite`. It contains the same Shad/Rubika series IDs and Zabbix item IDs used by V4. However, the V4 dashboard, Baseline and Formula source paths read only `data/graphs/<graph_id>/hot|cold` and did not migrate the legacy Bus history. Thus older points could exist in the project but remain invisible to the V4 graph and model.

**Correction:** V4 now performs a one-time, idempotent, read-only import of the previous Bus history when all source identity fields match exactly: series ID, Zabbix item ID, `zabbix.history_uint`, and Grafana datasource UID. It imports only the configured 100-day window, does not modify the legacy database, does not overwrite existing V4 points, and lets the normal V4 conflict ledger record mismatches. V4 remains the only live/model read path after import.

### 3. Historical recovery could replay a large stale gap as a live request

When a recovery run found an old latest timestamp, the ordinary current request could span the entire gap to now while historical recovery chunks were also queued.

**Correction:** recovery now keeps the ordinary live request close to the current tail (bounded to approximately 30 minutes, with canonical grid alignment). Older missing periods are handled by the bounded historical recovery queue.

### 4. The graph's visible window was being confused with the model's history context

The source dashboard requests a selected detailed window (24 hours by default, up to 7 days). The 90-day navigator is a downsampled overview for choosing historical windows; it is not a full-resolution 90-day chart. Formula V4 independently reads up to 91 days from V4 SQLite, then returns model points for the timestamps requested by the visible window.

**Correction:** the chart now labels its local presets as `CHART VIEW` to distinguish zooming within loaded data from the page-level data-window request. When diagnostics are available, the chart header also displays the actual model input-history duration, row count and checkpoint reuse state.

The source audit now also displays the Initial Backfill status/chunk completion and the legacy-history import result, so the end-to-end data path can be checked in the dashboard itself rather than by running a separate diagnostic script.

## Data and model semantics preserved

- Collector V4 still requests 100 days from `zabbix.history_uint` in bounded chunks.
- Formula V4 still uses its configured 91-day history context.
- Baseline Builder and Formula V4 continue to use the shared Hot/Cold SQLite source adapter.
- `historical_backfill` and delayed/stale observed rows remain eligible historical telemetry.
- Future, conflict, interpolated and invalid rows remain excluded from model input but are retained for audit.
- No Baseline formula, S95 calculation, READY rule, model parameters or existing SQLite row is rewritten by these changes.
- No database or historical artifact is deleted.

## Verification

- Collector V4, recovery and legacy-import tests: passed.
- Baseline V4 source and source-history tests: passed.
- Dashboard startup and Formula V4 shadow/artifact tests: passed.
- Combined focused suite: **94 passed**.
- Python compileall: passed.
- A production Vite build was not run in this environment because `web-dashboard/node_modules` is not present. Run the normal `npm run build` in the project environment after extraction.

## Important limit of this audit

The submitted source archive does not contain the live SQLite databases (`data/bus/points.sqlite` or the per-graph V4 Hot/Cold databases and metadata). Therefore the source code path is audited, but the actual number and date span of historical rows on the user's server cannot be proven from this archive alone. The new collector will import the matching legacy history automatically if that Bus database is present on the server; otherwise it will perform/recover the direct 100-day Grafana backfill.
