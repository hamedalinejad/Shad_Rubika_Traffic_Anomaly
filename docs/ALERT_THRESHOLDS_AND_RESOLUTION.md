# Alert thresholds & exit from CRITICAL

## Where to configure

| Level | Path in `config/core.json` |
|-------|----------------------------|
| Global default | `ops_monitor.point_change` / `ops_monitor.missing_data` / `ops_monitor.flatline` |
| **Per panel / series** | `ops_monitor.series_overrides.<SERIES_ID>` |

Example:

```json
"series_overrides": {
  "SHAD_RUBIKA_TRAFFIC": {
    "expected_lag_seconds": 360,
    "point_change": {
      "enabled": true,
      "high_pct": 20.0,
      "low_pct": -20.0,
      "critical_pct": 30.0,
      "warn_after_hits": 1,
      "critical_after_hits": 2,
      "resolve_after_ok_hits": 2
    },
    "missing_data": {
      "enabled": true,
      "warn_after_missed_slots": 2,
      "critical_after_missed_slots": 3,
      "expected_lag_seconds": 360,
      "lag_slack_seconds": 120
    }
  }
}
```

Override keys **merge on top of** the global rule object. Only fields you set are replaced.

---

## Point-change (SPIKE_UP / SPIKE_DOWN)

### Enter WARNING
- Adjacent point vs previous changes by ≥ `high_pct` or ≤ `low_pct`
- And consecutive hits in the **same direction** ≥ `warn_after_hits`

### Enter / stay CRITICAL
- Same-direction streak ≥ `critical_after_hits`, **or**
- Absolute change ≥ `critical_pct` (immediate critical by magnitude)

### Exit CRITICAL / WARNING (resolve) — standard path
1. A new point arrives with change **inside** the band `(low_pct, high_pct)`.
2. Counter `ok_streak` increments (only for comparable / adjacent points).
3. When `ok_streak ≥ resolve_after_ok_hits` → alert for that direction is **RESOLVED**.
4. State resets: `change_direction=null`, streaks=0.

Default `resolve_after_ok_hits = 1` means “first normal point clears”.  
For production noise control use **2** (two consecutive in-band points).

### Other resolve reasons
| Reason | Meaning |
|--------|---------|
| `back_within_threshold` | In-band recovery after enough OK hits |
| `direction_reversed` | SPIKE_UP then SPIKE_DOWN (or reverse) closes the previous direction first |
| `comparison_gap` | Gap too large for fair % compare; recovery still counted toward OK streak |

Out-of-order or duplicate timestamps **never** resolve or open alerts.

---

## Missing data (MISSING)

### Effective age
```
effective_age = max(0, now - last_point_ts - expected_lag_seconds - lag_slack_seconds)
missed_slots  = floor(effective_age / interval_seconds)
```

### Enter WARNING / CRITICAL
- `missed_slots ≥ warn_after_missed_slots` → warning  
- `missed_slots ≥ critical_after_missed_slots` → critical  

### Exit CRITICAL / WARNING
| Condition | Reason code |
|-----------|-------------|
| New accepted point for that series | `new_point_received` |
| Silence check finds age back inside lag budget | `within_lag_budget` |

There is no OK-streak for MISSING: the first valid fresh point clears it (industry standard for “link up”).

---

## Recommended profiles (already seeded)

| Family | high/low | critical_pct | critical_after_hits | resolve_after_ok_hits |
|--------|----------|--------------|---------------------|------------------------|
| SHAD traffic / sessions | ±20% | 30% | 2 | 2 |
| FG / FW / Edge sessions | ±30% | 40% | 2 | 2 |
| ASR RX/TX | ±25% | 35% | 2 | 2 |

Tune per `SERIES_ID` under `series_overrides` without code changes. Restart Core after editing `config/core.json`.
