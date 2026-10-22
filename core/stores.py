"""Durable detections, managed alerts, alert transitions and operational monitor state."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class DetectionStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._latest_timestamp_cache: dict[str, int | None] = {}
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            # journal_mode is persistent per database: configure it during init,
            # not on every hot-path connection open.
            conn.execute("PRAGMA journal_mode=WAL;")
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
        with self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO detections (
                        bus_id, series_id, timestamp_ms, value,
                        weekday_index, slot_index, label, severity,
                        agree, baseline_status, detail_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row.get("bus_id"),
                        row["series_id"],
                        row["timestamp_ms"],
                        row["value"],
                        row.get("weekday_index"),
                        row.get("slot_index"),
                        row["label"],
                        row["severity"],
                        row.get("agree", 0),
                        row.get("baseline_status"),
                        json.dumps(row.get("detail") or {}, ensure_ascii=False, allow_nan=False),
                    ),
                )
                conn.commit()
                series_id = str(row["series_id"])
                timestamp_ms = int(row["timestamp_ms"])
                cached = self._latest_timestamp_cache.get(series_id)
                if cached is None or timestamp_ms > cached:
                    self._latest_timestamp_cache[series_id] = timestamp_ms
                return True
            except sqlite3.IntegrityError as exc:
                # Only the declared idempotency key is a harmless duplicate.
                # Do not mask NOT NULL, CHECK, or other integrity violations.
                if (
                    "UNIQUE constraint failed: detections.series_id, detections.timestamp_ms"
                    in str(exc)
                ):
                    return False
                raise

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 10000))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detections ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_timestamp(self, series_id: str) -> int | None:
        """Return the latest timestamp, cached per series after the first indexed query."""
        sid = str(series_id)
        if sid in self._latest_timestamp_cache:
            return self._latest_timestamp_cache[sid]
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(timestamp_ms) AS timestamp_ms FROM detections WHERE series_id = ?",
                (sid,),
            ).fetchone()
        latest = int(row["timestamp_ms"]) if row and row["timestamp_ms"] is not None else None
        self._latest_timestamp_cache[sid] = latest
        return latest


class AlertStore:
    """Managed alerts with durable per-series state and a transition audit trail."""

    _SEVERITY_RANK = {"none": 0, "info": 1, "warning": 2, "critical": 3}

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA synchronous=FULL;")
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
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
                "CREATE INDEX IF NOT EXISTS idx_alerts_open_recent "
                "ON alerts(status, last_seen_utc DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_status_severity "
                "ON alerts(status, severity)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_status_severity_direction "
                "ON alerts(status, severity, direction)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_series_status "
                "ON alerts(series_id, status, direction)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_history_series_id "
                "ON alert_history(series_id, id DESC)"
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
        """Durably count retries and quarantine a repeatedly failing bus row."""
        max_attempts = max(1, int(max_attempts))
        safe_error = str(error or "unknown processing error")[:4000]
        with self._connect() as conn:
            row = conn.execute(
                "SELECT attempts FROM core_processing_failures WHERE bus_table = ? AND bus_id = ?",
                (str(bus_table), int(bus_id)),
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
                (str(bus_table), int(bus_id), str(series_id), attempts, status, safe_error),
            )
            conn.commit()
        return {"attempts": attempts, "max_attempts": max_attempts, "quarantined": quarantined, "status": status}

    def mark_processing_recovered(self, items: list[tuple[str, int]]) -> int:
        """Mark prior retry records recovered in one write, preserving the audit row."""
        if not items:
            return 0
        rows = [(str(table), int(bus_id)) for table, bus_id in items]
        changed = 0
        with self._connect() as conn:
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

    def processing_failures(self, limit: int = 100, *, status: str | None = None) -> list[dict[str, Any]]:
        """Return newest retry/quarantine history for CLI, API, and operations tooling."""
        limit = max(1, min(int(limit), 10000))
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM core_processing_failures WHERE status = ? ORDER BY last_seen_utc DESC LIMIT ?",
                    (str(status).upper(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM core_processing_failures ORDER BY last_seen_utc DESC LIMIT ?",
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
        fp = f"{series_id}:{direction}"
        detail_json = json.dumps(detail or {}, ensure_ascii=False, allow_nan=False)
        row = conn.execute(
            """
            SELECT id, severity, title, detail_json FROM alerts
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
    ) -> int:
        if direction:
            rows = conn.execute(
                "SELECT id, fingerprint, direction, severity, title, detail_json FROM alerts "
                "WHERE series_id = ? AND direction = ? AND status = 'OPEN'",
                (series_id, direction),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, fingerprint, direction, severity, title, detail_json FROM alerts "
                "WHERE series_id = ? AND status = 'OPEN'",
                (series_id,),
            ).fetchall()
        if not rows:
            return 0
        conn.execute(
            """
            UPDATE alerts
            SET status = 'RESOLVED',
                resolved_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
            WHERE series_id = ? AND status = 'OPEN'
            """ + (" AND direction = ?" if direction else ""),
            (series_id, direction) if direction else (series_id,),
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
        with self._connect() as conn:
            result = self._open_or_touch_on_connection(conn, series_id, direction, severity, title, detail)
            conn.commit()
            return result

    def resolve_if_open(
        self,
        series_id: str,
        direction: str | None = None,
        *,
        detail: dict[str, Any] | None = None,
    ) -> int:
        """Resolve OPEN alerts for a series/direction and log the transition."""
        with self._connect() as conn:
            count = self._resolve_on_connection(conn, series_id, direction, detail=detail)
            conn.commit()
            return count

    def apply_ops_actions_with_state(
        self,
        actions: list[dict[str, Any]],
        state_updates: dict[str, dict[str, Any]],
    ) -> dict[str, int]:
        """Commit operational alert transitions and monitor state atomically."""
        counts = {"opened": 0, "updated": 0, "resolved": 0}
        with self._connect() as conn:
            for action in actions:
                series_id = str(action.get("series_id") or "")
                direction = str(action.get("direction") or "")
                if not series_id or not direction:
                    continue
                if action.get("action") == "resolve":
                    counts["resolved"] += self._resolve_on_connection(
                        conn, series_id, direction, detail=action.get("detail")
                    )
                elif action.get("action") == "open":
                    result = self._open_or_touch_on_connection(
                        conn,
                        series_id,
                        direction,
                        str(action.get("severity") or "warning"),
                        str(action.get("title") or f"{series_id} {direction}"),
                        action.get("detail") if isinstance(action.get("detail"), dict) else {},
                    )
                    counts["opened" if result == "opened" else "updated"] += 1

            conn.executemany(
                """
                INSERT INTO ops_series_state (series_id, state_json)
                VALUES (?, ?)
                ON CONFLICT(series_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                """,
                (
                    (str(series_id), json.dumps(state, ensure_ascii=False, allow_nan=False))
                    for series_id, state in state_updates.items()
                ),
            )
            conn.commit()
        return counts

    def load_ops_states(self) -> dict[str, dict[str, Any]]:
        """Load persistent monitor state; a corrupt row does not block other series."""
        with self._connect() as conn:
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

    def get_ops_states(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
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
        with self._connect() as conn:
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
        """Aggregate open-alert counts without materializing alert detail JSON."""
        counts = {"open": 0, "critical": 0, "warning": 0, "critical_signals": 0}
        signal_directions = {"SPIKE_UP", "SPIKE_DOWN", "MISSING"}
        with self._connect() as conn:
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
        limit = max(1, min(int(limit), 10000))
        with self._connect() as conn:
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
        limit = max(1, min(int(limit), 10000))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alerts WHERE status = 'OPEN' AND upper(series_id) NOT LIKE '%WAF_POLICY%' ORDER BY last_seen_utc DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]
