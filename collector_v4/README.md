# Formula V4 Raw Collector

Separate new collector/storage implementation. It does not use legacy Bus/archive or historical CSV/Parquet paths.

**Graphs:** `shad_rubika_traffic` (itemid 771910) and `shad_rubika_sessions` (itemid 771818).

Each graph stores Hot and Cold in separate SQLite files under `data/graphs/<graph_id>/`. Hot retains the rolling 100-day source-timestamp window. Cold is retained indefinitely. Data is copied and value-verified in Cold before Hot deletion.

Run from repository root:
```bash
python -m collector_v4.collector
python -m collector_v4.collector --loop
python -m collector_v4.collector --graph shad_rubika_traffic
```
Uses existing Grafana credential resolution (`GRAFANA_USER` / `GRAFANA_PASSWORD` or config secrets). Initial collection requests 100 days in five-day chunks, with four bounded concurrent requests and up to three retries per failed chunk. Each completed chunk is committed immediately, so one failed range does not discard successful ranges. Subsequent collection uses a configurable 15-minute overlap by default (rather than re-downloading two days on every 120-second cycle). Exact timestamp uniqueness prevents duplicate storage. Every failed historical chunk is persisted in the graph-local recovery ledger and retried on later cycles, even after newer data has arrived. Conflicting values are logged to the graph-local conflicts table rather than overwriting original points.

Metadata records requested and actual initial-history bounds, coverage counts, Hot/Cold counts and collector status. Empty chunks are valid successes; datasource/query failures fail the run. A completely successful empty initial history is marked complete and subsequent cycles move to the short incremental tail instead of repeatedly scanning the full 100-day range. If initial chunks fail, their recovery ledger remains authoritative and the original `initial_collection.status` is promoted from `partial_history` to `success` only after all pending chunks recover. A per-graph OS file lock prevents a second collector process from working on the same graph concurrently. Operational run/successful-chunk ledgers are pruned after the configured retention (30 days by default); unresolved chunks are never pruned. Cadence estimation uses a bounded recent timestamp sample rather than sorting the lifetime Cold history on every cycle.

Before production: validate SQL query behavior and Grafana field extraction against the live datasource. The collector processes graph targets independently and bounds per-graph request concurrency. Chunk-level progress reports received, newly inserted, already-present, duplicate-in-batch, conflicting, invalid, retried and failed counts. The Grafana maxDataPoints hint follows the last observed cadence and uses a conservative 10-second fallback only before the first observations; it is not a timestamp acceptance rule. Source timestamps are preserved exactly. Newly fetched historical chunks are labeled `historical_backfill`; incremental observations exceeding `max_source_lag_seconds` (30 minutes by default) are labeled `stale`, and timestamps more than `future_timestamp_tolerance_seconds` (120 seconds by default) ahead of receive time are labeled `future_timestamp`. These quality labels do not rewrite or delete raw values; stale/future observations are excluded from Formula V4 calculations. Off-grid classification remains intentionally unassigned until a cadence/phase-neutral definition is validated. Coverage is an explicitly approximate, SQL-calculated estimate from unique timestamps and the median observed interval; no fixed timestamp phase or exact-second requirement is applied.
