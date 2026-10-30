"""Historical Shad/Rubika reference data helpers.

The public server wrappers inject their original helper/config namespace on
entry. The extracted functions call each other locally, while tests may still
patch the corresponding wrappers on the server module.
"""
from __future__ import annotations

from typing import Any

_EXTRACTED = frozenset({
    "_historical_data_path",
    "_slot_index_iran",
    "_grid_minute_pair",
    "_load_historical_records",
    "_historical_weekday_comparison",
})


def invoke(services: dict[str, Any], function_name: str, *args, **kwargs):
    if function_name not in _EXTRACTED:
        raise ValueError(f"Unknown historical service: {function_name}")
    globals().update({
        name: value
        for name, value in services.items()
        if not name.startswith("__") and name not in _EXTRACTED
    })
    return globals()[function_name](*args, **kwargs)


def _historical_data_path() -> Path:
    """Prefer parquet, then CSV, under common project locations."""
    names = (HISTORICAL_PARQUET_NAME, HISTORICAL_CSV_NAME)
    dirs = (
        PROJECT_ROOT / "data" / "historical",
        PROJECT_ROOT / "data" / "raw",
        PROJECT_ROOT / "data",
        PROJECT_ROOT,
    )
    for directory in dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return PROJECT_ROOT / "data" / "historical" / HISTORICAL_PARQUET_NAME


def _slot_index_iran(local: datetime) -> int:
    """2-minute slot index in Iran local wall clock (00:00=0, 00:01=0, 00:02=1, ...)."""
    return (int(local.hour) * 60 + int(local.minute)) // 2


def _grid_minute_pair(local: datetime) -> tuple[int, int]:
    """Floor to the active 2-minute grid used by SHAD (:01/:03/... or even minutes)."""
    total = int(local.hour) * 60 + int(local.minute)
    # Snap to nearest lower odd-minute grid first (collector phase_minute_mod=1),
    # then even grid as fallback key material.
    odd_floor = total if (total % 2 == 1) else max(0, total - 1)
    even_floor = total if (total % 2 == 0) else max(0, total - 1)
    return odd_floor, even_floor


