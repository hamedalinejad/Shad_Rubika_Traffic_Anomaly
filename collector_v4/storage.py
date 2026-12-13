"""Per-graph SQLite storage with bounded metadata work and durable chunk recovery."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
import time
from decimal import Decimal, InvalidOperation
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from history_collector.storage import write_json_atomic

ROOT = Path(__file__).resolve().parents[1]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _same_numeric_value(left, right) -> bool:
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, TypeError, ValueError):
        return str(left) == str(right)


class GraphStore:
    def __init__(self, graph: dict, root: Path | None = None, hot_days: int = 100, *, initialize: bool = True):
        self.graph = graph
        self.root = Path(root or ROOT / "data" / "graphs") / graph["graph_id"]
        self.hot_path = self.root / "hot" / f"{graph['graph_id']}_hot.sqlite"
        self.cold_path = self.root / "cold" / f"{graph['graph_id']}_cold.sqlite"
        self.metadata_path = self.root / "metadata.json"
        self.hot_days = int(hot_days)
        # Read-only callers (initialize=False) must not attempt to create or
        # mutate the graph directory. Writable initialization creates the
        # database parents through _connect().
        if initialize:
            self.initialize()

    def initialize(self) -> None:
        self._init(self.hot_path)
        self._init(self.cold_path)
        self._init_metadata()

    def _lock_paths(self, filename: str) -> tuple[Path, Path]:
        """Return a shared project lock path and a per-user temp fallback.

        Lock files live outside each graph directory so a read-only/stale
        per-series lock file cannot disable that graph's SQLite writer and
        dashboard reader. The fallback is deterministic for all processes
        running this project under the same OS user.
        """
        graph_id = str(self.graph.get("graph_id") or "graph")
        primary = self.root.parent / ".locks" / f"{graph_id}{filename}"
        identity = os.path.normcase(str(self.root.resolve())) + "|" + filename
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        fallback = Path(tempfile.gettempdir()) / "trafficwatch-v4-locks" / f"{digest}.lock"
        return primary, fallback

    @contextmanager
    def _named_file_lock(self, filename: str, *, wait_seconds: float = 0.0):
        """Acquire an OS-released per-graph file lock with a safe writable fallback."""
        primary_path, fallback_path = self._lock_paths(filename)
        lock_path = primary_path
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(lock_path, "a+b")
        except PermissionError as primary_error:
            # A Windows read-only attribute/ACL on a legacy per-graph lock must
            # not stop live collection. Sharing/lock violations are contention,
            # not a reason to bypass the primary lock.
            if getattr(primary_error, "winerror", None) in {32, 33}:
                raise RuntimeError(
                    f"Graph store lock is unavailable/busy for {self.graph['graph_id']}: {primary_path}"
                ) from primary_error
            lock_path = fallback_path
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                handle = open(lock_path, "a+b")
            except OSError as fallback_error:
                raise PermissionError(
                    f"Cannot open Formula V4 lock for {self.graph['graph_id']}; "
                    f"primary='{primary_path}' ({primary_error}); "
                    f"fallback='{fallback_path}' ({fallback_error})"
                ) from fallback_error
        locked = False
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                if handle.read(1) == b"":
                    handle.seek(0)
                    handle.write(b"0")
                    handle.flush()
                while not locked:
                    handle.seek(0)
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise RuntimeError(
                                f"Graph store is busy for {self.graph['graph_id']} (lock='{lock_path}')"
                            ) from exc
                        time.sleep(0.05)
            else:
                import fcntl
                while not locked:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise RuntimeError(
                                f"Graph store is busy for {self.graph['graph_id']} (lock='{lock_path}')"
                            ) from exc
                        time.sleep(0.05)
            yield
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            handle.close()

    @contextmanager
    def single_instance_lock(self, *, wait_seconds: float = 0.0):
        """Serialize collector/build operations for one graph."""
        with self._named_file_lock(".collector.lock", wait_seconds=wait_seconds):
            yield

    @contextmanager
    def collector_loop_lock(self, *, wait_seconds: float = 0.0):
        """Allow only one long-running Formula V4 loop for this project."""
        with self._named_file_lock(".process.lock", wait_seconds=wait_seconds):
            yield

    @contextmanager
    def data_snapshot_lock(self, *, wait_seconds: float = 30.0):
        """Exclude only multi-database mutations while a Hot/Cold snapshot is read."""
        with self._named_file_lock(".snapshot.lock", wait_seconds=wait_seconds):
            yield

    @staticmethod
    @contextmanager
    def _connect(path: Path):
        """Open one SQLite connection and always close it after commit/rollback.

        ``sqlite3.Connection`` implements a transaction context manager, but its
        ``__exit__`` does not close the file handle. The previous helper returned
        a bare connection and every ``with self._connect(...)`` therefore left
        handles to garbage collection. Collector cycles and repeated readiness
        checks could accumulate connections unnecessarily.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=30000")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()

    def _init(self, path: Path) -> None:
        with self._connect(path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS raw_points(
                    timestamp_ms INTEGER PRIMARY KEY,
                    value REAL NOT NULL,
                    collected_at_utc TEXT NOT NULL,
                    source_lag_seconds REAL,
                    grid_status TEXT NOT NULL DEFAULT 'unknown',
                    query_hash TEXT NOT NULL DEFAULT ''
                )"""
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(raw_points)")}
            if "value_raw" not in columns:
                conn.execute("ALTER TABLE raw_points ADD COLUMN value_raw TEXT")
                # Legacy REAL rows cannot be made source-exact retroactively.
                conn.execute("UPDATE raw_points SET value_raw=CAST(value AS TEXT) WHERE value_raw IS NULL")
            # timestamp_ms is INTEGER PRIMARY KEY (the rowid alias); a second
            # B-tree on the same column only adds write and storage overhead.
            conn.execute("DROP INDEX IF EXISTS idx_points_ts")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS conflicts(
                    timestamp_ms INTEGER NOT NULL,
                    old_value REAL NOT NULL,
                    new_value REAL NOT NULL,
                    observed_at_utc TEXT NOT NULL,
                    PRIMARY KEY(timestamp_ms, observed_at_utc)
                )"""
            )
            # Replay fingerprints must follow raw telemetry changes only.
            # Operational collection_runs/chunks writes must not invalidate a
            # multi-week causal replay on every collection cycle.
            conn.execute(
                """CREATE TABLE IF NOT EXISTS raw_data_revision(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    revision INTEGER NOT NULL
                )"""
            )
            conn.execute(
                "INSERT OR IGNORE INTO raw_data_revision(id,revision) VALUES(1,0)"
            )
            # Moving the same row from Hot to Cold is a storage-layout change,
            # not a logical source mutation. Both databases use this transaction-
            # scoped switch to suppress their raw_points triggers during transfer.
            conn.execute(
                """CREATE TABLE IF NOT EXISTS raw_revision_control(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    suppress_raw_revision INTEGER NOT NULL DEFAULT 0
                )"""
            )
            conn.execute(
                "INSERT OR IGNORE INTO raw_revision_control(id,suppress_raw_revision) VALUES(1,0)"
            )
            conn.execute(
                "UPDATE raw_revision_control SET suppress_raw_revision=0 WHERE id=1"
            )
            for trigger_name in (
                "trg_raw_points_revision_insert",
                "trg_raw_points_revision_delete",
                "trg_raw_points_revision_update",
                "trg_raw_points_revision_update_v2",
            ):
                conn.execute(f"DROP TRIGGER IF EXISTS {trigger_name}")
            conn.execute(
                """CREATE TRIGGER trg_raw_points_revision_insert
                   AFTER INSERT ON raw_points
                   WHEN COALESCE(
                       (SELECT suppress_raw_revision FROM raw_revision_control WHERE id=1),0
                   )=0
                   BEGIN
                     UPDATE raw_data_revision SET revision=revision+1 WHERE id=1;
                   END"""
            )
            conn.execute(
                """CREATE TRIGGER trg_raw_points_revision_delete
                   AFTER DELETE ON raw_points
                   WHEN COALESCE(
                       (SELECT suppress_raw_revision FROM raw_revision_control WHERE id=1),0
                   )=0
                   BEGIN
                     UPDATE raw_data_revision SET revision=revision+1 WHERE id=1;
                   END"""
            )
            conn.execute(
                """CREATE TRIGGER trg_raw_points_revision_update_v2
                   AFTER UPDATE OF timestamp_ms,value,value_raw,grid_status ON raw_points
                   WHEN COALESCE(
                       (SELECT suppress_raw_revision FROM raw_revision_control WHERE id=1),0
                   )=0
                   BEGIN
                     UPDATE raw_data_revision SET revision=revision+1 WHERE id=1;
                   END"""
            )
            # Replay only depends on the set of conflicted timestamps, not on
            # every repeated conflict observation stored for the same timestamp.
            # Remove the earlier row-level conflict triggers once, then track
            # transitions into/out of that set instead.
            legacy_conflict_triggers = (
                "trg_conflicts_revision_insert",
                "trg_conflicts_revision_update",
                "trg_conflicts_revision_delete",
            )
            for trigger_name in legacy_conflict_triggers:
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
                    (trigger_name,),
                ).fetchone():
                    conn.execute(f"DROP TRIGGER {trigger_name}")
            conn.execute(
                """CREATE TRIGGER IF NOT EXISTS trg_conflicts_revision_insert_v2
                   AFTER INSERT ON conflicts
                   WHEN (SELECT COUNT(*) FROM conflicts WHERE timestamp_ms=NEW.timestamp_ms)=1
                   BEGIN
                     UPDATE raw_data_revision SET revision=revision+1 WHERE id=1;
                   END"""
            )
            conn.execute(
                """CREATE TRIGGER IF NOT EXISTS trg_conflicts_revision_delete_v2
                   AFTER DELETE ON conflicts
                   WHEN NOT EXISTS (SELECT 1 FROM conflicts WHERE timestamp_ms=OLD.timestamp_ms)
                   BEGIN
                     UPDATE raw_data_revision SET revision=revision+1 WHERE id=1;
                   END"""
            )
            conn.execute(
                """CREATE TRIGGER IF NOT EXISTS trg_conflicts_revision_update_v2
                   AFTER UPDATE OF timestamp_ms ON conflicts
                   WHEN OLD.timestamp_ms != NEW.timestamp_ms
                    AND (
                      NOT EXISTS (SELECT 1 FROM conflicts WHERE timestamp_ms=OLD.timestamp_ms)
                      OR (SELECT COUNT(*) FROM conflicts WHERE timestamp_ms=NEW.timestamp_ms)=1
                    )
                   BEGIN
                     UPDATE raw_data_revision SET revision=revision+1 WHERE id=1;
                   END"""
            )
            conflict_columns = {row[1] for row in conn.execute("PRAGMA table_info(conflicts)")}
            if "old_value_raw" not in conflict_columns:
                conn.execute("ALTER TABLE conflicts ADD COLUMN old_value_raw TEXT")
            if "new_value_raw" not in conflict_columns:
                conn.execute("ALTER TABLE conflicts ADD COLUMN new_value_raw TEXT")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS collection_runs(
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at_utc TEXT NOT NULL,
                    finished_at_utc TEXT,
                    mode TEXT NOT NULL,
                    requested_from_ms INTEGER,
                    requested_to_ms INTEGER,
                    points_received INTEGER DEFAULT 0,
                    points_inserted INTEGER DEFAULT 0,
                    status TEXT NOT NULL,
                    error TEXT
                )"""
            )
            # Persist failed historical ranges so a later successful tail fetch
            # cannot hide a hole left by an earlier failed chunk.
            conn.execute(
                """CREATE TABLE IF NOT EXISTS collection_chunks(
                    start_ms INTEGER NOT NULL,
                    end_ms INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    historical_backfill INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    points_received INTEGER NOT NULL DEFAULT 0,
                    points_inserted INTEGER NOT NULL DEFAULT 0,
                    points_existing INTEGER NOT NULL DEFAULT 0,
                    conflicts INTEGER NOT NULL DEFAULT 0,
                    invalid_points INTEGER NOT NULL DEFAULT 0,
                    expected_points INTEGER NOT NULL DEFAULT 0,
                    missing_points INTEGER NOT NULL DEFAULT 0,
                    off_grid_points INTEGER NOT NULL DEFAULT 0,
                    missing_ranges_json TEXT NOT NULL DEFAULT '[]',
                    last_error TEXT,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY(start_ms, end_ms)
                )"""
            )
            chunk_columns = {row[1] for row in conn.execute("PRAGMA table_info(collection_chunks)")}
            if "historical_backfill" not in chunk_columns:
                conn.execute(
                    "ALTER TABLE collection_chunks ADD COLUMN historical_backfill INTEGER NOT NULL DEFAULT 0"
                )
                # Before this column existed, non-success ledger entries
                # originated from the initial historical backfill.
                conn.execute(
                    "UPDATE collection_chunks SET historical_backfill=1 WHERE status!='success'"
                )
            for column, declaration in (
                ("expected_points", "INTEGER NOT NULL DEFAULT 0"),
                ("missing_points", "INTEGER NOT NULL DEFAULT 0"),
                ("off_grid_points", "INTEGER NOT NULL DEFAULT 0"),
                ("missing_ranges_json", "TEXT NOT NULL DEFAULT '[]'"),
            ):
                if column not in chunk_columns:
                    conn.execute(f"ALTER TABLE collection_chunks ADD COLUMN {column} {declaration}")

        # Per-database counters are maintained by SQLite triggers, so metadata
        # refresh does not COUNT or UNION the lifetime Cold history each cycle.
        with self._connect(path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS store_stats(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    total_points INTEGER NOT NULL,
                    eligible_points INTEGER NOT NULL,
                    first_timestamp_ms INTEGER,
                    last_timestamp_ms INTEGER
                )"""
            )
            if conn.execute("SELECT 1 FROM store_stats WHERE id=1").fetchone() is None:
                count, eligible, first, last = conn.execute(
                    "SELECT COUNT(*),SUM(CASE WHEN grid_status!='future_timestamp' THEN 1 ELSE 0 END),"
                    "MIN(CASE WHEN grid_status!='future_timestamp' THEN timestamp_ms END),"
                    "MAX(CASE WHEN grid_status!='future_timestamp' THEN timestamp_ms END) FROM raw_points"
                ).fetchone()
                conn.execute(
                    "INSERT INTO store_stats VALUES(1,?,?,?,?)",
                    (int(count or 0), int(eligible or 0), first, last),
                )
            conn.execute(
                """CREATE TRIGGER IF NOT EXISTS trg_raw_points_stats_insert
                   AFTER INSERT ON raw_points BEGIN
                     UPDATE store_stats SET
                       total_points=total_points+1,
                       eligible_points=eligible_points+CASE WHEN NEW.grid_status!='future_timestamp' THEN 1 ELSE 0 END,
                       first_timestamp_ms=CASE
                         WHEN NEW.grid_status='future_timestamp' THEN first_timestamp_ms
                         WHEN first_timestamp_ms IS NULL THEN NEW.timestamp_ms
                         ELSE MIN(first_timestamp_ms,NEW.timestamp_ms) END,
                       last_timestamp_ms=CASE
                         WHEN NEW.grid_status='future_timestamp' THEN last_timestamp_ms
                         WHEN last_timestamp_ms IS NULL THEN NEW.timestamp_ms
                         ELSE MAX(last_timestamp_ms,NEW.timestamp_ms) END
                     WHERE id=1;
                   END"""
            )
            conn.execute(
                """CREATE TRIGGER IF NOT EXISTS trg_raw_points_stats_delete
                   AFTER DELETE ON raw_points BEGIN
                     UPDATE store_stats SET
                       total_points=MAX(0,total_points-1),
                       eligible_points=MAX(0,eligible_points-CASE WHEN OLD.grid_status!='future_timestamp' THEN 1 ELSE 0 END)
                     WHERE id=1;
                   END"""
            )
            conn.execute(
                """CREATE TRIGGER IF NOT EXISTS trg_raw_points_stats_quality_update
                   AFTER UPDATE OF grid_status ON raw_points BEGIN
                     UPDATE store_stats SET
                       eligible_points=MAX(0,eligible_points
                         + CASE WHEN NEW.grid_status!='future_timestamp' THEN 1 ELSE 0 END
                         - CASE WHEN OLD.grid_status!='future_timestamp' THEN 1 ELSE 0 END),
                       first_timestamp_ms=(
                         SELECT MIN(timestamp_ms) FROM raw_points
                         WHERE grid_status!='future_timestamp'
                       ),
                       last_timestamp_ms=(
                         SELECT MAX(timestamp_ms) FROM raw_points
                         WHERE grid_status!='future_timestamp'
                       )
                     WHERE id=1;
                   END"""
            )

        # Dedicated lookup indexes keep recovery and ledger cleanup bounded.
        with self._connect(self.hot_path) as conn:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_status_updated ON collection_chunks(status, updated_at_utc)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_finished ON collection_runs(finished_at_utc)")

    def _init_metadata(self) -> None:
        if not self.metadata_path.exists():
            self._write_metadata({
                "schema_version": 1,
                "graph_id": self.graph["graph_id"],
                "display_name": self.graph["display_name"],
                "series_id": self.graph["series_id"],
                "query_file": self.graph["query_file"],
                "itemid": self.graph["itemid"],
                "initial_collection": {
                    "requested_days": None,
                    "requested_from_ms": None,
                    "requested_to_ms": None,
                    "actual_from_ms": None,
                    "actual_to_ms": None,
                    "status": "not_started",
                },
                "coverage": {
                    "first_timestamp_ms": None,
                    "last_timestamp_ms": None,
                    "total_points": 0,
                    "hot_points": 0,
                    "cold_points": 0,
                    "coverage_days": 0,
                    "coverage_ratio": 0.0,
                    "coverage_percent": 0.0,
                },
                "last_successful_collection_utc": None,
                "last_collection_status": "not_started",
            })

    def _write_metadata(self, data: dict) -> None:
        data["updated_at_utc"] = utc_now()
        write_json_atomic(self.metadata_path, data)

    def _extreme(self, func: str):
        values = []
        for path in (self.hot_path, self.cold_path):
            with self._connect(path) as conn:
                value = conn.execute(f"SELECT {func}(timestamp_ms) FROM raw_points WHERE grid_status!='future_timestamp'").fetchone()[0]
                if value is not None:
                    values.append(int(value))
        if not values:
            return None
        return max(values) if func == "MAX" else min(values)

    def latest_timestamp(self):
        return self._extreme("MAX")

    def first_timestamp(self):
        return self._extreme("MIN")

    def insert_points(
        self, points, query_hash: str, *, historical_backfill: bool = False,
        max_source_lag_seconds: float = 1800.0, future_tolerance_seconds: float = 120.0,
    ) -> dict:
        with self.data_snapshot_lock(wait_seconds=30):
            return self._insert_points_unlocked(
                points, query_hash, historical_backfill=historical_backfill,
                max_source_lag_seconds=max_source_lag_seconds,
                future_tolerance_seconds=future_tolerance_seconds,
            )

    def _insert_points_unlocked(
        self, points, query_hash: str, *, historical_backfill: bool = False,
        max_source_lag_seconds: float = 1800.0, future_tolerance_seconds: float = 120.0,
    ) -> dict:
        """Insert a batch with bounded SQL round-trips and explicit duplicate accounting.

        The original source timestamps are preserved exactly. Repeated observations
        with the same timestamp/value are counted as already present; differing
        values are recorded as conflicts and remain excluded from baseline building.
        """
        grouped: dict[int, list[tuple[float, str]]] = {}
        received = 0
        invalid = 0
        for item in points:
            received += 1
            try:
                raw_ts, raw_value = item
                timestamp_ms = int(raw_ts)
                raw_text = format(Decimal(str(raw_value).strip()), "f")
                value = float(raw_text)
            except (InvalidOperation, TypeError, ValueError, OverflowError):
                invalid += 1
                continue
            if timestamp_ms <= 0 or not math.isfinite(value):
                invalid += 1
                continue
            grouped.setdefault(timestamp_ms, []).append((value, raw_text))

        if not grouped:
            return {
                "received": received,
                "inserted": 0,
                "already_present": 0,
                "duplicates_in_batch": 0,
                "conflicts": 0,
                "invalid": invalid,
            }

        timestamps = list(grouped)
        existing: dict[int, tuple[float, str, str]] = {}
        stored_conflicts: set[int] = set()
        now = utc_now()
        received_ms = datetime.now(timezone.utc).timestamp() * 1000
        to_insert = []
        conflict_rows = []
        already_present = 0
        duplicates_in_batch = 0
        conflict_count = 0

        with self._connect(self.hot_path) as hot, self._connect(self.cold_path) as cold:
            hot.execute("BEGIN IMMEDIATE")

            # SQLite builds commonly retain the conservative 999 bind-variable
            # limit. Query in batches rather than issuing two SELECTs per point.
            for offset in range(0, len(timestamps), 400):
                batch = timestamps[offset:offset + 400]
                placeholders = ",".join("?" for _ in batch)
                params = tuple(batch)
                for row in hot.execute(
                    f"SELECT timestamp_ms,value,value_raw,grid_status FROM raw_points WHERE timestamp_ms IN ({placeholders})",
                    params,
                ):
                    existing[int(row[0])] = (
                        float(row[1]), str(row[2] if row[2] is not None else row[1]), str(row[3] or "unknown")
                    )
                for row in cold.execute(
                    f"SELECT timestamp_ms,value,value_raw,grid_status FROM raw_points WHERE timestamp_ms IN ({placeholders})",
                    params,
                ):
                    ts = int(row[0])
                    candidate = (float(row[1]), str(row[2] if row[2] is not None else row[1]), str(row[3] or "unknown"))
                    if ts in existing and not _same_numeric_value(existing[ts][1], candidate[1]):
                        stored_conflicts.add(ts)
                    else:
                        existing.setdefault(ts, candidate)

            for timestamp_ms, values in grouped.items():
                original = existing.get(timestamp_ms)
                distinct_values = {Decimal(raw).normalize() for _number, raw in values}
                # Count repeated observations in this response regardless of
                # whether the timestamp was already present in either store.
                duplicates_in_batch += max(0, len(values) - 1)
                if original is not None:
                    original_number, original_raw, original_quality = original
                    matching = sum(1 for _number, raw in values if _same_numeric_value(raw, original_raw))
                    already_present += matching
                    mismatch_values = [(number, raw) for number, raw in values if not _same_numeric_value(raw, original_raw)]
                    if mismatch_values or timestamp_ms in stored_conflicts:
                        conflict_count += 1
                        new_number, new_raw = mismatch_values[0] if mismatch_values else values[0]
                        conflict_rows.append((timestamp_ms, original_number, new_number, now, original_raw, new_raw))
                    # Reclassify old stale/future labels when the source point is
                    # observed again. A future timestamp may become valid after
                    # clock skew is corrected; a stale point may become accepted
                    # or historical_backfill depending on its current source lag.
                    source_lag = (received_ms - timestamp_ms) / 1000.0
                    if original_quality in {"stale", "future_timestamp"}:
                        repaired_quality = (
                            "future_timestamp"
                            if source_lag < -max(0.0, float(future_tolerance_seconds))
                            else "historical_backfill"
                            if historical_backfill
                            else "stale"
                            if source_lag > max(0.0, float(max_source_lag_seconds))
                            else "accepted"
                        )
                        if repaired_quality != original_quality:
                            for database in (hot, cold):
                                database.execute(
                                    "UPDATE raw_points SET grid_status=?,collected_at_utc=?,source_lag_seconds=? "
                                    "WHERE timestamp_ms=? AND grid_status=?",
                                    (repaired_quality, now, source_lag, timestamp_ms, original_quality),
                                )
                    continue

                # Late arrivals are kept as usable historical observations.
                # Source lag remains separate and still drives freshness diagnostics.
                first_value, first_raw = values[0]
                source_lag = (received_ms - timestamp_ms) / 1000.0
                quality = (
                    "future_timestamp" if source_lag < -max(0.0, float(future_tolerance_seconds)) else
                    "historical_backfill" if historical_backfill else
                    "stale" if source_lag > max(0.0, float(max_source_lag_seconds)) else
                    "accepted"
                )
                to_insert.append((
                    timestamp_ms,
                    first_value,
                    first_raw,
                    now,
                    source_lag,
                    quality,
                    query_hash,
                ))
                if len(distinct_values) > 1:
                    conflict_count += 1
                    other_value, other_raw = next(value for value in values if not _same_numeric_value(value[1], first_raw))
                    conflict_rows.append((timestamp_ms, first_value, other_value, now, first_raw, other_raw))

            if to_insert:
                hot.executemany(
                    "INSERT OR IGNORE INTO raw_points(timestamp_ms,value,value_raw,collected_at_utc,source_lag_seconds,grid_status,query_hash) VALUES(?,?,?,?,?,?,?)",
                    to_insert,
                )
            if conflict_rows:
                hot.executemany(
                    "INSERT OR IGNORE INTO conflicts(timestamp_ms,old_value,new_value,observed_at_utc,old_value_raw,new_value_raw) VALUES(?,?,?,?,?,?)",
                    conflict_rows,
                )
            hot.commit()

        return {
            "received": received,
            "inserted": len(to_insert),
            "already_present": already_present,
            "duplicates_in_batch": duplicates_in_batch,
            "conflicts": conflict_count,
            "invalid": invalid,
        }

    def record_chunk(
        self,
        start_ms: int,
        end_ms: int,
        status: str,
        *,
        historical_backfill: bool = False,
        attempts: int = 1,
        stats: dict | None = None,
        error: str | None = None,
    ) -> None:
        stats = stats or {}
        with self._connect(self.hot_path) as conn:
            conn.execute(
                """INSERT INTO collection_chunks(
                    start_ms,end_ms,status,historical_backfill,attempts,points_received,points_inserted,
                    points_existing,conflicts,invalid_points,expected_points,missing_points,
                    off_grid_points,missing_ranges_json,last_error,updated_at_utc
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(start_ms,end_ms) DO UPDATE SET
                    status=excluded.status,
                    historical_backfill=MAX(collection_chunks.historical_backfill,excluded.historical_backfill),
                    attempts=collection_chunks.attempts+excluded.attempts,
                    points_received=excluded.points_received,
                    points_inserted=excluded.points_inserted,
                    points_existing=excluded.points_existing,
                    conflicts=CASE WHEN excluded.status='in_progress' THEN collection_chunks.conflicts ELSE excluded.conflicts END,
                    invalid_points=CASE WHEN excluded.status='in_progress' THEN collection_chunks.invalid_points ELSE excluded.invalid_points END,
                    expected_points=CASE WHEN excluded.status='in_progress' THEN collection_chunks.expected_points ELSE excluded.expected_points END,
                    missing_points=CASE WHEN excluded.status='in_progress' THEN collection_chunks.missing_points ELSE excluded.missing_points END,
                    off_grid_points=CASE WHEN excluded.status='in_progress' THEN collection_chunks.off_grid_points ELSE excluded.off_grid_points END,
                    missing_ranges_json=CASE WHEN excluded.status='in_progress' THEN collection_chunks.missing_ranges_json ELSE excluded.missing_ranges_json END,
                    last_error=excluded.last_error,
                    updated_at_utc=excluded.updated_at_utc""",
                (
                    int(start_ms), int(end_ms), str(status), int(bool(historical_backfill)), max(0, int(attempts)),
                    int(stats.get("received", 0)), int(stats.get("inserted", 0)),
                    int(stats.get("already_present", 0)), int(stats.get("conflicts", 0)),
                    int(stats.get("invalid", 0)), int(stats.get("expected_points", 0)),
                    int(stats.get("missing_points", 0)), int(stats.get("off_grid_points", 0)),
                    json.dumps(stats.get("missing_ranges", []), separators=(",", ":")),
                    str(error)[:1000] if error else None, utc_now(),
                ),
            )

    def has_chunk_history(self) -> bool:
        with self._connect(self.hot_path) as conn:
            return conn.execute(
                "SELECT 1 FROM collection_chunks LIMIT 1"
            ).fetchone() is not None

    def audit_range_coverage(
        self,
        start_ms: int,
        end_ms: int,
        *,
        interval_seconds: int = 120,
    ) -> dict:
        """Count distinct eligible source slots in one half-open collection range."""
        start_ms = int(start_ms)
        end_ms = int(end_ms)
        interval_ms = max(1, int(interval_seconds)) * 1000
        if end_ms <= start_ms:
            return {
                "expected_points": 0,
                "observed_points": 0,
                "missing_points": 0,
                "coverage_ratio": 0.0,
            }

        phase_ms = interval_ms // 2

        def first_grid_slot_at_or_after(timestamp_ms: int) -> int:
            delta = int(timestamp_ms) - phase_ms
            quotient, remainder = divmod(delta, interval_ms)
            if remainder:
                quotient += 1
            return quotient * interval_ms + phase_ms

        first_slot = first_grid_slot_at_or_after(start_ms)
        expected = (
            max(0, (end_ms - 1 - first_slot) // interval_ms + 1)
            if first_slot < end_ms else 0
        )
        if expected == 0:
            return {
                "expected_points": 0,
                "observed_points": 0,
                "missing_points": 0,
                "coverage_ratio": 1.0,
            }
        last_slot = first_slot + (expected - 1) * interval_ms
        first_slot_index = (first_slot - phase_ms) // interval_ms
        last_slot_index = (last_slot - phase_ms) // interval_ms

        with self._connect(self.hot_path) as conn:
            conn.execute("ATTACH DATABASE ? AS cold_db", (str(self.cold_path),))
            observed = int(conn.execute(
                """
                SELECT COUNT(DISTINCT slot_index)
                FROM (
                    SELECT CAST(
                        (timestamp_ms - ?) / ?
                        + CASE
                            WHEN (timestamp_ms - ?) % ? > ? THEN 1
                            ELSE 0
                          END
                        AS INTEGER
                    ) AS slot_index
                    FROM raw_points
                    WHERE timestamp_ms >= ? AND timestamp_ms < ?
                      AND grid_status NOT IN ('stale','future_timestamp','conflict','interpolated','invalid')
                      AND NOT EXISTS (
                          SELECT 1 FROM conflicts c WHERE c.timestamp_ms=raw_points.timestamp_ms
                      )
                    UNION
                    SELECT CAST(
                        (timestamp_ms - ?) / ?
                        + CASE
                            WHEN (timestamp_ms - ?) % ? > ? THEN 1
                            ELSE 0
                          END
                        AS INTEGER
                    ) AS slot_index
                    FROM cold_db.raw_points
                    WHERE timestamp_ms >= ? AND timestamp_ms < ?
                      AND grid_status NOT IN ('stale','future_timestamp','conflict','interpolated','invalid')
                      AND NOT EXISTS (
                          SELECT 1 FROM cold_db.conflicts c WHERE c.timestamp_ms=cold_db.raw_points.timestamp_ms
                      )
                ) AS eligible_slots
                WHERE slot_index BETWEEN ? AND ?
                """,
                (
                    phase_ms, interval_ms, phase_ms, interval_ms, interval_ms // 2,
                    start_ms, end_ms,
                    phase_ms, interval_ms, phase_ms, interval_ms, interval_ms // 2,
                    start_ms, end_ms,
                    first_slot_index, last_slot_index,
                ),
            ).fetchone()[0] or 0)
        missing = max(0, expected - observed)
        return {
            "expected_points": expected,
            "observed_points": observed,
            "missing_points": missing,
            "coverage_ratio": round(min(1.0, observed / expected), 6),
        }

    def audit_initial_ranges_coverage(
        self,
        ranges,
        *,
        interval_seconds: int = 120,
    ) -> dict[tuple[int, int], dict]:
        """Audit every initial chunk in one Hot/Cold range scan."""
        normalized = [
            (int(start), int(end))
            for start, end in ranges
            if int(end) > int(start)
        ]
        if not normalized:
            return {}
        base_start = min(start for start, _end in normalized)
        overall_end = max(end for _start, end in normalized)
        chunk_ms = max(end - start for start, end in normalized)
        interval_ms = max(1, int(interval_seconds)) * 1000
        phase_ms = interval_ms // 2

        def first_grid_slot_at_or_after(timestamp_ms: int) -> int:
            quotient, remainder = divmod(int(timestamp_ms) - phase_ms, interval_ms)
            if remainder:
                quotient += 1
            return quotient * interval_ms + phase_ms

        first_slot = first_grid_slot_at_or_after(base_start)
        last_slot = first_slot + max(
            0, (overall_end - 1 - first_slot) // interval_ms
        ) * interval_ms
        first_slot_index = (first_slot - phase_ms) // interval_ms
        last_slot_index = (last_slot - phase_ms) // interval_ms
        slot_counts: dict[int, int] = {}
        with self._connect(self.hot_path) as conn:
            conn.execute("ATTACH DATABASE ? AS cold_db", (str(self.cold_path),))
            rows = conn.execute(
                """
                WITH eligible_timestamps AS (
                    SELECT timestamp_ms
                    FROM raw_points
                    WHERE timestamp_ms >= ? AND timestamp_ms < ?
                      AND grid_status NOT IN ('stale','future_timestamp','conflict','interpolated','invalid')
                      AND NOT EXISTS (
                          SELECT 1 FROM conflicts c WHERE c.timestamp_ms=raw_points.timestamp_ms
                      )
                    UNION
                    SELECT timestamp_ms
                    FROM cold_db.raw_points
                    WHERE timestamp_ms >= ? AND timestamp_ms < ?
                      AND grid_status NOT IN ('stale','future_timestamp','conflict','interpolated','invalid')
                      AND NOT EXISTS (
                          SELECT 1 FROM cold_db.conflicts c
                          WHERE c.timestamp_ms=cold_db.raw_points.timestamp_ms
                      )
                ),
                canonical_slots AS (
                    SELECT
                        timestamp_ms,
                        CAST(
                            (timestamp_ms - ?) / ?
                            + CASE
                                WHEN (timestamp_ms - ?) % ? > ? THEN 1
                                ELSE 0
                              END
                            AS INTEGER
                        ) AS slot_index
                    FROM eligible_timestamps
                ),
                chunk_slots AS (
                    SELECT
                        CAST((timestamp_ms - ?) / ? AS INTEGER) AS chunk_index,
                        slot_index
                    FROM canonical_slots
                    WHERE slot_index BETWEEN ? AND ?
                )
                SELECT chunk_index, COUNT(DISTINCT slot_index)
                FROM chunk_slots
                GROUP BY chunk_index
                """,
                (
                    base_start, overall_end,
                    base_start, overall_end,
                    phase_ms, interval_ms, phase_ms, interval_ms, interval_ms // 2,
                    base_start, chunk_ms,
                    first_slot_index, last_slot_index,
                ),
            ).fetchall()
            slot_counts = {int(row[0]): int(row[1]) for row in rows}

        result: dict[tuple[int, int], dict] = {}
        for range_start, range_end in normalized:
            first = first_grid_slot_at_or_after(range_start)
            expected = (
                max(0, (range_end - 1 - first) // interval_ms + 1)
                if first < range_end else 0
            )
            chunk_index = (range_start - base_start) // chunk_ms
            observed = slot_counts.get(int(chunk_index), 0)
            missing = max(0, expected - observed)
            result[(range_start, range_end)] = {
                "expected_points": expected,
                "observed_points": observed,
                "missing_points": missing,
                "coverage_ratio": (
                    round(min(1.0, observed / expected), 6) if expected else 1.0
                ),
            }
        return result

    def reconcile_initial_chunk_coverage(
        self,
        ranges,
        *,
        interval_seconds: int = 120,
        minimum_coverage_ratio: float = 0.98,
    ) -> list[tuple[int, int]]:
        """Reconcile durable chunk status with actual eligible Hot/Cold coverage."""
        minimum_coverage_ratio = float(minimum_coverage_ratio)
        if not math.isfinite(minimum_coverage_ratio) or not 0.0 < minimum_coverage_ratio <= 1.0:
            raise ValueError("minimum_coverage_ratio must be between 0 and 1.")
        incomplete: list[tuple[int, int]] = []
        audits = self.audit_initial_ranges_coverage(
            ranges, interval_seconds=interval_seconds
        )
        for raw_start, raw_end in ranges:
            start_ms, end_ms = int(raw_start), int(raw_end)
            audit = audits[(start_ms, end_ms)]
            with self._connect(self.hot_path) as conn:
                row = conn.execute(
                    """SELECT status,historical_backfill,last_error,points_received,
                              points_inserted,points_existing,conflicts,invalid_points,
                              off_grid_points,missing_ranges_json,expected_points,
                              missing_points,updated_at_utc
                       FROM collection_chunks WHERE start_ms=? AND end_ms=?""",
                    (start_ms, end_ms),
                ).fetchone()
            previous_status = str(row[0] if row else "").casefold()
            previous_historical = bool(row[1]) if row else False
            previous_error = str(row[2] or "").strip() if row else ""
            # Reconciliation is an audit, not a new fetch. Preserve the fetch
            # counters and original source error instead of replacing them with
            # zero-valued defaults / a generic coverage message on every cycle.
            previous_missing_ranges = []
            if row and row[9]:
                try:
                    parsed_missing_ranges = json.loads(row[9])
                    if isinstance(parsed_missing_ranges, list):
                        previous_missing_ranges = parsed_missing_ranges
                except (TypeError, ValueError, json.JSONDecodeError):
                    previous_missing_ranges = []
            preserved_stats = {
                "received": int(row[3] or 0) if row else 0,
                "inserted": int(row[4] or 0) if row else 0,
                "already_present": int(row[5] or 0) if row else 0,
                "conflicts": int(row[6] or 0) if row else 0,
                "invalid": int(row[7] or 0) if row else 0,
                "off_grid_points": int(row[8] or 0) if row else 0,
                "missing_ranges": previous_missing_ranges,
                "expected_points": int(audit.get("expected_points", 0)),
                "missing_points": int(audit.get("missing_points", 0)),
            }

            if audit["coverage_ratio"] < minimum_coverage_ratio:
                audit_detail = (
                    "Stored history integrity check found "
                    f"{audit['missing_points']}/{audit['expected_points']} missing "
                    f"two-minute source slots (coverage={audit['coverage_ratio']:.2%}, "
                    f"minimum={minimum_coverage_ratio:.2%})."
                )
                # Keep the actual Grafana/extraction failure visible. The audit
                # detail is appended, never substituted for the source error.
                audit_error = previous_error or ""
                if audit_detail not in audit_error:
                    audit_error = f"{audit_error} | {audit_detail}".strip(" |")

                # Reconciliation runs on every collector cycle. Rewriting an
                # unchanged partial row here would refresh updated_at_utc and
                # continually reset its automatic retry backoff, preventing an
                # exhausted chunk from ever becoming due. Only write when the
                # audited coverage/status actually changed.
                already_reconciled = bool(
                    previous_status == "partial"
                    and previous_historical
                    and int(row[10] or 0) == int(audit.get("expected_points", 0))
                    and int(row[11] or 0) == int(audit.get("missing_points", 0))
                    and audit_detail in previous_error
                )
                if not already_reconciled:
                    self.record_chunk(
                        start_ms,
                        end_ms,
                        "partial",
                        historical_backfill=True,
                        attempts=0,
                        stats=preserved_stats,
                        error=audit_error,
                    )
                incomplete.append((start_ms, end_ms))
            elif previous_status != "success" or not previous_historical:
                # Recreate absent legacy ledger rows, promote accepted coverage,
                # and backfill historical provenance for pre-V4.3 ledger rows.
                self.record_chunk(
                    start_ms,
                    end_ms,
                    "success",
                    historical_backfill=True,
                    attempts=0,
                    stats=preserved_stats,
                )
        return incomplete

    def chunk_status_counts(
        self,
        start_ms: int | None = None,
        end_ms: int | None = None,
        *,
        historical_backfill: bool | None = None,
    ) -> dict[str, int]:
        """Count durable chunk outcomes intersecting an optional time window."""
        clauses: list[str] = []
        params: list[int] = []
        if start_ms is not None:
            clauses.append("end_ms > ?")
            params.append(int(start_ms))
        if end_ms is not None:
            clauses.append("start_ms < ?")
            params.append(int(end_ms))
        if historical_backfill is not None:
            clauses.append("historical_backfill = ?")
            params.append(int(historical_backfill))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect(self.hot_path) as conn:
            rows = conn.execute(
                "SELECT status,COUNT(*) FROM collection_chunks" + where + " GROUP BY status",
                params,
            ).fetchall()
        return {str(status).casefold(): int(count) for status, count in rows}

    def historical_chunk_status_counts(self, ranges) -> dict[str, int]:
        """Verify the exact persisted initial-backfill chunk boundaries."""
        counts: dict[str, int] = {}
        with self._connect(self.hot_path) as conn:
            for raw_start, raw_end in ranges:
                start_ms, end_ms = int(raw_start), int(raw_end)
                row = conn.execute(
                    """SELECT status FROM collection_chunks
                       WHERE start_ms=? AND end_ms=? AND historical_backfill=1""",
                    (start_ms, end_ms),
                ).fetchone()
                status = str(row[0]).casefold() if row else "missing"
                counts[status] = counts.get(status, 0) + 1
        return counts

    @staticmethod
    def _retry_delay_seconds(attempts: int, expected_points: int, missing_points: int) -> float:
        """Bound retries without permanently abandoning recoverable historical gaps.

        ``attempts`` is cumulative Grafana request attempts, not collector cycles.
        Once the former 12-request ceiling is reached, transient/partial work
        remains automatic but backs off. Empty/near-empty historical ranges back
        off more aggressively because they are often outside source retention.
        """
        attempts = max(0, int(attempts))
        if attempts < 12:
            return 0.0
        expected = max(0, int(expected_points))
        missing = max(0, int(missing_points))
        coverage = 1.0 - (min(expected, missing) / expected) if expected else 0.0
        base = 1800.0 if coverage <= 0.10 else 300.0
        retry_round = max(0, (attempts - 12) // 4)
        return min(6 * 3600.0, base * (2 ** min(6, retry_round)))

    @staticmethod
    def _retry_due(updated_at_utc: str | None, delay_seconds: float, now: datetime) -> bool:
        if delay_seconds <= 0:
            return True
        try:
            raw = str(updated_at_utc or "").strip()
            if not raw:
                return True
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age = (now - parsed.astimezone(timezone.utc)).total_seconds()
            return age >= delay_seconds
        except (TypeError, ValueError, OverflowError):
            # A malformed operational timestamp must not strand valid recovery work.
            return True

    def _eligible_pending_chunk_rows(
        self, *, historical_backfill: bool | None = None
    ) -> list[sqlite3.Row]:
        clauses = ["status IN ('failed','in_progress','partial')"]
        params: list[object] = []
        if historical_backfill is not None:
            clauses.append("historical_backfill = ?")
            params.append(int(bool(historical_backfill)))
        with self._connect(self.hot_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT start_ms,end_ms,historical_backfill,status,attempts,
                          expected_points,missing_points,updated_at_utc
                   FROM collection_chunks WHERE """ + " AND ".join(clauses) +
                " ORDER BY updated_at_utc ASC, start_ms ASC",
                params,
            ).fetchall()
        now = datetime.now(timezone.utc)
        eligible = []
        for row in rows:
            delay = self._retry_delay_seconds(
                row["attempts"], row["expected_points"], row["missing_points"]
            )
            if self._retry_due(row["updated_at_utc"], delay, now):
                eligible.append(row)
        return eligible

    def pending_chunk_records(
        self,
        limit: int = 2,
        *,
        historical_backfill: bool | None = None,
    ) -> list[tuple[int, int, bool]]:
        """Return due retry work; exhausted partial history is retried with backoff.

        Permanent configuration/auth failures are stored as ``blocked`` and are
        intentionally excluded. Recoverable transport/coverage gaps never become
        permanently abandoned merely because cumulative request attempts reached 12.
        """
        limit = max(1, min(100, int(limit)))
        rows = self._eligible_pending_chunk_rows(
            historical_backfill=historical_backfill
        )
        return [
            (int(row["start_ms"]), int(row["end_ms"]), bool(row["historical_backfill"]))
            for row in rows[:limit]
        ]

    def pending_chunks(
        self,
        limit: int = 2,
        *,
        historical_backfill: bool | None = None,
    ) -> list[tuple[int, int]]:
        return [
            (start, end)
            for start, end, _historical in self.pending_chunk_records(
                limit, historical_backfill=historical_backfill
            )
        ]

    def count_pending_chunks(self, *, historical_backfill: bool | None = None) -> int:
        """Count currently due automatic retries, including backoff-managed work."""
        return len(self._eligible_pending_chunk_rows(
            historical_backfill=historical_backfill
        ))

    def count_unresolved_chunks(self, *, historical_backfill: bool | None = None) -> int:
        """Count all non-success ledger rows, including exhausted/blocked work."""
        clauses = ["status != 'success'"]
        params: list[object] = []
        if historical_backfill is not None:
            clauses.append("historical_backfill = ?")
            params.append(int(bool(historical_backfill)))
        with self._connect(self.hot_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM collection_chunks WHERE " + " AND ".join(clauses),
                params,
            ).fetchone()
        return int(row[0] or 0)

    def ensure_initial_backfill_chunks(self, ranges) -> int:
        """Fill missing ledger rows for a persisted initial-backfill range."""
        values = [
            (
                int(start), int(end), utc_now(),
                "Recovered interrupted initial backfill from metadata bounds",
            )
            for start, end in ranges if int(end) > int(start)
        ]
        if not values:
            return 0
        with self._connect(self.hot_path) as conn:
            before = conn.total_changes
            conn.executemany(
                """INSERT OR IGNORE INTO collection_chunks(
                    start_ms,end_ms,status,historical_backfill,attempts,last_error,updated_at_utc
                ) VALUES(?,?,'failed',1,0,?,?)""",
                [(start, end, error, updated) for start, end, updated, error in values],
            )
            return int(conn.total_changes - before)

    def mark_initial_collection_started(
        self, start_ms: int, end_ms: int, *, chunk_days: int = 5
    ) -> None:
        """Persist the initial-backfill attempt and its chunking contract before network work."""
        meta = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        initial = dict(meta.get("initial_collection") or {})
        initial.update({
            "requested_days": self.hot_days,
            "requested_from_ms": int(start_ms),
            "requested_to_ms": int(end_ms),
            "chunk_days": max(1, int(chunk_days)),
            "status": "initial_backfill",
            "started_at_utc": utc_now(),
        })
        meta["initial_collection"] = initial
        self._write_metadata(meta)

    def mark_initial_collection_incomplete(self, reason: str) -> None:
        """Revoke a stale success marker when stored history no longer matches it."""
        meta = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        initial = dict(meta.get("initial_collection") or {})
        initial.update({
            "status": "partial_history",
            "integrity_failure": str(reason)[:1000],
            "integrity_checked_at_utc": utc_now(),
        })
        meta["initial_collection"] = initial
        self._write_metadata(meta)

    def record_run(
        self, mode, start, end, received, inserted, status,
        error=None, started=None, quality=None,
    ):
        started = started or utc_now()
        with self._connect(self.hot_path) as conn:
            conn.execute(
                """INSERT INTO collection_runs(
                    started_at_utc,finished_at_utc,mode,requested_from_ms,requested_to_ms,
                    points_received,points_inserted,status,error
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (started, utc_now(), mode, start, end, received, inserted, status, error),
            )
        meta = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        initial = meta.get("initial_collection") or {}
        if mode == "initial":
            initial = {
                "requested_days": self.hot_days,
                "requested_from_ms": start,
                "requested_to_ms": end,
                "chunk_days": initial.get("chunk_days"),
                "actual_from_ms": self.first_timestamp(),
                "actual_to_ms": self.latest_timestamp(),
                "status": status,
                "quality": quality or {},
            }
        elif initial.get("status") in {"partial_history", "initial_backfill", "partial", "error"}:
            # Initial-history completion is determined ONLY by its exact
            # historical chunk contract. Incremental tail gaps must not keep a
            # fully imported 100-day history permanently in partial_history.
            initial_from = initial.get("requested_from_ms")
            initial_to = initial.get("requested_to_ms")
            chunk_days = max(1, int(initial.get("chunk_days") or 5))
            try:
                initial_from = int(initial_from)
                initial_to = int(initial_to)
            except (TypeError, ValueError, OverflowError):
                initial_from = initial_to = 0
            expected_ranges: list[tuple[int, int]] = []
            if initial_to > initial_from:
                chunk_ms = chunk_days * 86_400_000
                phase_ms, grid_ms = 60_000, 120_000
                aligned_start = max(0, initial_from - ((initial_from - phase_ms) % grid_ms))
                cursor = aligned_start
                while cursor < initial_to:
                    expected_ranges.append((cursor, min(initial_to, cursor + chunk_ms)))
                    cursor += chunk_ms

            historical_statuses: list[tuple[str, int, int, int, int]] = []
            if expected_ranges:
                with self._connect(self.hot_path) as conn:
                    for range_start, range_end in expected_ranges:
                        row = conn.execute(
                            """SELECT status,conflicts,invalid_points,off_grid_points,missing_points
                               FROM collection_chunks
                               WHERE start_ms=? AND end_ms=? AND historical_backfill=1""",
                            (range_start, range_end),
                        ).fetchone()
                        if row is None:
                            historical_statuses.append(("missing", 0, 0, 0, 0))
                        else:
                            historical_statuses.append((
                                str(row[0]).casefold(),
                                int(row[1] or 0), int(row[2] or 0),
                                int(row[3] or 0), int(row[4] or 0),
                            ))

            history_complete = bool(expected_ranges) and len(historical_statuses) == len(expected_ranges) and all(
                item[0] == "success" for item in historical_statuses
            )
            if history_complete:
                has_quality_warnings = any(any(value > 0 for value in item[1:]) for item in historical_statuses)
                initial["status"] = (
                    "success_with_quality_warnings" if has_quality_warnings else "success"
                )
                initial["actual_from_ms"] = self.first_timestamp()
                initial["actual_to_ms"] = self.latest_timestamp()
                initial["recovered_at_utc"] = utc_now()
                initial["recovery_quality"] = quality or {}
        if initial:
            meta["initial_collection"] = initial
        meta["last_collection_status"] = status
        meta["last_collection_attempt_utc"] = utc_now()
        if quality is not None:
            meta["last_collection_quality"] = quality
        # A partial run may have inserted useful points, but it is not a
        # successful completion of the requested collection/recovery work.
        if status in ("success", "success_with_quality_warnings"):
            meta["last_successful_collection_utc"] = utc_now()
        # Metadata coverage is refreshed once by the collector after the batch,
        # not once here and again after each maintenance operation.
        self._write_metadata(meta)

    def refresh_metadata(self):
        """Refresh coverage with SQL-side ordering; do not materialize all timestamps in Python."""
        with self._connect(self.hot_path) as conn:
            conn.execute("ATTACH DATABASE ? AS cold_db", (str(self.cold_path),))
            hot_stats = conn.execute(
                "SELECT total_points,eligible_points,first_timestamp_ms,last_timestamp_ms FROM store_stats WHERE id=1"
            ).fetchone()
            cold_stats = conn.execute(
                "SELECT total_points,eligible_points,first_timestamp_ms,last_timestamp_ms FROM cold_db.store_stats WHERE id=1"
            ).fetchone()
            hot_points = int(hot_stats[0]) if hot_stats else 0
            cold_points = int(cold_stats[0]) if cold_stats else 0
            total = (int(hot_stats[1]) if hot_stats else 0) + (int(cold_stats[1]) if cold_stats else 0)
            first_values = [int(x) for x in (hot_stats[2] if hot_stats else None, cold_stats[2] if cold_stats else None) if x is not None]
            last_values = [int(x) for x in (hot_stats[3] if hot_stats else None, cold_stats[3] if cold_stats else None) if x is not None]
            first = min(first_values) if first_values else None
            last = max(last_values) if last_values else None

            # Read at most 10,001 indexed timestamps from each store, then merge
            # the bounded tails in Python. Never UNION/sort lifetime Cold data.
            hot_recent = [int(row[0]) for row in conn.execute(
                "SELECT timestamp_ms FROM raw_points WHERE grid_status!='future_timestamp' ORDER BY timestamp_ms DESC LIMIT 10001"
            ).fetchall()]
            cold_recent = [int(row[0]) for row in conn.execute(
                "SELECT timestamp_ms FROM cold_db.raw_points WHERE grid_status!='future_timestamp' ORDER BY timestamp_ms DESC LIMIT 10001"
            ).fetchall()]
            recent = sorted(set(hot_recent + cold_recent))[-10001:]
            deltas = [right - left for left, right in zip(recent, recent[1:]) if right > left]
            cadence_ms = float(sorted(deltas)[len(deltas) // 2]) if deltas else None

        expected = (
            int(round((last - first) / cadence_ms)) + 1
            if first is not None and last is not None and cadence_ms and cadence_ms > 0
            else total
        )
        coverage_ratio = min(1.0, total / expected) if expected > 0 else 0.0
        meta = json.loads(self.metadata_path.read_text(encoding="utf-8"))
        meta["coverage"] = {
            "first_timestamp_ms": first,
            "last_timestamp_ms": last,
            "total_points": total,
            "hot_points": hot_points,
            "cold_points": cold_points,
            "coverage_days": round((last - first) / 86400000, 3) if first is not None and last is not None else 0,
            "inferred_cadence_seconds": cadence_ms / 1000.0 if cadence_ms else None,
            "expected_points_estimate": expected,
            "coverage_ratio": round(coverage_ratio, 6),
            "coverage_percent": round(coverage_ratio * 100, 2),
            "storage_coverage_ratio": round(coverage_ratio, 6),
            "storage_coverage_percent": round(coverage_ratio * 100, 2),
            "coverage_type": "storage_presence_estimate_not_model_readiness",
            "coverage_basis": (
                "unique non-future stored timestamps / expected timestamps from SQL median observed interval; "
                "estimate only, no fixed phase; includes stale and conflicted storage and is not model-usable coverage"
            ),
        }
        self._write_metadata(meta)
        return meta["coverage"]

    def prune_ledgers(self, retention_days: int = 30) -> dict:
        """Bound operational ledger growth while preserving unresolved recovery work."""
        cutoff = datetime.now(timezone.utc).timestamp() - max(7, int(retention_days)) * 86400
        cutoff_utc = datetime.fromtimestamp(cutoff, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with self._connect(self.hot_path) as conn:
            runs = conn.execute("DELETE FROM collection_runs WHERE finished_at_utc < ?", (cutoff_utc,)).rowcount
            # Successful live-tail chunks are short-lived operational history.
            # Initial historical-backfill chunks are retained permanently: they are
            # the independent record used to verify that the original 100-day range
            # still exists after restarts or storage repair.
            chunks = conn.execute(
                """DELETE FROM collection_chunks
                   WHERE status='success'
                     AND historical_backfill=0
                     AND updated_at_utc < ?""",
                (cutoff_utc,),
            ).rowcount
            # Preserve one conflict marker per timestamp forever (the marker is
            # needed to exclude an ambiguous raw value), but compact repeated
            # observations after retention so a persistent conflict cannot grow
            # this table without bound.
            compacted_conflicts = conn.execute(
                """DELETE FROM conflicts
                   WHERE observed_at_utc < ?
                     AND rowid NOT IN (
                       SELECT MAX(rowid) FROM conflicts GROUP BY timestamp_ms
                     )""",
                (cutoff_utc,),
            ).rowcount
        return {
            "runs_deleted": max(0, int(runs)),
            "successful_chunks_deleted": max(0, int(chunks)),
            "conflict_observations_compacted": max(0, int(compacted_conflicts)),
        }

    def activate_adaptive_historical_recovery(self, *, version: int = 1) -> int:
        """One-time release of historical retry backoff when adaptive range recovery ships.

        Existing V8/V9 chunks may be sleeping for a long backoff after repeated
        empty five-day requests. The new collector can probe those ranges safely
        in daily slices, so release each existing partial/failed historical chunk
        once without resetting its cumulative attempt counter or touching raw data.
        Original timestamps and retry delays are preserved in metadata for audit.
        """
        version = max(1, int(version))
        metadata = json.loads(self.metadata_path.read_text(encoding="utf-8-sig"))
        if not isinstance(metadata, dict):
            raise ValueError("Collector V4 metadata must be a JSON object.")
        try:
            current_version = int(metadata.get("adaptive_historical_recovery_version") or 0)
        except (TypeError, ValueError, OverflowError):
            current_version = 0
        if current_version >= version:
            return 0

        now = datetime.now(timezone.utc)
        now_text = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        audit_rows: list[dict[str, object]] = []
        updated_count = 0
        with self._connect(self.hot_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT start_ms,end_ms,status,attempts,expected_points,
                          missing_points,updated_at_utc
                   FROM collection_chunks
                   WHERE historical_backfill=1
                     AND status IN ('failed','partial','in_progress')
                     AND attempts>=12
                   ORDER BY start_ms"""
            ).fetchall()
            for row in rows:
                delay = self._retry_delay_seconds(
                    row["attempts"], row["expected_points"], row["missing_points"]
                )
                original_updated = str(row["updated_at_utc"] or "")
                try:
                    parsed = datetime.fromisoformat(original_updated.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    due_at = parsed.astimezone(timezone.utc) + timedelta(seconds=delay)
                except (TypeError, ValueError, OverflowError):
                    due_at = now - timedelta(seconds=1)
                if due_at > now:
                    # Move only the scheduler timestamp; keep the original attempt
                    # count, coverage counters, raw rows and last_error unchanged.
                    forced_due_at = now - timedelta(seconds=max(1.0, delay + 1.0))
                    conn.execute(
                        """UPDATE collection_chunks SET updated_at_utc=?
                           WHERE start_ms=? AND end_ms=? AND historical_backfill=1
                             AND status IN ('failed','partial','in_progress')""",
                        (
                            forced_due_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                            int(row["start_ms"]), int(row["end_ms"]),
                        ),
                    )
                    updated_count += 1
                    audit_rows.append({
                        "start_ms": int(row["start_ms"]),
                        "end_ms": int(row["end_ms"]),
                        "status": str(row["status"]),
                        "attempts": int(row["attempts"]),
                        "original_updated_at_utc": original_updated,
                        "previous_retry_delay_seconds": int(delay),
                    })
        metadata["adaptive_historical_recovery_version"] = version
        metadata["adaptive_historical_recovery_activated_at_utc"] = now_text
        metadata["adaptive_historical_recovery_requeued_chunks"] = audit_rows
        self._write_metadata(metadata)
        return updated_count

    def retry_exhausted_chunks(self) -> int:
        """Explicitly re-queue blocked chunks and failures at the automatic retry ceiling."""
        with self._connect(self.hot_path) as conn:
            return max(0, int(conn.execute(
                """UPDATE collection_chunks
                   SET status='failed', attempts=0,
                       last_error=substr(COALESCE(last_error,'') || ' | manually re-queued',1,1000),
                       updated_at_utc=?
                   WHERE status='blocked' OR
                         (status IN ('failed','in_progress','partial') AND attempts>=12)""",
                (utc_now(),),
            ).rowcount or 0))

    def move_expired(self, now_ms=None, *, refresh: bool = True, batch_size: int = 400):
        with self.data_snapshot_lock(wait_seconds=30):
            return self._move_expired_unlocked(now_ms, refresh=refresh, batch_size=batch_size)

    def _move_expired_unlocked(self, now_ms=None, *, refresh: bool = True, batch_size: int = 400):
        """Move old rows in verified bounded batches; never delete Hot before Cold is verified."""
        now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
        cutoff = now_ms - self.hot_days * 86400000
        batch_size = max(50, min(2000, int(batch_size)))
        moved_total = 0

        while True:
            with self._connect(self.hot_path) as hot:
                rows = hot.execute(
                    "SELECT * FROM raw_points WHERE timestamp_ms<? ORDER BY timestamp_ms LIMIT ?",
                    (cutoff, batch_size),
                ).fetchall()
            if not rows:
                break
            timestamps = [int(row[0]) for row in rows]
            with self._connect(self.cold_path) as cold:
                cold.execute("BEGIN IMMEDIATE")
                cold.execute(
                    "UPDATE raw_revision_control SET suppress_raw_revision=1 WHERE id=1"
                )
                cold.executemany(
                    "INSERT OR IGNORE INTO raw_points("
                    "timestamp_ms,value,collected_at_utc,source_lag_seconds,grid_status,query_hash,value_raw"
                    ") VALUES(?,?,?,?,?,?,?)",
                    rows,
                )
                verified = {}
                for offset in range(0, len(timestamps), 400):
                    part = timestamps[offset:offset + 400]
                    placeholders = ",".join("?" for _ in part)
                    query = (
                        "SELECT timestamp_ms,value,value_raw,collected_at_utc,source_lag_seconds,grid_status,query_hash "
                        "FROM raw_points "
                        f"WHERE timestamp_ms IN ({placeholders})"
                    )
                    for item in cold.execute(query, part):
                        verified[int(item[0])] = tuple(item)
                for row in rows:
                    stored = verified.get(int(row[0]))
                    expected = tuple(row)
                    exact_match = stored is not None and len(expected) >= 7 and len(stored) == 7
                    if exact_match:
                        # Verify every persisted field, not just the metric value.
                        # If a pre-existing Cold row has different quality or
                        # provenance, keep the Hot copy and fail safely.
                        exact_match = (
                            int(stored[0]) == int(expected[0])
                            and _same_numeric_value(stored[1], expected[1])
                            and str(stored[2] or "") == str(expected[6] or "")
                            and str(stored[3] or "") == str(expected[2] or "")
                            and (
                                stored[4] is None and expected[3] is None
                                or stored[4] is not None and expected[3] is not None
                                and abs(float(stored[4]) - float(expected[3])) <= 1e-9
                            )
                            and str(stored[5] or "") == str(expected[4] or "")
                            and str(stored[6] or "") == str(expected[5] or "")
                        )
                    if not exact_match:
                        cold.rollback()
                        raise RuntimeError("Cold-store full-row verification failed; Hot rows retained")
                cold.execute(
                    "UPDATE raw_revision_control SET suppress_raw_revision=0 WHERE id=1"
                )
                cold.commit()

            # Delete only after the verified Cold transaction has committed.
            with self._connect(self.hot_path) as hot:
                hot.execute("BEGIN IMMEDIATE")
                hot.execute(
                    "UPDATE raw_revision_control SET suppress_raw_revision=1 WHERE id=1"
                )
                hot.executemany(
                    "DELETE FROM raw_points WHERE timestamp_ms=?",
                    ((timestamp_ms,) for timestamp_ms in timestamps),
                )
                hot.execute(
                    """UPDATE store_stats SET
                         first_timestamp_ms=(SELECT MIN(timestamp_ms) FROM raw_points WHERE grid_status!='future_timestamp'),
                         last_timestamp_ms=(SELECT MAX(timestamp_ms) FROM raw_points WHERE grid_status!='future_timestamp')
                       WHERE id=1"""
                )
                hot.execute(
                    "UPDATE raw_revision_control SET suppress_raw_revision=0 WHERE id=1"
                )
                hot.commit()
            moved_total += len(rows)

        if refresh:
            self.refresh_metadata()
        return moved_total
