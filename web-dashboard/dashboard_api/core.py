"""Core API HTTP route dispatch — PHASE D formal routes only (D6.1/D6.2)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

# Legacy endpoints explicitly retired (D6.1)
_RETIRED = {
    "/api/core/detections",
    "/api/core/alerts",
    "/api/core/alert-history",
    "/api/core/feedback",
    "/api/core/feedback-stats",
    "/api/core/tune-feedback",
    "/api/core/notify-log",
    "/api/core/webhook-test",
    "/api/core/maintenance",
    "/api/core/alerts/resolve",
    "/api/shad-rubika/dashboard",
}


def _gone(handler, path: str) -> bool:
    if path in _RETIRED or path.startswith("/api/core/feedback") or path.startswith("/api/shad-rubika"):
        handler.send_json(410, {
            "error": "endpoint_retired",
            "path": path,
            "note": "Use /api/series, /api/points, /api/core/evaluations, /api/core/baselines, /api/core/rules-config, /api/core/monitor-status",
        })
        return True
    return False


def handle_core_get(handler, path: str, parsed, services: dict) -> bool:
    if _gone(handler, path):
        return True

    if path == "/api/core/monitor-status":
        try:
            from dashboard_api.phase_d_api import api_monitor_status
            handler.send_json(200, api_monitor_status())
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/core/evaluations":
        from dashboard_api.phase_d_api import api_evaluations
        query = parse_qs(parsed.query)

        def _i(name):
            raw = query.get(name, [None])[0]
            if raw in (None, ""):
                return None
            return int(raw)

        try:
            limit = int(query.get("limit", ["50"])[0])
        except Exception:
            limit = 50
        try:
            handler.send_json(200, api_evaluations(
                series_id=query.get("series_id", [None])[0],
                from_ms=_i("from_ms"),
                to_ms=_i("to_ms"),
                rule_id=query.get("rule_id", [None])[0],
                result=query.get("result", [None])[0],
                cursor=_i("cursor"),
                limit=limit,
            ))
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/core/baselines":
        from dashboard_api.phase_d_api import api_baselines
        query = parse_qs(parsed.query)
        try:
            handler.send_json(200, api_baselines(query.get("series_id", [None])[0]))
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True

    if path in ("/api/core/rules-config", "/api/core/config"):
        # /api/core/config kept as alias to rules-config for revision tooling
        from dashboard_api.phase_d_api import api_rule_config_get
        try:
            handler.send_json(200, api_rule_config_get())
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True

    return False


def handle_core_post(handler, path: str, parsed, services: dict) -> bool:
    if _gone(handler, path):
        return True

    def _body() -> dict:
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b"{}"
        payload = json.loads(raw.decode("utf-8") or "{}")
        return payload if isinstance(payload, dict) else {}

    if path == "/api/core/baselines/build":
        from dashboard_api.phase_d_api import api_baseline_build
        try:
            result = api_baseline_build(_body())
            status = int(result.get("status") or (200 if result.get("ok") else 400))
            handler.send_json(status, result)
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/core/baselines/activate":
        from dashboard_api.phase_d_api import api_baseline_activate
        try:
            result = api_baseline_activate(_body())
            handler.send_json(200 if result.get("ok") else 400, result)
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path in ("/api/core/rules-config", "/api/core/config"):
        from dashboard_api.phase_d_api import api_rule_config_post
        try:
            result = api_rule_config_post(_body())
            status = int(result.get("status") or (200 if result.get("ok") else 400))
            handler.send_json(status, result)
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    return False
