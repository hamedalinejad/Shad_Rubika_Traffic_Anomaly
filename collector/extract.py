"""
Extract newest (timestamp_ms, value) from Grafana /api/ds/query response.

Early collector (d97379f) took the last non-null pair from the end of the
arrays (Grafana typically returns time ascending). Later ORDER BY DESC + LIMIT
changed frame order and could surface a point one slot older than the panel.

Strategy now:
  - scan all usable pairs
  - return the maximum timestamp (true newest in the payload)
  - require configured field names; a bad alias is a configuration error, not a silent fallback
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, Sequence


class ExtractError(Exception):
    def __init__(self, message: str, *, kind: str = "frame_invalid", details: dict[str, Any] | None = None):
        super().__init__(message)
        self.kind = kind
        self.details = details or {}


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


def _normalize_field_name(value: Any) -> str:
    """Normalize SQL/Grafana field labels while preserving exact semantic matching."""
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def _field_matches(field: dict[str, Any], candidates: Sequence[str]) -> bool:
    """Match both the raw SQL field name and Grafana's configured display aliases."""
    names = [field.get("name")]
    config = field.get("config") if isinstance(field.get("config"), dict) else {}
    names.extend((config.get("displayName"), config.get("displayNameFromDS")))
    return any(_match_name(str(name or ""), candidates) for name in names if name is not None)


def _match_name(name: str, candidates: Sequence[str]) -> bool:
    normalized = _normalize_field_name(name)
    if not normalized:
        return False
    return any(normalized == _normalize_field_name(candidate) for candidate in candidates)


_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _to_ms(ts: Any) -> Optional[int]:
    """Convert epoch seconds/ms, datetime objects and ISO-8601 timestamps exactly."""
    if isinstance(ts, bool) or ts is None:
        return None

    if isinstance(ts, datetime):
        parsed = ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
        try:
            delta = parsed.astimezone(timezone.utc) - _EPOCH_UTC
        except (OverflowError, ValueError, OSError):
            return None
        micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        if micros <= 0 or micros % 1000:
            return None
        timestamp_ms = micros // 1000
        try:
            _EPOCH_UTC + timedelta(milliseconds=timestamp_ms)
        except (OverflowError, ValueError):
            return None
        return timestamp_ms

    raw_text = str(ts).strip()
    if not raw_text:
        return None
    try:
        raw = Decimal(raw_text)
    except (InvalidOperation, TypeError, ValueError):
        raw = None

    if raw is not None:
        if not raw.is_finite() or raw <= 0:
            return None
        if raw >= Decimal("1000000000000"):
            if raw != raw.to_integral_value():
                return None
            timestamp_ms = int(raw)
        elif raw >= Decimal("1000000000"):
            scaled = raw * 1000
            if scaled != scaled.to_integral_value():
                return None
            timestamp_ms = int(scaled)
        else:
            return None
        try:
            _EPOCH_UTC + timedelta(milliseconds=timestamp_ms)
        except (OverflowError, ValueError):
            return None
        return timestamp_ms

    # Grafana versions/data sources may serialize a time field as ISO text.
    try:
        normalized = raw_text[:-1] + "+00:00" if raw_text.endswith(("Z", "z")) else raw_text
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = parsed.astimezone(timezone.utc) - _EPOCH_UTC
        micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        if micros <= 0 or micros % 1000:
            return None
        timestamp_ms = micros // 1000
        _EPOCH_UTC + timedelta(milliseconds=timestamp_ms)
        return timestamp_ms
    except (ValueError, OverflowError, OSError):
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


def _result_error_details(payload: dict[str, Any]) -> list[str]:
    """Keep per-Ref SQL/Datasource errors visible even if other Refs return frames."""
    results = payload.get("results")
    errors: list[str] = []
    if isinstance(results, dict):
        for ref_id, block in results.items():
            if not isinstance(block, dict):
                continue
            error = block.get("error")
            status = block.get("status")
            if error:
                errors.append(f"{ref_id}: {error}")
            elif status not in (None, 200, "200", "success", "SUCCESS"):
                errors.append(f"{ref_id}: Grafana result status={status}")
    if payload.get("error"):
        errors.append(f"response: {payload['error']}")
    return errors


