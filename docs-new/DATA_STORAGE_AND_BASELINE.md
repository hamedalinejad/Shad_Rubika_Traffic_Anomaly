# Data Storage and Baseline Lineage Contract

## 1. Canonical storage map

| File / directory | Purpose | Write owner |
|---|---|---|
| `data/bus/points.sqlite` | Shared raw-point Bus. Each enabled Registry series writes to its declared `bus_table`. | Collector |
| `data/events/collector_events.sqlite` | Operational Collector events; kept separate from traffic samples. | Collector |
| `data/core/detections.sqlite` | Canonical rule evaluations (`evaluations` table). | Core |
| `data/core/alerts.sqlite` | Core retry/quarantine ledger and engine-state checkpoints. It is not an alert lifecycle database. | Core |
| `raw_collector/YYYY-MM-DD/{run_id}/` | Immutable downloaded CSVs, metadata sidecars, `collection_manifest.json` and progress for each History run. | **History Collector only** |
| `data/historical/{panel_folder}/` | Prepared History derived from a selected completed Raw History run; immutable versions plus a latest pointer. | Baseline Builder |
| `data/baseline/{panel_folder}/` | Immutable Baseline versions plus an active pointer consumed by Core. | Baseline Builder |

History Collector is the only component allowed to issue historical Grafana queries or
write new raw History files. Its configured output root defaults to `raw_collector/`,
with each run isolated under `YYYY-MM-DD/{run_id}/`. A run manifest records each
panel's CSV and metadata sidecar path, row count, checksum and status.

Baseline Builder is strictly a consumer of completed History runs. Manual mode
uses the explicitly selected raw run or a previously prepared History version;
automatic selected/all/new-DCN modes choose the latest completed downloaded run
for each eligible Series. Baseline creation must never launch History Collector,
send Grafana queries, or create new files under `data/raw/`.

The old `data/raw/` tree is a read-only compatibility source for discovering
historical runs created by earlier deployments. It is not a write destination.
New raw extracts continue to use the versioned `__rawv2__` filename segment,
preserving older immutable CSVs while recording Grafana RefID + frame +
field/label identity in `series_name` and the metadata sidecar.

The Collector Registry (`config/collector.json`) is the source of truth for
`series_id`, `bus_table`, `baseline_folder`, query file and dashboard source
identity. Folder and table names must never be inferred from a query filename.

## 2. SQLite identity and retention rules

### Point Bus

Logical raw sample identity is:

`(series_id, source_timestamp_ms)`

The SQLite compatibility columns `timestamp_ms` and `value` must remain equal
to canonical `source_timestamp_ms` and `value_raw`. Duplicate inserts are
idempotent. A conflicting value at the same logical timestamp is reported; the
first stored raw value is not silently overwritten.

New points carry:
- `query_identity`: Registry `source_query_key` (or the query filename fallback)
- `query_hash`: SHA-256 of the exact Registry query JSON file
- `grid_status`: `on_grid` / `off_grid`
- collection time, source lag and RawPoint schema version

Existing Bus rows are not assigned a newly computed query hash: the current
query file may differ from the query that originally produced those rows.

### Evaluations

Logical Evaluation identity remains:

`(series_id, source_timestamp_ms, rule_id, rule_version)`

Every new Evaluation also records `bus_table`, `point_id`, `query_identity`,
`query_hash` and `grid_status`, alongside the existing Baseline ID, rule
version, configuration revision and detailed threshold/reason payload.

The additive schema migration preserves old rows and creates a SQLite backup
before adding columns. Older Evaluation rows naturally have NULL provenance
columns because their original query hash cannot be reconstructed reliably.

### Core operational state

`core_processing_failures` identifies a failed raw point by
`(bus_table, bus_id)`; the table name is necessary because point IDs are only
unique inside one Bus table. `core_engine_state` stores durable per-series
checkpoints. These are operational ledgers, not traffic history.

## 3. Versioned history and Baseline naming

The History Collector raw run and the Baseline Builder's prepared History
version are separate, immutable stages. Baseline runs retain the prepared input
independently of the mutable latest Parquet mirror:

```text
data/historical/{panel_folder}/
  active.json
  {series_id_lower}_historical.parquet       # compatibility/latest mirror
  versions/{history_run_id}/
    historical.parquet
    historical.csv                           # when available
    manifest.json

data/baseline/{panel_folder}/
  active.json
  baseline_current.parquet                   # export/compatibility mirror
  versions/{baseline_id}/
    baseline.parquet
    manifest.json
```

