"""Core API domain services outside the HTTP server bootstrap.

A compatibility binding layer keeps existing server-level monkeypatches and
call signatures stable while the business logic is extracted into this module.
"""
from __future__ import annotations

from typing import Any

_NAMES = frozenset(["read_core_alert_history","post_core_feedback","list_core_feedback","feedback_stats_api","apply_tune_api","webhook_test_api","notify_log_api","resolve_core_alert_api","maintenance_api"])


def invoke(services: dict[str, Any], function_name: str, *args, **kwargs):
    if function_name not in _NAMES:
        raise ValueError(f"Unknown Core API service: {function_name}")
    globals().update({
        name: value
        for name, value in services.items()
        if not name.startswith("__") and name not in _NAMES
    })
    return globals()[function_name](*args, **kwargs)


def read_core_alert_history(limit: int) -> dict:
    """Read alert open/escalation/recovery transitions from the read-only dashboard."""
    _, db_path = core_store_paths()
    if not db_path.is_file():
        return {"history": [], "count": 0, "exists": False, "generated_at_utc": utc_now()}
    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alert_history'"
            ).fetchone()
            if not table:
                return {
                    "history": [], "count": 0, "exists": True,
                    "note": "Alert history will populate after the upgraded Core first records a transition.",
                    "generated_at_utc": utc_now(),
                }
            rows = connection.execute(
                "SELECT id, alert_id, fingerprint, series_id, direction, event_type, severity, "
                "status, title, detail_json, created_at_utc FROM alert_history "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read Core alert history: {exc}") from exc

    history = []
    for row in rows:
        detail = _parse_json_object(row["detail_json"])
        ts_ms = detail.get("timestamp_ms") or detail.get("last_timestamp_ms")
        iran_time = ""
        try:
            if ts_ms is not None:
                iran_time = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=IRAN).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OverflowError, OSError):
            iran_time = ""
        history.append({
            "id": int(row["id"]),
            "alert_id": row["alert_id"],
            "fingerprint": str(row["fingerprint"] or ""),
            "series_id": str(row["series_id"] or ""),
            "direction": str(row["direction"] or ""),
            "event_type": str(row["event_type"] or ""),
            "severity": str(row["severity"] or ""),
            "status": str(row["status"] or ""),
            "title": str(row["title"] or ""),
            "created_at_utc": str(row["created_at_utc"] or ""),
            "time_iran": iran_time,
            "detail": detail,
        })
    return {"history": history, "count": len(history), "exists": True, "generated_at_utc": utc_now()}

def post_core_feedback(payload: dict) -> dict:
    """Record operator feedback (TP/FP) via Core FeedbackStore."""
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback import VALID_LABELS, feedback_cfg, open_feedback_store
    except Exception as exc:
        raise DashboardError(f"Core feedback module unavailable: {type(exc).__name__}: {exc}") from exc

    cfg = load_core_config()
    fc = feedback_cfg(cfg)
    if not fc.get("enabled", True):
        raise DashboardError("Feedback is disabled in config/core.json")

    series_id = str(payload.get("series_id") or "").strip()
    label = str(payload.get("label") or "").strip().lower()
    note = payload.get("note")
    if note is not None:
        note = str(note).strip() or None
    if not series_id:
        raise DashboardError("series_id is required")
    if label not in VALID_LABELS:
        raise DashboardError(f"label must be one of: {', '.join(VALID_LABELS)}")
    if label == "false_positive" and fc.get("require_note_for_fp") and not note:
        raise DashboardError("false_positive requires a note")

    alert_id = payload.get("alert_id")
    try:
        alert_id_i = int(alert_id) if alert_id is not None else None
    except (TypeError, ValueError):
        alert_id_i = None

    store = open_feedback_store(cfg)
    direction = str(payload.get("direction") or "") or None
    fid = store.record(
        series_id=series_id,
        label=label,
        direction=direction,
        severity=str(payload.get("severity") or "") or None,
        alert_id=alert_id_i,
        fingerprint=str(payload.get("fingerprint") or "") or None,
        note=note,
        source=str(payload.get("source") or "web"),
        operator=str(payload.get("operator") or "") or None,
        alert_title=str(payload.get("title") or "") or None,
        alert_detail=payload.get("detail"),
        idempotency_key=str(payload.get("idempotency_key") or "").strip() or None,
    )
    resolved = 0
    resolve_flag = bool(payload.get("resolve_alert"))
    if resolve_flag or (label == "false_positive" and bool(payload.get("resolve_on_fp", True))):
        try:
            from core.config import load_core_config, resolve_path
            from core.stores import AlertStore
            cfg2 = load_core_config()
            stores = cfg2.get("stores") if isinstance(cfg2.get("stores"), dict) else {}
            alerts = AlertStore(resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite")))
            resolved = int(alerts.resolve_if_open(
                series_id,
                direction,
                detail={
                    "resolved_via": "feedback",
                    "label": label,
                    "note": note,
                    "rule": str(payload.get("rule") or "").strip() or None,
                },
                rule=str(payload.get("rule") or "").strip() or None,
                alert_id=alert_id_i,
            ) or 0)
        except Exception:
            resolved = 0
    return {
        "ok": True,
        "id": fid,
        "series_id": series_id,
        "label": label,
        "note": note,
        "resolved": resolved,
    }

def list_core_feedback(limit: int = 50, series_id: str | None = None) -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback import open_feedback_store
    except Exception as exc:
        raise DashboardError(f"Core feedback module unavailable: {type(exc).__name__}: {exc}") from exc
    cfg = load_core_config()
    store = open_feedback_store(cfg)
    rows = store.list_recent(limit, series_id=series_id)
    stats = store.stats()
    return {"ok": True, "feedback": rows, "count": len(rows), "stats": stats}

def feedback_stats_api() -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback import open_feedback_store
        from core.feedback_tune import build_tune_plan
    except Exception as exc:
        raise DashboardError(f"Feedback modules unavailable: {type(exc).__name__}: {exc}") from exc
    cfg = load_core_config()
    store = open_feedback_store(cfg)
    stats = store.stats()
    recent = store.list_recent(40)
    try:
        plan = build_tune_plan(cfg)
        tune = {
            "change_count": plan.get("change_count"),
            "skip_count": plan.get("skip_count"),
            "changes": (plan.get("changes") or [])[:30],
        }
    except Exception as exc:
        tune = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "stats": stats,
        "recent": recent,
        "tune": tune,
        "generated_at_utc": utc_now(),
    }

