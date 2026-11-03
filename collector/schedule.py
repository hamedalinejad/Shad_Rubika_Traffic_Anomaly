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
        if "slot_seconds" not in base and tg.get("slot_seconds"):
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
        return cls(
            slot_seconds=int(base.get("slot_seconds") or 120),
            phase_minute_mod=int(base.get("phase_minute_mod", 0)) % 2,
            collect_delay_seconds=int(base.get("collect_delay_seconds") or 25),
            expected_lag_seconds=int(base.get("expected_lag_seconds") or 300),
            stale_slack_seconds=int(base.get("stale_slack_seconds") or 120),
            stale_error_slack_seconds=int(base.get("stale_error_slack_seconds") or 300),
        )

    def stale_warn_seconds(self) -> float:
        return float(self.expected_lag_seconds + self.stale_slack_seconds)

    def stale_error_seconds(self) -> float:
        return float(self.expected_lag_seconds + self.stale_error_slack_seconds)


def iran_now() -> datetime:
    return datetime.now(IRAN)


def seconds_until_next_collect(sched: SeriesSchedule, now: datetime | None = None) -> float:
    """
    Next fire = Iran grid minute (phase) + collect_delay.

    Important: if we are already at/past this slot's fire time (or less than
    2 seconds away), skip to the *next* grid slot. Otherwise loop would
    collect twice one second apart (NEW then immediate DUP).
    """
    now = now or iran_now()
    delay = max(0, int(sched.collect_delay_seconds))
    phase = int(sched.phase_minute_mod) % 2
    # require fire to be meaningfully in the future
    min_ahead = 2.0

    t = now.replace(second=0, microsecond=0)
    for _ in range(0, 10):
        if (t.minute % 2) == phase:
            fire = t + timedelta(seconds=delay)
            delta = (fire - now).total_seconds()
            if delta >= min_ahead:
                return delta
        t = t + timedelta(minutes=1)

    return float(max(60, int(sched.slot_seconds)))


def describe_next_collect(sched: SeriesSchedule, now: datetime | None = None) -> str:
    now = now or iran_now()
    sec = seconds_until_next_collect(sched, now)
    fire = now + timedelta(seconds=sec)
    return fire.strftime("%Y-%m-%d %H:%M:%S IRAN")
