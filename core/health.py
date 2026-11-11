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
        "alerts": resolve_path(stores.get("alerts_sqlite") or "data/core/alerts.sqlite"),
        # The canonical Rule result store is evaluations_sqlite. Keep the
        # legacy detections_sqlite key as a fallback for older deployments.
        "detections": resolve_path(
            stores.get("evaluations_sqlite")
            or stores.get("detections_sqlite")
            or "data/core/detections.sqlite"
        ),
        "feedback": resolve_path((cfg.get("feedback") or {}).get("store_path", "data/core/alert_feedback.sqlite")),
    }
    bus_config_error = None
    try:
        # The shared Bus path is owned by the Collector Registry, not core.json.
        from collector.config_loader import load_collector_config, resolve_bus_path
        bus_path = resolve_bus_path(load_collector_config())
    except Exception as exc:
        # Keep the health command useful during a Registry/configuration failure,
        # but make the fallback explicit instead of silently reporting the wrong DB.
        bus_path = resolve_path("data/bus/points.sqlite")
        bus_config_error = f"{type(exc).__name__}: {exc}"

    def _sqlite_stats(p: Path) -> dict[str, Any]:
        info: dict[str, Any] = {"path": str(p), "exists": p.exists()}
        if not p.exists():
            return info
        info["size_bytes"] = p.stat().st_size
        conn = None
        try:
            import sqlite3
            conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5)
            conn.execute("PRAGMA query_only = ON")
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
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if conn is not None:
                conn.close()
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

    # Feedback / tune engines were removed from product scope (E2).
    return {
        "ts_unix": time.time(),
        "flags": flags,
        "feedback_tune": {"status": "retired"},
        "open_alerts": open_alerts,
        "open_critical": critical,
        "alert_error": alert_err,
        "feedback": {"status": "retired"},
        "stores": {k: _sqlite_stats(Path(v)) for k, v in paths.items()},
        "bus_config_error": bus_config_error,
        "bus": _sqlite_stats(Path(bus_path)),
    }
