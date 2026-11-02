# RETIRED — Legacy detector package

This directory is **not** part of the product evaluation path.

## Canonical rules (only)

| Rule ID | Family |
|---------|--------|
| `live.value_threshold` | LIVE |
| `live.change_pct_from_previous` | LIVE |
| `baseline.median_deviation` | BASELINE |

Implementation: `core/rules/canonical.py`  
Runtime entry: `core/pipeline.py` → `process_point`

Do **not** re-wire L1/L2/L3/L4 detectors into Collector, Core worker, API, or Dashboard.

See `docs-new/PROJECT_RULES.md` §7 and §11.
