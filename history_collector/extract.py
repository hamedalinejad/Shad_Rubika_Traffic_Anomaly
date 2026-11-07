"""Extract timestamp/value rows from Grafana's datasource-query response."""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any


class ResponseExtractionError(ValueError):
    """Grafana returned an unusable or malformed historical response."""


class NoSourceDataError(ResponseExtractionError):
    """Grafana answered successfully, but the requested range has no rows."""


def _checked_timestamp_ms(value: int) -> int | None:
    """Reject epoch values that cannot be converted safely on Python/Windows."""
    if value <= 0:
        return None
    try:
        datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
    except (OverflowError, ValueError):
        return None
    return value


def _timestamp_ms(value: Any, tz: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            n = Decimal(str(value))
            if not n.is_finite():
                return None
            if n <= 0:
                return None
            if n >= Decimal("100000000000"):
                return _checked_timestamp_ms(int(n)) if n == n.to_integral_value() else None
            if n >= Decimal("1000000000"):
                scaled = n * 1000
                return _checked_timestamp_ms(int(scaled)) if scaled == scaled.to_integral_value() else None
            return None
        except (InvalidOperation, ValueError, OverflowError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            n = Decimal(text)
            if n.is_finite():
                if n <= 0:
                    return None
                if n >= Decimal("100000000000"):
                    return _checked_timestamp_ms(int(n)) if n == n.to_integral_value() else None
                if n >= Decimal("1000000000"):
                    scaled = n * 1000
                    return _checked_timestamp_ms(int(scaled)) if scaled == scaled.to_integral_value() else None
        except InvalidOperation:
            pass
        try:
            normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
            parsed = datetime.fromisoformat(normalized)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=tz)
            # Avoid datetime.timestamp()'s float conversion: epoch milliseconds
            # must be exact, including for timestamps near the current epoch.
            utc_value = parsed.astimezone(timezone.utc)
            delta = utc_value - datetime(1970, 1, 1, tzinfo=timezone.utc)
            total_microseconds = (
                (delta.days * 86400 + delta.seconds) * 1_000_000
                + delta.microseconds
            )
            if total_microseconds <= 0 or total_microseconds % 1000:
                return None
            return _checked_timestamp_ms(total_microseconds // 1000)
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _raw_value(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return repr(value)
    if isinstance(value, str):
        text = value.strip()
        if not text or text.lower() in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
            return None
        if "," in text and not re.fullmatch(
            r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?\d+)?",
            text,
        ):
            return None
        try:
            number = Decimal(text.replace(",", ""))
            if not number.is_finite():
                return None
            return format(number, "f")
        except InvalidOperation:
            return None
    return None


def _get_frames(payload: dict[str, Any]) -> list[dict[str, Any]]:
    results = payload.get("results")
    if not isinstance(results, dict) or not results:
        raise ResponseExtractionError(
            "Grafana response is missing or has an empty 'results' object"
        )
    frames: list[dict[str, Any]] = []
    errors: list[str] = []
    for ref_id, result in results.items():
        if not isinstance(result, dict):
            raise ResponseExtractionError(
                f"Grafana result block {ref_id!r} is not an object"
            )
        if result.get("error"):
            errors.append(f"{ref_id}: {result.get('error')}")
        status = result.get("status")
        if status not in (None, 200, "200"):
            errors.append(f"{ref_id}: status={status}")
        raw_frames = result.get("frames")
        if not isinstance(raw_frames, list):
            raise ResponseExtractionError(
                f"Grafana result block {ref_id!r} is missing a valid frames array"
            )
        for index, frame in enumerate(raw_frames):
            if not isinstance(frame, dict):
                raise ResponseExtractionError(
                    f"Grafana frame {ref_id}[{index}] is not an object"
                )
            frames.append(frame)
    if errors:
        raise ResponseExtractionError(
            "Grafana query result error: " + "; ".join(errors)
        )
    if not frames:
        raise NoSourceDataError(
            "Grafana query succeeded but returned no data frames for this time range"
        )
    return frames

def _field_arrays(frame: dict[str, Any]) -> tuple[list[dict[str, Any]], list[list[Any]]]:
    """Return validated column arrays; never silently turn malformed columns into empty data."""
    schema = frame.get("schema")
    data = frame.get("data")
    if isinstance(schema, dict) and "fields" in schema:
        fields_raw = schema.get("fields")
        if not isinstance(fields_raw, list) or not isinstance(data, dict):
            raise ResponseExtractionError("Grafana frame has malformed schema/data objects")
        matrix = data.get("values")
        if not isinstance(matrix, list):
            raise ResponseExtractionError("Grafana frame is missing a valid data.values array")
        if len(fields_raw) != len(matrix):
            raise ResponseExtractionError(
                f"Grafana frame field/value column counts differ ({len(fields_raw)} fields, {len(matrix)} columns)"
            )
        if any(not isinstance(field, dict) for field in fields_raw):
            raise ResponseExtractionError("Grafana frame contains malformed field metadata")
        if any(not isinstance(values, list) for values in matrix):
            raise ResponseExtractionError("Grafana frame contains a non-list value column")
        lengths = {len(values) for values in matrix}
        if len(lengths) > 1:
            raise ResponseExtractionError(
                "Grafana frame columns have inconsistent row counts: "
                + str(sorted(lengths))
            )
        return fields_raw, matrix

    # Legacy-like shape supported for future Grafana variations.
    fields_raw = frame.get("fields")
    if isinstance(fields_raw, list):
        fields: list[dict[str, Any]] = []
        arrays: list[list[Any]] = []
        for index, item in enumerate(fields_raw):
            if not isinstance(item, dict):
                raise ResponseExtractionError(
                    f"Legacy Grafana frame field {index} is not an object"
                )
            name = str(item.get("name") or "")
            values: list[Any] = []
            nested = item.get("data")
            if nested is not None:
                if not isinstance(nested, dict) or not isinstance(nested.get("values"), list):
                    raise ResponseExtractionError(
                        f"Legacy Grafana frame field {name or index!r} has malformed data.values"
                    )
                values = nested["values"]
                if values and isinstance(values[0], list):
                    if len(values) != 1:
                        raise ResponseExtractionError(
                            f"Legacy Grafana frame field {name or index!r} has ambiguous nested values"
                        )
                    values = values[0]
            elif "values" in item:
                if not isinstance(item.get("values"), list):
                    raise ResponseExtractionError(
                        f"Legacy Grafana frame field {name or index!r} values are not an array"
                    )
                values = item["values"]
            fields.append({"name": name, "type": item.get("type")})
            arrays.append(values)
        lengths = {len(values) for values in arrays}
        if len(lengths) > 1:
            raise ResponseExtractionError(
                "Legacy Grafana frame columns have inconsistent row counts: "
                + str(sorted(lengths))
            )
        return fields, arrays

    raise ResponseExtractionError(
        "Grafana frame has neither a valid schema/data frame nor a supported legacy fields array"
    )

def extract_points(payload: dict[str, Any], tz: Any) -> tuple[list[dict[str, Any]], int]:
    """Return long-form records and the count of malformed pairs skipped."""
    frames = _get_frames(payload)
    rows: list[dict[str, Any]] = []
    invalid_count = 0
    frame_diagnostics: list[str] = []
    has_any_raw_rows = False

    time_names = {"clock*1000", "timestamp_ms", "timestamp", "time", "clock", "datetime", "datetime_iran", "date time"}
    value_names = {"value", "traffic", "bytes", "traffic_value"}

    for frame in frames:
        fields, arrays = _field_arrays(frame)
        frame_name = str((frame.get("schema") or {}).get("name") or frame.get("name") or "unnamed")
        field_names = [str(field.get("name") or "?") for field in fields]
        lengths = [len(values) for values in arrays]
        frame_diagnostics.append(
            f"{frame_name}: fields={field_names}, lengths={lengths}"
        )
        if not fields and not arrays:
            # Valid empty Grafana frames have an empty fields/values pair.
            continue
        if not fields or not arrays:
            invalid_count += 1
            continue
        if not any(arrays):
            # The frame has a valid schema, but the query produced zero row values.
            continue
        has_any_raw_rows = True
        time_index: int | None = None
        for i, field in enumerate(fields):
            name = str(field.get("name") or "").strip().casefold()
            ftype = str(field.get("type") or "").strip().casefold()
            if name in time_names or ftype == "time":
                time_index = i
                break
        if time_index is None and arrays and arrays[0]:
            # Repository query files use table SELECTs whose first column is clock*1000.
            if _timestamp_ms(arrays[0][0], tz) is not None:
                time_index = 0
        if time_index is None or time_index >= len(arrays):
            invalid_count += max((len(a) for a in arrays), default=1)
            continue

        value_indices = [i for i in range(min(len(fields), len(arrays))) if i != time_index]
        if not value_indices:
            invalid_count += len(arrays[time_index])
            continue
        preferred = [i for i in value_indices if str(fields[i].get("name") or "").strip().casefold() in value_names]
        # If a query returns several value columns, keep every measurement in long format.
        ordered_value_indices = preferred + [i for i in value_indices if i not in preferred]
        time_values = arrays[time_index]
        for value_index in ordered_value_indices:
            value_values = arrays[value_index]
            count = min(len(time_values), len(value_values))
            series_name = str(fields[value_index].get("name") or f"series_{value_index}").strip()
            for idx in range(count):
                ts = _timestamp_ms(time_values[idx], tz)
                raw_value = _raw_value(value_values[idx])
                if ts is None or raw_value is None:
                    invalid_count += 1
                    continue
                rows.append({"timestamp_ms": ts, "value": raw_value, "series_name": series_name})
            if len(time_values) != len(value_values):
                invalid_count += abs(len(time_values) - len(value_values))

    rows.sort(key=lambda row: row["timestamp_ms"])
    if not rows:
        detail = "; ".join(frame_diagnostics[:8]) or "no frame schema available"
        if len(frame_diagnostics) > 8:
            detail += f"; ... {len(frame_diagnostics) - 8} more frame(s)"
        if not has_any_raw_rows and invalid_count == 0:
            raise NoSourceDataError(
                "Grafana returned valid frame(s) with zero rows for this time range. "
                f"Frame diagnostics: {detail}. Check item status, value_type, history table and retention."
            )
        raise ResponseExtractionError(
            "Grafana returned non-empty frames but no usable timestamp/value rows. "
            f"Invalid pairs skipped: {invalid_count}. Frame diagnostics: {detail}. "
            "Check the item history table/retention and Grafana frame fields for this query; "
            "the collector does not silently switch history tables."
        )
    return rows, invalid_count
