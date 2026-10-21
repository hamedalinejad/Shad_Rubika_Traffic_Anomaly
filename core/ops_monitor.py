"""
Operational monitoring for every collected series (baseline-independent).

Rules (NOC-configurable via config/core.json → ops_monitor):
  1) point_change — |Δ| vs previous point ≥ pct threshold → warn, then escalate
  2) missing_data — no new point for N schedule intervals → warn, then escalate
  3) zero_or_flat — optional: repeated identical values (optional soft signal)

State is process-local (resets on restart). Alerts are durable in AlertStore.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class SeriesOpsState:
    last_timestamp_ms: int | None = None
    last_value: float | None = None
    change_streak: int = 0
    change_direction: str | None = None  # SPIKE_UP | SPIKE_DOWN
    missing_streak: int = 0
    last_seen_monotonic_slots: int = 0


@dataclass
class OpsMonitor:
    """Stateful consecutive-hit evaluator for operational anomalies."""

    cfg: dict[str, Any]
    states: dict[str, SeriesOpsState] = field(default_factory=dict)

    @classmethod
    def from_core_config(cls, core_cfg: dict[str, Any]) -> "OpsMonitor":
        return cls(cfg=dict(core_cfg.get("ops_monitor") or {}))

    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    def _state(self, series_id: str) -> SeriesOpsState:
        st = self.states.get(series_id)
        if st is None:
            st = SeriesOpsState()
            self.states[series_id] = st
        return st

    def on_point(
        self,
        series_id: str,
        timestamp_ms: int,
        value: float,
    ) -> list[dict[str, Any]]:
        """Evaluate a newly observed point. Returns list of alert actions."""
        if not self.enabled():
            return []

        actions: list[dict[str, Any]] = []
        st = self._state(series_id)
        change_cfg = self.cfg.get("point_change") or {}
        missing_cfg = self.cfg.get("missing_data") or {}

        # --- missing streak resets when a point arrives ---
        if st.missing_streak > 0:
            actions.append(
                {
                    "action": "resolve",
                    "direction": "MISSING",
                    "series_id": series_id,
                    "detail": {"reason": "point_received", "timestamp_ms": timestamp_ms},
                }
            )
        st.missing_streak = 0

        # --- point-to-point percent change ---
        if change_cfg.get("enabled", True) and st.last_value is not None and st.last_timestamp_ms is not None:
            prev = float(st.last_value)
            if abs(prev) > 1e-12:
                pct = (float(value) - prev) / abs(prev) * 100.0
            else:
                pct = 0.0 if abs(float(value)) < 1e-12 else (100.0 if value > 0 else -100.0)

            high = float(change_cfg.get("high_pct", 20.0))
            low = float(change_cfg.get("low_pct", -20.0))
            warn_hits = max(1, int(change_cfg.get("warn_after_hits", 1)))
            crit_hits = max(warn_hits, int(change_cfg.get("critical_after_hits", 2)))

            direction: str | None = None
            if pct >= high:
                direction = "SPIKE_UP"
            elif pct <= low:
                direction = "SPIKE_DOWN"

            if direction:
                if st.change_direction == direction:
                    st.change_streak += 1
                else:
                    st.change_direction = direction
                    st.change_streak = 1

                if st.change_streak >= crit_hits:
                    severity = "critical"
                elif st.change_streak >= warn_hits:
                    severity = "warning"
                else:
                    severity = None

                if severity:
                    actions.append(
                        {
                            "action": "open",
                            "direction": direction,
                            "series_id": series_id,
                            "severity": severity,
                            "title": (
                                f"{series_id} {direction.replace('_', ' ').lower()} "
                                f"{pct:+.1f}% vs previous point (streak={st.change_streak})"
                            ),
                            "detail": {
                                "rule": "point_change",
                                "pct": round(pct, 3),
                                "previous_value": prev,
                                "value": float(value),
                                "previous_timestamp_ms": st.last_timestamp_ms,
                                "timestamp_ms": timestamp_ms,
                                "streak": st.change_streak,
                                "high_pct": high,
                                "low_pct": low,
                            },
                        }
                    )
            else:
                # back to normal band — resolve spike alerts
                if st.change_streak > 0 and st.change_direction:
                    actions.append(
                        {
                            "action": "resolve",
                            "direction": st.change_direction,
                            "series_id": series_id,
                            "detail": {"reason": "back_to_band", "pct": round(pct, 3)},
                        }
                    )
                st.change_streak = 0
                st.change_direction = None

        st.last_timestamp_ms = int(timestamp_ms)
        st.last_value = float(value)
        return actions

    def evaluate_silence(
        self,
        series_id: str,
        last_timestamp_ms: int | None,
        *,
        now_ms: int | None = None,
        interval_seconds: float = 120.0,
    ) -> list[dict[str, Any]]:
        """Call periodically for series that may have stopped reporting."""
        if not self.enabled():
            return []
        missing_cfg = self.cfg.get("missing_data") or {}
        if not missing_cfg.get("enabled", True):
            return []

        now = now_ms if now_ms is not None else int(_utc_now().timestamp() * 1000)
        interval_ms = max(30_000, int(float(interval_seconds) * 1000))
        warn_after = max(1, int(missing_cfg.get("warn_after_missed_slots", 1)))
        crit_after = max(warn_after, int(missing_cfg.get("critical_after_missed_slots", 2)))

        st = self._state(series_id)
        if last_timestamp_ms is None:
            # never seen — do not alert until collector has produced at least once
            return []

        age_ms = max(0, now - int(last_timestamp_ms))
        missed = int(age_ms // interval_ms)
        st.missing_streak = missed

        if missed < warn_after:
            # healthy enough — resolve any open MISSING
            if missed == 0:
                return [
                    {
                        "action": "resolve",
                        "direction": "MISSING",
                        "series_id": series_id,
                        "detail": {"reason": "fresh", "age_ms": age_ms},
                    }
                ]
            return []

        severity = "critical" if missed >= crit_after else "warning"
        return [
            {
                "action": "open",
                "direction": "MISSING",
                "series_id": series_id,
                "severity": severity,
                "title": (
                    f"{series_id} missing data · ~{missed} slot(s) "
                    f"({age_ms/60000:.1f} min lag)"
                ),
                "detail": {
                    "rule": "missing_data",
                    "missed_slots": missed,
                    "age_seconds": round(age_ms / 1000.0, 1),
                    "last_timestamp_ms": last_timestamp_ms,
                    "interval_seconds": interval_seconds,
                    "warn_after_missed_slots": warn_after,
                    "critical_after_missed_slots": crit_after,
                },
            }
        ]


def apply_ops_actions(alerts: Any, actions: list[dict[str, Any]]) -> dict[str, int]:
    """Apply open/resolve actions to AlertStore. Returns counters."""
    counts = {"opened": 0, "updated": 0, "resolved": 0}
    for act in actions:
        action = act.get("action")
        series_id = str(act.get("series_id") or "")
        direction = str(act.get("direction") or "")
        if not series_id or not direction:
            continue
        if action == "resolve":
            n = alerts.resolve_if_open(series_id, direction)
            counts["resolved"] += int(n or 0)
        elif action == "open":
            result = alerts.open_or_touch(
                series_id,
                direction,
                str(act.get("severity") or "warning"),
                str(act.get("title") or f"{series_id} {direction}"),
                detail=act.get("detail"),
            )
            if result == "opened":
                counts["opened"] += 1
            else:
                counts["updated"] += 1
    return counts
