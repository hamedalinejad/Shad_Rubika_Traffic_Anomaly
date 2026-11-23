"""Core API HTTP route dispatch — PHASE D formal routes only (D6.1/D6.2)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

# Legacy endpoints explicitly retired (D6.1)
_MAX_REQUEST_BODY_BYTES = 1_048_576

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
            try:
                value = int(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} must be an integer.") from exc
            if value <= 0:
                raise ValueError(f"{name} must be positive.")
            return value

        try:
            limit = int(query.get("limit", ["50"])[0])
            from_ms = _i("from_ms")
            to_ms = _i("to_ms")
            cursor = _i("cursor")
            if from_ms is not None and to_ms is not None and from_ms > to_ms:
                raise ValueError("from_ms must be less than or equal to to_ms.")
        except (TypeError, ValueError, OverflowError) as exc:
            handler.send_json(400, {"error": f"Invalid evaluation query: {exc}"})
            return True

        try:
            handler.send_json(200, api_evaluations(
                series_id=query.get("series_id", [None])[0],
                from_ms=from_ms,
                to_ms=to_ms,
                rule_id=query.get("rule_id", [None])[0],
                result=query.get("result", [None])[0],
                cursor=cursor,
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

    def _body(max_bytes: int = _MAX_REQUEST_BODY_BYTES) -> dict:
        raw_length = handler.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else 0
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Content-Length must be a valid integer.") from exc
        if length < 0 or length > max_bytes:
            raise ValueError(
                f"Request body must be between 0 and {max_bytes} bytes."
            )
        raw = handler.rfile.read(length) if length else b"{}"
        if len(raw) != length and length:
            raise ValueError("Request body ended before Content-Length bytes were received.")
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Request body must contain valid UTF-8 JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")
        return payload

    if path == "/api/core/baselines/build":
        from dashboard_api.phase_d_api import api_baseline_build
        try:
            result = api_baseline_build(_body())
            status = int(result.get("status") or (200 if result.get("ok") else 400))
            handler.send_json(status, result)
        except ValueError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/core/baseline-curves":
        from dashboard_api.phase_d_api import api_baseline_curves
        try:
            result = api_baseline_curves(_body(max_bytes=4_194_304))
            handler.send_json(200, result)
        except ValueError as exc:
            handler.send_json(400, {"error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True

    if path == "/api/core/baselines/activate":
        from dashboard_api.phase_d_api import api_baseline_activate
        try:
            result = api_baseline_activate(_body())
            handler.send_json(200 if result.get("ok") else 400, result)
        except ValueError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    if path in ("/api/core/rules-config", "/api/core/config"):
        from dashboard_api.phase_d_api import api_rule_config_post
        try:
            result = api_rule_config_post(_body())
            status = int(result.get("status") or (200 if result.get("ok") else 400))
            handler.send_json(status, result)
        except ValueError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True

    return False
