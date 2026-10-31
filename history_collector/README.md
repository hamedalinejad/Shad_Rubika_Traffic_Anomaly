# Standalone History Collector

This module is intentionally independent from `collector/`, `src/`, the application runtime, the SQLite bus, and the dashboard. It uses Python's standard library only. To discover panel definitions, it reads only JSON files in the configured query directory (default: the project's `config/queries/`). It does not read `config/collector.json` to discover panels.

## 1. Configure the run

Edit `history_collector/config.json` before starting:

- `timezone`: timezone used for timestamps without an explicit offset. Default: `Asia/Tehran`.
- `range.start` and `range.end`: exact history range, as ISO datetimes such as `2026-07-05T00:01:00`.
- `range.end_inclusive`: `true` includes the final second; `false` treats the end as exclusive. The Zabbix `clock` column stores epoch seconds.
- `source.queries_dir`: panel query JSON directory; default is `config/queries`.
- `source.panel_files`: a list of query filenames or filename stems. Set it to `["*"]` to select every `*.json` file. The default selects only `shad_traffic_query.json`, preventing accidental queries against every panel.
- `output.directory`: destination directory; default is project-root `raw_collector/`.
- `output.panel_subdirectories` (optional): map a query filename or stem to a safe one-level subfolder under `output.directory`. Baseline Creator uses this to write each panel to its Core-mapped `data/raw/<panel_folder>/`; without this setting, the original flat output layout is unchanged.
- `output.overwrite_existing`: defaults to `false`; existing files are never replaced accidentally.
- `grafana`: independent URL, timeout, TLS validation, retries, response-size bound and credential environment variable names.

Credentials are read from the configured environment variables (defaults `GRAFANA_USER` and `GRAFANA_PASSWORD`) or from `config/secrets.json` / `config/secrets.local.json`. Credential values are never printed. Do not commit local secrets files.

### Examples for selecting panels

One panel:

```json
"panel_files": ["shad_traffic_query.json"]
```

Several panels:

```json
"panel_files": ["shad_traffic_query.json", "shad_traffic_in_query.json"]
```

All query files (the command line will still ask separately about each one):

```json
"panel_files": ["*"]
```


### Per-panel output folders

For an automated multi-panel workflow, the output block may include:

```json
{
  "directory": "data/raw",
  "panel_subdirectories": {
    "shad_traffic_query.json": "shad_traffic",
    "mci_tohid_fg_sessions_re608.json": "mci_tohid_fg_sessions_re608"
  }
}
```

The collector writes each CSV and companion metadata file under its mapped folder. Folder values are restricted to a single safe folder name; path traversal is rejected. If this setting is absent, existing History Collector runs continue to write into one flat output directory.

## 2. Run

From the repository root in PowerShell:

```powershell
python -m history_collector
```

The direct runner is also available:

```powershell
python history_collector\run.py
```

Preview the selected panels, date bounds and generated SQL without contacting Grafana or writing files:

```powershell
python -m history_collector --dry-run
```

Override the configured panel selection from the command line:

```powershell
python -m history_collector --panel shad_traffic_query.json --panel shad_traffic_in_query.json
```

`--yes` explicitly bypasses interactive confirmations. Use it only after checking the selected panels and time range.

## 3. Per-panel confirmation and output

The command line presents each valid selected query file and asks:

```text
Download this panel's history? [y/N]:
```

Only `y` or `yes` confirms that panel. `n`, an empty answer, invalid answers after the configured retry count, and unavailable interactive input all skip it safely.

The collector saves CSV files in project-root `raw_collector/`. File names include the panel and configured range. CSV columns are:

1. `timestamp_ms` — epoch milliseconds.
2. `value` — raw numeric measurement text; no normalization, scaling or unit conversion is applied.
3. `timestamp_utc` and `timestamp_local` — audit-friendly timestamps.
4. `series_name` — source field alias; supports multiple measurement columns.

When enabled, a companion `.metadata.json` stores the source query-file hash, collection range, point count, skipped malformed pairs, timestamp coverage and output filename. CSV and metadata are written through temporary files and renamed into place to avoid leaving partially written output on interruption. Existing output is not overwritten by default.

## 4. Query handling, resilience and limits

- Each selected query file must contain a non-empty `queries` array. Every query must define `datasource.uid` and a single read-only `SELECT` statement that exposes the Zabbix `clock` column.
- The date bounds are inserted into the SQL as epoch seconds. Existing filters are parenthesized, so an `OR` condition cannot bypass the time window.
- Existing `ORDER BY`, `LIMIT` and `OFFSET` clauses are removed before querying so history is not truncated by a panel's short live-view limit. Results are sorted chronologically locally.
- Timeout, authentication, HTTP/network errors, invalid JSON, invalid query files, oversized responses and file-write errors are reported clearly. A failed panel does not need to stop other approved panels; set `runtime.continue_on_panel_error` to `false` to stop after the first collection failure.
- The sample date range in `config.json` is an example based on the currently used project history interval. Review it before each collection run.
- Some Windows installations lack an IANA timezone database. If `Asia/Tehran` cannot be loaded, the module falls back to fixed UTC+03:30 for recent data. Install `tzdata` if collecting historical dates that may have different timezone offsets.

## 5. Unit tests

These offline tests need no Grafana connection:

```powershell
python -m unittest discover -s history_collector\tests -v
```


## All 28 panels

`config.json` → `source.panel_files` lists every enabled collector series query file.
`source.series_catalog` maps each file to `series_id` / panel title for confirmation prompts.

Interactive mode (default):

```text
python -m history_collector
```

You will be asked **y/N for each panel** before any download.

Skip prompts only when intentional:

```text
python -m history_collector --yes
python -m history_collector --panel shad_traffic_query.json
python -m history_collector --panel mci_tohid_fg_sessions_re608.json --panel shad_sessions_query.json
```
