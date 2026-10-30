"""Alert priority / suppression helpers (Phase 5 foundation).

Priority rank (higher wins for operator attention):
  HARD_ZERO / HARD_CLIP > MISSING > SPIKE_* > BASELINE HIGH/LOW > DRIFT

When a higher-priority alert is OPEN for a series, lower-priority page
noise can be annotated (not auto-closed — operator retains full history).
"""

from __future__ import annotations

from typing import Any

from core import constants as C

PRIORITY = {
    C.DIR_HARD_ZERO: 100,
    C.DIR_HARD_CLIP: 95,
    C.DIR_MISSING: 80,
    C.DIR_SPIKE_UP: 60,
    C.DIR_SPIKE_DOWN: 60,
    C.DIR_FLATLINE: 50,
    C.DIR_HIGH: 40,
    C.DIR_LOW: 40,
    C.DIR_MIXED: 35,
    C.DIR_DRIFT_UP: 25,
    C.DIR_DRIFT_DOWN: 25,
}


def direction_priority(direction: str) -> int:
    return int(PRIORITY.get(str(direction or ""), 0))


def sort_open_alerts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(r: dict[str, Any]) -> tuple:
        sev = str(r.get("severity") or "").lower()
        sev_rank = {"critical": 0, "warning": 1, "info": 2, "none": 3}.get(sev, 4)
        return (sev_rank, -direction_priority(str(r.get("direction") or "")), str(r.get("series_id") or ""))

    return sorted(rows, key=key)
