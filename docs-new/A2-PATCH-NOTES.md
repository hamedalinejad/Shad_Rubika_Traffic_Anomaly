# A2.1 / A2.2 — patch notes for runner + collector.json

کد اصلی تقریباً درست بود. این دو تغییر کوچک باقی مانده روی `collector/runner.py` و `config/collector.json`:

## 1) `collector/runner.py` — cmd_status

جایگزین کنید:

```python
        ("Offset", f"{poll.get('slot_offset_seconds', 45)}s"),
```

با:

```python
        ("Collect delay", f"{SeriesSchedule.from_cfg(cfg, (series[0] if series else None)).collect_delay_seconds}s"),
```

## 2) `collector/runner.py` — off_grid detail

جایگزین کنید:

```python
            detail={"timestamp_ms": grid.timestamp_ms, "offset_ms": grid.offset_ms},
```

با:

```python
            detail={
                "timestamp_ms": int(ts_raw),
                "value_raw": val,
                "offset_ms": int(grid.offset_ms),
                "phase_sec": int(phase_sec),
                "reason": "off_grid",
                "query_file": str(series.get("query_file") or ""),
                "endpoint": str((resolve_endpoint(cfg, series) or {}).get("_endpoint_name") or series.get("endpoint") or ""),
            },
```

## 3) `config/collector.json`

- از `poll` کلید `slot_offset_seconds` را حذف کنید.
- از `events.policy` کلید `snap_event_min_offset_sec` را حذف کنید.
- در `events.catalog`: کلید `ts_snapped` را حذف و اضافه کنید:
  `"off_grid_sample": "Source timestamp off grid; point not written to Bus"`

## انجام‌شده روی Git

- `collector/events.py` — `ts_snapped` → `off_grid_sample` (و fix syntax)
- `docs-new/A2.1-RESULT.md`, `A2.2-RESULT.md`, `TASK-STATUS.md`

پس از اعمال دو فایل بالا، A2.1 و A2.2 کامل است.
