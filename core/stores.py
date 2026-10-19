
"""Durable detections + managed alerts (SQLite, separate from Collector)."""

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
                """
                SELECT * FROM detections ORDER BY id DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]


class AlertStore:
    """
    Simple managed alerts:
      OPEN -> (same fingerprint updates last_seen)
      resolve when NORMAL seen for same fingerprint after open
    fingerprint = series_id + direction (HIGH/LOW)
    """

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
            # Allow multiple historical resolved; only one OPEN per fingerprint
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alert_fp_status "
                "ON alerts(fingerprint, status)"
            )
            conn.commit()

    def open_or_touch(
        self,
        series_id: str,
        direction: str,
        severity: str,
        title: str,
        detail: dict[str, Any] | None = None,
    ) -> str:
        fp = f"{series_id}:{direction}"
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id FROM alerts
                WHERE fingerprint = ? AND status = 'OPEN'
                """,
                (fp,),
            ).fetchone()
            if row:
                conn.execute(
                    """
                    UPDATE alerts
                    SET last_seen_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                        severity = ?,
                        detail_json = ?
                    WHERE id = ?
                    """,
                    (
                        severity,
                        json.dumps(detail or {}, ensure_ascii=False),
                        int(row["id"]),
                    ),
                )
                conn.commit()
                return "updated"
            conn.execute(
                """
                INSERT INTO alerts (
                    fingerprint, series_id, direction, severity, status,
                    title, detail_json
                ) VALUES (?, ?, ?, ?, 'OPEN', ?, ?)
                """,
                (
                    fp,
                    series_id,
                    direction,
                    severity,
                    title,
                    json.dumps(detail or {}, ensure_ascii=False),
                ),
            )
            conn.commit()
            return "opened"

    def resolve_if_open(self, series_id: str, direction: str | None = None) -> int:
        """Resolve OPEN alerts for series (optional direction filter)."""
        with self._connect() as conn:
            if direction:
                cur = conn.execute(
                    """
                    UPDATE alerts
                    SET status = 'RESOLVED',
                        resolved_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    WHERE series_id = ? AND direction = ? AND status = 'OPEN'
                    """,
                    (series_id, direction),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE alerts
                    SET status = 'RESOLVED',
                        resolved_at_utc = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                    WHERE series_id = ? AND status = 'OPEN'
                    """,
                    (series_id,),
                )
            conn.commit()
            return int(cur.rowcount or 0)

    def open_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM alerts WHERE status = 'OPEN'
                ORDER BY last_seen_utc DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]