def _load_historical_records() -> dict:
    """Load historical traffic rows; cache until file size/mtime changes."""
    path = _historical_data_path()
    try:
        relative = str(path.relative_to(PROJECT_ROOT)) if path.is_relative_to(PROJECT_ROOT) else str(path)
    except Exception:
        relative = str(path)

    if not path.is_file():
        return {
            "available": False, "path": relative, "rows": 0,
            "coverage_start": None, "coverage_end": None,
            "error": (
                "Historical file not found. Expected data/historical/"
                + HISTORICAL_PARQUET_NAME + " or " + HISTORICAL_CSV_NAME
            ),
            "records": [],
        }
    try:
        stat = path.stat()
    except OSError as exc:
        return {
            "available": False, "path": relative, "rows": 0,
            "coverage_start": None, "coverage_end": None,
            "error": "Cannot inspect historical file: " + str(exc), "records": [],
        }

    if (
        _HISTORICAL_CACHE.get("path") == str(path.resolve())
        and _HISTORICAL_CACHE.get("mtime_ns") == stat.st_mtime_ns
        and _HISTORICAL_CACHE.get("size") == stat.st_size
        and _HISTORICAL_CACHE.get("records") is not None
        and not _HISTORICAL_CACHE.get("error")
    ):
        cached = dict(_HISTORICAL_CACHE)
        cached["path"] = relative
        return cached

    try:
        import pandas as pd

        suffix = path.suffix.lower()
        if suffix == ".parquet":
            try:
                frame = pd.read_parquet(path)
            except Exception:
                # Explicit pyarrow path for environments where engine discovery fails.
                import pyarrow.parquet as pq
                frame = pq.read_table(path).to_pandas()
        else:
            frame = pd.read_csv(path)

        if frame is None or frame.empty:
            raise ValueError("Historical file contains zero rows.")

        # Normalize columns
        cols = {str(c).strip(): c for c in frame.columns}
        lower = {str(c).strip().lower(): c for c in frame.columns}

        def pick(*names: str):
            for name in names:
                if name in cols:
                    return cols[name]
                if name.lower() in lower:
                    return lower[name.lower()]
            return None

        timestamp_column = pick(
            "timestamp_ms", "timestamp", "clock*1000", "datetime_iran", "datetime", "time"
        )
        value_column = pick(
            "value", "traffic", "traffic_value", "bytes",
            "Shad-Trraffic", "Shad-Traffic", "shad-traffic", "Shad-Trraffic".lower(),
        )
        if timestamp_column is None or value_column is None:
            raise ValueError(
                "Historical file must contain timestamp_ms/timestamp and value/traffic columns. "
                f"Found: {list(frame.columns)[:12]}"
            )

        timestamp_values = frame[timestamp_column]
        if str(timestamp_column).lower() in {"timestamp_ms", "clock*1000"} or (
            pd.api.types.is_numeric_dtype(timestamp_values)
            and not str(timestamp_column).lower().startswith("datetime")
        ):
            timestamp_numbers = pd.to_numeric(timestamp_values, errors="coerce")
            valid_sample = timestamp_numbers.dropna()
            if not valid_sample.empty and abs(float(valid_sample.iloc[0])) < 100_000_000_000:
                ts_ms_values = timestamp_numbers * 1000
            else:
                ts_ms_values = timestamp_numbers
        else:
            parsed = pd.to_datetime(timestamp_values, errors="coerce", utc=True)
            # If values are naive Iran-local strings, interpret as Iran then convert.
            if parsed.isna().all():
                parsed = pd.to_datetime(timestamp_values, errors="coerce")
                if getattr(parsed.dt, "tz", None) is None:
                    # treat as Iran local wall time
                    parsed = parsed.dt.tz_localize(
                        "Asia/Tehran", ambiguous="NaT", nonexistent="NaT"
                    ).dt.tz_convert("UTC")
            ts_ms_values = parsed.astype("int64", copy=False) // 1_000_000
            ts_ms_values = ts_ms_values.where(parsed.notna())

        values = pd.to_numeric(frame[value_column], errors="coerce")
        slot_col = pick("slot_index")
        weekday_col = pick("weekday_index")

        records = []
        seen: dict[int, dict] = {}
        for idx, (ts_raw, value_raw) in enumerate(zip(ts_ms_values, values)):
            try:
                if pd.isna(ts_raw) or pd.isna(value_raw):
                    continue
                ts_ms = int(ts_raw)
                value_number = float(value_raw)
                if not (value_number == value_number and abs(value_number) != float("inf")):
                    continue
                value = int(value_number) if float(value_number).is_integer() else value_number
                local = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
                slot = _slot_index_iran(local)
                if slot_col is not None:
                    try:
                        raw_slot = frame.iloc[idx][slot_col]
                        if not pd.isna(raw_slot):
                            slot = int(raw_slot)
                    except Exception:
                        pass
                seen[ts_ms] = {
                    "timestamp_ms": ts_ms,
                    "value": value,
                    "date": local.strftime("%Y-%m-%d"),
                    "time": local.strftime("%H:%M"),
                    "weekday_index_python": local.weekday(),
                    "slot_index": slot,
                    "label_iran": local.strftime("%H:%M"),
                    "datetime_iran": local.strftime("%Y-%m-%d %H:%M:%S"),
                }
            except (TypeError, ValueError, OverflowError, OSError):
                continue

        records = [seen[key] for key in sorted(seen)]
        if not records:
            raise ValueError("Historical file had no valid timestamp/value rows.")

        payload = {
            "available": True,
            "path": relative,
            "rows": len(records),
            "coverage_start": records[0]["datetime_iran"],
            "coverage_end": records[-1]["datetime_iran"],
            "error": None,
            "records": records,
            "min_timestamp_ms": records[0]["timestamp_ms"],
            "max_timestamp_ms": records[-1]["timestamp_ms"],
        }
        _HISTORICAL_CACHE.update({
            "path": str(path.resolve()),
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "records": records,
            "rows": len(records),
            "min_timestamp_ms": records[0]["timestamp_ms"],
            "max_timestamp_ms": records[-1]["timestamp_ms"],
            "error": None,
        })
        return payload
    except Exception as exc:
        message = f"Cannot read historical file ({type(exc).__name__}): {exc}"
        _HISTORICAL_CACHE.update({
            "path": str(path.resolve()), "mtime_ns": stat.st_mtime_ns, "size": stat.st_size,
            "records": [], "rows": 0, "min_timestamp_ms": None, "max_timestamp_ms": None,
            "error": message,
        })
        return {
            "available": False, "path": relative, "rows": 0,
            "coverage_start": None, "coverage_end": None,
            "error": message, "records": [],
        }


