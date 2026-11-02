"""Time features aligned with historical baseline (Sat=0, 2-min slots)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from zoneinfo import ZoneInfo
    IRAN = ZoneInfo("Asia/Tehran")
except Exception:  # pragma: no cover
    IRAN = timezone(timedelta(hours=3, minutes=30))

# Python weekday Mon=0..Sun=6 → project Saturday=0 .. Friday=6
_WEEKDAY_MAP = {5: 0, 6: 1, 0: 2, 1: 3, 2: 4, 3: 5, 4: 6}


class GridTimestampError(ValueError):
    """Raised when a source timestamp is not on the fixed 2-minute Iran grid."""


def grid_timestamp_error(timestamp_ms: int) -> str | None:
    """Return a stable rejection reason; never coerce an off-grid time to a slot."""
    try:
        ts = int(timestamp_ms)
        if isinstance(timestamp_ms, float) and not timestamp_ms.is_integer():
            return "timestamp_not_integer"
    except (TypeError, ValueError, OverflowError):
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


def features_from_timestamp_ms(timestamp_ms: int) -> dict[str, Any]:
    reason = grid_timestamp_error(timestamp_ms)
    if reason:
        raise GridTimestampError(f"off_grid_timestamp:{reason}")
    seconds = int(timestamp_ms) // 1000
    dt = datetime.fromtimestamp(seconds, tz=IRAN)
    slot_index = (dt.hour * 60 + dt.minute - 1) // 2
    return {
        "datetime_iran": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "date": dt.strftime("%Y-%m-%d"),
        "year": dt.year,
        "month": dt.month,
        "hour": dt.hour,
        "minute": dt.minute,
        "weekday_index": _WEEKDAY_MAP[dt.weekday()],
        "slot_index": int(slot_index),
    }
