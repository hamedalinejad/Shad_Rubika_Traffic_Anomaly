"""Durable canonical Evaluations and retained Core processing/state ledgers."""
from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from collector.sqlite_support import backup_sqlite_file






@contextmanager
def _managed_connection(factory):
    """Keep sqlite transaction semantics and always close the connection."""
    conn = factory()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _strict_sqlite_integer(value: Any, field: str, *, minimum: int = 0) -> int:
    """Validate an exact integer before binding it to SQLite INTEGER columns."""
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError(f"{field} must be a finite integer")
    result = int(number)
    if result < minimum or result > 9_223_372_036_854_775_807:
        raise ValueError(f"{field} is outside the supported SQLite integer range")
    return result


def _finite_sqlite_number(value: Any, field: str) -> float | None:
    """Validate optional numeric Evaluation/Detection fields before persistence."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number")
    return number


def _enable_wal_once(conn: sqlite3.Connection, owner: Any) -> None:
    """Enable persistent WAL mode once per store instance, not per query."""
    if getattr(owner, "_wal_initialized", False):
        return
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
    if not mode or str(mode[0]).lower() != "wal":
        raise RuntimeError(f"Could not enable SQLite WAL mode for {owner.db_path}")
    owner._wal_initialized = True


class DetectionStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._wal_initialized = False
        self._latest_timestamp_cache: dict[str, int | None] = {}
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            _enable_wal_once(conn, self)
        except Exception:
            conn.close()
            raise
        return conn

    def _init(self) -> None:
        with _managed_connection(self._connect) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bus_id INTEGER,
                    series_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    value REAL NOT NULL,
                    weekday_index INTEGER,
                    slot_index INTEGER,
                    label TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    agree INTEGER NOT NULL,
                    baseline_status TEXT,
                    detail_json TEXT,
                    created_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    UNIQUE(series_id, timestamp_ms)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_det_series_ts "
                "ON detections(series_id, timestamp_ms)"
            )
            conn.commit()

    def save(self, row: dict[str, Any]) -> bool:
        """Insert detection; False if duplicate key."""
        timestamp_ms = _strict_sqlite_integer(row.get("timestamp_ms"), "timestamp_ms", minimum=1)
        value = _finite_sqlite_number(row.get("value"), "value")
        if value is None:
            raise ValueError("value is required for a detection")
        agree = _strict_sqlite_integer(row.get("agree", 0), "agree", minimum=0)
        series_id = str(row.get("series_id") or "").strip()
        if not series_id:
            raise ValueError("series_id is required for a detection")
        label = str(row.get("label") or "").strip()
        severity = str(row.get("severity") or "").strip()
        if not label or not severity:
            raise ValueError("label and severity are required for a detection")
        bus_id = (
            _strict_sqlite_integer(row.get("bus_id"), "bus_id", minimum=1)
            if row.get("bus_id") is not None else None
        )
        weekday = (
            _strict_sqlite_integer(row.get("weekday_index"), "weekday_index", minimum=0)
            if row.get("weekday_index") is not None else None
        )
        slot = (
            _strict_sqlite_integer(row.get("slot_index"), "slot_index", minimum=0)
            if row.get("slot_index") is not None else None
        )
        if weekday is not None and weekday > 6:
            raise ValueError("weekday_index must be in [0, 6]")
        if slot is not None and slot > 719:
            raise ValueError("slot_index must be in [0, 719]")
        detail_json = json.dumps(row.get("detail") or {}, ensure_ascii=False, allow_nan=False)
        with _managed_connection(self._connect) as conn:
            cursor = conn.execute(
                """
                INSERT INTO detections (
                    bus_id, series_id, timestamp_ms, value,
                    weekday_index, slot_index, label, severity,
                    agree, baseline_status, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_id, timestamp_ms) DO NOTHING
                """,
                (
                    bus_id,
                    series_id,
                    timestamp_ms,
                    value,
                    weekday,
                    slot,
                    label,
                    severity,
                    agree,
                    row.get("baseline_status"),
                    detail_json,
                ),
            )
            if cursor.rowcount == 0:
                return False
            conn.commit()
            cached = self._latest_timestamp_cache.get(series_id)
            if cached is None or timestamp_ms > cached:
                self._latest_timestamp_cache[series_id] = timestamp_ms
            return True

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = _strict_sqlite_integer(limit, "limit", minimum=0)
        if safe_limit > 100_000:
            raise ValueError("limit must not exceed 100000")
        if safe_limit == 0:
            return []
        with _managed_connection(self._connect) as conn:
            rows = conn.execute(
                "SELECT * FROM detections ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_timestamp(self, series_id: str) -> int | None:
        """Return the latest persisted timestamp, caching indexed lookups per series."""
        sid = str(series_id)
        if sid in self._latest_timestamp_cache:
            return self._latest_timestamp_cache[sid]
        with _managed_connection(self._connect) as conn:
            row = conn.execute(
                "SELECT MAX(timestamp_ms) AS timestamp_ms FROM detections WHERE series_id = ?",
                (sid,),
            ).fetchone()
        latest = int(row["timestamp_ms"]) if row and row["timestamp_ms"] is not None else None
        self._latest_timestamp_cache[sid] = latest
        return latest

    @staticmethod
    def _has_v4_completion_marker(detail: Any, timestamp_ms: int) -> bool:
        if not isinstance(detail, dict) or detail.get("pipeline_completed") is not True:
            return False
        try:
            version = int(detail.get("pipeline_completion_version") or 0)
        except (TypeError, ValueError, OverflowError):
            return False
        baseline_state = detail.get("baseline_state_after")
        if version < 4 or not isinstance(baseline_state, dict):
            return False
        try:
            snapshot_timestamp = int(baseline_state.get("last_timestamp_ms"))
        except (TypeError, ValueError, OverflowError):
            return False
        if snapshot_timestamp != int(timestamp_ms):
            return False
        window_state = detail.get("multi_window_state_after")
        if window_state is None:
            return True
        if not isinstance(window_state, dict):
            return False
        try:
            window_version = int(window_state.get("history_schema_version") or 0)
        except (TypeError, ValueError, OverflowError):
            return False
        return (
            window_version == 2
            and isinstance(window_state.get("history"), dict)
            and isinstance(window_state.get("last_timestamp_ms"), dict)
        )

    def completed_record(self, series_id: str, timestamp_ms: int) -> dict[str, Any] | None:
        """Return the completed v4 Detection row and parsed detail, if present.

        Legacy rows do not prove that the AlertStore transition also finished;
        they remain eligible for retry so a missing alert can be repaired.
        """
        with _managed_connection(self._connect) as conn:
            row = conn.execute(
                "SELECT * FROM detections WHERE series_id = ? AND timestamp_ms = ?",
                (str(series_id), int(timestamp_ms)),
            ).fetchone()
        if row is None:
            return None
        try:
            detail = json.loads(row["detail_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return None
        if not self._has_v4_completion_marker(detail, timestamp_ms):
            return None
        record = dict(row)
        record["detail"] = detail
        return record

    def is_completed_timestamp(self, series_id: str, timestamp_ms: int) -> bool:
        """Return True only when this exact point has a v4 completed decision and state snapshot."""
        return self.completed_record(series_id, timestamp_ms) is not None

    def upgrade_incomplete_timestamp(self, record: dict[str, Any]) -> bool:
        """Replace a legacy/incomplete row with the completed v4 decision.

        The row is updated only when it does not already carry the completion
        marker. This is the recovery path for rows written by older Core builds
        before their AlertStore transition failed.
        """
        series_id = str(record["series_id"])
        timestamp_ms = int(record["timestamp_ms"])
        with _managed_connection(self._connect) as conn:
            existing = conn.execute(
                "SELECT detail_json FROM detections WHERE series_id = ? AND timestamp_ms = ?",
                (series_id, timestamp_ms),
            ).fetchone()
            if existing is None:
                return False
            try:
                detail = json.loads(existing["detail_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                detail = {}
            if self._has_v4_completion_marker(detail, timestamp_ms):
                return False
            payload = record.get("detail") if isinstance(record.get("detail"), dict) else {}
            conn.execute(
                """
                UPDATE detections
                SET bus_id = ?, value = ?, weekday_index = ?, slot_index = ?,
                    label = ?, severity = ?, agree = ?, baseline_status = ?,
                    detail_json = ?
                WHERE series_id = ? AND timestamp_ms = ?
                """,
                (
                    record.get("bus_id"), record["value"], record.get("weekday_index"),
                    record.get("slot_index"), record["label"], record["severity"],
                    record.get("agree", 0), record.get("baseline_status"),
                    json.dumps(payload, ensure_ascii=False, allow_nan=False),
                    series_id, timestamp_ms,
                ),
            )
            conn.commit()
        cached = self._latest_timestamp_cache.get(series_id)
        if cached is None or timestamp_ms > cached:
            self._latest_timestamp_cache[series_id] = timestamp_ms
        return True


class AlertStore:
    """Managed alerts with durable per-series state and a transition audit trail."""

    _SEVERITY_RANK = {"none": 0, "info": 1, "warning": 2, "critical": 3}

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._wal_initialized = False
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            _enable_wal_once(conn, self)
            conn.execute("PRAGMA busy_timeout=30000;")
        except Exception:
            conn.close()
            raise
        return conn

    def _init(self) -> None:
        with _managed_connection(self._connect) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fingerprint TEXT NOT NULL,
                    series_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail_json TEXT,
                    first_seen_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    last_seen_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    resolved_at_utc TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_fp_status "
                "ON alerts(fingerprint, status)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id INTEGER,
                    fingerprint TEXT NOT NULL,
                    series_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail_json TEXT,
                    created_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_history_series_time "
                "ON alert_history(series_id, created_at_utc DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS core_processing_failures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bus_table TEXT NOT NULL,
                    bus_id INTEGER NOT NULL,
                    series_id TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'RETRYING',
                    first_seen_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    last_seen_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    recovered_at_utc TEXT,
                    last_error TEXT NOT NULL,
                    UNIQUE(bus_table, bus_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_processing_failures_status_time "
                "ON core_processing_failures(status, last_seen_utc DESC)"
            )
            # System Status groups and filters by upper(status); this expression
            # index prevents repeated full scans as the processing ledger grows.
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_processing_failures_status_upper_time "
                "ON core_processing_failures(upper(status), last_seen_utc DESC, id DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ops_series_state (
                    series_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS core_engine_state (
                    engine_name TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.commit()

    def record_processing_failure(
        self,
        bus_table: str,
        bus_id: int,
        series_id: str,
        error: str,
        *,
        max_attempts: int = 5,
    ) -> dict[str, Any]:
        """Durably count failures and quarantine a repeatedly failing bus row."""
        max_attempts = min(
            100, _strict_sqlite_integer(max_attempts, "max_attempts", minimum=1)
        )
        safe_error = str(error or "unknown processing error")[:4000]
        table_name = str(bus_table)
        point_id = _strict_sqlite_integer(bus_id, "bus_id", minimum=1)
        with _managed_connection(self._connect) as conn:
            # Serialize read/increment/write so concurrent workers cannot lose attempts.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT attempts FROM core_processing_failures WHERE bus_table = ? AND bus_id = ?",
                (table_name, point_id),
            ).fetchone()
            attempts = (int(row["attempts"]) if row else 0) + 1
            quarantined = attempts >= max_attempts
            status = "QUARANTINED" if quarantined else "RETRYING"
            conn.execute(
                """
                INSERT INTO core_processing_failures (
                    bus_table, bus_id, series_id, attempts, status, last_error,
                    first_seen_utc, last_seen_utc, recovered_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?,
                    strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                    strftime('%Y-%m-%dT%H:%M:%SZ','now'), NULL)
                ON CONFLICT(bus_table, bus_id) DO UPDATE SET
                    series_id = excluded.series_id,
                    attempts = excluded.attempts,
                    status = excluded.status,
                    last_error = excluded.last_error,
                    last_seen_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                    recovered_at_utc = NULL
                """,
                (table_name, point_id, str(series_id), attempts, status, safe_error),
            )
            conn.commit()
        return {
            "attempts": attempts,
            "max_attempts": max_attempts,
            "quarantined": quarantined,
            "status": status,
        }

    def mark_processing_recovered(self, items: list[tuple[str, int]]) -> int:
        """Mark retried rows recovered after the source point processes successfully."""
        if not items:
            return 0
        rows = [(str(table), _strict_sqlite_integer(bus_id, "bus_id", minimum=1)) for table, bus_id in items]
        changed = 0
        with _managed_connection(self._connect) as conn:
            for table, bus_id in rows:
                cursor = conn.execute(
                    """
                    UPDATE core_processing_failures
                    SET status = 'RECOVERED',
                        recovered_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    WHERE bus_table = ? AND bus_id = ? AND status = 'RETRYING'
                    """,
                    (table, bus_id),
                )
                changed += max(0, int(cursor.rowcount or 0))
            conn.commit()
        return changed

    def processing_failures(
        self,
        limit: int = 100,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List retry, recovered and quarantined bus points for operator diagnosis."""
        limit = min(10000, _strict_sqlite_integer(limit, "limit", minimum=1))
        with _managed_connection(self._connect) as conn:
            if status:
                rows = conn.execute(
                    """SELECT * FROM core_processing_failures
                       WHERE status = ? ORDER BY last_seen_utc DESC, id DESC LIMIT ?""",
                    (str(status).upper(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM core_processing_failures
                       ORDER BY last_seen_utc DESC, id DESC LIMIT ?""",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def _history(
        self,
        conn: sqlite3.Connection,
        *,
        alert_id: int | None,
        fingerprint: str,
        series_id: str,
        direction: str,
        event_type: str,
        severity: str,
        status: str,
        title: str,
        detail: dict[str, Any] | str | None,
    ) -> None:
        if isinstance(detail, str):
            detail_json = detail
        else:
            detail_json = json.dumps(detail or {}, ensure_ascii=False, allow_nan=False)
        conn.execute(
            """
            INSERT INTO alert_history (
                alert_id, fingerprint, series_id, direction, event_type,
                severity, status, title, detail_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (alert_id, fingerprint, series_id, direction, event_type, severity, status, title, detail_json),
        )

    def _open_or_touch_on_connection(
        self,
        conn: sqlite3.Connection,
        series_id: str,
        direction: str,
        severity: str,
        title: str,
        detail: dict[str, Any] | None,
    ) -> str:
        rule = str((detail or {}).get("rule") or "").strip()
        legacy_fp = f"{series_id}:{direction}"
        fp = f"{legacy_fp}:{rule}" if rule else legacy_fp
        detail_json = json.dumps(detail or {}, ensure_ascii=False, allow_nan=False)

        row = None
        if rule:
            # Prefer the rule-aware key. A legacy key is adopted only when its
            # stored detail proves it belongs to this rule; never merge two
            # different rule lifecycles merely because their direction matches.
            candidates = conn.execute(
                """
                SELECT id, fingerprint, severity, title, detail_json
                FROM alerts
                WHERE fingerprint IN (?, ?) AND status = 'OPEN'
                ORDER BY CASE WHEN fingerprint = ? THEN 0 ELSE 1 END, id DESC
                """,
                (fp, legacy_fp, fp),
            ).fetchall()
            for candidate in candidates:
                if str(candidate["fingerprint"]) == fp:
                    row = candidate
                    break
                try:
                    existing_detail = json.loads(candidate["detail_json"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    existing_detail = {}
                if isinstance(existing_detail, dict) and str(existing_detail.get("rule") or "").strip() == rule:
                    row = candidate
                    conn.execute(
                        "UPDATE alerts SET fingerprint = ? WHERE id = ?",
                        (fp, int(candidate["id"])),
                    )
                    conn.execute(
                        "UPDATE alert_history SET fingerprint = ? WHERE alert_id = ?",
                        (fp, int(candidate["id"])),
                    )
                    break
        else:
            row = conn.execute(
                """
                SELECT id, fingerprint, severity, title, detail_json FROM alerts
                WHERE fingerprint = ? AND status = 'OPEN'
                ORDER BY id DESC LIMIT 1
                """,
                (fp,),
            ).fetchone()
        if row:
            alert_id = int(row["id"])
            old_severity = str(row["severity"] or "none").lower()
            old_title = str(row["title"] or "")
            conn.execute(
                """
                UPDATE alerts
                SET last_seen_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                    severity = ?,
                    title = ?,
                    detail_json = ?
                WHERE id = ?
                """,
                (severity, title, detail_json, alert_id),
            )
            old_rank = self._SEVERITY_RANK.get(old_severity, 0)
            new_rank = self._SEVERITY_RANK.get(str(severity).lower(), 0)
            event_type = "ESCALATED" if new_rank > old_rank else "DEESCALATED" if new_rank < old_rank else None
            # Preserve a history row only for an actual severity transition; the
            # current alert stores every latest observation without history spam.
            if event_type:
                self._history(
                    conn, alert_id=alert_id, fingerprint=fp, series_id=series_id,
                    direction=direction, event_type=event_type, severity=severity,
                    status="OPEN", title=title, detail=detail,
                )
            return "updated"

        cursor = conn.execute(
            """
            INSERT INTO alerts (
                fingerprint, series_id, direction, severity, status, title, detail_json
            ) VALUES (?, ?, ?, ?, 'OPEN', ?, ?)
            """,
            (fp, series_id, direction, severity, title, detail_json),
        )
        alert_id = int(cursor.lastrowid)
        self._history(
            conn, alert_id=alert_id, fingerprint=fp, series_id=series_id,
            direction=direction, event_type="OPENED", severity=severity,
            status="OPEN", title=title, detail=detail,
        )
        return "opened"

    def _resolve_on_connection(
        self,
        conn: sqlite3.Connection,
        series_id: str,
        direction: str | None = None,
        *,
        detail: dict[str, Any] | None = None,
        rule: str | None = None,
        alert_id: int | None = None,
    ) -> int:
        where = "status = 'OPEN'"
        params: list[Any] = []
        if series_id:
            where += " AND series_id = ?"
            params.append(series_id)
        if direction:
            where += " AND direction = ?"
            params.append(direction)
        if alert_id is not None:
            where += " AND id = ?"
            params.append(int(alert_id))
        rows = conn.execute(
            "SELECT id, fingerprint, direction, severity, title, detail_json FROM alerts "
            f"WHERE {where} ORDER BY id DESC",
            tuple(params),
        ).fetchall()
        if rule:
            selected = []
            for row in rows:
                try:
                    stored_detail = json.loads(row["detail_json"] or "{}")
                except (TypeError, json.JSONDecodeError):
                    stored_detail = {}
                stored_rule = str(stored_detail.get("rule") or "").strip() if isinstance(stored_detail, dict) else ""
                if stored_rule == str(rule).strip():
                    selected.append(row)
            rows = selected
        if not rows:
            return 0

        ids = [int(row["id"]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        conn.execute(
            """
            UPDATE alerts
            SET status = 'RESOLVED',
                resolved_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
            WHERE id IN (""" + placeholders + ")",
            tuple(ids),
        )
        for row in rows:
            raw_detail = detail if detail is not None else row["detail_json"]
            self._history(
                conn, alert_id=int(row["id"]), fingerprint=str(row["fingerprint"]),
                series_id=series_id, direction=str(row["direction"]),
                event_type="RESOLVED", severity=str(row["severity"] or "none"),
                status="RESOLVED", title=str(row["title"] or ""),
                detail=raw_detail if isinstance(raw_detail, (dict, str)) else {},
            )
        return len(rows)

    def open_or_touch(
        self,
        series_id: str,
        direction: str,
        severity: str,
        title: str,
        detail: dict[str, Any] | None = None,
    ) -> str:
        with _managed_connection(self._connect) as conn:
            result = self._open_or_touch_on_connection(conn, series_id, direction, severity, title, detail)
            conn.commit()
            return result

    def resolve_if_open(
        self,
        series_id: str,
        direction: str | None = None,
        *,
        detail: dict[str, Any] | None = None,
        rule: str | None = None,
        alert_id: int | None = None,
    ) -> int:
        """Resolve selected OPEN alerts, optionally scoped to rule or alert id."""
        with _managed_connection(self._connect) as conn:
            count = self._resolve_on_connection(
                conn, series_id, direction, detail=detail, rule=rule, alert_id=alert_id
            )
            conn.commit()
            return count

    def apply_ops_actions_with_state(
        self,
        actions: list[dict[str, Any]],
        state_updates: dict[str, dict[str, Any]],
        *,
        core_cfg: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        """Commit alert transitions and state atomically, then notify externally."""
        counts = {"opened": 0, "updated": 0, "resolved": 0}
        notifications: list[dict[str, Any]] = []
        with _managed_connection(self._connect) as conn:
            supported_actions = {"open", "open_or_touch", "touch", "resolve"}
            for action in actions:
                if not isinstance(action, dict):
                    raise ValueError("Core alert action must be an object")
                action_name = str(action.get("action") or "").strip().lower()
                if action_name not in supported_actions:
                    raise ValueError(f"Unsupported Core alert action: {action_name or '<missing>'}")
                series_id = str(action.get("series_id") or "")
                direction = str(action.get("direction") or "")
                if not series_id or not direction:
                    continue
                if action_name == "resolve":
                    detail = action.get("detail") if isinstance(action.get("detail"), dict) else None
                    counts["resolved"] += self._resolve_on_connection(
                        conn,
                        series_id,
                        direction,
                        detail=detail,
                        rule=str(detail.get("rule") or "").strip() or None if detail else None,
                    )
                elif action_name in ("open", "open_or_touch", "touch"):
                    result = self._open_or_touch_on_connection(
                        conn,
                        series_id,
                        direction,
                        str(action.get("severity") or "warning"),
                        str(action.get("title") or f"{series_id} {direction}"),
                        action.get("detail") if isinstance(action.get("detail"), dict) else {},
                    )
                    counts["opened" if result == "opened" else "updated"] += 1
                    if core_cfg is not None:
                        notifications.append({
                            "event": result,
                            "series_id": series_id,
                            "direction": direction,
                            "severity": str(action.get("severity") or "warning"),
                            "title": str(action.get("title") or ""),
                            "detail": action.get("detail") if isinstance(action.get("detail"), dict) else None,
                        })

            for series_id, state in state_updates.items():
                conn.execute(
                    """
                    INSERT INTO ops_series_state (series_id, state_json)
                    VALUES (?, ?)
                    ON CONFLICT(series_id) DO UPDATE SET
                        state_json = excluded.state_json,
                        updated_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    """,
                    (str(series_id), json.dumps(state, ensure_ascii=False, allow_nan=False)),
                )
            conn.commit()

        # Notify module retired — alert rows are persisted only.
        return counts

    def load_ops_states(self) -> dict[str, dict[str, Any]]:
        """Load persistent monitor state; a corrupt row does not block other series."""
        with _managed_connection(self._connect) as conn:
            rows = conn.execute("SELECT series_id, state_json FROM ops_series_state").fetchall()
        states: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                payload = json.loads(row["state_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict):
                states[str(row["series_id"])] = payload
        return states

    def load_engine_state(self, engine_name: str) -> dict[str, Any]:
        """Load persisted state for a stateful detector/gate."""
        with _managed_connection(self._connect) as conn:
            row = conn.execute(
                "SELECT state_json FROM core_engine_state WHERE engine_name = ?",
                (str(engine_name),),
            ).fetchone()
        if row is None:
            return {}
        try:
            state = json.loads(row["state_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Core engine state checkpoint is invalid for {engine_name!r}"
            ) from exc
        if not isinstance(state, dict):
            raise RuntimeError(
                f"Core engine state checkpoint for {engine_name!r} must be a JSON object"
            )
        return state

    def save_engine_state(self, engine_name: str, state: dict[str, Any]) -> None:
        """Durably upsert one JSON-safe detector/gate checkpoint."""
        self.save_engine_states({str(engine_name): state})

    def save_engine_states(self, states: dict[str, dict[str, Any]]) -> None:
        """Atomically checkpoint several engines in one SQLite transaction."""
        rows = [
            (
                str(name),
                json.dumps(state or {}, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
            )
            for name, state in (states or {}).items()
        ]
        if not rows:
            return
        with _managed_connection(self._connect) as conn:
            conn.executemany(
                """
                INSERT INTO core_engine_state (engine_name, state_json)
                VALUES (?, ?)
                ON CONFLICT(engine_name) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                """,
                rows,
            )
            conn.commit()

    def get_engine_states(self) -> list[dict[str, Any]]:
        with _managed_connection(self._connect) as conn:
            rows = conn.execute(
                "SELECT engine_name, state_json, updated_at_utc FROM core_engine_state ORDER BY engine_name"
            ).fetchall()
        result = []
        for row in rows:
            try:
                state = json.loads(row["state_json"])
            except (TypeError, json.JSONDecodeError):
                state = {}
            result.append({
                "engine_name": str(row["engine_name"]),
                "state": state if isinstance(state, dict) else {},
                "updated_at_utc": str(row["updated_at_utc"] or ""),
            })
        return result

    def get_ops_states(self) -> list[dict[str, Any]]:
        with _managed_connection(self._connect) as conn:
            rows = conn.execute(
                "SELECT series_id, state_json, updated_at_utc FROM ops_series_state ORDER BY series_id"
            ).fetchall()
        out = []
        for row in rows:
            try:
                state = json.loads(row["state_json"])
            except (TypeError, json.JSONDecodeError):
                state = {}
            out.append({
                "series_id": str(row["series_id"]),
                "state": state if isinstance(state, dict) else {},
                "updated_at_utc": str(row["updated_at_utc"] or ""),
            })
        return out

    def iter_open_alerts(self, batch_size: int = 1000):
        """Yield every OPEN alert in bounded memory for durable report exports."""
        batch_size = max(1, min(int(batch_size), 10000))
        with _managed_connection(self._connect) as conn:
            cursor = conn.execute(
                "SELECT * FROM alerts WHERE status = 'OPEN' AND upper(series_id) NOT LIKE '%WAF_POLICY%' ORDER BY id ASC"
            )
            while True:
                rows = cursor.fetchmany(batch_size)
                if not rows:
                    break
                for row in rows:
                    yield dict(row)

    def alert_counts(self) -> dict[str, int]:
        """Aggregate exact open-alert counts without materializing alert detail JSON."""
        counts = {"open": 0, "critical": 0, "warning": 0, "critical_signals": 0}
        signal_directions = {"SPIKE_UP", "SPIKE_DOWN", "MISSING"}
        with _managed_connection(self._connect) as conn:
            rows = conn.execute(
                """
                SELECT severity, direction, COUNT(*) AS count
                FROM alerts
                WHERE status = 'OPEN'
                  AND upper(series_id) NOT LIKE '%WAF_POLICY%'
                GROUP BY severity, direction
                """
            ).fetchall()
        for row in rows:
            severity = str(row["severity"] or "").lower()
            direction = str(row["direction"] or "").upper()
            count = int(row["count"] or 0)
            counts["open"] += count
            if severity in ("critical", "warning"):
                counts[severity] += count
            if severity == "critical" or direction in signal_directions:
                counts["critical_signals"] += count
        return counts

    def alert_history(self, limit: int = 100, *, series_id: str | None = None) -> list[dict[str, Any]]:
        with _managed_connection(self._connect) as conn:
            if series_id:
                rows = conn.execute(
                    "SELECT * FROM alert_history WHERE series_id = ? ORDER BY id DESC LIMIT ?",
                    (series_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM alert_history ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [dict(row) for row in rows]

    def open_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        with _managed_connection(self._connect) as conn:
            rows = conn.execute(
                "SELECT * FROM alerts WHERE status = 'OPEN' ORDER BY last_seen_utc DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]



class CoreStateStore:
    """Minimal durable Core operational state; no Alert lifecycle tables are created."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._wal_initialized = False
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            _enable_wal_once(conn, self)
            conn.execute("PRAGMA busy_timeout=30000;")
        except Exception:
            conn.close()
            raise
        return conn

    def _init(self) -> None:
        # These two ledgers are the only tables the canonical Core runtime owns.
        # Existing alerts/alert_history/ops tables in old deployments are untouched.
        with _managed_connection(self._connect) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS core_processing_failures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bus_table TEXT NOT NULL,
                    bus_id INTEGER NOT NULL,
                    series_id TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'RETRYING',
                    first_seen_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    last_seen_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    recovered_at_utc TEXT,
                    last_error TEXT NOT NULL,
                    UNIQUE(bus_table, bus_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_processing_failures_status_time "
                "ON core_processing_failures(status, last_seen_utc DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS core_engine_state (
                    engine_name TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.commit()

    def record_processing_failure(
        self,
        bus_table: str,
        bus_id: int,
        series_id: str,
        error: str,
        *,
        max_attempts: int = 5,
    ) -> dict[str, Any]:
        """Durably count failures and quarantine a repeatedly failing Bus row."""
        max_attempts = max(1, min(int(max_attempts), 100))
        safe_error = str(error or "unknown processing error")[:4000]
        table_name = str(bus_table)
        point_id = int(bus_id)
        with _managed_connection(self._connect) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT attempts FROM core_processing_failures WHERE bus_table = ? AND bus_id = ?",
                (table_name, point_id),
            ).fetchone()
            attempts = (int(row["attempts"]) if row else 0) + 1
            quarantined = attempts >= max_attempts
            status = "QUARANTINED" if quarantined else "RETRYING"
            conn.execute(
                """
                INSERT INTO core_processing_failures (
                    bus_table, bus_id, series_id, attempts, status, last_error,
                    first_seen_utc, last_seen_utc, recovered_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?,
                    strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                    strftime('%Y-%m-%dT%H:%M:%SZ','now'), NULL)
                ON CONFLICT(bus_table, bus_id) DO UPDATE SET
                    series_id = excluded.series_id,
                    attempts = excluded.attempts,
                    status = excluded.status,
                    last_error = excluded.last_error,
                    last_seen_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                    recovered_at_utc = NULL
                """,
                (table_name, point_id, str(series_id), attempts, status, safe_error),
            )
            conn.commit()
        return {
            "attempts": attempts,
            "max_attempts": max_attempts,
            "quarantined": quarantined,
            "status": status,
        }

    def mark_processing_recovered(self, items: list[tuple[str, int]]) -> int:
        """Mark retried points recovered after successful processing."""
        changed = 0
        if not items:
            return changed
        with _managed_connection(self._connect) as conn:
            for table, bus_id in items:
                cursor = conn.execute(
                    """
                    UPDATE core_processing_failures
                    SET status = 'RECOVERED',
                        recovered_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    WHERE bus_table = ? AND bus_id = ? AND status = 'RETRYING'
                    """,
                    (str(table), int(bus_id)),
                )
                changed += max(0, int(cursor.rowcount or 0))
            conn.commit()
        return changed

    def processing_failures(
        self,
        limit: int = 100,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List retrying, recovered and quarantined Bus points."""
        limit = max(1, min(int(limit), 10000))
        with _managed_connection(self._connect) as conn:
            if status:
                rows = conn.execute(
                    """SELECT * FROM core_processing_failures
                       WHERE status = ? ORDER BY last_seen_utc DESC, id DESC LIMIT ?""",
                    (str(status).upper(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM core_processing_failures
                       ORDER BY last_seen_utc DESC, id DESC LIMIT ?""",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def load_engine_state(self, engine_name: str) -> dict[str, Any]:
        """Load a persisted canonical per-series state checkpoint."""
        with _managed_connection(self._connect) as conn:
            row = conn.execute(
                "SELECT state_json FROM core_engine_state WHERE engine_name = ?",
                (str(engine_name),),
            ).fetchone()
        if row is None:
            return {}
        try:
            state = json.loads(row["state_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Core engine state {engine_name!r} contains invalid JSON"
            ) from exc
        if not isinstance(state, dict):
            raise RuntimeError(
                f"Core engine state {engine_name!r} must contain a JSON object, "
                f"got {type(state).__name__}"
            )
        return state

    def save_engine_states(self, states: dict[str, dict[str, Any]]) -> None:
        """Atomically checkpoint canonical state before the Bus ACK."""
        rows = [
            (
                str(name),
                json.dumps(state or {}, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
            )
            for name, state in (states or {}).items()
        ]
        if not rows:
            return
        with _managed_connection(self._connect) as conn:
            conn.executemany(
                """
                INSERT INTO core_engine_state (engine_name, state_json)
                VALUES (?, ?)
                ON CONFLICT(engine_name) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                """,
                rows,
            )
            conn.commit()


class EvaluationStore:
    """Canonical rule Evaluation rows (C2.2.1 / C2.2.2 / C3.1.x).

    Destination: same SQLite file as detections (default data/core/detections.sqlite).
    alerts.sqlite is never written by this store.

    Logical unique key: (series_id, source_timestamp_ms, rule_id, rule_version)
    INSERT is idempotent — duplicates do not create a new row.
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._wal_initialized = False
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            _enable_wal_once(conn, self)
        except Exception:
            conn.close()
            raise
        return conn

    def _init(self) -> None:
        # Back up the existing database before adding provenance columns.
        if self.db_path.is_file():
            probe = sqlite3.connect(str(self.db_path), timeout=30)
            try:
                exists = probe.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='evaluations'"
                ).fetchone() is not None
                columns = {str(row[1]) for row in probe.execute("PRAGMA table_info(evaluations)").fetchall()} if exists else set()
            finally:
                probe.close()
            required = {"bus_table", "query_identity", "query_hash", "grid_status"}
            if exists and not required.issubset(columns):
                backup = backup_sqlite_file(self.db_path, reason="evaluation_provenance_migration")
                if backup is None:
                    raise RuntimeError("Evaluation provenance migration backup could not be created")
        with _managed_connection(self._connect) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS evaluations (
                    evaluation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    series_id TEXT NOT NULL,
                    source_timestamp_ms INTEGER NOT NULL,
                    collected_at_utc TEXT,
                    rule_id TEXT NOT NULL,
                    family TEXT,
                    rule_version INTEGER NOT NULL,
                    result TEXT NOT NULL,
                    actual_value REAL,
                    previous_value REAL,
                    baseline_id TEXT,
                    threshold_json TEXT,
                    reason_code TEXT,
                    reason_text TEXT,
                    config_revision TEXT,
                    evaluated_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    point_id INTEGER,
                    detail_json TEXT,
                    bus_table TEXT,
                    query_identity TEXT,
                    query_hash TEXT,
                    grid_status TEXT,
                    UNIQUE(series_id, source_timestamp_ms, rule_id, rule_version)
                )
                """
            )
            # Forward-only migration: preserve every historical Evaluation row.
            existing_columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(evaluations)").fetchall()
            }
            for column, declaration in (
                ("bus_table", "TEXT"),
                ("query_identity", "TEXT"),
                ("query_hash", "TEXT"),
                ("grid_status", "TEXT"),
            ):
                if column not in existing_columns:
                    conn.execute(f"ALTER TABLE evaluations ADD COLUMN {column} {declaration}")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_series_ts "
                "ON evaluations(series_id, source_timestamp_ms)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_rule "
                "ON evaluations(rule_id, result)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_bus_point "
                "ON evaluations(bus_table, point_id)"
            )
            conn.commit()

    def save(self, row: dict[str, Any]) -> bool:
        """Insert one evaluation. Returns True if inserted, False if duplicate key."""
        series_id = str(row.get("series_id") or "").strip()
        if not series_id:
            raise ValueError("series_id is required for an Evaluation")
        ts = _strict_sqlite_integer(row["source_timestamp_ms"], "source_timestamp_ms", minimum=1)
        rule_id = str(row.get("rule_id") or "").strip()
        if not rule_id:
            raise ValueError("rule_id is required for an Evaluation")
        rule_version = _strict_sqlite_integer(row.get("rule_version") or 1, "rule_version", minimum=1)
        actual_value = _finite_sqlite_number(row.get("actual_value"), "actual_value")
        previous_value = _finite_sqlite_number(row.get("previous_value"), "previous_value")
        result = str(row["result"]).upper()
        if result not in {"MATCH", "NO_MATCH", "SKIPPED", "ERROR"}:
            raise ValueError(f"invalid evaluation result: {result}")
        if result == "SKIPPED" and not (row.get("reason_code") or row.get("reason_text")):
            raise ValueError("SKIPPED evaluation requires reason_code or reason_text")

        threshold = row.get("threshold") if row.get("threshold") is not None else row.get("effective_params")
        detail = row.get("detail")
        threshold_json = json.dumps(threshold, ensure_ascii=False, allow_nan=False) if threshold is not None else None
        detail_json = json.dumps(detail, ensure_ascii=False, allow_nan=False) if detail is not None else None
        point_id_raw = row.get("point_id") if row.get("point_id") is not None else row.get("bus_id")
        point_id = (
            _strict_sqlite_integer(point_id_raw, "point_id", minimum=1)
            if point_id_raw is not None else None
        )
        with _managed_connection(self._connect) as conn:
            cursor = conn.execute(
                """
                INSERT INTO evaluations (
                    series_id, source_timestamp_ms, collected_at_utc,
                    rule_id, family, rule_version, result,
                    actual_value, previous_value, baseline_id,
                    threshold_json, reason_code, reason_text,
                    config_revision, point_id, detail_json,
                    bus_table, query_identity, query_hash, grid_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_id, source_timestamp_ms, rule_id, rule_version) DO NOTHING
                """,
                (
                    series_id,
                    ts,
                    row.get("collected_at_utc"),
                    rule_id,
                    row.get("family"),
                    rule_version,
                    result,
                    actual_value,
                    previous_value,
                    row.get("baseline_id"),
                    threshold_json,
                    row.get("reason_code") or row.get("reason"),
                    row.get("reason_text") or row.get("reason"),
                    row.get("config_revision"),
                    point_id,
                    detail_json,
                    row.get("bus_table"),
                    row.get("query_identity"),
                    row.get("query_hash"),
                    row.get("grid_status"),
                ),
            )
            if cursor.rowcount == 0:
                return False
            conn.commit()
            return True

    def save_many(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        """C3.1.2: all evaluations for one point in a single transaction.

        On mid-batch failure the transaction rolls back — no partial write.
        Returns inserted/duplicates counts for the committed batch.
        """
        if not rows:
            return {"inserted": 0, "duplicates": 0}

        inserted = 0
        duplicates = 0
        with _managed_connection(self._connect) as conn:
            try:
                for row in rows:
                    series_id = str(row.get("series_id") or "").strip()
                    if not series_id:
                        raise ValueError("series_id is required for an Evaluation")
                    ts = _strict_sqlite_integer(row["source_timestamp_ms"], "source_timestamp_ms", minimum=1)
                    rule_id = str(row.get("rule_id") or "").strip()
                    if not rule_id:
                        raise ValueError("rule_id is required for an Evaluation")
                    rule_version = _strict_sqlite_integer(row.get("rule_version") or 1, "rule_version", minimum=1)
                    actual_value = _finite_sqlite_number(row.get("actual_value"), "actual_value")
                    previous_value = _finite_sqlite_number(row.get("previous_value"), "previous_value")
                    result = str(row["result"]).upper()
                    if result not in {"MATCH", "NO_MATCH", "SKIPPED", "ERROR"}:
                        raise ValueError(f"invalid evaluation result: {result}")
                    if result == "SKIPPED" and not (row.get("reason_code") or row.get("reason_text") or row.get("reason")):
                        raise ValueError("SKIPPED evaluation requires reason")
                    threshold = row.get("threshold") if row.get("threshold") is not None else row.get("effective_params")
                    detail = row.get("detail")
                    threshold_json = json.dumps(threshold, ensure_ascii=False, allow_nan=False) if threshold is not None else None
                    detail_json = json.dumps(detail, ensure_ascii=False, allow_nan=False) if detail is not None else None
                    point_id_raw = row.get("point_id") if row.get("point_id") is not None else row.get("bus_id")
                    point_id = (
                        _strict_sqlite_integer(point_id_raw, "point_id", minimum=1)
                        if point_id_raw is not None else None
                    )
                    cursor = conn.execute(
                        """
                        INSERT INTO evaluations (
                            series_id, source_timestamp_ms, collected_at_utc,
                            rule_id, family, rule_version, result,
                            actual_value, previous_value, baseline_id,
                            threshold_json, reason_code, reason_text,
                            config_revision, point_id, detail_json,
                            bus_table, query_identity, query_hash, grid_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(series_id, source_timestamp_ms, rule_id, rule_version) DO NOTHING
                        """,
                        (
                            series_id, ts, row.get("collected_at_utc"),
                            rule_id, row.get("family"), rule_version, result,
                            actual_value, previous_value,
                            row.get("baseline_id"),
                            threshold_json,
                            row.get("reason_code") or row.get("reason"),
                            row.get("reason_text") or row.get("reason"),
                            row.get("config_revision"),
                            point_id,
                            detail_json,
                            row.get("bus_table"),
                            row.get("query_identity"),
                            row.get("query_hash"),
                            row.get("grid_status"),
                        ),
                    )
                    if cursor.rowcount == 0:
                        duplicates += 1
                    else:
                        inserted += 1
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return {"inserted": inserted, "duplicates": duplicates}

    def count(self) -> int:
        with _managed_connection(self._connect) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0])

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with _managed_connection(self._connect) as conn:
            rows = conn.execute(
                """
                SELECT * FROM evaluations
                ORDER BY evaluation_id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]
