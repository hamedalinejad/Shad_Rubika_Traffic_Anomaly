"""
Extract newest (timestamp_ms, value) from Grafana /api/ds/query response.

Early collector (d97379f) took the last non-null pair from the end of the
arrays (Grafana typically returns time ascending). Later ORDER BY DESC + LIMIT
changed frame order and could surface a point one slot older than the panel.

Strategy now:
  - scan all usable pairs
  - return the maximum timestamp (true newest in the payload)
  - if named value fields do not match, fall back to the sole non-time numeric column
"""

from __future__ import annotations

import math
from typing import Any, Optional, Sequence


class ExtractError(Exception):
    pass


def _field_values(field: dict[str, Any]) -> list[Any]:
    data = field.get("data")
    if isinstance(data, dict) and "values" in data:
        vals = data.get("values")
        if isinstance(vals, list) and vals and isinstance(vals[0], list):
            return vals[0]
        if isinstance(vals, list):
            return vals
    values = field.get("values")
    if isinstance(values, list):
        return values
    return []


def _frames_from_response(payload: dict[str, Any]) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    results = payload.get("results")
    if not isinstance(results, dict):
        return frames
    for _ref, block in results.items():
        if not isinstance(block, dict) or block.get("error"):
            continue
        fl = block.get("frames")
        if isinstance(fl, list):
            for fr in fl:
                if isinstance(fr, dict):
                    frames.append(fr)
    return frames


def _match_name(name: str, candidates: Sequence[str]) -> bool:
    n = (name or "").strip().lower()
    for c in candidates:
        if n == (c or "").strip().lower():
            return True
    return False


def _to_ms(ts: Any) -> Optional[int]:
    try:
        v = float(ts)
    except (TypeError, ValueError, OverflowError):
        return None
    # Malformed JSON numbers such as Infinity must not escape extraction and
    # turn a bad panel payload into an unexpected worker exception.
    if not math.isfinite(v) or v <= 0 or not v.is_integer():
        # Source timestamps are integer milliseconds (or integer epoch seconds).
        # Never truncate a fractional timestamp into a different source instant.
        return None
    try:
        if v >= 1e12:
            return int(v)
        if v >= 1e9:
            return int(v * 1000)
    except (ValueError, OverflowError):
        return None
    return None


def _to_value(val: Any) -> Optional[float]:
    """Exact numeric sample; fractional values are never truncated or rounded."""
    if isinstance(val, bool):
        return None
    try:
        number = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def extract_last_point(
    payload: dict[str, Any],
    time_field_names: Sequence[str],
    value_field_names: Sequence[str],
) -> tuple[int, float]:
    frames = _frames_from_response(payload)
    if not frames:
        results = payload.get("results") or {}
        errors = []
        if isinstance(results, dict):
            for ref, block in results.items():
                if isinstance(block, dict) and block.get("error"):
                    errors.append(f"{ref}: {block.get('error')}")
        raise ExtractError(
            "No frames in ds/query response"
            + (f" ({'; '.join(errors)})" if errors else "")
        )

    best: Optional[tuple[int, float]] = None
    seen_field_names: list[str] = []

    for frame in frames:
        schema = frame.get("schema") or {}
        fields_meta = schema.get("fields") if isinstance(schema, dict) else None
        data = frame.get("data") or {}
        values_matrix = data.get("values") if isinstance(data, dict) else None

        time_vals: Optional[list[Any]] = None
        value_vals: Optional[list[Any]] = None

        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            for fm in fields_meta:
                if isinstance(fm, dict):
                    seen_field_names.append(str(fm.get("name") or ""))
            time_idx = value_idx = None
            for i, fm in enumerate(fields_meta):
                if not isinstance(fm, dict):
                    continue
                name = str(fm.get("name") or "")
                if time_idx is None and _match_name(name, time_field_names):
                    time_idx = i
                if value_idx is None and _match_name(name, value_field_names):
                    value_idx = i
            # Fallback: exactly one non-time column → treat as the measurement.
            if time_idx is not None and value_idx is None and len(fields_meta) == 2:
                value_idx = 1 - time_idx
            if time_idx is None or value_idx is None:
                continue
            if time_idx >= len(values_matrix) or value_idx >= len(values_matrix):
                continue
            t_arr = values_matrix[time_idx]
            v_arr = values_matrix[value_idx]
            if not isinstance(t_arr, list) or not isinstance(v_arr, list):
                continue
            time_vals, value_vals = t_arr, v_arr
        else:
            fields = frame.get("fields")
            if isinstance(fields, list):
                for f in fields:
                    if not isinstance(f, dict):
                        continue
                    name = str(f.get("name") or "")
                    seen_field_names.append(name)
                    vals = _field_values(f)
                    if time_vals is None and _match_name(name, time_field_names):
                        time_vals = vals
                    if value_vals is None and _match_name(name, value_field_names):
                        value_vals = vals
                if time_vals is not None and value_vals is None:
                    non_time = [
                        f for f in fields
                        if isinstance(f, dict)
                        and not _match_name(str(f.get("name") or ""), time_field_names)
                    ]
                    if len(non_time) == 1:
                        value_vals = _field_values(non_time[0])

        if not time_vals or not value_vals:
            continue

        n = min(len(time_vals), len(value_vals))
        for i in range(n):
            ts_ms = _to_ms(time_vals[i])
            val = _to_value(value_vals[i])
            if ts_ms is None or val is None:
                continue
            if best is None or ts_ms > best[0]:
                best = (ts_ms, val)

    if best is None:
        unique_names = sorted({n for n in seen_field_names if n})
        raise ExtractError(
            "Could not find a usable time/value pair "
            f"(time={list(time_field_names)}, value={list(value_field_names)}"
            + (f", frame_fields={unique_names}" if unique_names else "")
            + ")"
        )
    return best
