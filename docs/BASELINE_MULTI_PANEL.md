# Multi-panel baseline comparison (Core)

## Flow

1. Collector writes live points per `series_id` into the bus SQLite tables.
2. Core ops_monitor still checks spikes / missing / flatline (baseline-independent).
3. If `baseline_detect.enabled` and `series.{SERIES_ID}.enabled`, Core also runs L1/L2/L3 against the baseline slot for that weekday+slot.
4. Baseline files are loaded from:

   - `data/baseline/{panel_folder}/baseline_current.parquet` (preferred)
   - legacy `data/baseline/baseline_current.parquet`

5. Mapping collector series → folder is `config/core.json` → `baseline.panel_map`.

## Thresholds (per series)

```json
"series": {
  "MCI_TOHID_FG_SESSIONS_RE608": {
    "enabled": true,
    "detectors": {
      "l1_pct": { "enabled": true, "high_pct": 25.0, "low_pct": -25.0 },
      "l2_robust_z": { "enabled": true, "z_threshold": 2.8 },
      "l3_quantile": { "enabled": true }
    },
    "alert_policy": { "enabled": true, "min_methods_agree": 2 }
  }
}
```

Global defaults live under `defaults.detectors` / `defaults.alert_policy`.
Per-series keys override defaults only for fields you set.

## Adding a new panel later

1. Put historical CSV in `data/raw/{folder}/`
2. Run prepare + build baseline (menu) for that folder
3. Ensure `baseline.panel_map` has `"COLLECTOR_SERIES_ID": "{folder}"`
4. Ensure `series.COLLECTOR_SERIES_ID.enabled = true` with desired thresholds
5. Restart Core (`run_core.py loop`)

No code change required for a new panel once the baseline file exists and the map entry is present.

## Automatic creator (menu 11)

See `src/baseline_creator.py` and `config/baseline_creator.json`. Interpolated points are excluded from baseline statistics.
