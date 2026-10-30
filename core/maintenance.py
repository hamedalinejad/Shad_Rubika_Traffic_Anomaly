"""Retention / cleanup jobs for Core operational stores (Phase 14+).

Config: core.json → maintenance
  enabled
  notify_log_keep_days (0 = keep forever)
  feedback_keep_days (0 = keep forever)
  shadow_keep_days (0 = keep forever)
  detections_keep_days (0 = keep forever)

CLI: python run_core.py maintenance [--dry-run]
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.config import load_core_config, resolve_path


def _m_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get("maintenance") if isinstance(cfg.get("maintenance"), dict) else {}
    def integer_setting(name: str, default: int, minimum: int = 0) -> int:
        raw = root.get(name, default)
        if raw is None:
            raw = default
        try:
            return max(minimum, int(raw))
        except (TypeError, ValueError, OverflowError):
            return max(minimum, default)

    return {
        "enabled": bool(root.get("enabled", True)),
        "auto_run": bool(root.get("auto_run", False)),
        "interval_hours": integer_setting("interval_hours", 24, minimum=1),
        "state_path": str(root.get("state_path") or "data/core/maintenance_state.json"),
        "notify_log_keep_days": integer_setting("notify_log_keep_days", 30),
        "feedback_keep_days": integer_setting("feedback_keep_days", 0),
        "shadow_keep_days": integer_setting("shadow_keep_days", 30),
        "detections_keep_days": integer_setting("detections_keep_days", 0),
    }


def maintenance_due(last_run_utc: str | None, now: datetime, interval_hours: int) -> bool:
    """Return whether the configured maintenance interval has elapsed."""
    if not last_run_utc:
        return True
    try:
        previous = datetime.fromisoformat(str(last_run_utc).replace("Z", "+00:00"))
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    return (now - previous.astimezone(timezone.utc)).total_seconds() >= max(1, int(interval_hours)) * 3600


def _purge_sqlite(
    path: Path,
    table: str,
    ts_col: str,
    older_than_utc: str,
    *,
    dry_run: bool,
) -> dict[str, Any]:
    if not path.is_file():
        return {"path": str(path), "exists": False, "deleted": 0}
    conn = sqlite3.connect(str(path), timeout=30)
    try:
        # table exists?
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not row:
            return {"path": str(path), "exists": True, "table": table, "deleted": 0, "note": "table_missing"}
        count = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {ts_col} < ?",
            (older_than_utc,),
        ).fetchone()[0]
        if not dry_run and count:
            conn.execute(f"DELETE FROM {table} WHERE {ts_col} < ?", (older_than_utc,))
            conn.commit()
        return {
            "path": str(path),
            "exists": True,
            "table": table,
            "deleted": int(count),
            "dry_run": dry_run,
            "cutoff_utc": older_than_utc,
        }
    finally:
        conn.close()


def run_maintenance(cfg: dict[str, Any] | None = None, *, dry_run: bool = True) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    mc = _m_cfg(cfg)
    if not mc["enabled"]:
        return {"ok": True, "skipped": "maintenance.enabled=false", "actions": []}

    now = datetime.now(timezone.utc)
    actions: list[dict[str, Any]] = []

    def cutoff(days: int) -> str:
        return (now - timedelta(days=max(1, days))).strftime("%Y-%m-%dT%H:%M:%SZ")

    # notify log
    notify = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    notify_path = resolve_path(str(notify.get("log_path") or "data/core/notify_log.sqlite"))
    if mc["notify_log_keep_days"] > 0:
        actions.append(
            _purge_sqlite(
                notify_path,
                "notify_log",
                "created_at_utc",
                cutoff(mc["notify_log_keep_days"]),
                dry_run=dry_run,
            )
        )

    # feedback
    fb = cfg.get("feedback") if isinstance(cfg.get("feedback"), dict) else {}
    fb_path = resolve_path(str(fb.get("store_path") or "data/core/alert_feedback.sqlite"))
    if mc["feedback_keep_days"] > 0:
        actions.append(
            _purge_sqlite(
                fb_path,
                "alert_feedback",
                "created_at_utc",
                cutoff(mc["feedback_keep_days"]),
                dry_run=dry_run,
            )
        )

    # shadow
    sh = cfg.get("shadow_store") if isinstance(cfg.get("shadow_store"), dict) else {}
    sh_path = resolve_path(str(sh.get("path") or "data/core/shadow_decisions.sqlite"))
    if mc["shadow_keep_days"] > 0:
        actions.append(
            _purge_sqlite(
                sh_path,
                "shadow_decisions",
                "created_at_utc",
                cutoff(mc["shadow_keep_days"]),
                dry_run=dry_run,
            )
        )

    # detections (optional)
    stores = cfg.get("stores") if isinstance(cfg.get("stores"), dict) else {}
    det_path = resolve_path(str(stores.get("detections_sqlite") or "data/core/detections.sqlite"))
    if mc["detections_keep_days"] > 0:
        actions.append(
            _purge_sqlite(
                det_path,
                "detections",
                "created_at_utc",
                cutoff(mc["detections_keep_days"]),
                dry_run=dry_run,
            )
        )

    return {
        "ok": True,
        "dry_run": dry_run,
        "params": mc,
        "actions": actions,
        "generated_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
