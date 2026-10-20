"""Shared per-database write locks for SQLite stores used by collector workers.

SQLite still performs the durable writes, and its UNIQUE constraints remain the
source of truth for deduplication. These locks only serialize writes made by
threads in this process; SQLite's own busy timeout still handles other processes.
"""
from __future__ import annotations

import threading
from pathlib import Path

_registry_guard = threading.Lock()
_write_locks: dict[str, threading.RLock] = {}


def write_lock_for(database_path: str | Path) -> threading.RLock:
    """Return one shared re-entrant write lock for each canonical database path."""
    key = str(Path(database_path).expanduser().resolve())
    with _registry_guard:
        lock = _write_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _write_locks[key] = lock
        return lock
