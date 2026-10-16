"""
Collect schedule aligned to Iran wall-clock 2-min grid.

Data points land on :01, :03, :05, ... (phase).
They may appear up to collect_delay_seconds after that wall time.
Grafana/source is typically expected_lag_seconds behind "now".
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

IRAN = timezone(timedelta(hours=3, minutes=30))


@dataclass
class SeriesSchedule:
    slot_seconds: int = 120
    # Iran local: minute % 2 == phase_minute_mod  (1 => :01,:03,:05)
    phase_minute_mod: int = 1
    # wait after grid tick so point can arrive (e.g. 15s for up to 10s source delay)
    collect_delay_seconds: int = 15
    # structural lag of source vs wall clock (5 min)
    expected_lag_seconds: int = 300
    # warn if lag > expected + this
    stale_slack_seconds: int = 120
    # error if lag > expected + this
    stale_error_slack_seconds: int = 300

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any], series: dict[str, Any] | None = None) -> "SeriesSchedule":
        base = dict(cfg.get("schedule") or {})
        # global time_grid fallbacks
        tg = cfg.get("time_grid") or {}
        if "slot_seconds" not in base and tg.get("slot_seconds"):
            base["slot_seconds"] = tg["slot_seconds"]
        # per-series overrides
        if series:
            ov = series.get("schedule") or {}
            base.update(ov)
            # allow flat keys on series too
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
            phase_minute_mod=int(base.get("phase_minute_mod", 1)) % 2,
            collect_delay_seconds=int(base.get("collect_delay_seconds") or 15),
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
    Next fire time = next Iran grid tick (odd/even minute) + collect_delay_seconds.
    If we are still within the current slot's collect window and haven't passed it, use current.
    """
    now = now or iran_now()
    slot = max(60, int(sched.slot_seconds))
    delay = max(0, int(sched.collect_delay_seconds))
    phase = int(sched.phase_minute_mod) % 2

    # candidate: floor to minute, find next minute matching phase
    t = now.replace(second=0, microsecond=0)
    # if we're past delay into this minute and minute matches phase, next is +slot
    for _ in range(0, 6):  # search a few minutes ahead
        if (t.minute % 2) == phase:
            fire = t + timedelta(seconds=delay)
            if fire > now:
                return max(0.5, (fire - now).total_seconds())
        t = t + timedelta(minutes=1)

    # fallback: half slot
    return float(slot // 2)


def describe_next_collect(sched: SeriesSchedule, now: datetime | None = None) -> str:
    now = now or iran_now()
    sec = seconds_until_next_collect(sched, now)
    fire = now + timedelta(seconds=sec)
    return fire.strftime("%Y-%m-%d %H:%M:%S IRAN")
