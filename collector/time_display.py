"""Human-readable times for operator (UTC + Asia/Tehran)."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta

IRAN = timezone(timedelta(hours=3, minutes=30))


def ms_to_utc(ms: int) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)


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
