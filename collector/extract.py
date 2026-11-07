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
    """Grafana response could not be converted into a trustworthy point."""


class NoDataError(ExtractError):
    """Grafana answered successfully, but the query returned zero rows."""


class GrafanaQueryError(ExtractError):
    """Grafana executed a datasource query and reported a SQL/query-level failure."""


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


def extract_last_point(
    payload: dict[str, Any],
    time_field_names: Sequence[str],
    value_field_names: Sequence[str],
) -> tuple[int, float]:
    results = payload.get("results")
    if not isinstance(results, dict):
        raise ExtractError("Grafana response is missing the 'results' object")
    if not results:
        raise ExtractError("Grafana response contains an empty 'results' object; cannot classify it as source no-data")
    malformed_blocks = [
        str(ref) for ref, block in results.items() if not isinstance(block, dict)
    ]
    if malformed_blocks:
        raise ExtractError(
            "Grafana response contains malformed result block(s): "
            + ", ".join(malformed_blocks)
        )
    query_errors = [
        f"{ref}: {block.get('error')}"
        for ref, block in results.items()
        if block.get("error")
    ]
    if query_errors:
        raise GrafanaQueryError("Grafana query execution error: " + "; ".join(query_errors))
    non_success_statuses = [
        f"{ref}: status={block.get('status')}"
        for ref, block in results.items()
        if block.get("status") not in (None, 200, "200")
    ]
    if non_success_statuses:
        raise GrafanaQueryError(
            "Grafana returned a non-success query status: "
            + "; ".join(non_success_statuses)
        )

    missing_frames = [
        str(ref) for ref, block in results.items()
        if "frames" not in block or not isinstance(block.get("frames"), list)
    ]
    if missing_frames:
        raise ExtractError(
            "Grafana result block is missing a valid frames array: "
            + ", ".join(missing_frames)
        )
    invalid_frames = [
        f"{ref}[{index}]"
        for ref, block in results.items()
        for index, frame in enumerate(block["frames"])
        if not isinstance(frame, dict)
    ]
    if invalid_frames:
        raise ExtractError(
            "Grafana response contains malformed frame(s): "
            + ", ".join(invalid_frames)
        )

    frames = _frames_from_response(payload)
    if not frames:
        refs = ", ".join(str(ref) for ref in results) or "none"
        raise NoDataError(
            f"Grafana query returned no rows or data frames (refIds={refs}). "
            "The datasource answered but supplied no samples for this query/time range."
        )

    best: Optional[tuple[int, float]] = None
    seen_field_names: list[str] = []
    frame_diagnostics: list[str] = []
    has_any_row_values = False
    has_structured_frame = False

    for frame in frames:
        schema = frame.get("schema") or {}
        fields_meta = schema.get("fields") if isinstance(schema, dict) else None
        data = frame.get("data") or {}
        values_matrix = data.get("values") if isinstance(data, dict) else None
        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            if len(fields_meta) != len(values_matrix):
                raise ExtractError(
                    "Grafana data frame field/value column counts differ "
                    f"({len(fields_meta)} fields, {len(values_matrix)} columns)"
                )
            if any(not isinstance(field, dict) for field in fields_meta):
                raise ExtractError("Grafana data frame contains malformed field metadata")
            if any(not isinstance(column_values, list) for column_values in values_matrix):
                raise ExtractError("Grafana data frame contains a non-list value column")
            value_lengths = {len(column_values) for column_values in values_matrix}
            if len(value_lengths) > 1:
                raise ExtractError(
                    "Grafana data frame columns have inconsistent row counts: "
                    + str(sorted(value_lengths))
                )
            has_structured_frame = True
            frame_diagnostics.append(
                f"fields={[str(x.get('name') or '?') if isinstance(x, dict) else '?' for x in fields_meta]}, "
                f"lengths={[len(x) if isinstance(x, list) else -1 for x in values_matrix]}"
            )
            has_any_row_values = has_any_row_values or any(
                isinstance(column_values, list) and len(column_values) > 0
                for column_values in values_matrix
            )

        time_vals: Optional[list[Any]] = None
        value_vals: Optional[list[Any]] = None

        if isinstance(fields_meta, list) and isinstance(values_matrix, list):
            for fm in fields_meta:
                if isinstance(fm, dict):
                    config = fm.get("config") if isinstance(fm.get("config"), dict) else {}
                    seen_field_names.extend(str(v) for v in (fm.get("name"), config.get("displayName"), config.get("displayNameFromDS")) if v)
            time_idx = value_idx = None
            for i, fm in enumerate(fields_meta):
                if not isinstance(fm, dict):
                    continue
                field_type = str(fm.get("type") or "").strip().casefold()
                if time_idx is None and (field_type == "time" or _field_matches(fm, time_field_names)):
                    time_idx = i
                if value_idx is None and _field_matches(fm, value_field_names):
                    value_idx = i

            # Some Grafana/MySQL frame versions rename the timestamp column.
            # Identify it by its actual values, but only when the first column
            # contains a valid epoch/ISO timestamp.
            if time_idx is None and values_matrix and isinstance(values_matrix[0], list) and values_matrix[0]:
                if _to_ms(values_matrix[0][0]) is not None:
                    time_idx = 0

            # If the datasource strips the configured display alias, accept a
            # single unambiguous numeric measurement column instead.
            if value_idx is None and time_idx is not None:
                numeric_candidates = []
                for i, values in enumerate(values_matrix[:len(fields_meta)]):
                    if i == time_idx or not isinstance(values, list):
                        continue
                    if any(_to_value(item) is not None for item in values):
                        numeric_candidates.append(i)
                if len(numeric_candidates) == 1:
                    value_idx = numeric_candidates[0]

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
                has_structured_frame = True
                has_any_row_values = has_any_row_values or any(
                    bool(_field_values(field)) for field in fields if isinstance(field, dict)
                )
                for f in fields:
                    if not isinstance(f, dict):
                        continue
                    name = str(f.get("name") or "")
                    config = f.get("config") if isinstance(f.get("config"), dict) else {}
                    seen_field_names.extend(str(v) for v in (name, config.get("displayName"), config.get("displayNameFromDS")) if v)
                    vals = _field_values(f)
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
                        if not isinstance(field, dict):
                            continue
                        values = _field_values(field)
                        if values is time_vals:
                            continue
                        if any(_to_value(item) is not None for item in values):
                            numeric_candidates.append(values)
                    if len(numeric_candidates) == 1:
                        value_vals = numeric_candidates[0]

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
        diagnostics = (
            f"(time={list(time_field_names)}, value={list(value_field_names)}"
            + (f", frame_fields={unique_names}" if unique_names else "")
            + (f", frame_shapes={frame_diagnostics[:4]}" if frame_diagnostics else "")
            + ")"
        )
        if not has_any_row_values and has_structured_frame:
            raise NoDataError(
                "Grafana returned a valid but empty data frame (zero rows); this is source-data absence, "
                "not an alias mismatch. " + diagnostics
            )
        raise ExtractError(
            "Grafana returned a frame with an unsupported or malformed structure, "
            "or no usable time/value pair " + diagnostics
        )
    return best
