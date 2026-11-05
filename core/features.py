"""Time features aligned with historical baseline (Sat=0, 2-min slots)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import numpy as np

try:
    from zoneinfo import ZoneInfo
    IRAN = ZoneInfo("Asia/Tehran")
except Exception:  # pragma: no cover
    IRAN = timezone(timedelta(hours=3, minutes=30))

# Python weekday Mon=0..Sun=6 → project Saturday=0 .. Friday=6
_WEEKDAY_MAP = {5: 0, 6: 1, 0: 2, 1: 3, 2: 4, 3: 5, 4: 6}
_WEEKDAY_INDEX_BY_PYTHON = np.array([2, 3, 4, 5, 6, 0, 1], dtype=np.int8)


def weekday_slot_from_components(python_weekday, hour, minute):
    """Canonical Saturday-based weekday and two-minute slot from local parts.

    Scalar and broadcast-compatible array inputs are supported. Components
    must be exact integers and minute must be an odd minute on the sample grid.
    """
    if np.isscalar(python_weekday) and np.isscalar(hour) and np.isscalar(minute):
        raw = (python_weekday, hour, minute)
        if any(isinstance(value, (bool, np.bool_)) for value in raw):
            raise ValueError("local_time_components_must_be_exact_integers")
        try:
            numeric = tuple(float(value) for value in raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("local_time_components_must_be_exact_integers") from exc
        if not all(np.isfinite(value) and value.is_integer() for value in numeric):
            raise ValueError("local_time_components_must_be_exact_integers")
        weekday, h, m = (int(value) for value in numeric)
        if weekday not in _WEEKDAY_MAP or not 0 <= h <= 23 or not 1 <= m <= 59 or m % 2 != 1:
            raise ValueError("local_time_components_must_be_valid_odd_minute_grid")
        return _WEEKDAY_MAP[weekday], (h * 60 + m - 1) // 2

    for components in (python_weekday, hour, minute):
        raw_components = np.asarray(components, dtype=object)
        if any(isinstance(value, (bool, np.bool_)) for value in raw_components.flat):
            raise ValueError("local_time_components_must_not_be_boolean")

    try:
        raw_weekdays = np.asarray(python_weekday, dtype=np.float64)
        raw_hours = np.asarray(hour, dtype=np.float64)
        raw_minutes = np.asarray(minute, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("local_time_components_must_be_exact_integers") from exc
    try:
        raw_weekdays, raw_hours, raw_minutes = np.broadcast_arrays(
            raw_weekdays, raw_hours, raw_minutes
        )
    except ValueError as exc:
        raise ValueError("local_time_component_arrays_must_be_broadcast_compatible") from exc
    for values in (raw_weekdays, raw_hours, raw_minutes):
        if np.any(~np.isfinite(values)) or np.any(values != np.floor(values)):
            raise ValueError("local_time_components_must_be_exact_integers")
    # Range-check before int64 conversion; casting first can overflow/wrap.
    if (
        np.any((raw_weekdays < 0) | (raw_weekdays > 6))
        or np.any((raw_hours < 0) | (raw_hours > 23))
        or np.any((raw_minutes < 1) | (raw_minutes > 59) | (np.remainder(raw_minutes, 2) == 0))
    ):
        raise ValueError("local_time_components_must_be_valid_odd_minute_grid")
    weekdays = raw_weekdays.astype(np.int64)
    hours = raw_hours.astype(np.int64)
    minutes = raw_minutes.astype(np.int64)
    return np.take(_WEEKDAY_INDEX_BY_PYTHON, weekdays), ((hours * 60 + minutes - 1) // 2).astype(np.int64)


class GridTimestampError(ValueError):
    """Raised when a source timestamp is not on the fixed 2-minute Iran grid."""


# These reasons describe valid source instants that do not exactly align with
# the 2-minute grid; Baseline uses nearest-slot features and LIVE keeps raw time.
OFF_GRID_TIMESTAMP_REASONS = frozenset({
    "minute_not_odd",
    "second_not_zero",
    "millisecond_not_zero",
})


def grid_timestamp_error(timestamp_ms: int) -> str | None:
    """Return a stable rejection reason; never coerce an off-grid time to a slot."""
    try:
        if isinstance(timestamp_ms, bool):
            return "timestamp_not_integer"
        raw_timestamp = Decimal(str(timestamp_ms))
        if not raw_timestamp.is_finite() or raw_timestamp != raw_timestamp.to_integral_value():
            return "timestamp_not_integer"
        ts = int(raw_timestamp)
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return "timestamp_not_integer"
    if ts <= 0:
        return "timestamp_not_positive"
    seconds, milliseconds = divmod(ts, 1000)
    try:
        dt = datetime.fromtimestamp(seconds, tz=IRAN)
    except (OverflowError, OSError, ValueError):
        return "timestamp_out_of_range"
    if dt.minute % 2 != 1:
        return "minute_not_odd"
    if dt.second != 0:
        return "second_not_zero"
    if milliseconds != 0:
        return "millisecond_not_zero"
    return None


def nearest_grid_timestamp_ms(timestamp_ms: int) -> tuple[int, int]:
    """
    Map a valid source instant to its nearest 2-minute Baseline slot.

    The raw timestamp is never modified in storage or LIVE evaluation. Ties
    exactly halfway between slots deterministically map to the earlier slot.
    """
    reason = grid_timestamp_error(timestamp_ms)
    if reason and reason not in OFF_GRID_TIMESTAMP_REASONS:
        raise GridTimestampError(f"invalid_source_timestamp:{reason}")
    ts = int(timestamp_ms)
    slot_ms = 120_000
    phase_ms = 60_000
    offset = (ts - phase_ms) % slot_ms
    signed_offset = offset if offset <= slot_ms // 2 else offset - slot_ms
    snapped = ts - signed_offset
    return int(snapped), int(abs(signed_offset))


def features_from_nearest_grid_timestamp_ms(timestamp_ms: int) -> dict[str, Any]:
    """Build Baseline time features from the nearest slot, preserving raw input."""
    slot_ts, offset_ms = nearest_grid_timestamp_ms(timestamp_ms)
    dt = datetime.fromtimestamp(slot_ts // 1000, tz=IRAN)
    weekday_index, slot_index = weekday_slot_from_components(dt.weekday(), dt.hour, dt.minute)
    return {
        "datetime_iran": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "date": dt.strftime("%Y-%m-%d"),
        "year": dt.year,
        "month": dt.month,
        "hour": dt.hour,
        "minute": dt.minute,
        "weekday_index": int(weekday_index),
        "slot_index": int(slot_index),
        "baseline_slot_timestamp_ms": int(slot_ts),
        "baseline_slot_offset_ms": int(offset_ms),
    }


def features_from_timestamp_ms(timestamp_ms: int) -> dict[str, Any]:
    reason = grid_timestamp_error(timestamp_ms)
    if reason:
        raise GridTimestampError(f"off_grid_timestamp:{reason}")
    features = features_from_nearest_grid_timestamp_ms(timestamp_ms)
    features["baseline_slot_timestamp_ms"] = int(timestamp_ms)
    features["baseline_slot_offset_ms"] = 0
    return features
