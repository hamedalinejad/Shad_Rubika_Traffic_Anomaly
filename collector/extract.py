"""
Extract last (timestamp_ms, value) from Grafana /api/ds/query response.
Supports Grafana data frames and flexible field name lists per series config.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence


class ExtractError(Exception):
    pass


def _field_values(field: dict[str, Any]) -> list[Any]:
    data = field.get("data")
    if isinstance(data, dict) and "values" in data:
        # some payloads nest values
        vals = data.get("values")
        if isinstance(vals, list) and vals and isinstance(vals[0], list):
            return vals[0]
        if isinstance(vals, list):
            return vals
    values = field.get("values")
    if isinstance(values, list):
        return values
    # dataframe style: field has no values here — parent frame data.values by index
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


def extract_last_point(
    payload: dict[str, Any],
    time_field_names: Sequence[str],
    value_field_names: Sequence[str],
) -> tuple[int, int]:
    """
    Return (timestamp_ms, value) from the last aligned pair in the first usable frame.
    """
    frames = _frames_from_response(payload)
    if not frames:
        # sometimes error at top level
        results = payload.get("results") or {}
        errors = []
        if isinstance(results, dict):
            for ref, block in results.items():
                if isinstance(block, dict) and block.get("error"):
                    errors.append(f"{ref}: {block.get('error')}")
        msg = "; ".join(errors) if errors else "no frames in ds/query response"
        raise ExtractError(msg)

    for frame in frames:
        schema = frame.get("schema") or {}
        fields_meta = schema.get("fields") if isinstance(schema, dict) else None
        data = frame.get("data") or {}
        values_matrix = data.get("values") if isinstance(data, dict) else None

        # Modern Grafana: data.values is list-of-series arrays aligned by index
        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            time_idx = value_idx = None
            for i, fm in enumerate(fields_meta):
                if not isinstance(fm, dict):
                    continue
                name = str(fm.get("name") or "")
                if time_idx is None and _match_name(name, time_field_names):
                    time_idx = i
                if value_idx is None and _match_name(name, value_field_names):
                    value_idx = i
            if time_idx is None or value_idx is None:
                continue
            if time_idx >= len(values_matrix) or value_idx >= len(values_matrix):
                continue
            t_arr = values_matrix[time_idx]
            v_arr = values_matrix[value_idx]
            if not isinstance(t_arr, list) or not isinstance(v_arr, list) or not t_arr:
                continue
            # last non-null pair from the end
            for j in range(len(t_arr) - 1, -1, -1):
                t = t_arr[j] if j < len(t_arr) else None
                v = v_arr[j] if j < len(v_arr) else None
                if t is None or v is None:
                    continue
                try:
                    ts = int(float(t))
                    val = int(float(v))
                except (TypeError, ValueError):
                    continue
                if ts > 0:
                    return ts, val

        # Fallback: fields array each with values
        fields = frame.get("fields")
        if isinstance(fields, list):
            t_arr = v_arr = None
            for f in fields:
                if not isinstance(f, dict):
                    continue
                name = str(f.get("name") or "")
                vals = _field_values(f)
                if t_arr is None and _match_name(name, time_field_names) and vals:
                    t_arr = vals
                if v_arr is None and _match_name(name, value_field_names) and vals:
                    v_arr = vals
            if t_arr and v_arr:
                for j in range(len(t_arr) - 1, -1, -1):
                    t = t_arr[j] if j < len(t_arr) else None
                    v = v_arr[j] if j < len(v_arr) else None
                    if t is None or v is None:
                        continue
                    try:
                        ts = int(float(t))
                        val = int(float(v))
                    except (TypeError, ValueError):
                        continue
                    if ts > 0:
                        return ts, val

    raise ExtractError(
        "Could not find matching time/value fields. "
        f"time_names={list(time_field_names)} value_names={list(value_field_names)}"
    )
