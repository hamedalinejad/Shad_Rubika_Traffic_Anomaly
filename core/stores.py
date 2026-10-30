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
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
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
                        json.dumps(row.get("detail") or {}, ensure_ascii=False),
                    ),
                )
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM detections ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]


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
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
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
                CREATE TABLE IF NOT EXISTS ops_series_state (
                    series_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.commit()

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
        *,
        core_cfg: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        """Commit alert transitions and state atomically, then notify externally."""
        counts = {"opened": 0, "updated": 0, "resolved": 0}
        notifications: list[dict[str, Any]] = []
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
                elif action.get("action") in ("open", "open_or_touch", "touch"):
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

        # Never hold a SQLite transaction open during network I/O.
        if core_cfg is not None and notifications:
            try:
                from core.notify import notify_alert_event
                for event in notifications:
                    try:
                        notify_alert_event(core_cfg, **event)
                    except Exception:
                        continue
            except Exception:
                pass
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

    def alert_history(self, limit: int = 100, *, series_id: str | None = None) -> list[dict[str, Any]]:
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
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alerts WHERE status = 'OPEN' ORDER BY last_seen_utc DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]
