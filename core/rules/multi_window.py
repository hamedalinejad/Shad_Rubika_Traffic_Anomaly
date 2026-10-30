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
        overrides = root.get("series_overrides") if isinstance(root.get("series_overrides"), dict) else {}
        self.overrides = overrides

    def _key(self, series_id: str, direction: str) -> str:
        return f"{series_id}|{direction}"

    def _params_for(self, series_id: str) -> dict[str, int]:
        ov = self.overrides.get(series_id) if isinstance(self.overrides.get(series_id), dict) else {}
        short = int(ov.get("short_slots") or self.short_slots)
        long = max(short, int(ov.get("long_slots") or self.long_slots))
        return {
            "short_slots": short,
            "long_slots": long,
            "min_short": int(ov.get("min_short_breaches") or min(self.min_short, short)),
            "min_long": int(ov.get("min_long_breaches") or min(self.min_long, long)),
        }

    def record(self, series_id: str, direction: str, breached: bool) -> None:
        if not self.enabled:
            return
        key = self._key(series_id, direction)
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
        if self.apply_dirs is not None and direction not in self.apply_dirs:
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
        if self.apply_dirs is not None and direction not in self.apply_dirs:
            return sev, meta

        breached = bool(force_record_breach) if force_record_breach is not None else (
            sev in (C.SEV_WARNING, C.SEV_CRITICAL, C.SEV_INFO)
        )
        # Only treat warning+ as breach signal for window history when recording
        # is done by caller; here we record based on proposed severity.
        self.record(series_id, direction, breached=sev in (C.SEV_WARNING, C.SEV_CRITICAL))

        confirmed = self.confirmed(series_id, direction)
        meta["confirmed"] = confirmed
        params = self._params_for(series_id)
        dq = list(self._hist.get(self._key(series_id, direction), []))
        meta["short_slots"] = params["short_slots"]
        meta["long_slots"] = params["long_slots"]
        meta["short_hits"] = sum(1 for x in dq[-params["short_slots"]:] if x)
        meta["long_hits"] = sum(1 for x in dq if x)

        if sev == self.apply_sev or (self.apply_sev == C.SEV_CRITICAL and sev == C.SEV_CRITICAL):
            if not confirmed:
                meta["demoted_from"] = sev
                return C.SEV_WARNING, meta
        return sev, meta

    def filter_actions(self, actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
