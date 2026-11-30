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
Uses existing Grafana credential resolution (`GRAFANA_USER` / `GRAFANA_PASSWORD` or config secrets). Initial collection requests 100 days, in daily chunks. Subsequent collection overlaps two days to recover gaps; timestamp uniqueness prevents duplicates. Conflicting values are logged to the graph-local conflicts table rather than overwriting original points.

Metadata records requested and actual initial-history bounds, coverage counts, Hot/Cold counts and collector status. Empty chunks are valid; datasource/query failures fail the run.

Before production: validate SQL query behavior and Grafana field extraction against the live datasource. The collector is intentionally sequential for the two initial graph targets to keep query load bounded.
