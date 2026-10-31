"""Timestamp-aware multi-window confirmation gate.

Every accepted source point contributes one observation (breach or non-breach)
to each configured direction. Detector hits update that same timestamp from
False to True. This prevents sparse alert-only histories from being mistaken
for consecutive or sustained breaches.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from core import constants as C


class MultiWindowGate:
    _OPS_DIRECTIONS = (
        C.DIR_SPIKE_UP, C.DIR_SPIKE_DOWN, C.DIR_FLATLINE,
    )
    _BASELINE_DIRECTIONS = (C.DIR_HIGH, C.DIR_LOW, C.DIR_MIXED)
    _DRIFT_DIRECTIONS = (C.DIR_DRIFT_UP, C.DIR_DRIFT_DOWN)
    # HARD ZERO/CLIP are absolute guards; MISSING is age/lag based. They are
    # intentionally outside this sample-count confirmation gate.
    _DIRECTIONS = _OPS_DIRECTIONS + _BASELINE_DIRECTIONS + _DRIFT_DIRECTIONS
    _BYPASS_DIRECTIONS = (C.DIR_MISSING, C.DIR_HARD_ZERO, C.DIR_HARD_CLIP)

    def __init__(self, cfg: dict[str, Any]):
        root = cfg.get("multi_window") if isinstance(cfg.get("multi_window"), dict) else {}
        self.root = root
        self.enabled = bool(root.get("enabled", False))
        self.short_slots = max(1, int(root.get("short_slots", 2)))
        self.long_slots = max(self.short_slots, int(root.get("long_slots", 6)))
        self.min_short = int(root.get("min_short_breaches", self.short_slots))
        self.min_long = int(root.get("min_long_breaches", max(1, (self.long_slots + 1) // 2)))
        self.apply_sev = str(root.get("apply_to_severity") or C.SEV_CRITICAL).lower()
        dirs = root.get("apply_to_directions")
        self.apply_dirs = {str(d) for d in dirs} if isinstance(dirs, list) and dirs else None
        self._hist: dict[str, deque[bool]] = defaultdict(lambda: deque(maxlen=self.long_slots))
        self._last_timestamp_ms: dict[str, int] = {}
        overrides = root.get("series_overrides")
        self.overrides = overrides if isinstance(overrides, dict) else {}

    def _key(self, series_id: str, direction: str) -> str:
        return f"{series_id}|{direction}"

    def export_state(self) -> dict[str, Any]:
        return {
            "history_schema_version": 2,
            "history": {key: list(values) for key, values in self._hist.items()},
            "last_timestamp_ms": dict(self._last_timestamp_ms),
        }

    def export_series_state(self, series_id: str) -> dict[str, Any]:
        """Export only one series' confirmation windows for point-level recovery."""
        prefix = f"{series_id}|"
        return {
            "history_schema_version": 2,
            "history": {
                key: list(values)
                for key, values in self._hist.items()
                if key.startswith(prefix)
            },
            "last_timestamp_ms": {
                key: value
                for key, value in self._last_timestamp_ms.items()
                if key.startswith(prefix)
            },
        }

    def restore_series_state(self, series_id: str, payload: dict[str, Any] | None) -> None:
        """Replace one series' window state from a completed Detection snapshot."""
        prefix = f"{series_id}|"
        for key in [key for key in self._hist if key.startswith(prefix)]:
            self._hist.pop(key, None)
        for key in [key for key in self._last_timestamp_ms if key.startswith(prefix)]:
            self._last_timestamp_ms.pop(key, None)
        if not isinstance(payload, dict):
            return
        try:
            schema_version = int(payload.get("history_schema_version") or 0)
        except (TypeError, ValueError, OverflowError):
            return
        if schema_version != 2:
            return

        history = payload.get("history")
        if isinstance(history, dict):
            long_slots = self._params_for(series_id)["long_slots"]
            for key, raw in history.items():
                if (
                    not isinstance(key, str)
                    or not key.startswith(prefix)
                    or not isinstance(raw, list)
                ):
                    continue
                if any(
                    not isinstance(value, (bool, int))
                    or value not in (False, True, 0, 1)
                    for value in raw
                ):
                    continue
                self._hist[key] = deque(
                    [bool(value) for value in raw[-long_slots:]],
                    maxlen=long_slots,
                )

        timestamps = payload.get("last_timestamp_ms")
        if isinstance(timestamps, dict):
            for key, value in timestamps.items():
                if not isinstance(key, str) or not key.startswith(prefix):
                    continue
                try:
                    self._last_timestamp_ms[key] = int(value)
                except (TypeError, ValueError, OverflowError):
                    continue

    def load_state(self, payload: dict[str, Any] | None) -> None:
        self._hist = defaultdict(lambda: deque(maxlen=self.long_slots))
        self._last_timestamp_ms = {}
        if not isinstance(payload, dict):
            return
        # The timestamp cursor is still valid in legacy checkpoints and must
        # survive migration so a replayed source point cannot become a new slot.
        timestamps = payload.get("last_timestamp_ms")
        if isinstance(timestamps, dict):
            for key, value in timestamps.items():
                try:
                    self._last_timestamp_ms[str(key)] = int(value)
                except (TypeError, ValueError, OverflowError):
                    continue

        # Legacy versions recorded only alert events, not every accepted source
        # observation. Treating those sparse events as a complete time window
        # could falsely satisfy short/long confirmation immediately after upgrade.
        # Start with empty windows until fresh schema-v2 observations arrive.
        try:
            schema_version = int(payload.get("history_schema_version") or 1)
        except (TypeError, ValueError, OverflowError):
            schema_version = 1
        if schema_version != 2:
            return
        history = payload.get("history")
        if isinstance(history, dict):
            for key, raw in history.items():
                if not isinstance(key, str) or not isinstance(raw, list):
                    continue
                # Window length is resolved per series, not from the global
                # default. A per-series long_slots override may be larger than
                # the global window and must survive restart/hot-reload.
                series_id, separator, direction = key.rpartition("|")
                if not separator or not series_id or not direction:
                    continue
                long_slots = self._params_for(series_id)["long_slots"]
                # Exported states are booleans. Reject malformed legacy values
                # instead of treating strings such as "false" as True.
                if any(not isinstance(value, (bool, int)) or value not in (False, True, 0, 1) for value in raw):
                    continue
                values = [bool(value) for value in raw[-long_slots:]]
                self._hist[key] = deque(values, maxlen=long_slots)
    def _params_for(self, series_id: str) -> dict[str, int]:
        ov = self.overrides.get(series_id)
        ov = ov if isinstance(ov, dict) else {}
        short = max(1, int(ov.get("short_slots", self.short_slots)))
        long = max(short, int(ov.get("long_slots", self.long_slots)))
        min_short = int(ov.get("min_short_breaches", min(self.min_short, short)))
        min_long = int(ov.get("min_long_breaches", min(self.min_long, long)))
        return {
            "short_slots": short,
            "long_slots": long,
            "min_short": max(1, min(min_short, short)),
            "min_long": max(1, min(min_long, long)),
        }

    def _policy_for(self, series_id: str) -> tuple[str, set[str] | None]:
        """Resolve direction/severity gating with per-series overrides."""
        ov = self.overrides.get(series_id)
        ov = ov if isinstance(ov, dict) else {}
        severity = str(ov.get("apply_to_severity", self.apply_sev) or C.SEV_CRITICAL).lower()
        if "apply_to_directions" not in ov:
            directions = self.apply_dirs
        else:
            raw = ov.get("apply_to_directions")
            directions = {str(value) for value in raw} if isinstance(raw, list) and raw else None
        return severity, directions

    def record(
        self,
        series_id: str,
        direction: str,
        breached: bool,
        *,
        timestamp_ms: int | None = None,
    ) -> None:
        # MISSING is age/lag based; HARD ZERO/CLIP are absolute guards.
        # None of these families should enter the sample-count confirmation gate.
        if direction in self._BYPASS_DIRECTIONS or direction not in self._DIRECTIONS or not self.enabled:
            return
        _apply_severity, allowed = self._policy_for(series_id)
        if allowed is not None and direction not in allowed:
            return
        key = self._key(series_id, direction)
        params = self._params_for(series_id)
        dq = self._hist.get(key)
        if dq is None or dq.maxlen != params["long_slots"]:
            old = list(dq) if dq is not None else []
            dq = deque(old[-params["long_slots"]:], maxlen=params["long_slots"])
            self._hist[key] = dq

        if timestamp_ms is not None:
            timestamp = int(timestamp_ms)
            last_timestamp = self._last_timestamp_ms.get(key)
            if last_timestamp is not None:
                if timestamp < last_timestamp:
                    return
                if timestamp == last_timestamp:
                    # A detector may mark a point as breached after the worker
                    # seeded all directions with False. True wins for that
                    # timestamp; later False calls never erase the breach.
                    if breached and dq:
                        dq[-1] = True
                    return
            self._last_timestamp_ms[key] = timestamp
        dq.append(bool(breached))

    def begin_observation(self, series_id: str, timestamp_ms: int) -> None:
        """Seed one accepted source observation for baseline-independent Ops rules."""
        if not self.enabled:
            return
        _severity, allowed = self._policy_for(series_id)
        directions = allowed if allowed is not None else self._OPS_DIRECTIONS
        for direction in directions:
            if direction in self._OPS_DIRECTIONS:
                self.record(series_id, direction, False, timestamp_ms=timestamp_ms)

    def begin_baseline_observation(self, series_id: str, timestamp_ms: int) -> None:
        """Seed a supported Baseline observation as non-breach for HIGH/LOW/MIXED."""
        if not self.enabled:
            return
        _severity, allowed = self._policy_for(series_id)
        directions = allowed if allowed is not None else (C.DIR_HIGH, C.DIR_LOW, C.DIR_MIXED)
        for direction in directions:
            if direction in (C.DIR_HIGH, C.DIR_LOW, C.DIR_MIXED):
                self.record(series_id, direction, False, timestamp_ms=timestamp_ms)

    def _window_counts(self, series_id: str, direction: str) -> dict[str, Any]:
        params = self._params_for(series_id)
        data = list(self._hist.get(self._key(series_id, direction), []))
        short = data[-params["short_slots"]:]
        long = data[-params["long_slots"]:]
        return {
            **params,
            "observations": len(data),
            "short_observations": len(short),
            "long_observations": len(long),
            "short_hits": sum(bool(x) for x in short),
            "long_hits": sum(bool(x) for x in long),
            "short_ready": len(short) >= params["short_slots"],
            "long_ready": len(long) >= params["long_slots"],
        }

    def confirmed(self, series_id: str, direction: str) -> bool:
        if direction in self._BYPASS_DIRECTIONS or direction not in self._DIRECTIONS or not self.enabled:
            return True
        _severity, allowed = self._policy_for(series_id)
        if allowed is not None and direction not in allowed:
            return True
        counts = self._window_counts(series_id, direction)
        return bool(
            counts["short_ready"]
            and counts["long_ready"]
            and counts["short_hits"] >= counts["min_short"]
            and counts["long_hits"] >= counts["min_long"]
        )

    def adjust_severity(
        self,
        series_id: str,
        direction: str,
        severity: str,
        *,
        force_record_breach: bool | None = None,
        timestamp_ms: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Demote escalation until full, timestamped short and long windows agree."""
        sev = (severity or C.SEV_NONE).lower()
        meta: dict[str, Any] = {
            "multi_window_enabled": self.enabled,
            "confirmed": True,
        }
        if direction in self._BYPASS_DIRECTIONS or direction not in self._DIRECTIONS:
            meta["applies"] = False
            meta["bypass_reason"] = (
                "age_based_missing_data_rule" if direction == C.DIR_MISSING
                else "absolute_guard_bypasses_multi_window" if direction in (C.DIR_HARD_ZERO, C.DIR_HARD_CLIP)
                else "unsupported_multi_window_direction"
            )
            return sev, meta
        if not self.enabled:
            meta["applies"] = False
            return sev, meta
        meta["applies"] = True

        apply_severity, allowed = self._policy_for(series_id)
        if allowed is not None and direction not in allowed:
            return sev, meta

        breached = (
            bool(force_record_breach)
            if force_record_breach is not None
            else sev in (C.SEV_WARNING, C.SEV_CRITICAL)
        )
        self.record(series_id, direction, breached, timestamp_ms=timestamp_ms)
        counts = self._window_counts(series_id, direction)
        confirmed = self.confirmed(series_id, direction)
        meta.update(counts)
        meta["confirmed"] = confirmed
        meta["apply_to_severity"] = apply_severity

        ranks = {C.SEV_INFO: 1, C.SEV_WARNING: 2, C.SEV_CRITICAL: 3}
        threshold_rank = ranks.get(apply_severity, ranks[C.SEV_CRITICAL])
        current_rank = ranks.get(sev, 0)
        if current_rank >= threshold_rank and not confirmed:
            meta["demoted_from"] = sev
            return (C.SEV_WARNING if current_rank >= 3 else C.SEV_INFO), meta
        return sev, meta

    def filter_actions(
        self,
        actions: list[dict[str, Any]],
        *,
        timestamp_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Apply the window gate to active alert actions; non-breaches are seeded separately."""
        if not self.enabled or not actions:
            return actions
        out: list[dict[str, Any]] = []
        for action in actions:
            current = dict(action)
            if str(current.get("action") or "") in ("open", "touch", "open_or_touch"):
                detail = current.get("detail") if isinstance(current.get("detail"), dict) else {}
                event_ts = timestamp_ms
                if event_ts is None and detail.get("timestamp_ms") is not None:
                    event_ts = int(detail["timestamp_ms"])
                new_severity, meta = self.adjust_severity(
                    str(current.get("series_id") or ""),
                    str(current.get("direction") or ""),
                    str(current.get("severity") or C.SEV_WARNING),
                    timestamp_ms=event_ts,
                )
                current["severity"] = new_severity
                detail = dict(detail)
                detail["multi_window"] = meta
                if meta.get("demoted_from"):
                    explanation = str(detail.get("explanation") or current.get("title") or "")
                    detail["explanation"] = (
                        explanation + " Critical escalation is withheld because the configured "
                        "short/long confirmation windows are not yet satisfied."
                    ).strip()
                    current["title"] = str(current.get("title") or "") + " [confirmation pending]"
                current["detail"] = detail
            out.append(current)
        return out
