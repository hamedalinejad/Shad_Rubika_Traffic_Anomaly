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


def features_from_timestamp_ms(timestamp_ms: int) -> dict[str, Any]:
    dt = datetime.fromtimestamp(int(timestamp_ms) / 1000.0, tz=IRAN)
    slot_index = (dt.hour * 60 + dt.minute) // 2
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
