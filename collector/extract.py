
"""
Extract newest (timestamp_ms, value) from Grafana /api/ds/query response.
Picks the row with maximum timestamp — not merely the last array index —
so sort order from MySQL/Grafana cannot make lag look +2 minutes off.
"""

from __future__ import annotations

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
        if not isinstance(block, dict):
            continue
        if block.get("error"):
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
    except (TypeError, ValueError):
        return None
    if v > 1e12:  # already ms
        return int(v)
    if v > 1e9:  # seconds
        return int(v * 1000)
    return None


def _to_int_value(val: Any) -> Optional[int]:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def extract_last_point(
    payload: dict[str, Any],
    time_field_names: Sequence[str],
    value_field_names: Sequence[str],
) -> tuple[int, int]:
    """
    Return (timestamp_ms, value) for the newest usable sample in the response.
    """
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

    best: Optional[tuple[int, int]] = None  # (ts_ms, value)

    for frame in frames:
        schema = frame.get("schema") or {}
        fields_meta = schema.get("fields") if isinstance(schema, dict) else None
        data = frame.get("data") or {}
        values_matrix = data.get("values") if isinstance(data, dict) else None

        # Build list of (name, values)
        columns: list[tuple[str, list[Any]]] = []

        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            for i, meta in enumerate(fields_meta):
                if not isinstance(meta, dict):
                    continue
                name = str(meta.get("name") or "")
                col_vals: list[Any] = []
                if i < len(values_matrix) and isinstance(values_matrix[i], list):
                    col_vals = values_matrix[i]
                else:
                    # per-field values fallback
                    col_vals = _field_values(meta)
                columns.append((name, col_vals))
        else:
            # alternate shape: fields array with embedded values
            fields = frame.get("fields")
            if isinstance(fields, list):
                for f in fields:
                    if isinstance(f, dict):
                        columns.append(
                            (str(f.get("name") or ""), _field_values(f))
                        )

        time_vals: Optional[list[Any]] = None
        value_vals: Optional[list[Any]] = None
        for name, vals in columns:
            if time_vals is None and _match_name(name, time_field_names):
                time_vals = vals
            if value_vals is None and _match_name(name, value_field_names):
                value_vals = vals

        if not time_vals or not value_vals:
            continue

        n = min(len(time_vals), len(value_vals))
        for i in range(n):
            ts_ms = _to_ms(time_vals[i])
            val = _to_int_value(value_vals[i])
            if ts_ms is None or val is None:
                continue
            if best is None or ts_ms > best[0]:
                best = (ts_ms, val)

    if best is None:
        raise ExtractError(
            "Could not find a usable time/value pair "
            f"(time fields={list(time_field_names)}, value fields={list(value_field_names)})"
        )
    return best
