"""Shadow detection store (Phase 11).

Writes detector decisions to a separate SQLite DB so regression / what-if
runs never touch live alerts or live detections.

Config: core.json → shadow_store
  enabled, path, retention_days
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class ShadowStore:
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
                CREATE TABLE IF NOT EXISTS shadow_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    series_id TEXT NOT NULL,
                    timestamp_ms INTEGER,
                    direction TEXT,
                    severity TEXT,
                    rule TEXT,
                    title TEXT,
                    detail_json TEXT,
                    created_at_utc TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_shadow_run ON shadow_decisions(run_id, series_id)"
            )
            conn.commit()

    def record_many(self, run_id: str, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO shadow_decisions (
                        run_id, series_id, timestamp_ms, direction, severity, rule, title, detail_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        str(r.get("series_id") or ""),
                        r.get("timestamp_ms"),
                        r.get("direction"),
                        r.get("severity"),
                        r.get("rule"),
                        r.get("title"),
                        json.dumps(r.get("detail") or {}, ensure_ascii=False) if isinstance(r.get("detail"), dict) else r.get("detail"),
                    ),
                )
            conn.commit()
        return len(rows)

    def counts_by_run(self, run_id: str) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT severity, COUNT(*) AS n
                FROM shadow_decisions
                WHERE run_id = ?
                GROUP BY severity
                """,
                (run_id,),
            ).fetchall()
            return {str(r["severity"] or "none"): int(r["n"]) for r in rows}


def shadow_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("shadow_store") if isinstance(cfg.get("shadow_store"), dict) else {}
    return {
        "enabled": bool(root.get("enabled", True)),
        "path": str(root.get("path") or "data/core/shadow_decisions.sqlite"),
        "retention_days": int(root.get("retention_days") or 30),
    }