def apply_tune_api(payload: dict) -> dict:
    """Dry-run or write feedback-driven threshold tune plan."""
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback_tune import apply_tune_plan, build_tune_plan, save_tune_report
    except Exception as exc:
        raise DashboardError(f"Tune module unavailable: {type(exc).__name__}: {exc}") from exc
    dry_run = bool(payload.get("dry_run", True))
    cfg = load_core_config()
    plan = build_tune_plan(cfg)
    plan = apply_tune_plan(plan, cfg, dry_run=dry_run)
    path = save_tune_report(plan, cfg)
    return {
        "ok": True,
        "dry_run": dry_run,
        "change_count": plan.get("change_count"),
        "skip_count": plan.get("skip_count"),
        "changes": plan.get("changes") or [],
        "backup_path": plan.get("backup_path"),
        "report_path": str(path),
        "written": bool(plan.get("written")),
        "generated_at_utc": utc_now(),
    }

def webhook_test_api() -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.notify import test_webhook
    except Exception as exc:
        raise DashboardError(f"Notify module unavailable: {type(exc).__name__}: {exc}") from exc
    cfg = load_core_config()
    result = test_webhook(cfg)
    return {"ok": bool(result.get("ok")), "result": result, "generated_at_utc": utc_now()}

def notify_log_api(
    limit: int = 30,
    offset: int = 0,
    *,
    event: str | None = None,
    series_id: str | None = None,
    ok: bool | None = None,
) -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config, resolve_path
        import sqlite3
    except Exception as exc:
        raise DashboardError(str(exc)) from exc
    cfg = load_core_config()
    root = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    path = resolve_path(str(root.get("log_path") or "data/core/notify_log.sqlite"))
    safe_limit = max(1, min(int(limit), MAX_LIMIT))
    safe_offset = max(0, int(offset))
    if not path.is_file():
        return {
            "ok": True, "rows": [], "count": 0, "total": 0,
            "limit": safe_limit, "offset": safe_offset, "has_more": False,
            "exists": False,
        }
    clauses: list[str] = []
    args: list[Any] = []
    if event:
        clauses.append("event = ?")
        args.append(str(event).strip())
    if series_id:
        clauses.append("series_id = ?")
        args.append(str(series_id).strip())
    if ok is not None:
        clauses.append("ok = ?")
        args.append(1 if ok else 0)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    try:
        with sqlite3.connect(str(path), timeout=3.0) as conn:
            conn.row_factory = sqlite3.Row
            total = int(conn.execute(f"SELECT COUNT(*) FROM notify_log{where}", args).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM notify_log{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*args, safe_limit, safe_offset],
            ).fetchall()
        out = [dict(row) for row in rows]
    except Exception as exc:
        raise DashboardError(f"Cannot read notify log: {exc}") from exc
    return {
        "ok": True,
        "rows": out,
        "count": len(out),
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "has_more": safe_offset + len(out) < total,
        "exists": True,
        "generated_at_utc": utc_now(),
    }

def resolve_core_alert_api(payload: dict) -> dict:
    """Resolve an OPEN core alert by series_id + direction (optional alert_id)."""
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config, resolve_path
        from core.stores import AlertStore
    except Exception as exc:
        raise DashboardError(f"Core stores unavailable: {type(exc).__name__}: {exc}") from exc

    series_id = str(payload.get("series_id") or "").strip()
    direction = str(payload.get("direction") or "").strip() or None
    rule = str(payload.get("rule") or "").strip() or None
    try:
        alert_id = int(payload.get("alert_id")) if payload.get("alert_id") is not None else None
    except (TypeError, ValueError):
        raise DashboardError("alert_id must be an integer")
    if not series_id and alert_id is None:
        raise DashboardError("series_id or alert_id is required")
    cfg = load_core_config()
    stores = cfg.get("stores") if isinstance(cfg.get("stores"), dict) else {}
    path = resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite"))
    store = AlertStore(path)
    detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else {
        "resolved_via": "web",
        "note": payload.get("note"),
    }
    n = store.resolve_if_open(
        series_id,
        direction,
        detail=detail,
        rule=rule,
        alert_id=alert_id,
    )
    return {
        "ok": True,
        "resolved": int(n or 0),
        "series_id": series_id,
        "direction": direction,
        "generated_at_utc": utc_now(),
    }

def maintenance_api(payload: dict | None = None) -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.maintenance import run_maintenance
    except Exception as exc:
        raise DashboardError(f"Maintenance unavailable: {type(exc).__name__}: {exc}") from exc
    payload = payload or {}
    dry_run = bool(payload.get("dry_run", True))
    result = run_maintenance(dry_run=dry_run)
    result["ok"] = True
    return result
