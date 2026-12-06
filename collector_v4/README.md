# Formula V4 Raw Collector

The Formula V4 collector is an isolated raw-ingestion path. It writes per-graph Hot/Cold SQLite stores under `data/graphs/<graph_id>/`; it does not use the legacy Bus, archive, CSV, or Parquet paths.

**Configured graphs:** `shad_rubika_traffic` (itemid `771910`) and `shad_rubika_sessions` (itemid `771818`).

## Collection and recovery

Run from the repository root:

```powershell
python -m collector_v4.collector
python -m collector_v4.collector --loop
python -m collector_v4.collector --graph shad_rubika_traffic
```

Validate registry IDs, query-file paths and the exact local MySQL source definitions without contacting Grafana:

```powershell
python -m collector_v4.collector --check
```

The check validates unique graph/series IDs, ASCII-numeric Zabbix item IDs, query-file containment/existence, MySQL raw-table datasource metadata, and exact `zabbix.history_uint` item-ID agreement.

The first run requests the configured 100-day history in five-day chunks. Before any initial network request, the collector persists an `initial_backfill` marker. If the process is interrupted or a chunk fails, the next cycle enters recovery mode: it retries only the durable failed/in-progress chunks (bounded by `max_recovery_chunks_per_cycle`) and fetches the short incremental tail. Permanently blocked chunks require an explicit operator re-queue after the source/configuration issue is corrected. It does not restart the entire 100-day scan merely because no valid timestamp has yet been stored.

Chunk provenance is durable. A retry of an intentionally requested historical range remains `historical_backfill`; a late observation received during normal incremental collection is labeled `stale` when it exceeds `max_source_lag_seconds`. These states are not interchangeable. Stale and future observations remain stored for audit, but Formula V4 excludes them from model calculations.

A successful Grafana response completes its chunk even if the returned records contain duplicate conflicts or invalid points. Such findings remain visible as quality warnings; retrying the same successful source response cannot repair them. Failed network/HTTP/JSON requests stay in the recovery ledger. The ledger also keeps exhausted failures visible instead of silently treating the initial history as complete.

## Bounded resource use

- `max_concurrent_grafana_requests` is a process-wide semaphore shared by every graph and every chunk worker. Nested graph/chunk pools cannot multiply the number of active Grafana requests beyond this limit.
- Each graph's chunk responses are processed through a bounded in-flight window. Completed Future objects and large Grafana payloads are released before additional ranges are submitted.
- A response classified as payload-too-large (including HTTP 413) is recursively divided into smaller time ranges, down to `minimum_payload_chunk_seconds`. A truly oversized minimum range is recorded as blocked rather than retried unchanged.
- The loop targets `collection_interval_seconds` from cycle start, but always waits at least `minimum_cycle_pause_seconds` after an overrun. A slow cycle can no longer trigger an immediate zero-sleep restart.

Transient transport failures are retried with a bounded per-cycle policy and a cumulative 12-request ceiling. Permanent authentication, configuration, HTTP client, and query/schema failures are marked **blocked** instead of being repeated every two minutes. If an oversized response still fails at the configured minimum split size, that leaf is also blocked. When a parent range is split, every successful child is persisted even if a sibling fails; only the failed range remains unresolved.

Blocked and exhausted ranges remain visible in the recovery ledger and are not retried automatically. After correcting the Grafana/source/configuration issue, an operator can explicitly re-queue them:

```powershell
python -m collector_v4.collector --retry-exhausted
python -m collector_v4.collector --retry-exhausted --graph shad_rubika_traffic
```

## Timestamp and quality semantics

Source timestamps are preserved exactly. Shad/Rubika samples are expected on a 120-second grid with a 60-second phase (`00:01, 00:03, 00:05 ...`). Chunk diagnostics map each observation to its nearest expected slot only for coverage auditing; a few seconds of source delay are accepted, their offset is reported, and no point is rejected or rewritten because of phase. Internal missing slots and offsets above 30 seconds are quality warnings, not data-deletion or automatic transport-retry rules. Chunk boundaries are aligned to the expected phase so delayed samples do not straddle adjacent historical chunks.

Grafana's `maxDataPoints` hint uses the latest observed cadence when available and a conservative fallback before the first observations; it is not a timestamp acceptance rule. Each chunk is committed independently, so a failed range does not discard successful ranges.

## Baseline V4 SQLite source

`collector_v4/baseline_source.py` is the shared read-only source adapter for Baseline Builder, Live Formula and the Shad/Rubika `/api/points` route. It locks the Hot/Cold pair against insert/migration, opens both databases read-only, deduplicates identical Hot/Cold overlap, detects cross-store value mismatches, and writes immutable per-graph Parquet snapshots with an audit manifest. `historical_backfill` remains eligible. Conflict, stale, future and invalid rows are excluded from model input but are never removed from SQLite. The manifest includes per-database row counts/revisions, source time range, inclusion/exclusion counts, 2-minute slot coverage, timestamp offsets and a stable data-version ID.

## Storage

Each graph has Hot and Cold SQLite stores. Hot retains the rolling configured window; older points are copied and value-verified in Cold before deletion from Hot. Exact `value_raw` text is retained alongside the floating-point analytical column. Exact raw values cannot be reconstructed for legacy rows whose source text was not retained before this schema existed.

A per-graph OS file lock prevents two Collector instances from writing the same graph concurrently. SQLite WAL, bounded metadata refresh, per-store counters and bounded recent-timestamp cadence estimation are retained. The timestamp primary key is already indexed by SQLite; a redundant second timestamp index is removed during store initialization. Cold migration uses bounded, full-row-verified batches and deletes the Hot copy only after timestamp, numeric/raw value, collection time, source lag, quality state and query provenance all match in Cold. A mismatch keeps the Hot row intact. The overall source record remains in one of the two databases.

Before production rollout, run the focused offline collector tests and validate Grafana query behavior against the live datasource. No raw database, artifact, or historical data needs to be deleted for these code changes.
