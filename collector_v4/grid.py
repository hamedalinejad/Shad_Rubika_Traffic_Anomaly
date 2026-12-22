"""Single time contract for scheduling, coverage, baseline and display (epoch ms)."""
GRID_MS = 120_000
GRID_PHASE_MS = 60_000
MAX_OFFSET_MS = 60_000
LAG_MS = 300_000
DAY_MS = 86_400_000


def floor_slot(ms: int) -> int:
    return int(ms) - (int(ms) - GRID_PHASE_MS) % GRID_MS


def map_source(ms: int) -> tuple[int, int]:
    """At exactly +60 s the ties belong to the earlier odd minute."""
    lower = floor_slot(ms)
    slot = lower if ms - lower <= MAX_OFFSET_MS else lower + GRID_MS
    return slot, abs(ms - slot)


def due_slot(now: int) -> int:
    return floor_slot(now - LAG_MS)


def mature_slot(now: int) -> int:
    return due_slot(now - MAX_OFFSET_MS)


def next_poll(now: int, missing: bool) -> int:
    """Normal read 12 s after publication, one conditional read after the grace period."""
    publication = due_slot(now) + LAG_MS
    first = publication + 12_000
    retry = publication + MAX_OFFSET_MS + 5_000
    if now < first:
        return first
    if missing and now < retry:
        return retry
    return first + GRID_MS