def _historical_weekday_comparison(live_points: list[dict]) -> dict:
    """Align each live point to the latest older historical point on same weekday/slot."""
    from bisect import bisect_left

    loaded = _load_historical_records()
    public = {
        "available": bool(loaded.get("available")),
        "path": loaded.get("path"),
        "rows": int(loaded.get("rows") or 0),
        "coverage_start": loaded.get("coverage_start"),
        "coverage_end": loaded.get("coverage_end"),
        "error": loaded.get("error"),
        "reference_date": None,
        "reference_weekday": None,
        "matching_points": 0,
        "points": [],
        "reference_dates": [],
        "message": None,
    }
    records = loaded.get("records") or []
    if not records:
        public["message"] = loaded.get("error") or "No historical records available."
        return public

    # Index by (python_weekday, slot). Values sorted by date ascending.
    records_by_key: dict[tuple[int, int], list[dict]] = {}
    for record in records:
        key = (int(record["weekday_index_python"]), int(record["slot_index"]))
        records_by_key.setdefault(key, []).append(record)
    for key in records_by_key:
        records_by_key[key].sort(key=lambda item: item["date"])

    aligned = []
    reference_dates = set()
    latest_reference = None
    latest_live_ts = int(live_points[-1]["timestamp_ms"]) if live_points else None
    weekday_names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

    def _pick_reference(live_dt: datetime, slot: int) -> dict | None:
        live_date = live_dt.strftime("%Y-%m-%d")
        weekday = live_dt.weekday()
        # Try exact slot, then ±1 neighbor slots (handles off-by-one minute grids).
        for delta in (0, -1, 1, -2, 2):
            candidates = records_by_key.get((weekday, slot + delta), [])
            if not candidates:
                continue
            dates = [item["date"] for item in candidates]
            index = bisect_left(dates, live_date) - 1
            if index >= 0:
                return candidates[index]
        return None

    for point in live_points:
        try:
            live_ts = int(point["timestamp_ms"])
            live_dt = datetime.fromtimestamp(live_ts / 1000.0, tz=IRAN)
            slot = int(point.get("slot_index")) if point.get("slot_index") is not None else _slot_index_iran(live_dt)
            reference = _pick_reference(live_dt, slot)
            if reference is None:
                continue
            aligned.append({
                "live_timestamp_ms": live_ts,
                "live_label_iran": live_dt.strftime("%H:%M"),
                "live_datetime_iran": live_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "live_slot_index": slot,
                "value": reference["value"],
                "reference_timestamp_ms": reference["timestamp_ms"],
                "reference_date": reference["date"],
                "reference_time": reference["time"],
                "reference_datetime_iran": reference["datetime_iran"],
            })
            reference_dates.add(reference["date"])
            if latest_live_ts == live_ts:
                latest_reference = reference
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue

    latest_live_dt = (
        datetime.fromtimestamp(latest_live_ts / 1000.0, tz=IRAN)
        if latest_live_ts is not None else datetime.now(IRAN)
    )
    latest_weekday = weekday_names[latest_live_dt.weekday()]
    if aligned:
        message = (
            "Each live point is aligned to the latest historical value on the same weekday "
            "and 2-minute Iran-local slot (neighbor slots allowed), strictly before that live date."
        )
    else:
        message = (
            f"No historical {latest_weekday} samples matched the live time slots before "
            f"{latest_live_dt.date().isoformat()}. Coverage: "
            f"{loaded.get('coverage_start')} → {loaded.get('coverage_end')} "
            f"({public['rows']} rows from {public['path']})."
        )
    return public | {
        "reference_date": latest_reference["date"] if latest_reference else None,
        "reference_weekday": latest_weekday,
        "matching_points": len(aligned),
        "points": aligned,
        "reference_dates": sorted(reference_dates),
        "message": message,
    }
