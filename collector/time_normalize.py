"""
Grid validation for source sample timestamps.

Confirmed production contract (see docs-new/PROJECT_RULES.md §4):
  - samples are every 120 seconds;
  - sample labels (Asia/Tehran) are odd minute with second 0: :01:00, :03:00, :05:00, ...;
  - Grafana exposes a sample about 300 seconds after its label, plus a few seconds of fetch delay.

Rules implemented here:
  - a timestamp that already lies on the grid is returned unchanged (no snapping);
  - a timestamp off the grid is reported as off-grid and is NEVER moved to another slot;
  - off-grid is a Baseline eligibility status, not a reason to discard a valid raw Live sample;
  - the 5-minute Grafana lag is never applied as a timestamp correction.

Epoch phase: Asia/Tehran is UTC+03:30, an offset that is a multiple of 120 s, so the
phase of the odd-minute :00 grid in epoch time is 60 s modulo 120 s
(e.g. 2026-07-05 00:01:00 Asia/Tehran == 1783197060000 ms).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from core.features import features_from_timestamp_ms

SLOT_MS = 120_000
# :01:00, :03:00, ... Asia/Tehran expressed as epoch seconds modulo 120.
DEFAULT_PHASE_SEC = 60


@dataclass(frozen=True)
class GridCheck:
    timestamp_ms: int
    on_grid: bool
    offset_ms: int  # signed distance from the nearest grid point; 0 when on grid
    weekday_index: int | None = None
    slot_index: int | None = None


def check_grid_timestamp_ms(
    timestamp_ms: int,
    slot_ms: int = SLOT_MS,
    phase_sec: int = DEFAULT_PHASE_SEC,
) -> GridCheck:
    """Validate that timestamp_ms lies exactly on the grid. Never snaps."""
    if isinstance(timestamp_ms, bool):
        raise ValueError("timestamp_ms_must_be_integer")
    try:
        timestamp = Decimal(str(timestamp_ms))
        slot = int(slot_ms)
        phase = int(phase_sec)
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_grid_parameters_or_timestamp") from exc
    if not timestamp.is_finite() or timestamp != timestamp.to_integral_value():
        raise ValueError("timestamp_ms_must_be_finite_integer")
    if slot <= 0:
        raise ValueError("slot_ms_must_be_positive")
    ts = int(timestamp)
    phase_ms = (phase * 1000) % slot
    rem = (ts - phase_ms) % slot
    if rem == 0:
        weekday_index = slot_index = None
        if int(slot_ms) == SLOT_MS and phase_ms == DEFAULT_PHASE_SEC * 1000:
            weekday_index, slot_index = weekday_slot_from_timestamp_ms(ts)
        return GridCheck(
            timestamp_ms=ts,
            on_grid=True,
            offset_ms=0,
            weekday_index=weekday_index,
            slot_index=slot_index,
        )
    # signed distance to the nearest grid point
    offset = rem if rem <= slot // 2 else rem - slot
    return GridCheck(timestamp_ms=ts, on_grid=False, offset_ms=int(offset))


def weekday_slot_from_timestamp_ms(timestamp_ms: int) -> tuple[int, int]:
    """Return the canonical Saturday-based weekday and slot; reject off-grid times."""
    features = features_from_timestamp_ms(timestamp_ms)
    return int(features["weekday_index"]), int(features["slot_index"])
