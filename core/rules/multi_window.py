"""Multi-window confirmation gate (Phase 4) — Google SRE style.

Critical severity is only allowed when both a short window and a long window
show sustained breach for the same series+direction family.

Config root: core.json → multi_window
  enabled, short_slots, long_slots, min_short_breaches, min_long_breaches,
  apply_to_severity ("critical"), apply_to_directions (optional list),
  series_overrides

Usage:
  gate.record(series_id, direction, breached=True/False)
  severity = gate.adjust_severity(series_id, direction, proposed_severity)
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from core import constants as C


class MultiWindowGate:
    def __init__(self, cfg: dict[str, Any]):
        root = cfg.get("multi_window") if isinstance(cfg.get("multi_window"), dict) else {}
        self.root = root
        self.enabled = bool(root.get("enabled", False))
        self.short_slots = max(1, int(root.get("short_slots") or 2))
        self.long_slots = max(self.short_slots, int(root.get("long_slots") or 6))
        self.min_short = int(root.get("min_short_breaches") or self.short_slots)
        self.min_long = int(root.get("min_long_breaches") or max(1, (self.long_slots + 1) // 2))
        self.apply_sev = str(root.get("apply_to_severity") or C.SEV_CRITICAL).lower()
        dirs = root.get("apply_to_directions")
        self.apply_dirs = {str(d) for d in dirs} if isinstance(dirs, list) and dirs else None
        # key -> deque of bool breaches (newest last), maxlen = long_slots
        self._hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=self.long_slots))
        self._last_timestamp_ms: dict[str, int] = {}
        overrides = root.get("series_overrides") if isinstance(root.get("series_overrides"), dict) else {}
        self.overrides = overrides

    def _key(self, series_id: str, direction: str) -> str:
        return f"{series_id}|{direction}"

    def export_state(self) -> dict[str, Any]:
        """Return compact, JSON-safe confirmation windows and timestamp cursors."""
        return {
            "history": {key: list(values) for key, values in self._hist.items()},
            "last_timestamp_ms": dict(self._last_timestamp_ms),
        }

    def load_state(self, payload: dict[str, Any] | None) -> None:
        """Restore bounded windows while skipping malformed keys/rows."""
        self._hist = defaultdict(lambda: deque(maxlen=self.long_slots))
        self._last_timestamp_ms = {}
        if not isinstance(payload, dict):
            return
        history = payload.get("history")
        if isinstance(history, dict):
            for key, raw in history.items():
                if not isinstance(key, str) or not isinstance(raw, list):
                    continue
                try:
                    values = [bool(value) for value in raw[-self.long_slots:]]
                except Exception:
                    continue
                self._hist[key] = deque(values, maxlen=self.long_slots)
        timestamps = payload.get("last_timestamp_ms")
        if isinstance(timestamps, dict):
            for key, value in timestamps.items():
                try:
                    self._last_timestamp_ms[str(key)] = int(value)
                except (TypeError, ValueError, OverflowError):
                    continue

    def _params_for(self, series_id: str) -> dict[str, int]:
        ov = self.overrides.get(series_id) if isinstance(self.overrides.get(series_id), dict) else {}
        short = max(1, int(ov.get("short_slots") or self.short_slots))
        long = max(short, int(ov.get("long_slots") or self.long_slots))
        return {
            "short_slots": short,
            "long_slots": long,
            "min_short": max(1, min(int(ov.get("min_short_breaches") or min(self.min_short, short)), short)),
            "min_long": max(1, min(int(ov.get("min_long_breaches") or min(self.min_long, long)), long)),
        }

    def _policy_for(self, series_id: str) -> tuple[str, set[str] | None]:
        """Resolve direction/severity gating with per-series overrides."""
        ov = self.overrides.get(series_id) if isinstance(self.overrides.get(series_id), dict) else {}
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
        if not self.enabled:
            return
        _apply_severity, apply_directions = self._policy_for(series_id)
        if apply_directions is not None and direction not in apply_directions:
            return
        key = self._key(series_id, direction)
        if timestamp_ms is not None:
            timestamp = int(timestamp_ms)
            last_timestamp = self._last_timestamp_ms.get(key)
            # A bus row can be fetched again if the worker dies before marking
            # it processed. Do not append the same source slot to the window twice.
            if last_timestamp is not None and timestamp <= last_timestamp:
                return
            self._last_timestamp_ms[key] = timestamp
        params = self._params_for(series_id)
        dq = self._hist.get(key)
        if dq is None or dq.maxlen != params["long_slots"]:
            old = list(dq) if dq is not None else []
            dq = deque(old[-params["long_slots"]:], maxlen=params["long_slots"])
            self._hist[key] = dq
        dq.append(bool(breached))

    def confirmed(self, series_id: str, direction: str) -> bool:
        if not self.enabled:
            return True  # gate open when feature disabled
        _apply_severity, apply_directions = self._policy_for(series_id)
        if apply_directions is not None and direction not in apply_directions:
            return True
        params = self._params_for(series_id)
        dq = self._hist.get(self._key(series_id, direction))
        if not dq:
            return False
        data = list(dq)
        short_n = params["short_slots"]
        short = data[-short_n:] if len(data) >= short_n else data
        long = data[-params["long_slots"]:]
        short_hits = sum(1 for x in short if x)
        long_hits = sum(1 for x in long if x)
        return short_hits >= params["min_short"] and long_hits >= params["min_long"]

    def adjust_severity(
        self,
        series_id: str,
        direction: str,
        severity: str,
        *,
        force_record_breach: bool | None = None,
        timestamp_ms: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Possibly demote critical → warning until multi-window confirms.

        Returns (severity, meta).
        """
        sev = (severity or C.SEV_NONE).lower()
        meta: dict[str, Any] = {
            "multi_window_enabled": self.enabled,
            "confirmed": True,
        }
        if not self.enabled:
            return sev, meta
        apply_severity, apply_directions = self._policy_for(series_id)
        if apply_directions is not None and direction not in apply_directions:
            return sev, meta

        breached = (
            bool(force_record_breach)
            if force_record_breach is not None
            else sev in (C.SEV_WARNING, C.SEV_CRITICAL)
        )
        # Only treat warning+ as breach signal for window history when recording
        # is done by caller; here we record based on proposed severity.
        self.record(
            series_id,
            direction,
            breached=breached,
            timestamp_ms=timestamp_ms,
        )

        confirmed = self.confirmed(series_id, direction)
        meta["confirmed"] = confirmed
        params = self._params_for(series_id)
        dq = list(self._hist.get(self._key(series_id, direction), []))
        meta["short_slots"] = params["short_slots"]
        meta["long_slots"] = params["long_slots"]
        meta["short_hits"] = sum(1 for x in dq[-params["short_slots"]:] if x)
        meta["long_hits"] = sum(1 for x in dq if x)

        severity_rank = {
            C.SEV_INFO: 1,
            C.SEV_WARNING: 2,
            C.SEV_CRITICAL: 3,
        }
        threshold_rank = severity_rank.get(apply_severity, severity_rank[C.SEV_CRITICAL])
        current_rank = severity_rank.get(sev, 0)
        if current_rank >= threshold_rank and not confirmed:
            meta["demoted_from"] = sev
            demoted = (
                C.SEV_WARNING if current_rank >= 3
                else C.SEV_INFO
            )
            return demoted, meta
        return sev, meta

    def filter_actions(
        self,
        actions: list[dict[str, Any]],
        *,
        timestamp_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Adjust severities on open_or_touch actions in-place copy."""
        if not self.enabled or not actions:
            return actions
        out: list[dict[str, Any]] = []
        for a in actions:
            a2 = dict(a)
            if str(a2.get("action") or "") in ("open", "touch", "open_or_touch"):
                sev = str(a2.get("severity") or C.SEV_WARNING)
                new_sev, meta = self.adjust_severity(
                    str(a2.get("series_id") or ""),
                    str(a2.get("direction") or ""),
                    sev,
                    timestamp_ms=(
                        timestamp_ms
                        if timestamp_ms is not None
                        else (
                            int(a2["detail"].get("timestamp_ms"))
                            if isinstance(a2.get("detail"), dict) and a2["detail"].get("timestamp_ms") is not None
                            else None
                        )
                    ),
                )
                a2["severity"] = new_sev
                detail = dict(a2.get("detail") or {})
                detail["multi_window"] = meta
                if meta.get("demoted_from"):
                    title = str(a2.get("title") or "")
                    a2["title"] = f"{title} [mw:waiting short+long]"
                    detail["explanation"] = a2["title"]
                a2["detail"] = detail
            out.append(a2)
        return out
