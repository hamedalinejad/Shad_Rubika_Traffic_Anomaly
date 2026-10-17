"""
Snap collected timestamps onto the 2-minute grid used by the project.

Historical data is on :01:10, :03:10, :05:10, ...
Source timestamps include a stable 10-second phase (e.g. 00:01:10).
We snap to nearest 2-minute boundary consistent with observed phase.

Grid rule (Iran local / any local wall clock on the ms value):
  - slot length = 120_000 ms
  - preferred phase from historical: minutes % 2 == 1 and seconds ~= 0
    i.e. ...01:10, :03:10, :05:10 -> remainder when divided by 120s is 70s past even minute

Practical approach used here:
  1) Take timestamp_ms
  2) Snap to nearest multiple of 120_000 ms that matches the dominant phase
     (phase_ms = 70_000 for :01:10,:03:10,:05:10... if epoch-aligned that way)

Because Zabbix clock is unix seconds, the 2-min grid is simply:
  snap to nearest 120-second boundary AFTER detecting which phase the series uses.

We detect phase from the timestamp itself:
  mod = ts_sec % 120
  if mod is near 0  -> even-minute grid (00:00, 00:02, ...)
  if mod is near 60 -> odd-minute grid  (00:01, 00:03, ...)

Historical SHAD data uses :01:10, :03:10, :05:10. Default preferred_phase_sec=70.
"""

from __future__ import annotations

from dataclasses import dataclass


SLOT_MS = 120_000
DEFAULT_PHASE_SEC = 70  # :01:10, :03:10, :05:10 ...


@dataclass
class NormalizeResult:
    original_ms: int
    normalized_ms: int
    snapped: bool
    offset_sec: float


def normalize_timestamp_ms(
    timestamp_ms: int,
    slot_ms: int = SLOT_MS,
    phase_sec: int = DEFAULT_PHASE_SEC,
    max_snap_sec: float = 90.0,
) -> NormalizeResult:
    """
    Snap timestamp to grid: epoch boundaries where (t_sec % (slot_ms/1000)) == phase_sec.

    If offset from grid exceeds max_snap_sec, still snap but caller may log a warning event.
    """
    ts = int(timestamp_ms)
    slot_sec = int(slot_ms // 1000)
    phase = int(phase_sec) % slot_sec

    ts_sec = ts / 1000.0
    # floor to previous slot start (phase-aligned)
    # Find n such that n*slot + phase is closest to ts_sec
    # candidate index
    raw = (ts_sec - phase) / slot_sec
    n0 = int(raw // 1)  # floor
    candidates = [
        (n0 - 1) * slot_sec + phase,
        n0 * slot_sec + phase,
        (n0 + 1) * slot_sec + phase,
    ]
    best = min(candidates, key=lambda c: abs(c - ts_sec))
    norm_ms = int(best * 1000)
    offset = abs(ts_sec - best)
    snapped = norm_ms != ts
    return NormalizeResult(
        original_ms=ts,
        normalized_ms=norm_ms,
        snapped=snapped,
        offset_sec=float(offset),
    )
