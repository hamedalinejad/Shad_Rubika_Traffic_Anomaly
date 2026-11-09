# Data Storage and Baseline Lineage Contract

## 1. Canonical storage map

| File / directory | Purpose | Write owner |
|---|---|---|
| `data/bus/points.sqlite` | Shared raw-point Bus. Each enabled Registry series writes to its declared `bus_table`. | Collector |
| `data/events/collector_events.sqlite` | Operational Collector events; kept separate from traffic samples. | Collector |
| `data/core/detections.sqlite` | Canonical rule evaluations (`evaluations` table). | Core |
| `data/core/alerts.sqlite` | Core retry/quarantine ledger and engine-state checkpoints. It is not an alert lifecycle database. | Core |
| `data/raw/{panel_folder}/` | Immutable CSV + metadata sidecar used by automatic Baseline creation. | History Collector / Baseline Creator |
| `data/historical/{panel_folder}/` | Prepared history, now retained as immutable versions plus a latest pointer. | Baseline Creator |
| `data/baseline/{panel_folder}/` | Immutable Baseline versions plus an active pointer consumed by Core. | Baseline Creator |
| `data/reports/storage_audit/` | Versioned and latest read-only storage audit reports. | Storage audit utility |

New raw extracts use a versioned `__rawv2__` filename segment. This keeps
legacy immutable CSVs intact while the extractor records Grafana RefID + frame +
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

Automatic Baseline runs retain the prepared input independently of the mutable
latest Parquet mirror:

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
build must not replace the last good Baseline.

Each automatic history manifest records:
- Registry series and panel folder;
- dashboard/panel/datasource identity;
- exact query-file SHA-256 and SQL request hashes, with the complete Query JSON
  copied into the immutable history version as `query_definition.json`;
- raw CSV and metadata sidecar paths + SHA-256;
- exact History Collector run and manifest checksum;
- prepared Parquet/CSV checksums and row/time range;
- validation result, duplicate/conflict counts and gap-fill policy;
- hashes of the Collector Registry, Core config, Baseline config and
  Baseline Creator config.

The Baseline manifest carries this lineage forward (including the archived Query
JSON snapshot and its checksum) and adds its own artifact
checksum, window, minimum READY sample count and slot-quality metrics.
Core validates the Baseline artifact, lineage manifest and Query definition
before activation. Full hashing of large source files is performed by the
read-only audit utility, not on every Core restart.

## 4. Baseline calculation contract

- Timezone: `Asia/Tehran`.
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
- Coverage is measured against each series' Registry source cadence, not a
  universal 5,040-slot denominator: expected slots/day is
  `min(720, ceil(86400 / source_interval_seconds))`. Reports expose observed
  slot coverage, READY coverage, and per-weekday coverage. The legacy
  `ready_ratio` remains READY / observed groups for compatibility.
- Statistics retained are median, MAD, P10, P90, count and status. Core's
  current Baseline rule consumes the READY median; descriptive statistics
  must not be represented as active detectors unless a rule explicitly uses
  them.
- Automatic Baseline mode selects enabled Registry series whose query files
  are configured in History Collector. The current Registry/History Collector
  alignment must be checked by the audit before assuming all enabled series
  have usable history.

## 5. Read-only database and artifact audit

Run on the Windows host from the project root (or invoke by full path):

```powershell
python scripts/audit_storage.py
```

The utility does not modify any SQLite database or source artifact. After deploying
these changes, start Core once so its additive Evaluation schema migration can
run (it makes a SQLite backup first), then run the audit. It checks:
- SQLite `integrity_check`, journal mode, file/WAL/SHM sizes and tables;
- Registry-to-Bus table mapping, required columns and unique keys;
- duplicate source keys, raw timestamp/value alias mismatches, null fields,
  pending/processed counts and query-hash coverage;
- Evaluation results, source-point/query provenance coverage, and sampled
  cross-database links from Evaluation rows back to exact Bus points;
- Core retry/quarantine state and malformed sampled event details;
- active Baseline/history pointers, version counts, artifact checksums,
  query definition hashes and full source-lineage checksums.

Reports are written to:
- `data/reports/storage_audit/latest.json`
- `data/reports/storage_audit/storage_audit_{UTC timestamp}.json`

A non-zero exit code means one or more issues need review. Missing Baselines or
history versions are reported as coverage gaps; they are not silently treated
as valid artifacts.

## 6. Important migration note

This repository does not contain the live SQLite files from the Windows server.
The code and schemas can be audited here, but actual row counts, file integrity,
WAL state, missing samples and per-panel Baseline coverage must be established
by running `scripts/audit_storage.py` against the real `data/` directory.
