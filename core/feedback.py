"""Operator alert feedback (Phase 6).

Stores durable True Positive / False Positive / Expected / Unknown labels
against open or historical alerts so the system can measure precision and
later drive threshold suggestions.

Config: core.json → feedback
  enabled: bool
  store_path: sqlite path
  require_note_for_fp: bool
  labels: optional override list
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

VALID_LABELS = ("true_positive", "false_positive", "expected", "unknown")


class FeedbackStore:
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
        create_sql = """
            CREATE TABLE alert_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_id INTEGER,
                fingerprint TEXT,
                series_id TEXT NOT NULL,
                direction TEXT,
                severity TEXT,
                label TEXT NOT NULL,
                note TEXT,
                source TEXT DEFAULT 'cli',
                operator TEXT,
                alert_title TEXT,
                alert_detail_json TEXT,
                created_at_utc TEXT NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                idempotency_key TEXT
            )
        """
        columns = [
            "id", "alert_id", "fingerprint", "series_id", "direction", "severity",
            "label", "note", "source", "operator", "alert_title",
            "alert_detail_json", "created_at_utc", "idempotency_key",
        ]
        with self._connect() as conn:
            table = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='alert_feedback'"
            ).fetchone()
            if table is None:
                conn.execute(create_sql)
            else:
                existing = {
                    str(row["name"])
                    for row in conn.execute("PRAGMA table_info(alert_feedback)").fetchall()
                }
                definition = str(table["sql"] or "").lower().replace(" ", "").replace("\n", "")
                needs_rebuild = (
                    "idempotency_key" not in existing
                    or "unique(alert_id,label,created_at_utc)" in definition
                )
                if needs_rebuild:
                    conn.execute("DROP TABLE IF EXISTS alert_feedback_new")
                    conn.execute(create_sql.replace("CREATE TABLE alert_feedback", "CREATE TABLE alert_feedback_new", 1))
                    common = [name for name in columns if name in existing]
                    names = ", ".join(f'"{name}"' for name in common)
                    conn.execute(
                        f"INSERT INTO alert_feedback_new ({names}) SELECT {names} FROM alert_feedback"
                    )
                    conn.execute("DROP TABLE alert_feedback")
                    conn.execute("ALTER TABLE alert_feedback_new RENAME TO alert_feedback")

            # Feedback is an append-only operator audit log. Repeated labels at
            # different times are valid; only a supplied request key deduplicates
            # a retried POST safely.
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_fb_idempotency "
                "ON alert_feedback(idempotency_key) WHERE idempotency_key IS NOT NULL"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fb_series ON alert_feedback(series_id, created_at_utc)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fb_series_label ON alert_feedback(series_id, label)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fb_label ON alert_feedback(label, created_at_utc)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fb_fp ON alert_feedback(fingerprint)"
            )
            conn.commit()

    def record(
        self,
        *,
        series_id: str,
        label: str,
        direction: str | None = None,
        severity: str | None = None,
        alert_id: int | None = None,
        fingerprint: str | None = None,
        note: str | None = None,
        source: str = "cli",
        operator: str | None = None,
        alert_title: str | None = None,
        alert_detail: dict[str, Any] | str | None = None,
        idempotency_key: str | None = None,
    ) -> int:
        lab = str(label or "").strip().lower()
        if lab not in VALID_LABELS:
            raise ValueError(f"label must be one of {VALID_LABELS}, got {label!r}")
        if not series_id:
            raise ValueError("series_id required")
        detail_json = None
        if isinstance(alert_detail, dict):
            detail_json = json.dumps(alert_detail, ensure_ascii=False, allow_nan=False)
        elif isinstance(alert_detail, str):
            detail_json = alert_detail
        request_key = str(idempotency_key).strip() if idempotency_key is not None else ""
        request_key = request_key or None

        with self._connect() as conn:
            values = (
                alert_id,
                fingerprint,
                series_id,
                direction,
                severity,
                lab,
                note,
                source,
                operator,
                alert_title,
                detail_json,
                request_key,
            )
            sql = """
                INSERT {ignore} INTO alert_feedback (
                    alert_id, fingerprint, series_id, direction, severity,
                    label, note, source, operator, alert_title, alert_detail_json,
                    idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            cur = conn.execute(sql.format(ignore="OR IGNORE" if request_key else ""), values)
            if request_key and cur.rowcount == 0:
                existing = conn.execute(
                    "SELECT id FROM alert_feedback WHERE idempotency_key = ?",
                    (request_key,),
                ).fetchone()
                if existing is None:
                    raise RuntimeError("Feedback idempotency key conflicted but no record was found")
                conn.commit()
                return int(existing["id"])
            conn.commit()
            return int(cur.lastrowid)

    def counts_by_series_and_label(self) -> list[dict[str, Any]]:
        """Aggregate the complete append-only feedback ledger without a row cap."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT series_id, label, COUNT(*) AS n
                FROM alert_feedback
                GROUP BY series_id, label
                ORDER BY series_id, label
                """
            ).fetchall()
            return [
                {"series_id": str(row["series_id"] or ""), "label": str(row["label"] or ""), "n": int(row["n"])}
                for row in rows
            ]
    def list_recent(self, limit: int = 50, *, series_id: str | None = None, label: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM alert_feedback"
        clauses: list[str] = []
        args: list[Any] = []
        if series_id:
            clauses.append("series_id = ?")
            args.append(series_id)
        if label:
            clauses.append("label = ?")
            args.append(label.lower())
        if clauses:
            q += " WHERE " + " AND ".join(clauses)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(q, args).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            by_label = {
                str(r["label"]): int(r["n"])
                for r in conn.execute(
                    "SELECT label, COUNT(*) AS n FROM alert_feedback GROUP BY label"
                ).fetchall()
            }
            by_series = [
                {"series_id": r["series_id"], "label": r["label"], "n": int(r["n"])}
                for r in conn.execute(
                    """
                    SELECT series_id, label, COUNT(*) AS n
                    FROM alert_feedback
                    GROUP BY series_id, label
                    ORDER BY n DESC
                    LIMIT 40
                    """
                ).fetchall()
            ]
            total = int(conn.execute("SELECT COUNT(*) AS n FROM alert_feedback").fetchone()["n"])
            fp = by_label.get("false_positive", 0)
            tp = by_label.get("true_positive", 0)
            precision = (tp / (tp + fp)) if (tp + fp) > 0 else None
            return {
                "total": total,
                "by_label": by_label,
                "precision_tp_fp": precision,
                "top_series": by_series,
            }


def feedback_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("feedback") if isinstance(cfg.get("feedback"), dict) else {}
    return {
        "enabled": bool(root.get("enabled", True)),
        "store_path": str(root.get("store_path") or "data/core/alert_feedback.sqlite"),
        "require_note_for_fp": bool(root.get("require_note_for_fp", True)),
        "labels": list(root.get("labels") or list(VALID_LABELS)),
    }


def open_feedback_store(cfg: dict[str, Any]) -> FeedbackStore:
    from core.config import resolve_path

    fc = feedback_cfg(cfg)
    return FeedbackStore(resolve_path(fc["store_path"]))
