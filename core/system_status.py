"""Series health from data freshness (C3.3.2).

Missing-data leaves anomaly/Alert path and becomes HEALTHY / DEGRADED / UNAVAILABLE.
Collector freshness remains separate (lag 300 + stale 420/600).
"""

from __future__ import annotations

import math
import time
from typing import Any


HEALTHY = "HEALTHY"
DEGRADED = "DEGRADED"
UNAVAILABLE = "UNAVAILABLE"


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def effective_status_params(
    core_cfg: dict[str, Any],
    series_id: str,
    *,
    registry_expected_lag: int | None = None,
    interval_seconds: int = 120,
) -> dict[str, Any]:
    section = core_cfg.get("system_status") if isinstance(core_cfg.get("system_status"), dict) else {}
    defaults = dict(section.get("defaults") or {})
    overrides = dict((section.get("series_overrides") or {}).get(series_id) or {})
    expected = overrides.get("expected_lag_seconds")
    if expected is None:
        expected = registry_expected_lag
    if expected is None:
        expected = defaults.get("expected_lag_seconds", 300)
    return {
        "expected_lag_seconds": _int(expected, 300),
        "lag_slack_seconds": _int(overrides.get("lag_slack_seconds", defaults.get("lag_slack_seconds", 120)), 120),
        "warn_after_missed_slots": _int(
            overrides.get("warn_after_missed_slots", defaults.get("warn_after_missed_slots", 2)), 2
        ),
        "critical_after_missed_slots": _int(
            overrides.get("critical_after_missed_slots", defaults.get("critical_after_missed_slots", 2)), 2
        ),
        "never_seen_warn_after_seconds": _int(
            overrides.get("never_seen_warn_after_seconds", defaults.get("never_seen_warn_after_seconds", 600)), 600
        ),
        "never_seen_critical_after_seconds": _int(
            overrides.get(
                "never_seen_critical_after_seconds",
                defaults.get("never_seen_critical_after_seconds", 900),
            ),
            900,
        ),
        "interval_seconds": int(interval_seconds),
    }


def classify_series_health(
    *,
    last_source_timestamp_ms: int | None,
    now_ms: int | None = None,
    params: dict[str, Any],
    ever_seen: bool = True,
) -> dict[str, Any]:
    """Return health state without opening alerts."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    interval = max(1, _int(params.get("interval_seconds"), 120))
    expected = _int(params.get("expected_lag_seconds"), 300)
    slack = _int(params.get("lag_slack_seconds"), 120)
    warn_slots = max(1, _int(params.get("warn_after_missed_slots"), 2))
    crit_slots = max(warn_slots, _int(params.get("critical_after_missed_slots"), 2))

    if last_source_timestamp_ms is None:
        # Apply the configured first-sample grace period when the monitoring
        # start time is known. Without it, do not invent an elapsed age.
        started = params.get("monitoring_started_at_ms")
        if started is None:
            return {
                "state": DEGRADED,
                "missed_slots": None,
                "raw_age_seconds": None,
                "effective_age_seconds": None,
                "reason": "never_seen_start_unknown",
            }
        never_seen_age = max(0.0, (now - int(started)) / 1000.0)
        warn_after = max(0, _int(params.get("never_seen_warn_after_seconds"), 600))
        critical_after = max(warn_after, _int(params.get("never_seen_critical_after_seconds"), 900))
        state = UNAVAILABLE if never_seen_age >= critical_after else (
            DEGRADED if never_seen_age >= warn_after else HEALTHY
        )
        return {
            "state": state,
            "missed_slots": None,
            "raw_age_seconds": never_seen_age,
            "effective_age_seconds": never_seen_age,
            "reason": "never_seen",
        }

    raw_age = (now - int(last_source_timestamp_ms)) / 1000.0
    if raw_age < 0:
        return {
            "state": DEGRADED,
            "missed_slots": 0,
            "raw_age_seconds": raw_age,
            "effective_age_seconds": raw_age,
            "reason": "future_source_timestamp",
        }
    effective_age = max(0.0, raw_age - (expected + slack))
    missed = int(math.floor(effective_age / interval))
    if missed >= crit_slots:
        state = UNAVAILABLE
    elif missed >= warn_slots:
        state = DEGRADED
    else:
        state = HEALTHY
    return {
        "state": state,
        "missed_slots": missed,
        "raw_age_seconds": raw_age,
        "effective_age_seconds": effective_age,
        "reason": "freshness",
    }


class SeriesHealthTracker:
    """In-memory last-seen timestamps for system_status (not AlertStore)."""

    def __init__(self) -> None:
        self._last_ts: dict[str, int] = {}

    def observe(self, series_id: str, source_timestamp_ms: int) -> None:
        sid = str(series_id)
        ts = int(source_timestamp_ms)
        prev = self._last_ts.get(sid)
        if prev is None or ts > prev:
            self._last_ts[sid] = ts

    def last_ts(self, series_id: str) -> int | None:
        return self._last_ts.get(str(series_id))

    def health_for(
        self,
        series_id: str,
        core_cfg: dict[str, Any],
        *,
        registry_expected_lag: int | None = None,
        interval_seconds: int = 120,
        now_ms: int | None = None,
        monitoring_started_at_ms: int | None = None,
    ) -> dict[str, Any]:
        params = effective_status_params(
            core_cfg,
            series_id,
            registry_expected_lag=registry_expected_lag,
            interval_seconds=interval_seconds,
        )
        last = self.last_ts(series_id)
        params["monitoring_started_at_ms"] = monitoring_started_at_ms
        return classify_series_health(
            last_source_timestamp_ms=last,
            now_ms=now_ms,
            params=params,
            ever_seen=last is not None,
        )
