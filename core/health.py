"""Core operational health snapshot (Phase 7)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from core.config import load_core_config, resolve_path


def build_health_report(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_core_config()
    stores = cfg.get("stores") if isinstance(cfg.get("stores"), dict) else {}
    paths = {
        "alerts": resolve_path(stores.get("alerts_sqlite", "data/core/alerts.sqlite")),
        "detections": resolve_path(stores.get("detections_sqlite", "data/core/detections.sqlite")),
        "feedback": resolve_path((cfg.get("feedback") or {}).get("store_path", "data/core/alert_feedback.sqlite")),
    }
    bus_cfg = cfg.get("bus") if isinstance(cfg.get("bus"), dict) else {}
    bus_path = resolve_path(bus_cfg.get("sqlite_path") or bus_cfg.get("path") or "data/collector/bus.sqlite")

    def _sqlite_stats(p: Path) -> dict[str, Any]:
        info: dict[str, Any] = {"path": str(p), "exists": p.exists()}
        if not p.exists():
            return info
        info["size_bytes"] = p.stat().st_size
        try:
            import sqlite3
            conn = sqlite3.connect(str(p))
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()]
            info["tables"] = tables
            counts = {}
            for t in tables[:20]:
                try:
                    counts[t] = int(conn.execute(f"SELECT COUNT(*) FROM [{t}]").fetchone()[0])
                except Exception:
                    counts[t] = None
            info["row_counts"] = counts
            conn.close()
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        return info

    # Feature flags
    flags = {
        "hard_rules": bool((cfg.get("hard_rules") or {}).get("enabled")),
        "drift": bool((cfg.get("drift") or {}).get("enabled")),
        "multi_window": bool((cfg.get("multi_window") or {}).get("enabled")),
        "feedback": bool((cfg.get("feedback") or {}).get("enabled", True)),
        "shadow_mode": bool((cfg.get("shadow_mode") or {}).get("enabled")),
        "baseline_detect_global": bool((cfg.get("baseline_detect") or {}).get("enabled", True)),
    }

    open_alerts = 0
    critical = 0
    try:
        from core.stores import AlertStore
        alerts = AlertStore(paths["alerts"])
        rows = alerts.open_alerts(500)
        open_alerts = len(rows)
        critical = sum(1 for r in rows if str(r.get("severity") or "").lower() == "critical")
    except Exception as exc:
        open_alerts = -1
        critical = -1
        alert_err = f"{type(exc).__name__}: {exc}"
    else:
        alert_err = None

    fb_stats = None
    try:
        from core.feedback import open_feedback_store
        fb_stats = open_feedback_store(cfg).stats()
    except Exception as exc:
        fb_stats = {"error": f"{type(exc).__name__}: {exc}"}

    # feedback volume for tune readiness
    tune_ready = None
    try:
        from core.feedback_tune import build_tune_plan
        plan = build_tune_plan(cfg)
        tune_ready = {
            "change_count": plan.get("change_count"),
            "skip_count": plan.get("skip_count"),
        }
    except Exception as exc:
        tune_ready = {"error": f"{type(exc).__name__}: {exc}"}

    return {
        "ts_unix": time.time(),
        "flags": flags,
        "feedback_tune": tune_ready,
        "open_alerts": open_alerts,
        "open_critical": critical,
        "alert_error": alert_err,
        "feedback": fb_stats,
        "stores": {k: _sqlite_stats(Path(v)) for k, v in paths.items()},
        "bus": _sqlite_stats(Path(bus_path)),
    }
