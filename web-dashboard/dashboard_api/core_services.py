"""Core API domain services outside the HTTP server bootstrap.

A compatibility binding layer keeps existing server-level monkeypatches and
call signatures stable while the business logic is extracted into this module.
"""
from __future__ import annotations

from typing import Any
import threading
import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path

_CONFIG_SAVE_LOCK = threading.RLock()

_NAMES = frozenset(["read_core_alert_history","post_core_feedback","list_core_feedback","feedback_stats_api","apply_tune_api","webhook_test_api","notify_log_api","resolve_core_alert_api","maintenance_api","read_core_config_api","save_core_config_api","core_store_paths","read_core_detections","read_core_alerts","_number_or_none","_int_or_default","_load_baseline_csv","_parse_json_object"])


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
    with _CONFIG_SAVE_LOCK:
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


def read_core_config_api() -> dict:
    """Read config and revision under the same process lock used by writers."""
    with _CONFIG_SAVE_LOCK:
        return _read_core_config_api_locked()


def _load_valid_core_config_snapshot(path: Path) -> tuple[dict, str, int]:
    """Use Core's parser/validator and hash exactly the bytes that it parsed."""
    import sys

    project_root = Path(PROJECT_ROOT).resolve()
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    try:
        from core.config import ConfigurationError, load_core_config_snapshot
        return load_core_config_snapshot(path)
    except Exception as exc:
        raise DashboardError(f"Cannot load a valid Core configuration snapshot: {exc}") from exc


