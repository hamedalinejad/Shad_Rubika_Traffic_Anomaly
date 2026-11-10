"""
Collect schedule aligned to Iran wall-clock 2-min grid.

CONTRACT (all clocks are Asia/Tehran; no TZ conversion in the collector path):

- Sample labels land on odd minutes at second 0: :01:00, :03:00, :05:00, ...
- The durable point available at wall time T is the odd-minute slot about five
  minutes earlier. Example: at 00:10 collect expects the 00:05 sample; at 00:12
  expects 00:07. Structural lag is expected_lag_seconds (default 300).
- Polls fire on the even-minute availability boundary plus collect_delay_seconds
  (default 25). Publication is usually visible 15–30s after that fire; worst case
  up to ~2 minutes (the next collect cycle).
- source_timestamp_ms is the sample label from Grafana/Zabbix, never the poll time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any

IRAN = timezone(timedelta(hours=3, minutes=30))


@dataclass
class SeriesSchedule:
    slot_seconds: int = 120
    phase_minute_mod: int = 0  # poll on even-minute availability boundary; sample labels are odd minutes
    collect_delay_seconds: int = 25
    expected_lag_seconds: int = 300
    stale_slack_seconds: int = 120
    stale_error_slack_seconds: int = 300

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any], series: dict[str, Any] | None = None) -> "SeriesSchedule":
        base = dict(cfg.get("schedule") or {})
        tg = cfg.get("time_grid") or {}
        if "slot_seconds" not in base and tg.get("slot_seconds") is not None:
            base["slot_seconds"] = tg["slot_seconds"]
        if series:
            ov = series.get("schedule") or {}
            base.update(ov)
            for k in (
                "slot_seconds",
                "phase_minute_mod",
                "collect_delay_seconds",
                "expected_lag_seconds",
                "stale_slack_seconds",
                "stale_error_slack_seconds",
            ):
                if series.get(k) is not None:
                    base[k] = series[k]
        def configured_int(key: str, default: int) -> int:
            raw = base.get(key)
            value = default if raw is None else raw
            if isinstance(value, bool):
                raise ValueError(f"schedule.{key} must be an integer")
            try:
                parsed = int(value)
                numeric = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"schedule.{key} must be an integer") from exc
            if not math.isfinite(numeric) or numeric != parsed:
                raise ValueError(f"schedule.{key} must be an exact integer")
            return parsed

        slot_seconds = configured_int("slot_seconds", 120)
        if slot_seconds != 120:
            raise ValueError("schedule.slot_seconds must be exactly 120 for the live 2-minute grid")
        phase_minute_mod = configured_int("phase_minute_mod", 0)
        if phase_minute_mod != 0:
            scope = "series" if series is not None else "global"
            raise ValueError(f"{scope} collector poll phase must be even-minute (phase_minute_mod=0)")
        collect_delay_seconds = max(0, configured_int("collect_delay_seconds", 25))
        if collect_delay_seconds >= 60:
            raise ValueError(
                "schedule.collect_delay_seconds must be below 60 so polling stays on the configured wall-clock minute"
            )
        return cls(
            slot_seconds=slot_seconds,
            phase_minute_mod=phase_minute_mod,
            collect_delay_seconds=collect_delay_seconds,
            expected_lag_seconds=max(0, configured_int("expected_lag_seconds", 300)),
            stale_slack_seconds=max(0, configured_int("stale_slack_seconds", 120)),
            stale_error_slack_seconds=max(0, configured_int("stale_error_slack_seconds", 300)),
        )

    def __post_init__(self) -> None:
        integer_fields = (
            "slot_seconds", "phase_minute_mod", "collect_delay_seconds",
            "expected_lag_seconds", "stale_slack_seconds", "stale_error_slack_seconds",
        )
        for name in integer_fields:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
        if self.slot_seconds != 120:
            raise ValueError("live sampling slot_seconds must be exactly 120")
        if self.phase_minute_mod != 0:
            raise ValueError("live collector poll phase must be even-minute (phase_minute_mod=0)")
        if not 0 <= self.collect_delay_seconds < 60:
            raise ValueError("collect_delay_seconds must be between 0 and 59")
        for name in ("expected_lag_seconds", "stale_slack_seconds", "stale_error_slack_seconds"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative")

    def stale_warn_seconds(self) -> float:
        return float(self.expected_lag_seconds + self.stale_slack_seconds)

    def stale_error_seconds(self) -> float:
        return float(self.expected_lag_seconds + self.stale_error_slack_seconds)


def iran_now() -> datetime:
    return datetime.now(IRAN)


def next_collect_at(
    sched: SeriesSchedule,
    now: datetime | None = None,
    *,
    safety_margin_seconds: float = 2.0,
) -> datetime:
    """Return the next even-minute + delay poll boundary in Asia/Tehran."""
    now = now or iran_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=IRAN)
    else:
        now = now.astimezone(IRAN)
    if sched.slot_seconds != 120 or sched.phase_minute_mod != 0:
        raise ValueError("live schedule must use a 120-second grid and even-minute poll phase")
    if isinstance(safety_margin_seconds, bool):
        raise ValueError("safety_margin_seconds must be finite and non-negative")
    margin = float(safety_margin_seconds)
    if not math.isfinite(margin) or margin < 0:
        raise ValueError("safety_margin_seconds must be finite and non-negative")
    delay = sched.collect_delay_seconds
    if not 0 <= delay < 60:
        raise ValueError("collect_delay_seconds must be between 0 and 59")

    minute_floor = now.replace(second=0, microsecond=0)
    even_boundary = minute_floor - timedelta(minutes=minute_floor.minute % 2)
    candidate = even_boundary + timedelta(seconds=delay)
    # Keep a 2-second safety margin so startup/loop jitter cannot launch
    # a request on a boundary that has already effectively passed.
    if (candidate - now).total_seconds() < margin:
        candidate += timedelta(seconds=120)
    return candidate


def seconds_until_next_collect(sched: SeriesSchedule, now: datetime | None = None) -> float:
    now = now or iran_now()
    return max(0.0, (next_collect_at(sched, now) - now).total_seconds())

def describe_next_collect(sched: SeriesSchedule, now: datetime | None = None) -> str:
    return next_collect_at(sched, now).strftime("%Y-%m-%d %H:%M:%S IRAN")
