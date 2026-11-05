"""Human-readable times for operator (UTC + Asia/Tehran)."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation

IRAN = timezone(timedelta(hours=3, minutes=30))


_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)


def ms_to_utc(ms: int) -> datetime:
    if isinstance(ms, bool):
        raise ValueError("timestamp_ms must be an integer")
    try:
        number = Decimal(str(ms))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("timestamp_ms must be an integer") from exc
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError("timestamp_ms must be a finite integer")
    return _EPOCH_UTC + timedelta(milliseconds=int(number))


def datetime_to_ms(value: datetime) -> int:
    if value.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    delta = value.astimezone(timezone.utc) - _EPOCH_UTC
    return (
        (delta.days * 86400 + delta.seconds) * 1000
        + delta.microseconds // 1000
    )


def ms_to_iran(ms: int) -> datetime:
    return ms_to_utc(ms).astimezone(IRAN)


def fmt_iran(ms: int) -> str:
    return ms_to_iran(ms).strftime("%Y-%m-%d %H:%M:%S")


def fmt_utc(ms: int) -> str:
    return ms_to_utc(ms).strftime("%Y-%m-%d %H:%M:%S UTC")


def now_pair() -> tuple[str, str]:
    n = datetime.now(timezone.utc)
    return (
        n.strftime("%Y-%m-%d %H:%M:%S UTC"),
        n.astimezone(IRAN).strftime("%Y-%m-%d %H:%M:%S IRAN"),
    )