Version IDs are unique per run. Existing versions are never overwritten.
`active.json` is the only pointer to the currently selected version; a failed
build must not replace the last good Baseline. The legacy
`baseline_current.parquet` mirror is eligible only in a folder with no finalized
version directories. If version directories exist but `active.json` is missing,
Core fails closed instead of guessing that the mutable mirror is current.

The History Collector `collection_manifest.json` records the exact query selection,
requested range, per-panel result, raw CSV and metadata sidecar paths, row counts,
content checksums, query-definition hashes and final run status.

Each prepared History version manifest records:
- Registry Series, panel folder and dashboard/panel/datasource identity;
- exact query-file SHA-256 and SQL request hashes, with the complete Query JSON
  copied into the immutable History version as `query_definition.json`;
- the source History run ID, collection manifest path and checksum;
- raw CSV and metadata sidecar paths + SHA-256, without copying or rewriting
  the raw source files;
- prepared Parquet/CSV checksums and row/time range;
- validation result, duplicate/conflict counts and gap-fill policy;
- hashes of the Collector Registry, Core config, Baseline config and
  Baseline preparation config.

The Baseline manifest carries this lineage forward (including the archived Query
JSON snapshot and its checksum) and adds its own artifact
checksum, window, minimum READY sample count and slot-quality metrics.
Core validates the Baseline artifact, lineage manifest and Query definition
before activation. Full source-file hashing belongs to the explicit health /
maintenance workflow, not every Core restart.

## 4. Baseline calculation contract

- Timezone: `Asia/Tehran`, using the full IANA historical rules. The `tzdata`
  dependency is required for Windows hosts without an operating-system IANA
  database; a fixed UTC+03:30 fallback is not valid for historical data that
  includes Iran's 2022 daylight-saving period.
- Weekly grouping: Saturday-based weekday index.
- Slot duration: 2 minutes, with the configured phase at :01/:03/:05 etc.
- Group key: `series_id + weekday_index + slot_index`.
- Raw source timestamps and values are never rewritten to fit the grid.
- Slot mapping is derived separately; multiple samples on one date/slot are
  reduced to the latest source observation for that date/slot.
- Each automatic Baseline input must resolve to exactly one Grafana query RefID
  and exactly one output series. Multi-query or multi-series panel outputs are
  rejected rather than silently pooled into a false reference; they need an
  explicit one-series Registry mapping before they can be baselined.
- Interpolated and conflicting observations are excluded from statistics.
  Repaired/unknown legacy observations are explicitly counted in provenance.
- A slot is READY only when its own weekday/slot group has at least the
  configured `min_samples_ready` observations (currently 3).
- A fixed Baseline window is a maximum lookback. Available History may be
  shorter than the requested window, but it must span at least
  `7 × min_samples_ready` days so each weekday/slot group can have that many
  weekly recurrences. The actual span is recorded and is never represented as
  complete coverage of the requested interval.
- The configured `window.minimum_coverage_ratio` is a quality-warning target,
  not a second all-or-nothing READY gate. Per-group sample counts determine
  READY/INSUFFICIENT; under-sampled groups remain unavailable. Reports expose
  requested-window coverage, effective actual span, effective sample coverage,
  observed slot coverage, READY coverage and per-weekday coverage. The legacy
  `ready_ratio` remains READY / observed groups for compatibility.
- Statistics retained are median, MAD, P10, P90, count and status. Core's
  current Baseline rule consumes the READY median; descriptive statistics
  must not be represented as active detectors unless a rule explicitly uses
  them.
- Automatic Baseline mode selects only enabled Registry Series whose query files
  are configured in History Collector **and** already have a completed raw
  History run. The newest completed run is selected independently per Series.
  A missing History run is a visible precondition failure; Baseline must not
  download it or query Grafana.

## 5. Operational verification

Database and artifact verification must remain part of the existing Core /
System Health workflow. Do not add standalone maintenance scripts under
`scripts/` for this purpose. Database checks must use read-only SQLite
connections while the services are running; any schema migration remains owned
by the component that owns that database.

The Registry, Bus, Evaluation, History and Baseline checks should be surfaced
through their existing modules and health reporting path. A health report must
identify the exact database path, table, series and provenance link involved;
it must never silently repair or rewrite production data.

## 6. Important migration note

This repository does not contain the live SQLite files from the Windows server.
The code and schemas can be audited here, but actual row counts, file integrity,
WAL state, missing samples and per-panel Baseline coverage must be established
against the real `data/` directory through the existing health workflow.
