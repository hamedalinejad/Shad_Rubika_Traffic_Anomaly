"""Baseline-independent operational monitoring for every enabled collector series.

The monitor is deliberately deterministic and configurable: data gaps account for
known source publication lag; duplicate/out-of-order samples never rewind state;
and each alert includes enough evidence for an operator to investigate it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import math
from typing import Any


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _finite_float(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return out if math.isfinite(out) else default


def _positive_seconds(value: Any, default: float) -> float:
    return max(0.0, _finite_float(value, default))


def _context(series_id: str, context: dict[str, Any] | None) -> dict[str, Any]:
    raw = context or {}
    return {
        "series_id": series_id,
        "panel_title": str(raw.get("panel_title") or raw.get("title") or series_id),
        "axis_name": str(raw.get("axis_name") or ""),
        "panel_id": raw.get("panel_id"),
        "itemid": str(raw.get("itemid") or ""),
        "dashboard_uid": str(raw.get("dashboard_uid") or ""),
        "dashboard_url": str(raw.get("dashboard_url") or ""),
        "query_file": str(raw.get("query_file") or ""),
        "endpoint": str(raw.get("endpoint") or ""),
    }


@dataclass
class SeriesOpsState:
    last_timestamp_ms: int | None = None
    last_value: float | None = None
    change_streak: int = 0
    change_direction: str | None = None
    ok_streak: int = 0  # consecutive in-band points (for resolve hysteresis)
    flatline_streak: int = 0
    missing_streak: int = 0
    monitored_since_ms: int | None = None
    last_percent_change: float | None = None


@dataclass
class OpsMonitor:
    """Stateful evaluator for point-to-point changes, flatlines and data silence."""

    cfg: dict[str, Any]
    states: dict[str, SeriesOpsState] = field(default_factory=dict)
    _last_window_signals: dict[str, set[str]] = field(default_factory=dict, init=False, repr=False)

    def window_signals(self, series_id: str) -> tuple[str, ...]:
        """Return detector breaches observed on the most recent accepted point."""
        return tuple(sorted(self._last_window_signals.get(str(series_id), set())))

    @classmethod
    def from_core_config(cls, core_cfg: dict[str, Any]) -> "OpsMonitor":
        return cls(cfg=dict(core_cfg.get("ops_monitor") or {}))

    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    def _state(self, series_id: str, now_ms: int | None = None) -> SeriesOpsState:
        state = self.states.get(series_id)
        if state is None:
            state = SeriesOpsState(monitored_since_ms=now_ms)
            self.states[series_id] = state
        elif state.monitored_since_ms is None and now_ms is not None:
            state.monitored_since_ms = int(now_ms)
        return state

    def state_payload(self, series_id: str) -> dict[str, Any]:
        return asdict(self._state(series_id))

    def snapshot(self, series_id: str) -> dict[str, Any] | None:
        state = self.states.get(series_id)
        return asdict(state) if state is not None else None

    def restore(self, series_id: str, snapshot: dict[str, Any] | None) -> None:
        if snapshot is None:
            self.states.pop(series_id, None)
            return
        valid = {}
        for key in SeriesOpsState.__dataclass_fields__:
            if key in snapshot:
                valid[key] = snapshot[key]
        try:
            self.states[series_id] = SeriesOpsState(**valid)
        except (TypeError, ValueError):
            self.states.pop(series_id, None)

    def load_states(self, stored: dict[str, dict[str, Any]]) -> None:
        for series_id, payload in stored.items():
            if not isinstance(payload, dict):
                continue
            valid = {}
            for key in SeriesOpsState.__dataclass_fields__:
                if key in payload:
                    valid[key] = payload[key]
            try:
                self.states[str(series_id)] = SeriesOpsState(**valid)
            except (TypeError, ValueError):
                # One malformed state row must not disable monitoring for other series.
                continue

    def _meta_detail(
        self,
        series_id: str,
        context: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return _context(series_id, context)


    def _rule_config(self, series_id: str, rule_name: str) -> dict[str, Any]:
        """Resolve global rule defaults plus an optional per-series override."""
        resolved = dict(self.cfg.get(rule_name) or {})
        overrides = self.cfg.get("series_overrides") or {}
        series_override = overrides.get(series_id) if isinstance(overrides, dict) else None
        if isinstance(series_override, dict):
            rule_override = series_override.get(rule_name)
            if isinstance(rule_override, dict):
                resolved.update(rule_override)
        return resolved

    def on_point(
        self,
        series_id: str,
        timestamp_ms: int,
        value: float,
        *,
        interval_seconds: float = 120.0,
        context: dict[str, Any] | None = None,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Evaluate a single observation; duplicate/out-of-order timestamps are inert."""
        self._last_window_signals[str(series_id)] = set()
        if not self.enabled():
            return []
        ts = int(timestamp_ms)
        current = float(value)
        if ts <= 0 or not math.isfinite(current):
            return []

        actions: list[dict[str, Any]] = []
        st = self._state(series_id, now_ms=now_ms or int(_utc_now().timestamp() * 1000))
        change_cfg = self._rule_config(series_id, "point_change")
        flat_cfg = self._rule_config(series_id, "flatline")
        interval = max(30.0, _positive_seconds(interval_seconds, 120.0))
        metadata = self._meta_detail(series_id, context)

        # Replayed pending rows after a Core restart are common in at-least-once
        # processing. Never rewind a series or resolve a newer alert from old data.
        if st.last_timestamp_ms is not None and ts <= int(st.last_timestamp_ms):
            return []

        previous_ts = st.last_timestamp_ms
        previous_value = st.last_value
        gap_seconds = ((ts - previous_ts) / 1000.0) if previous_ts is not None else None
        max_gap_slots = max(1.0, _finite_float(change_cfg.get("max_comparison_gap_slots", 1.5), 1.5))
        adjacent = previous_ts is not None and gap_seconds is not None and gap_seconds <= interval * max_gap_slots

        # Any newly accepted point proves that the series has resumed.
        if st.missing_streak > 0:
            actions.append({
                "action": "resolve",
                "direction": "MISSING",
                "series_id": series_id,
                "detail": {
                    "rule": "missing_data",
                    "reason": "new_point_received",
                    "timestamp_ms": ts,
                    "value": current,
                    "previous_missing_slots": st.missing_streak,
                    **metadata,
                },
            })
        st.missing_streak = 0

        direction: str | None = None
        pct: float | None = None
        zero_transition = False
        can_check_change = bool(change_cfg.get("enabled", True)) and adjacent and previous_value is not None
        if can_check_change:
            previous = float(previous_value)
            delta = current - previous
            epsilon = max(0.0, _finite_float(change_cfg.get("zero_epsilon", 1e-12), 1e-12))
            if abs(previous) <= epsilon:
                zero_transition = abs(current) > epsilon
                if zero_transition and bool(change_cfg.get("alert_zero_transition", True)):
                    direction = "SPIKE_UP" if current > 0 else "SPIKE_DOWN"
            else:
                pct = delta / abs(previous) * 100.0
                high = _finite_float(change_cfg.get("high_pct", 20.0), 20.0)
                low = _finite_float(change_cfg.get("low_pct", -20.0), -20.0)
                if pct >= high:
                    direction = "SPIKE_UP"
                elif pct <= low:
                    direction = "SPIKE_DOWN"

        # A comparison gap breaks the consecutive-run contract. We deliberately
        # do not compare across skipped/missing source slots.
        if previous_ts is not None and not adjacent and st.change_direction:
            actions.append({
                "action": "resolve",
                "direction": st.change_direction,
                "series_id": series_id,
                "detail": {
                    "rule": "point_change",
                    "reason": "comparison_gap",
                    "previous_timestamp_ms": previous_ts,
                    "timestamp_ms": ts,
                    "gap_seconds": gap_seconds,
                    "max_comparison_gap_seconds": round(interval * max_gap_slots, 3),
                    **metadata,
                },
            })
            st.change_streak = 0
            st.change_direction = None

        if direction and st.change_direction and st.change_direction != direction:
            # A direct reversal must close the old directional alert before
            # opening the opposite one; otherwise the old fingerprint could
            # remain OPEN indefinitely.
            actions.append({
                "action": "resolve",
                "direction": st.change_direction,
                "series_id": series_id,
                "detail": {
                    "rule": "point_change",
                    "reason": "direction_reversed",
                    "previous_direction": st.change_direction,
                    "new_direction": direction,
                    "previous_value": float(previous_value) if previous_value is not None else None,
                    "value": current,
                    "percent_change": round(pct, 3) if pct is not None else None,
                    "previous_timestamp_ms": previous_ts,
                    "timestamp_ms": ts,
                    **metadata,
                },
            })
            st.change_streak = 0
            st.change_direction = None
            st.ok_streak = 0

        if direction:
            self._last_window_signals[str(series_id)].add(direction)
            # Consecutive-hit hysteresis must reset after even one accepted
            # in-band point. A still-open alert may remain during its recovery
            # window, but that recovery point is never part of the breach streak.
            if st.change_direction == direction and adjacent and st.ok_streak == 0:
                st.change_streak += 1
            else:
                st.change_direction = direction
                st.change_streak = 1
            st.ok_streak = 0

            warn_hits = max(1, int(change_cfg.get("warn_after_hits", 1)))
            critical_hits = max(warn_hits, int(change_cfg.get("critical_after_hits", 1)))
            # A magnitude-based immediate critical threshold is opt-in. When it is
            # absent, critical severity follows the configured consecutive-hit
            # contract; using high_pct as an implicit critical threshold made every
            # first warning immediately critical.
            critical_pct_raw = change_cfg.get("critical_pct")
            critical_pct = (
                abs(_finite_float(critical_pct_raw, math.inf))
                if critical_pct_raw is not None
                else None
            )
            magnitude = abs(pct) if pct is not None else None
            zero_transition_critical = bool(change_cfg.get("zero_transition_critical", False))
            magnitude_critical = (
                critical_pct is not None
                and magnitude is not None
                and magnitude >= critical_pct
            )
            immediate_critical = (
                (zero_transition and zero_transition_critical) or magnitude_critical
            )
            streak_critical = st.change_streak >= critical_hits
            if streak_critical or immediate_critical:
                severity = "critical"
            elif st.change_streak >= warn_hits:
                severity = "warning"
            else:
                severity = None
            if severity:
                current_high = _finite_float(change_cfg.get("high_pct", 20.0), 20.0)
                current_low = _finite_float(change_cfg.get("low_pct", -20.0), -20.0)
                label = metadata["panel_title"]
                axis = f" / {metadata['axis_name']}" if metadata.get("axis_name") else ""
                if zero_transition:
                    why = (
                        f"zero→non-zero jump (value={current:,.0f})"
                        if direction == "SPIKE_UP"
                        else f"collapsed to ~0 (was {float(previous_value):,.0f})"
                    )
                    thr_text = f"threshold band +{current_high:g}% / {current_low:g}%"
                    over_text = "zero-transition rule"
                else:
                    pct_val = float(pct) if pct is not None else 0.0
                    thr = current_high if direction == "SPIKE_UP" else current_low
                    # How far past the threshold (percentage points)
                    if direction == "SPIKE_UP":
                        over_by = pct_val - current_high
                        thr_text = f"threshold +{current_high:g}%"
                        over_text = f"{over_by:+.1f}pp over threshold"
                    else:
                        over_by = current_low - pct_val
                        thr_text = f"threshold {current_low:g}%"
                        over_text = f"{over_by:.1f}pp beyond threshold"
                    why = (
                        f"{pct_val:+.1f}% vs previous point "
                        f"({float(previous_value):,.0f} → {current:,.0f}); "
                        f"{thr_text}; {over_text}"
                    )
                if streak_critical:
                    critical_trigger = "consecutive_hits"
                elif zero_transition and zero_transition_critical:
                    critical_trigger = "configured_zero_transition_override"
                elif magnitude_critical:
                    critical_trigger = "configured_magnitude_threshold"
                else:
                    critical_trigger = None
                severity_explanation = (
                    f"Warning requires {warn_hits} consecutive anomalous source point(s). "
                    f"Critical requires {critical_hits} consecutive anomalous point(s), "
                    f"or an absolute percentage change of at least {critical_pct:g}%"
                    if critical_pct is not None
                    else f"Warning requires {warn_hits} consecutive anomalous source point(s); "
                         f"Critical requires {critical_hits} consecutive anomalous point(s)"
                )
                if zero_transition_critical:
                    severity_explanation += "; zero↔non-zero transitions are configured as immediate Critical."
                title = (
                    f"{label}{axis}: {direction.replace('_', ' ')} — {why} "
                    f"[hits {st.change_streak}/{critical_hits}, severity={severity}; "
                    f"critical trigger={critical_trigger or 'not met'}]"
                )
                full_explanation = (
                    f"{why}. {severity_explanation}. "
                    f"Critical trigger: {critical_trigger or 'not met'}."
                )
                actions.append({
                    "action": "open",
                    "direction": direction,
                    "series_id": series_id,
                    "severity": severity,
                    "title": title,
                    "detail": {
                        "rule": "point_change",
                        "reason": "zero_transition" if zero_transition else "consecutive_point_change",
                        "explanation": full_explanation,
                        "percent_change": round(pct, 3) if pct is not None else None,
                        "threshold_high_pct": current_high,
                        "threshold_low_pct": current_low,
                        "threshold_applied_pct": current_high if direction == "SPIKE_UP" else current_low,
                        "over_threshold_pp": (
                            None if zero_transition or pct is None
                            else round(
                                (float(pct) - current_high) if direction == "SPIKE_UP"
                                else (current_low - float(pct)),
                                3,
                            )
                        ),
                        "critical_pct": critical_pct,
                        "magnitude_critical": magnitude_critical,
                        "zero_transition_critical": zero_transition_critical,
                        "immediate_critical": immediate_critical,
                        "streak_critical": streak_critical,
                        "critical_trigger": critical_trigger,
                        "delta": round(current - float(previous_value), 6) if previous_value is not None else None,
                        "previous_value": float(previous_value) if previous_value is not None else None,
                        "value": current,
                        "previous_timestamp_ms": previous_ts,
                        "timestamp_ms": ts,
                        "gap_seconds": gap_seconds,
                        "max_comparison_gap_seconds": round(interval * max_gap_slots, 3),
                        "streak": st.change_streak,
                        "high_pct": current_high,
                        "low_pct": current_low,
                        "warn_after_hits": warn_hits,
                        "critical_after_hits": critical_hits,
                        "zero_transition": zero_transition,
                        **metadata,
                    },
                })
        else:
            # Point is inside the configured high/low band (or not comparable).
            # Critical/warning SPIKE alerts clear only after resolve_after_ok_hits
            # consecutive in-band samples (hysteresis). Default = 1 (immediate).
            resolve_hits = max(1, int(change_cfg.get("resolve_after_ok_hits", 1)))
            if st.change_direction:
                if adjacent:
                    st.ok_streak = int(st.ok_streak or 0) + 1
                else:
                    # Gap too large: still count as recovery signal but reset streak base.
                    st.ok_streak = 1
                if st.ok_streak >= resolve_hits:
                    actions.append({
                        "action": "resolve",
                        "direction": st.change_direction,
                        "series_id": series_id,
                        "detail": {
                            "rule": "point_change",
                            "reason": "back_within_threshold" if adjacent else "comparison_gap",
                            "percent_change": round(pct, 3) if pct is not None else None,
                            "ok_streak": st.ok_streak,
                            "resolve_after_ok_hits": resolve_hits,
                            "previous_timestamp_ms": previous_ts,
                            "timestamp_ms": ts,
                            "value": current,
                            **metadata,
                        },
                    })
                    st.change_streak = 0
                    st.change_direction = None
                    st.ok_streak = 0
            else:
                st.ok_streak = 0
                st.change_streak = 0
        st.last_percent_change = round(pct, 3) if pct is not None else None

        # Optional flatline detector. Disabled by default because a stable value
        # can be legitimate for counters/sessions; configure it per NOC series.
        flat_enabled = bool(flat_cfg.get("enabled", False))
        if flat_enabled and adjacent and previous_value is not None and current == float(previous_value):
            st.flatline_streak += 1
            self._last_window_signals[str(series_id)].add("FLATLINE")
            warn_hits = max(1, int(flat_cfg.get("warn_after_hits", 5)))
            critical_hits = max(warn_hits, int(flat_cfg.get("critical_after_hits", 10)))
            if st.flatline_streak >= warn_hits:
                severity = "critical" if st.flatline_streak >= critical_hits else "warning"
                label = metadata["panel_title"]
                axis = f" / {metadata['axis_name']}" if metadata.get("axis_name") else ""
                actions.append({
                    "action": "open",
                    "direction": "FLATLINE",
                    "series_id": series_id,
                    "severity": severity,
                    "title": f"{label}{axis}: value unchanged for {st.flatline_streak} intervals",
                    "detail": {
                        "rule": "flatline",
                        "explanation": (
                            f"The value remained exactly {current:,.6g} across "
                            f"{st.flatline_streak} consecutive source intervals "
                            f"of {interval:.0f}s. Warning begins at {warn_hits} intervals; "
                            f"Critical begins at {critical_hits} intervals. This rule is intended "
                            f"for series where a constant reading is operationally abnormal."
                        ),
                        "previous_value": float(previous_value),
                        "value": current,
                        "unchanged_delta": 0.0,
                        "streak": st.flatline_streak,
                        "warn_after_hits": warn_hits,
                        "critical_after_hits": critical_hits,
                        "interval_seconds": interval,
                        "timestamp_ms": ts,
                        **metadata,
                    },
                })
        else:
            if st.flatline_streak > 0:
                actions.append({
                    "action": "resolve",
                    "direction": "FLATLINE",
                    "series_id": series_id,
                    "detail": {
                        "rule": "flatline",
                        "reason": "value_changed_or_gap",
                        "timestamp_ms": ts,
                        "value": current,
                        **metadata,
                    },
                })
            st.flatline_streak = 0

        st.last_timestamp_ms = ts
        st.last_value = current
        if st.monitored_since_ms is None:
            st.monitored_since_ms = int(now_ms or _utc_now().timestamp() * 1000)
        return actions

    def evaluate_silence(
        self,
        series_id: str,
        last_timestamp_ms: int | None,
        *,
        now_ms: int | None = None,
        interval_seconds: float = 120.0,
        expected_lag_seconds: float | None = None,
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Detect missing observations after subtracting normal upstream source lag."""
        if not self.enabled():
            return []
        missing_cfg = self._rule_config(series_id, "missing_data")
        if not missing_cfg.get("enabled", True):
            return []

        now = int(now_ms if now_ms is not None else _utc_now().timestamp() * 1000)
        interval = max(30.0, _positive_seconds(interval_seconds, 120.0))
        interval_ms = int(interval * 1000)
        expected_lag = _positive_seconds(
            expected_lag_seconds if expected_lag_seconds is not None else self.cfg.get("expected_lag_seconds", 0),
            0.0,
        )
        lag_slack = _positive_seconds(missing_cfg.get("lag_slack_seconds"), 0.0)
        # Budget = known Grafana publication lag + slack (covers retry windows)
        lag_budget = expected_lag + lag_slack
        expected_lag_ms = int(lag_budget * 1000)
        warn_after = max(1, int(missing_cfg.get("warn_after_missed_slots", 2)))
        critical_after = max(warn_after, int(missing_cfg.get("critical_after_missed_slots", 3)))
        st = self._state(series_id, now_ms=now)
        metadata = self._meta_detail(series_id, context)

        never_seen = last_timestamp_ms is None
        if never_seen:
            observed_since = int(st.monitored_since_ms if st.monitored_since_ms is not None else now)
            raw_age_ms = max(0, now - observed_since)
            reference_ts = None
        else:
            reference_ts = int(last_timestamp_ms)
            raw_age_ms = max(0, now - reference_ts)

        effective_age_ms = max(0, raw_age_ms - expected_lag_ms)
        missed = effective_age_ms // interval_ms
        previous_missing_streak = int(st.missing_streak or 0)
        st.missing_streak = int(missed)

        if never_seen:
            # No first value should not stay invisible forever. Grace defaults to
            # the expected upstream delay plus the configured number of missed slots.
            warn_seconds = _positive_seconds(
                missing_cfg.get("never_seen_warn_after_seconds"),
                expected_lag + interval * warn_after,
            )
            critical_seconds = _positive_seconds(
                missing_cfg.get("never_seen_critical_after_seconds"),
                expected_lag + interval * critical_after,
            )
            critical_seconds = max(warn_seconds, critical_seconds)
            elapsed_seconds = raw_age_ms / 1000.0
            if elapsed_seconds < warn_seconds:
                # Emit a harmless neutral transition so the timestamp-aware
                # MultiWindow gate can record a real non-breach observation.
                # AlertStore.resolve_if_open is a no-op when no MISSING alert
                # exists; this avoids treating the pre-grace period as "no data"
                # in the confirmation history.
                return [{
                    "action": "resolve",
                    "direction": "MISSING",
                    "series_id": series_id,
                    "detail": {
                        "rule": "missing_data",
                        "reason": "within_never_seen_grace",
                        "never_seen": True,
                        "missed_slots": 0,
                        "seconds_since_monitoring_started": round(elapsed_seconds, 1),
                        "warn_after_seconds": warn_seconds,
                        "critical_after_seconds": critical_seconds,
                        "expected_lag_seconds": expected_lag,
                        "interval_seconds": interval,
                        "timestamp_ms": now,
                        "last_timestamp_ms": None,
                        **metadata,
                    },
                }]
            severity = "critical" if elapsed_seconds >= critical_seconds else "warning"
            title = (
                f"{metadata['panel_title']}: NEVER SEEN — no point stored since monitor start "
                f"({elapsed_seconds/60.0:.1f} min elapsed; warn≥{warn_seconds/60.0:.1f}m critical≥{critical_seconds/60.0:.1f}m; "
                f"expected_lag={expected_lag:.0f}s)"
            )
            detail = {
                "rule": "missing_data",
                "reason": "never_seen",
                "never_seen": True,
                "explanation": (
                    f"No first observation has reached the Core bus since monitoring began. "
                    f"Elapsed={elapsed_seconds:.1f}s; warning grace={warn_seconds:.1f}s; "
                    f"critical grace={critical_seconds:.1f}s; expected source lag={expected_lag:.1f}s."
                ),
                "seconds_since_monitoring_started": round(elapsed_seconds, 1),
                "warn_after_seconds": warn_seconds,
                "critical_after_seconds": critical_seconds,
                "expected_lag_seconds": expected_lag,
                "interval_seconds": interval,
                "last_timestamp_ms": None,
                "last_value": None,
                **metadata,
            }
            return [{
                "action": "open", "direction": "MISSING", "series_id": series_id,
                "severity": severity, "title": title, "detail": detail,
            }]

        if missed < warn_after:
            # Always clear false-positive MISSING when inside the lag budget.
            return [{
                "action": "resolve",
                "direction": "MISSING",
                "series_id": series_id,
                "detail": {
                    "rule": "missing_data",
                    "reason": (
                        "recovered_within_threshold"
                        if previous_missing_streak > 0
                        else "within_lag_budget"
                    ),
                    "missed_slots": int(missed),
                    "raw_age_seconds": round(raw_age_ms / 1000.0, 1),
                    "effective_age_seconds": round(effective_age_ms / 1000.0, 1),
                    "expected_lag_seconds": expected_lag,
                    "lag_slack_seconds": lag_slack,
                    "lag_budget_seconds": lag_budget,
                    "last_timestamp_ms": reference_ts,
                    **metadata,
                },
            }]

        severity = "critical" if missed >= critical_after else "warning"
        last_value = st.last_value
        title = (
            f"{metadata['panel_title']}: MISSING — effective lag {effective_age_ms / 60000.0:.1f} min "
            f"({int(missed)} missed slot(s); warn≥{warn_after} critical≥{critical_after}; "
            f"raw_age={raw_age_ms/1000.0:.0f}s expected_lag={expected_lag:.0f}s interval={interval:.0f}s)"
        )
        detail = {
            "rule": "missing_data",
            "reason": "source_point_overdue",
            "explanation": (
                f"No new point after lag budget. effective_age={effective_age_ms/1000.0:.1f}s "
                f"(raw={raw_age_ms/1000.0:.1f}s − expected_lag={expected_lag:.0f}s). "
                f"missed_slots={int(missed)} vs warn={warn_after}/critical={critical_after}."
            ),
            "never_seen": False,
            "missed_slots": int(missed),
            "raw_age_seconds": round(raw_age_ms / 1000.0, 1),
            "effective_age_seconds": round(effective_age_ms / 1000.0, 1),
            "expected_lag_seconds": expected_lag,
            "lag_slack_seconds": lag_slack,
            "lag_budget_seconds": lag_budget,
            "interval_seconds": interval,
            "warn_after_missed_slots": warn_after,
            "critical_after_missed_slots": critical_after,
            "last_timestamp_ms": reference_ts,
            "last_value": last_value,
            **metadata,
        }
        return [{
            "action": "open",
            "direction": "MISSING",
            "series_id": series_id,
            "severity": severity,
            "title": title,
            "detail": detail,
        }]


def apply_ops_actions(
    alerts: Any,
    actions: list[dict[str, Any]],
    *,
    state_updates: dict[str, dict[str, Any]] | None = None,
    core_cfg: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Apply alert transitions and optional monitor state updates.

    AlertStore implementations that support atomic updates commit the actions and
    series state in one transaction. The fallback keeps compatibility with small
    test doubles and downstream integrations.
    """
    atomic = getattr(alerts, "apply_ops_actions_with_state", None)
    if callable(atomic) and state_updates is not None:
        # Commit state first; AlertStore delivers notifications after commit.
        try:
            return atomic(actions, state_updates, core_cfg=core_cfg)
        except TypeError as exc:
            if "core_cfg" not in str(exc):
                raise
            return atomic(actions, state_updates)

    counts = {"opened": 0, "updated": 0, "resolved": 0}
    supported_actions = {"open", "open_or_touch", "touch", "resolve"}
    for act in actions:
        if not isinstance(act, dict):
            raise ValueError("Core alert action must be an object")
        action = str(act.get("action") or "").strip().lower()
        if action not in supported_actions:
            # Never silently acknowledge a bus point after dropping a detector
            # action whose name drifted across the worker/store boundary.
            raise ValueError(f"Unsupported Core alert action: {action or '<missing>'}")
        series_id = str(act.get("series_id") or "")
        direction = str(act.get("direction") or "")
        if not series_id or not direction:
            continue
        if action == "resolve":
            detail = act.get("detail") if isinstance(act.get("detail"), dict) else None
            rule = str(detail.get("rule") or "").strip() if detail else ""
            try:
                n = alerts.resolve_if_open(
                    series_id, direction, detail=detail, rule=rule or None
                )
            except TypeError:
                # Retain support for minimal legacy adapters used by integrations.
                n = alerts.resolve_if_open(series_id, direction)
            counts["resolved"] += int(n or 0)
        elif action in ("open", "open_or_touch", "touch"):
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
            if core_cfg is not None:
                try:
                    from core.notify import notify_alert_event
                    notify_alert_event(
                        core_cfg,
                        event="opened" if result == "opened" else "updated",
                        series_id=series_id,
                        direction=direction,
                        severity=str(act.get("severity") or "warning"),
                        title=str(act.get("title") or ""),
                        detail=act.get("detail") if isinstance(act.get("detail"), dict) else None,
                    )
                except Exception:
                    pass
    return counts