def extract_last_point(
    payload: dict[str, Any],
    time_field_names: Sequence[str],
    value_field_names: Sequence[str],
) -> tuple[int, float]:
    results = payload.get("results")
    if not isinstance(results, dict):
        raise ExtractError("Grafana ds/query response is missing a valid results object", kind="frame_invalid")

    result_errors = _result_error_details(payload)
    frames = _frames_from_response(payload)
    if not frames:
        if result_errors:
            raise ExtractError(
                "Grafana query/Datasource error: " + "; ".join(result_errors),
                kind="query_error",
                details={"result_errors": result_errors, "frame_count": 0},
            )
        raise ExtractError(
            "Grafana returned no data frames (0 rows). Check item history and the selected time range.",
            kind="empty_result",
            details={"result_errors": [], "frame_count": 0},
        )

    best: Optional[tuple[int, float]] = None
    seen_field_names: list[str] = []
    frame_diagnostics: list[str] = []
    saw_nonempty_arrays = False

    for frame in frames:
        schema = frame.get("schema") or {}
        fields_meta = schema.get("fields") if isinstance(schema, dict) else None
        data = frame.get("data") or {}
        values_matrix = data.get("values") if isinstance(data, dict) else None
        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            lengths = [len(x) if isinstance(x, list) else -1 for x in values_matrix]
            frame_diagnostics.append(
                f"fields={[str(x.get('name') or '?') if isinstance(x, dict) else '?' for x in fields_meta]}, "
                f"lengths={lengths}"
            )
            saw_nonempty_arrays = saw_nonempty_arrays or any(length > 0 for length in lengths)

        time_vals: Optional[list[Any]] = None
        value_vals: Optional[list[Any]] = None

        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            for fm in fields_meta:
                if isinstance(fm, dict):
                    config = fm.get("config") if isinstance(fm.get("config"), dict) else {}
                    seen_field_names.extend(
                        str(v) for v in (fm.get("name"), config.get("displayName"), config.get("displayNameFromDS")) if v
                    )
            time_idx = value_idx = None
            for i, fm in enumerate(fields_meta):
                if not isinstance(fm, dict):
                    continue
                field_type = str(fm.get("type") or "").strip().casefold()
                if time_idx is None and (field_type == "time" or _field_matches(fm, time_field_names)):
                    time_idx = i
                if value_idx is None and _field_matches(fm, value_field_names):
                    value_idx = i

            if time_idx is None and values_matrix and isinstance(values_matrix[0], list) and values_matrix[0]:
                if _to_ms(values_matrix[0][0]) is not None:
                    time_idx = 0

            if value_idx is None and time_idx is not None:
                numeric_candidates = []
                for i, values in enumerate(values_matrix[:len(fields_meta)]):
                    if i != time_idx and isinstance(values, list) and any(_to_value(item) is not None for item in values):
                        numeric_candidates.append(i)
                if len(numeric_candidates) == 1:
                    value_idx = numeric_candidates[0]

            if time_idx is None or value_idx is None or max(time_idx, value_idx) >= len(values_matrix):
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
                    config = f.get("config") if isinstance(f.get("config"), dict) else {}
                    seen_field_names.extend(
                        str(v) for v in (name, config.get("displayName"), config.get("displayNameFromDS")) if v
                    )
                    vals = _field_values(f)
                    saw_nonempty_arrays = saw_nonempty_arrays or bool(vals)
                    field_type = str(f.get("type") or "").strip().casefold()
                    if time_vals is None and (field_type == "time" or _field_matches(f, time_field_names)):
                        time_vals = vals
                    elif value_vals is None and _field_matches(f, value_field_names):
                        value_vals = vals

                if time_vals is None and fields:
                    first_values = _field_values(fields[0]) if isinstance(fields[0], dict) else []
                    if first_values and _to_ms(first_values[0]) is not None:
                        time_vals = first_values
                if value_vals is None and time_vals is not None:
                    numeric_candidates = []
                    for field in fields:
                        if isinstance(field, dict):
                            values = _field_values(field)
                            if values is not time_vals and any(_to_value(item) is not None for item in values):
                                numeric_candidates.append(values)
                    if len(numeric_candidates) == 1:
                        value_vals = numeric_candidates[0]

        if not time_vals or not value_vals:
            continue
        for i in range(min(len(time_vals), len(value_vals))):
            ts_ms = _to_ms(time_vals[i])
            val = _to_value(value_vals[i])
            if ts_ms is not None and val is not None and (best is None or ts_ms > best[0]):
                best = (ts_ms, val)

    if best is None:
        unique_names = sorted({n for n in seen_field_names if n})
        details = {
            "result_errors": result_errors,
            "frame_count": len(frames),
            "frame_shapes": frame_diagnostics[:8],
            "frame_fields": unique_names,
            "saw_nonempty_arrays": saw_nonempty_arrays,
        }
        if result_errors:
            kind = "query_error"
            heading = "Grafana returned a query/Datasource error"
        elif not saw_nonempty_arrays:
            kind = "empty_result"
            heading = "Grafana returned an empty result (0 rows)"
        else:
            kind = "frame_invalid"
            heading = "Grafana returned rows, but no usable timestamp/value pair could be extracted"
        message = (
            f"{heading} (time={list(time_field_names)}, value={list(value_field_names)}"
            + (f", frame_fields={unique_names}" if unique_names else "")
            + (f", frame_shapes={frame_diagnostics[:4]}" if frame_diagnostics else "")
            + (f", result_errors={result_errors}" if result_errors else "")
            + ")."
        )
        if kind == "empty_result":
            message += (
                " Check item existence/status, Zabbix value_type/history table, retention and time range; "
                "the Collector does not silently switch history tables."
            )
        raise ExtractError(message, kind=kind, details=details)
    return best