def _read_core_config_api_locked() -> dict:
    """Return core.json for the configuration UI from one validated file snapshot."""
    try:
        cfg, config_revision, _config_mtime_ns = _load_valid_core_config_snapshot(CORE_CONFIG_PATH)
    except DashboardError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "path": str(CORE_CONFIG_PATH),
            "generated_at_utc": utc_now(),
        }
    ops = cfg.get("system_status") if isinstance(cfg.get("system_status"), dict) else (cfg.get("ops_monitor") if isinstance(cfg.get("ops_monitor"), dict) else {})
    defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    series = cfg.get("series") if isinstance(cfg.get("series"), dict) else {}
    baseline = cfg.get("baseline") if isinstance(cfg.get("baseline"), dict) else {}
    series_overrides = ops.get("series_overrides") if isinstance(ops.get("series_overrides"), dict) else {}

    # Read the Core worker's own heartbeat. The saved file revision alone
    # cannot prove that the running detector has hot-reloaded the new values.
    baseline_cfg = cfg.get("baseline") if isinstance(cfg.get("baseline"), dict) else {}
    configured_runtime_path = str(
        baseline_cfg.get("runtime_status_path") or "data/reports/core/baseline_runtime_status.json"
    )
    runtime_path = Path(configured_runtime_path)
    if not runtime_path.is_absolute():
        runtime_path = (PROJECT_ROOT / runtime_path).resolve()
    runtime_manifest: dict[str, Any] = {}
    if runtime_path.is_file():
        try:
            candidate = json.loads(runtime_path.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                runtime_manifest = candidate
        except (OSError, json.JSONDecodeError):
            runtime_manifest = {}

    runtime_age_seconds = None
    try:
        updated = str(runtime_manifest.get("updated_at_utc") or "")
        if updated:
            updated_dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            if updated_dt.tzinfo is None:
                updated_dt = updated_dt.replace(tzinfo=timezone.utc)
            runtime_age_seconds = max(0.0, (datetime.now(timezone.utc) - updated_dt).total_seconds())
    except (TypeError, ValueError, OverflowError):
        runtime_age_seconds = None
    stale_after_seconds = max(180.0, float((cfg.get("worker") or {}).get("poll_seconds", 30) or 30) * 4)
    runtime_is_fresh = runtime_age_seconds is not None and runtime_age_seconds <= stale_after_seconds
    loaded_revision = runtime_manifest.get("config_revision")
    if not runtime_manifest:
        config_runtime_state = "not_reported"
    elif not runtime_is_fresh:
        config_runtime_state = "stale"
    elif not loaded_revision:
        config_runtime_state = "revision_unavailable"
    elif loaded_revision != config_revision:
        config_runtime_state = "out_of_sync"
    else:
        config_runtime_state = "synced"

    # The worker keeps these SQLite handles/table bindings open for its lifetime.
    # A matching config revision alone is therefore insufficient to prove that
    # connection-level changes have reached the live process.
    bus_cfg = cfg.get("bus") if isinstance(cfg.get("bus"), dict) else {}
    stores_cfg = cfg.get("stores") if isinstance(cfg.get("stores"), dict) else {}
    configured_resources = {
        "bus.sqlite_path": str(_resolve(str(bus_cfg.get("sqlite_path") or "data/bus/points.sqlite"))),
        "bus.table": str(bus_cfg.get("table") or "points"),
        "stores.detections_sqlite": str(_resolve(str(stores_cfg.get("detections_sqlite") or "data/core/detections.sqlite"))),
        "stores.alerts_sqlite": str(_resolve(str(stores_cfg.get("alerts_sqlite") or "data/core/alerts.sqlite"))),
    }
    raw_opened_resources = runtime_manifest.get("opened_resources")
    opened_resources = raw_opened_resources if isinstance(raw_opened_resources, dict) else {}
    resource_mismatches = {
        key: {"configured": value, "opened": str(opened_resources.get(key))}
        for key, value in configured_resources.items()
        if key in opened_resources and str(opened_resources.get(key)) != value
    }
    resources_reported = all(key in opened_resources for key in configured_resources)
    resource_state = (
        "mismatch" if resource_mismatches
        else "matched" if resources_reported
        else "unreported"
    )
    if config_runtime_state == "synced" and resource_mismatches:
        config_runtime_state = "restart_required"

    legacy_series = (
        (cfg.get("baseline_detect") or {}).get("series")
        if isinstance(cfg.get("baseline_detect"), dict) else {}
    )
    panel_map = baseline_cfg.get("panel_map") if isinstance(baseline_cfg.get("panel_map"), dict) else {}
    # Include every enabled Collector series, even when no Baseline/Core
    # per-series block exists yet. This makes an unconfigured active panel
    # visible and editable instead of silently omitting it from the UI.
    try:
        from core.catalog import build_series_catalog
        collector_catalog = build_series_catalog(cfg)
    except Exception:
        collector_catalog = {}

    effective_ids = sorted(
        set(series.keys())
        | set(series_overrides.keys())
        | set((legacy_series or {}).keys())
        | set(panel_map.keys())
        | set(collector_catalog.keys())
        | set((runtime_manifest.get("effective_series") or {}).keys())
    )
    from core.config import effective_series_config
    disk_effective = {
        sid: effective_series_config(cfg, sid)
        for sid in effective_ids
    }
    runtime_effective = (
        runtime_manifest.get("effective_series")
        if isinstance(runtime_manifest.get("effective_series"), dict) else {}
    )
    runtime_effective_engines = (
        runtime_manifest.get("effective_engines")
        if isinstance(runtime_manifest.get("effective_engines"), dict) else {}
    )

    # Compute the expected effective settings with the same Core engine
    # classes used by the live worker. The web page must not invent a second
    # precedence implementation for Ops/HARD/DRIFT/Multi-window.
    try:
        try:
            from core.ops_monitor import OpsMonitor
        except Exception:
            OpsMonitor = None  # type: ignore
        from core.rules.hard import HardRulesEngine
        from core.rules.drift import DriftEngine
        from core.rules.multi_window import MultiWindowGate

        expected_ops_engine = OpsMonitor.from_core_config(cfg) if OpsMonitor else None
        expected_hard_engine = HardRulesEngine(cfg)
        expected_drift_engine = DriftEngine(cfg)
        expected_multi_window = MultiWindowGate(cfg)
        disk_effective_engines: dict[str, dict[str, Any]] = {}
        for sid in effective_ids:
            catalog_item = collector_catalog.get(sid) or {}
            ops_rules = {
                name: expected_ops_engine._rule_config(sid, name)
                for name in ("point_change", "missing_data", "flatline")
            }
            ops_snapshot = {
                "enabled": expected_ops_engine.enabled(),
                "expected_lag_seconds": catalog_item.get("expected_lag_seconds"),
                "interval_seconds": catalog_item.get("interval_seconds"),
                **ops_rules,
            }
            hard_snapshot = {
                "enabled": bool(expected_hard_engine.enabled),
                **expected_hard_engine._series_cfg(sid),
            }
            drift_snapshot = {
                "enabled": bool(expected_drift_engine.enabled),
                "params": expected_drift_engine._series_params(sid),
            }
            mw_severity, mw_directions = expected_multi_window._policy_for(sid)
            multi_window_snapshot = {
                "enabled": bool(expected_multi_window.enabled),
                "params": expected_multi_window._params_for(sid),
                "apply_to_severity": mw_severity,
                "apply_to_directions": sorted(mw_directions) if mw_directions is not None else None,
            }
            disk_effective_engines[sid] = {
                "ops": ops_snapshot,
                "hard": hard_snapshot,
                "drift": drift_snapshot,
                "multi_window": multi_window_snapshot,
            }
    except Exception as exc:
        # A failed expected snapshot is explicitly reported as unavailable;
        # never mislabel disk/runtime state as synchronized.
        disk_effective_engines = {}
        engine_snapshot_error = f"{type(exc).__name__}: {exc}"
    else:
        engine_snapshot_error = None

    effective_series = {}
    for sid in effective_ids:
        runtime = runtime_effective.get(sid)
        actual_engines = runtime_effective_engines.get(sid)
        expected_engines = disk_effective_engines.get(sid)
        if isinstance(actual_engines, dict) and isinstance(expected_engines, dict):
            engine_matches = {
                engine: actual_engines.get(engine) == expected_engines.get(engine)
                for engine in ("ops", "hard", "drift", "multi_window")
            }
            engines_match_core = all(engine_matches.values())
        else:
            engine_matches = {
                engine: None for engine in ("ops", "hard", "drift", "multi_window")
            }
            engines_match_core = None
        baseline_matches = runtime == disk_effective[sid] if isinstance(runtime, dict) else None
        effective_series[sid] = {
            **disk_effective[sid],
            "core_effective": runtime,
            "runtime_state": config_runtime_state,
            "matches_core": baseline_matches,
            "disk_engines": expected_engines,
            "engine_matches": engine_matches,
            "engines_match_core": engines_match_core,
            "engine_snapshot_error": engine_snapshot_error,
        }

    def _sec(name: str) -> dict:
        v = cfg.get(name)
        return v if isinstance(v, dict) else {}

    return {
        "ok": True,
        "path": "config/core.json",
        "version": cfg.get("version"),
        "description": cfg.get("description"),
        "baseline_detect": cfg.get("baseline_detect") or {},
        "defaults": defaults,
        "ops_monitor": {
            "enabled": ops.get("enabled", True),
            "auto_discover_collector_series": ops.get("auto_discover_collector_series", True),
            "expected_lag_seconds": ops.get("expected_lag_seconds"),
            "point_change": ops.get("point_change") or {},
            "missing_data": ops.get("missing_data") or {},
            "flatline": ops.get("flatline") or {},
            "note": ops.get("note"),
        },
        "series": series,
        "series_overrides": series_overrides,
        "baseline": {
            "root": baseline.get("root"),
            "auto_discover": baseline.get("auto_discover"),
            "panel_map": baseline.get("panel_map") or {},
            "path": baseline.get("path"),
            "csv_fallback": baseline.get("csv_fallback"),
            "runtime_status_path": baseline.get("runtime_status_path"),
            "note": baseline.get("note"),
        },
        "worker": cfg.get("worker") or {},
        "time": cfg.get("time") or {},
        "hard_rules": _sec("hard_rules"),
        "drift": _sec("drift"),
        "multi_window": _sec("multi_window"),
        "feedback": _sec("feedback"),
        "feedback_tune": _sec("feedback_tune"),
        "shadow_mode": _sec("shadow_mode"),
        "shadow_store": _sec("shadow_store"),
        "series_profiles": _sec("series_profiles"),
        "regression": _sec("regression"),
        "notify": _sec("notify"),
        "maintenance": _sec("maintenance"),
        "config_runtime": {
            "state": config_runtime_state,
            "runtime_status_path": str(runtime_path.relative_to(PROJECT_ROOT)) if runtime_path.is_relative_to(PROJECT_ROOT) else str(runtime_path),
            "core_pid": runtime_manifest.get("pid"),
            "phase": runtime_manifest.get("phase"),
            "worker_started_at_utc": runtime_manifest.get("worker_started_at_utc"),
            "config_loaded_at_utc": runtime_manifest.get("config_loaded_at_utc"),
            "last_heartbeat_utc": runtime_manifest.get("updated_at_utc"),
            "age_seconds": round(runtime_age_seconds, 1) if runtime_age_seconds is not None else None,
            "stale_after_seconds": stale_after_seconds,
            "disk_revision": config_revision,
            "core_loaded_revision": loaded_revision,
            "revision_matches": loaded_revision == config_revision if loaded_revision else None,
            "resource_state": resource_state,
            "configured_resources": configured_resources,
            "opened_resources": opened_resources,
            "resource_mismatches": resource_mismatches,
        },
        "effective_series": effective_series,
        "effective_engines": runtime_effective_engines,
        "document": cfg,
        "config_revision": config_revision,
        "generated_at_utc": utc_now(),
        "note_reload": "Core hot-reloads config/core.json automatically on the next poll cycle.",
    }

def save_core_config_api(payload: dict) -> dict:
    """Serialize config saves and compare-and-swap under one lock."""
    with _CONFIG_SAVE_LOCK:
        return _save_core_config_api_locked(payload)


def _save_core_config_api_locked(payload: dict) -> dict:
    """
    Persist selected threshold sections into config/core.json.
    Accepts either:
      - full document under payload['document']
      - partial update: ops_monitor / defaults / series / baseline_detect / series_overrides
    Creates a timestamped backup beside the file before write.
    """
    if not isinstance(payload, dict):
        raise DashboardError("Body must be a JSON object")

    if "document" in payload and not isinstance(payload["document"], dict):
        raise DashboardError("document must be an object")
    object_fields = (
        "ops_monitor", "defaults", "series", "baseline_detect", "series_overrides",
        "hard_rules", "drift", "multi_window", "feedback", "feedback_tune",
        "shadow_mode", "shadow_store", "series_profiles", "regression", "notify",
        "maintenance", "baseline", "worker", "time", "bus", "stores",
    )
    for field in object_fields:
        if field in payload and not isinstance(payload[field], dict):
            raise DashboardError(f"{field} must be an object")
    incoming_ops = payload.get("ops_monitor")
    if isinstance(incoming_ops, dict):
        for field in ("point_change", "missing_data", "flatline", "series_overrides"):
            if field in incoming_ops and not isinstance(incoming_ops[field], dict):
                raise DashboardError(f"ops_monitor.{field} must be an object")

    expected_revision = str(payload.get("expected_revision") or "").strip()
    if CORE_CONFIG_PATH.is_file():
        current, actual_revision, _current_mtime_ns = _load_valid_core_config_snapshot(CORE_CONFIG_PATH)
    else:
        current, actual_revision = {}, ""
    if expected_revision and not hmac.compare_digest(expected_revision, actual_revision):
        raise ConfigConflictError(
            "core.json changed after this page was loaded. Reload the configuration before saving "
            "to avoid overwriting another operator's changes."
        )
    if not current:
        # allow creating a new minimal file when none exists
        current = {"version": "2.0", "ops_monitor": {}, "defaults": {}, "series": {}}

    if isinstance(payload.get("document"), dict):
        new_cfg = payload["document"]
    else:
        new_cfg = dict(current)
        if "ops_monitor" in payload and isinstance(payload["ops_monitor"], dict):
            ops = dict(new_cfg.get("ops_monitor") or {})
            incoming = payload["ops_monitor"]
            for key in (
                "enabled",
                "auto_discover_collector_series",
                "expected_lag_seconds",
                "point_change",
                "missing_data",
                "flatline",
                "note",
            ):
                if key in incoming:
                    ops[key] = incoming[key]
            if "series_overrides" in payload and isinstance(payload["series_overrides"], dict):
                ops["series_overrides"] = payload["series_overrides"]
            elif "series_overrides" in incoming and isinstance(incoming.get("series_overrides"), dict):
                ops["series_overrides"] = incoming["series_overrides"]
            new_cfg["ops_monitor"] = ops
        if "series_overrides" in payload and isinstance(payload["series_overrides"], dict):
            ops = dict(new_cfg.get("ops_monitor") or {})
            ops["series_overrides"] = payload["series_overrides"]
            new_cfg["ops_monitor"] = ops
        if "defaults" in payload and isinstance(payload["defaults"], dict):
            new_cfg["defaults"] = payload["defaults"]
        if "series" in payload and isinstance(payload["series"], dict):
            new_cfg["series"] = payload["series"]
        if "baseline_detect" in payload and isinstance(payload["baseline_detect"], dict):
            new_cfg["baseline_detect"] = payload["baseline_detect"]
        for key in (
            "hard_rules", "drift", "multi_window", "feedback", "feedback_tune",
            "shadow_mode", "shadow_store", "series_profiles", "regression", "notify", "maintenance",
        ):
            if key in payload and isinstance(payload.get(key), dict):
                # deep-ish merge: replace section (UI sends full section)
                new_cfg[key] = payload[key]

        if "baseline" in payload and isinstance(payload["baseline"], dict):
            bl = dict(new_cfg.get("baseline") or {})
            for key in ("root", "path", "csv_fallback", "auto_discover", "runtime_status_path", "panel_map", "note"):
                if key in payload["baseline"]:
                    bl[key] = payload["baseline"][key]
            new_cfg["baseline"] = bl

        # System-level controls are first-class config sections, not ignored
        # UI-only values. Keep unrelated keys in each section intact by
        # merging the submitted section over the current document.
        for key in ("worker", "time", "bus", "stores"):
            if key in payload and isinstance(payload.get(key), dict):
                section = dict(new_cfg.get(key) or {})
                section.update(payload[key])
                new_cfg[key] = section

    # Validate the complete merged document before creating a backup or
    # replacing the live config. Invalid dashboard saves must be side-effect free.
    if not isinstance(new_cfg, dict):
        raise DashboardError("Invalid config document")
    from core.config import ConfigurationError, validate_core_config
    try:
        validate_core_config(new_cfg)
    except ConfigurationError as exc:
        raise DashboardError(f"Invalid Core configuration: {exc}") from exc

    # These resources are opened once in CoreWorker.__init__. The hot-reload
    # path deliberately keeps those handles alive, so changing their locations
    # or active bus table needs a process restart.
    restart_paths: list[str] = []
    for section, keys in {
        "bus": ("sqlite_path", "table"),
        "stores": ("detections_sqlite", "alerts_sqlite"),
    }.items():
        old_section = current.get(section) if isinstance(current.get(section), dict) else {}
        new_section = new_cfg.get(section) if isinstance(new_cfg.get(section), dict) else {}
        for key in keys:
            if old_section.get(key) != new_section.get(key):
                restart_paths.append(f"{section}.{key}")

    CORE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if CORE_CONFIG_PATH.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = CORE_CONFIG_PATH.with_name(f"core.json.bak.{stamp}")
        backup.write_text(CORE_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    tmp = CORE_CONFIG_PATH.with_suffix(".json.tmp")
    text = json.dumps(new_cfg, indent=2, ensure_ascii=False) + chr(10)
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(CORE_CONFIG_PATH)

    revision = hashlib.sha256(CORE_CONFIG_PATH.read_bytes()).hexdigest()
    return {
        "ok": True,
        "path": "config/core.json",
        "backup": str(backup.relative_to(PROJECT_ROOT)) if backup else None,
        "config_revision": revision,
        "generated_at_utc": utc_now(),
        "restart_required": bool(restart_paths),
        "restart_paths": restart_paths,
        "note_reload": (
            "Saved. Rule thresholds and Baseline settings hot-reload on the next Core poll cycle. "
            "Restart Core to apply construction-time resources: " + ", ".join(restart_paths)
            if restart_paths else
            "Saved. Core hot-reloads the changed settings on the next poll cycle — no process restart required."
        ),
    }

def core_store_paths() -> tuple[Path, Path]:
    """Detections + alerts sqlite paths from core.json with safe defaults."""
    cfg = load_core_config()
    stores = cfg.get("stores") or {}
    det = stores.get("detections_sqlite", "data/core/detections.sqlite")
    al = stores.get("alerts_sqlite", "data/core/alerts.sqlite")
    return _resolve(str(det)), _resolve(str(al))

def read_core_detections(limit: int) -> dict:
    db_path, _ = core_store_paths()
    if not db_path.is_file():
        return {
            "detections": [],
            "count": 0,
            "limit": limit,
            "database": db_path.name,
            "exists": False,
            "generated_at_utc": utc_now(),
        }
    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            rows = connection.execute(
                """
                SELECT id, bus_id, series_id, timestamp_ms, value,
                       weekday_index, slot_index, label, severity,
                       agree, baseline_status, detail_json, created_at_utc
                FROM detections
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read core detections: {exc}") from exc

    detections = []
    for row in rows:
        ts_ms = int(row["timestamp_ms"] or 0)
        try:
            iran = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
            time_iran = iran.strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            time_iran = ""
        detections.append(
            {
                "id": int(row["id"]),
                "bus_id": row["bus_id"],
                "series_id": str(row["series_id"] or ""),
                "timestamp_ms": ts_ms,
                "time_iran": time_iran,
                "value": (int(number_value) if number_value.is_integer() else number_value) if (number_value := _number_or_none(row["value"])) is not None else None,
                "label": str(row["label"] or ""),
                "severity": str(row["severity"] or "none"),
                "agree": int(row["agree"] or 0),
                "baseline_status": str(row["baseline_status"] or ""),
                "created_at_utc": str(row["created_at_utc"] or ""),
            }
        )
    return {
        "detections": detections,
        "count": len(detections),
        "limit": limit,
        "database": db_path.name,
        "exists": True,
        "generated_at_utc": utc_now(),
    }

def read_core_alerts(limit: int, open_only: bool = False) -> dict:
    _, db_path = core_store_paths()
    if not db_path.is_file():
        return {
            "alerts": [],
            "count": 0,
            "limit": limit,
            "database": db_path.name,
            "exists": False,
            "generated_at_utc": utc_now(),
        }
    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            if open_only:
                rows = connection.execute(
                    """
                    SELECT id, fingerprint, series_id, direction, severity,
                           status, title, detail_json, first_seen_utc, last_seen_utc,
                           resolved_at_utc
                    FROM alerts
                    WHERE status = 'OPEN'
                    ORDER BY last_seen_utc DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, fingerprint, series_id, direction, severity,
                           status, title, detail_json, first_seen_utc, last_seen_utc,
                           resolved_at_utc
                    FROM alerts
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read core alerts: {exc}") from exc

    alerts = []
    for row in rows:
        series_id = str(row["series_id"] or "")
        if _is_excluded_series(series_id):
            continue
        alerts.append(
            {
                "id": int(row["id"]),
                "fingerprint": str(row["fingerprint"] or ""),
                "series_id": series_id,
                "direction": str(row["direction"] or ""),
                "severity": str(row["severity"] or ""),
                "status": str(row["status"] or ""),
                "title": str(row["title"] or ""),
                "detail": _parse_json_object(row["detail_json"]),
                "first_seen_utc": str(row["first_seen_utc"] or ""),
                "last_seen_utc": str(row["last_seen_utc"] or ""),
                "resolved_at_utc": str(row["resolved_at_utc"] or ""),
            }
        )
    return {
        "alerts": alerts,
        "count": len(alerts),
        "limit": limit,
        "database": db_path.name,
        "exists": True,
        "generated_at_utc": utc_now(),
    }


SHAD_RUBIKA_SERIES_ID = "SHAD_RUBIKA_TRAFFIC"

def _number_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None

def _int_or_default(value, default=0):
    number = _number_or_none(value)
    return int(number) if number is not None else default

def _load_baseline_csv():
    """Load the production CSV fallback; never modify the baseline artifact."""
    core = load_core_config()
    baseline_cfg = core.get("baseline") or {}
    relative_path = str(
        baseline_cfg.get("csv_fallback") or "data/baseline/baseline_current.csv"
    )
    path = _resolve(relative_path)
    if not path.is_file():
        return {}, {
            "available": False,
            "path": relative_path,
            "rows": 0,
            "error": "Baseline CSV not found. Build the baseline and deploy data/baseline/baseline_current.csv.",
        }

    lookup = {}
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            required = {"weekday_index", "slot_index", "median", "count"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                return {}, {
                    "available": False,
                    "path": relative_path,
                    "rows": 0,
                    "error": "Baseline CSV is missing required columns: weekday_index, slot_index, median, count.",
                }
            for row in reader:
                try:
                    series_id = str(row.get("series_id") or SHAD_RUBIKA_SERIES_ID)
                    key = (
                        series_id,
                        int(row["weekday_index"]),
                        int(row["slot_index"]),
                    )
                except (TypeError, ValueError, KeyError):
                    continue
                stats = {
                    "count": _int_or_default(row.get("count")),
                    "median": _number_or_none(row.get("median")),
                    "mad": _number_or_none(row.get("mad")),
                    "mean": _number_or_none(row.get("mean")),
                    "std": _number_or_none(row.get("std")),
                    "p10": _number_or_none(row.get("p10")),
                    "p25": _number_or_none(row.get("p25")),
                    "p75": _number_or_none(row.get("p75")),
                    "p90": _number_or_none(row.get("p90")),
                    "iqr": _number_or_none(row.get("iqr")),
                    "min": _number_or_none(row.get("min")),
                    "max": _number_or_none(row.get("max")),
                    "status": str(row.get("status") or ""),
                }
                lookup[key] = stats
    except (OSError, csv.Error) as exc:
        return {}, {
            "available": False,
            "path": relative_path,
            "rows": 0,
            "error": "Cannot read baseline CSV: " + str(exc),
        }

    return lookup, {
        "available": bool(lookup),
        "path": relative_path,
        "rows": len(lookup),
        "error": None if lookup else "Baseline CSV has no usable rows.",
    }

def _parse_json_object(value: object) -> dict:
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}
