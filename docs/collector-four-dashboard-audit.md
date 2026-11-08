# Collector audit — four Grafana source exports

Audit scope: the four Grafana JSON exports under Other-Data, their query references, the live Collector Registry, every registered query file, and the History Collector selection.

## Source inventory

| Dashboard | Panels | Query references | Unique MySQL ItemIDs | Collector series |
|---|---:|---:|---:|---:|
| MCI-DC / DCN | 12 | 80 | 64 | 64 |
| MCI-WAN | 16 | 66 | 62 | 74 (62 MySQL + 12 WAF policies) |
| Rubika | 29 | 37 | 12 | 12 |
| Keyhan Users | 1 | 12 | 12 | 12 |
| **Total** | **58** | **195** | **150** | **162** |

The source query-reference count is not expected to equal the Registry row count: DCN mirrors 16 series across two panels, MCI-WAN has three aggregate WAF discovery queries expanded into twelve policy-specific queries, and Rubika contains current/stat, max-ranking and historical-comparison queries that are not independent live sample streams.

## Coverage and query contracts

- Registry: 162 rows, 162 enabled.
- Collector query files: 162/162 validated.
- History Collector query selection: 162/162 registered enabled series.
- MySQL live query contract: one query per series, MySQL datasource UID 32DK0lc4z, zabbix.history_uint, original epoch-millisecond clock, exact ItemID, exact canonical value alias, ORDER BY clock DESC, finite LIMIT 1..100.
- WAF live query contract: one MSSQL query per policy, datasource UID 7xyVBsZSk, explicit DATEADD(MINUTE, -210, dt) time bounds, exactly one $__timeFrom() and $__timeTo(), chronological ORDER BY dt ASC, and device scope matching the source panel.
- History Collector uses the same query files but strips live ORDER BY/LIMIT and injects bounded historical clock ranges for the 20 new Rubika/Keyhan files. These files are now included in history_collector/config.json.

## Findings in the source Grafana exports

### Query-builder state drift

62 rawQuery=true entries have query-builder ItemID metadata that disagrees with their rawSql:

| Dashboard | Mismatched entries |
|---|---:|
| MCI-DC / DCN | 31 |
| MCI-WAN | 8 |
| Rubika | 11 |
| Keyhan Users | 12 |
| **Total** | **62** |

For these entries Grafana's checked-in rawSql is the execution source because rawQuery=true; the Collector query files are built and checked against that SQL. The stale builder metadata is retained as an explicit warning rather than silently treated as the executed ItemID. It should be reconciled in the Grafana dashboards before switching those queries back to builder mode.

### MCI-WAN unresolved source identity

Panel 17, MCI - Tohid - DDOS-806, contains:

- Ref A: ItemID 684061, alias s.1
- Ref B: ItemID 684061, alias s.2

The Collector registers Ref A only. Ref B is intentionally not given a second Collector series because that would duplicate the same source ItemID under another label. The correct ItemID for s.2 must be confirmed from Grafana/Zabbix; no replacement ID is guessed.

### Rubika query classification

All 37 references are accounted for:

- 12 chronological time-series references map to the 12 live Collector series.
- 2 Timeshift references are historical comparisons.
- 11 single-value current/stat references are display-only.
- 12 ORDER BY value DESC references are maximum/ranking panels, not latest chronological samples.

The source export has two legacy alias spellings (Shad-Trraffic and Shad-Trraffic_IN) that differ from the canonical Collector axes. The original aliases are retained as source metadata; the Collector query files use the canonical axis names.

### DCN duplicate panel references

The two TDC panels (11 and 12) contain the same 16 ItemID/alias query pairs. Registry rows explicitly list both source panel IDs, so this is represented as mirrored dashboard coverage rather than 16 additional Collector series.

### WAF mapping

The three Grafana WAF top-policy discovery references (one TDC and two BDC) expand to twelve policy-specific Collector queries. The individual queries preserve the outer device scope from the source panel and use the corrected shifted-time filter. The Registry's active state and operational notes have been reconciled so enabled WAF series are no longer described as currently disabled.

### Grafana transformation defects

The audit also inspects panel transformations, not only SQL:

- DCN panels 4–10 use a MySQL FROM_UNIXTIME format of %y - %m - %d %h:%i - %p, but the Grafana convertFieldType transformation declares YYYY-MM-DD HH:mm-am. The two formats are incompatible. The Collector query files for these signals return numeric clock milliseconds, so this is a source-dashboard display issue rather than a live Collector timestamp issue.
- Rubika panel 5 has a convertFieldType rule with an empty targetField. Panel 6 asks Grafana to convert clock*1000 although its current-value SQL selects only value. These are stale/ineffective transformations on display-only current panels.
- MCI-WAN panel 17 calculates a row sum across s.1–s.8 while s.1 and s.2 both use ItemID 684061. That transformation double-counts the same source ItemID. The correct ItemID for s.2 remains unresolved.
- MCI-WAN panel 23 also calculates a derived row sum. Collector currently persists the raw input series, not a separate derived-sum series; the dashboard audit makes that distinction explicit.

## Runtime diagnostics

Each live series now logs its final state, attempts, total elapsed time, endpoint-slot wait, accumulated attempt time, accumulated successful Grafana query time, timestamp, lag and insertion outcome. Each cycle logs total query time, p95 successful query latency, aggregate queue wait and the ten slowest series. This is intended to make the next server log sufficient to distinguish slow Grafana requests, queue pressure, freshness retries, source-empty responses and local processing time.

## Capacity

- parallel.max_workers = 256
- parallel.max_per_endpoint = 200
- endpoints.main.max_concurrent_requests = 200
- Runtime hard ceiling: 256 workers / endpoint requests.
- Cycle budget remains bounded below the 120-second poll grid.

The 256-worker global pool is constrained to 200 concurrent requests per endpoint. Actual sustainable throughput must still be measured against the production Grafana/MSSQL/Zabbix environment.

## Remaining external confirmation

The only unresolved source identity in the four exports is MCI-WAN panel 17 Ref B (s.2, ItemID 684061). The audit exposes it as a warning and prevents a guessed mapping. A live production run is still required to verify actual Zabbix sample availability and latency.


## Follow-up remediation — 2026-11-09

### Multi-row Grafana intake

Live intake extracts every usable time/value pair from the bounded Grafana response, deduplicates timestamps, sorts the batch oldest-to-newest, and publishes every row to SQLite Bus. The existing unique key `(series_id, timestamp_ms)` keeps overlapping ten-row windows idempotent. The newest sample still controls freshness retries; historical backfill does not falsely satisfy the wait-for-next-live-sample rule. `extract_last_point` remains as a compatibility wrapper.

### Zabbix numeric history table selection

The five enabled items now resolve `items.value_type` and left-join only the matching numeric history table (`history` for float or `history_uint` for unsigned values): `819522`, `819553`, `819593`, `819596`, and `667134`. Numeric floats are stored in `history`; unsigned numeric values are stored in `history_uint`. Only the applicable table should return rows. Actual value_type and sample availability remain unverified until the read-only diagnostic is run on live Zabbix.

### DDOS-806 panel 17 — s.2 unresolved

The Grafana export still assigns ItemID `684061` to both refs A/s.1 and B/s.2. The Collector retains only the established s.1 mapping. `684069` is listed as a diagnostic candidate only; it is not registered or collected until Zabbix host, item name/key, value_type and samples confirm that it is DDOS-806 s.2.
