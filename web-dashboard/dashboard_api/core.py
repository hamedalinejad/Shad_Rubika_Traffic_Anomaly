"""Core API HTTP route dispatch. Domain services are injected by server.py."""
from __future__ import annotations
import json
from urllib.parse import parse_qs

def handle_core_get(handler, path: str, parsed, services: dict) -> bool:
    if path == "/api/core/notify-log":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", ["30"])[0])
            requested_offset = int(query.get("offset", ["0"])[0])
            raw_ok = str(query.get("ok", [""])[0]).strip().lower()
            ok_filter = True if raw_ok in ("1", "true", "yes") else False if raw_ok in ("0", "false", "no") else None
        except (ValueError, TypeError):
            handler.send_json(400, {"error": "limit/offset must be integers"})
            return True
        try:
            result = services["notify_log_api"](
                max(1, min(requested_limit, services["MAX_LIMIT"])), max(0, requested_offset),
                event=query.get("event", [None])[0] or None,
                series_id=query.get("series_id", [None])[0] or None, ok=ok_filter,
            )
            handler.send_json(200, result)
        except services["DashboardError"] as exc:
            handler.send_json(503, {"error": str(exc)})
        return True
    if path == "/api/core/detections":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", [str(services["DEFAULT_LIMIT"])])[0])
        except (ValueError, TypeError):
            handler.send_json(400, {"error": "The limit parameter must be an integer."})
            return True
        try:
            handler.send_json(200, services["read_core_detections"](max(1, min(requested_limit, services["MAX_LIMIT"]))))
        except services["DashboardError"] as exc:
            handler.send_json(503, {"error": str(exc)})
        return True
    if path == "/api/core/monitor-status":
        try:
            from dashboard_api.phase_d_api import api_monitor_status
            handler.send_json(200, api_monitor_status())
            return True
        except Exception:
            try:
                handler.send_json(200, services["read_core_monitor_status"]())
            except services["DashboardError"] as exc:
                handler.send_json(503, {"error": str(exc)})
            except Exception as exc:
                handler.send_json(503, {"error": "Core monitoring status unavailable: " + str(exc)})
            return True
    if path == "/api/core/alert-history":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", [str(services["DEFAULT_LIMIT"])])[0])
        except (ValueError, TypeError):
            handler.send_json(400, {"error": "The limit parameter must be an integer."})
            return True
        try:
            handler.send_json(200, services["read_core_alert_history"](max(1, min(requested_limit, services["MAX_LIMIT"]))))
        except services["DashboardError"] as exc:
            handler.send_json(503, {"error": str(exc)})
        return True
    if path == "/api/core/config":
        try:
            handler.send_json(200, services["read_core_config_api"]())
        except services["DashboardError"] as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(503, {"ok": False, "error": "Core config unavailable: " + str(exc)})
        return True
    if path == "/api/core/alerts":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", [str(services["DEFAULT_LIMIT"])])[0])
        except (ValueError, TypeError):
            handler.send_json(400, {"error": "The limit parameter must be an integer."})
            return True
        open_only = str(query.get("open", ["0"])[0]).lower() in ("1", "true", "yes")
        try:
            handler.send_json(200, services["read_core_alerts"](max(1, min(requested_limit, services["MAX_LIMIT"])), open_only=open_only))
        except services["DashboardError"] as exc:
            handler.send_json(503, {"error": str(exc)})
        return True
    if path == "/api/core/feedback":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", ["50"])[0])
        except ValueError:
            handler.send_json(400, {"error": "The limit parameter must be an integer."})
            return True
        try:
            handler.send_json(200, services["list_core_feedback"](
                max(1, min(requested_limit, services["MAX_LIMIT"])), series_id=query.get("series", [None])[0]
            ))
        except services["DashboardError"] as exc:
            handler.send_json(503, {"error": str(exc)})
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
            cursor = _i("cursor")
            payload = api_evaluations(
                series_id=query.get("series_id", [None])[0],
                from_ms=_i("from_ms"),
                to_ms=_i("to_ms"),
                rule_id=query.get("rule_id", [None])[0],
                result=query.get("result", [None])[0],
                cursor=cursor,
                limit=limit,
            )
            handler.send_json(200, payload)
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

    if path == "/api/core/rules-config":
        from dashboard_api.phase_d_api import api_rule_config_get
        try:
            handler.send_json(200, api_rule_config_get())
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True

    return False

def handle_core_post(handler, path: str, parsed, services: dict) -> bool:
    DashboardError = services["DashboardError"]
    if path == "/api/core/baselines/build":
        from dashboard_api.phase_d_api import api_baseline_build
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            body = handler.rfile.read(length) if length else b"{}"
            payload = json.loads(body.decode("utf-8") or "{}")
            result = api_baseline_build(payload if isinstance(payload, dict) else {})
            handler.send_json(200 if result.get("ok") else 400, result)
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/baselines/activate":
        from dashboard_api.phase_d_api import api_baseline_activate
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            body = handler.rfile.read(length) if length else b"{}"
            payload = json.loads(body.decode("utf-8") or "{}")
            result = api_baseline_activate(payload if isinstance(payload, dict) else {})
            handler.send_json(200 if result.get("ok") else 400, result)
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/rules-config":
        from dashboard_api.phase_d_api import api_rule_config_post
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            body = handler.rfile.read(length) if length else b"{}"
            payload = json.loads(body.decode("utf-8") or "{}")
            result = api_rule_config_post(payload if isinstance(payload, dict) else {})
            status = int(result.get("status") or (200 if result.get("ok") else 400))
            handler.send_json(status, result)
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/config":
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        raw = handler.rfile.read(max(0, min(length, 2_000_000)))
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            handler.send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
            return True
        if not isinstance(payload, dict):
            handler.send_json(400, {"ok": False, "error": "Body must be a JSON object"})
            return True
        try:
            handler.send_json(200, services["save_core_config_api"](payload))
        except services["ConfigConflictError"] as exc:
            handler.send_json(409, {"ok": False, "error": str(exc)})
        except DashboardError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"Save failed: {type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/notify-log":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", ["30"])[0])
        except ValueError:
            handler.send_json(400, {"error": "limit must be int"})
            return True
        try:
            handler.send_json(200, services["notify_log_api"](max(1, min(requested_limit, services["MAX_LIMIT"]))))
        except DashboardError as exc:
            handler.send_json(503, {"error": str(exc)})
        return True
    if path == "/api/core/feedback-stats":
        try:
            handler.send_json(200, services["feedback_stats_api"]())
        except DashboardError as exc:
            handler.send_json(503, {"error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/tune-feedback":
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        raw = handler.rfile.read(max(0, min(length, 50_000)))
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            handler.send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
            return True
        if not isinstance(payload, dict):
            payload = {}
        try:
            handler.send_json(200, services["apply_tune_api"](payload))
        except DashboardError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/webhook-test":
        try:
            handler.send_json(200, services["webhook_test_api"]())
        except DashboardError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/feedback":
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        raw = handler.rfile.read(max(0, min(length, 200_000)))
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            handler.send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
            return True
        if not isinstance(payload, dict):
            handler.send_json(400, {"ok": False, "error": "Body must be a JSON object"})
            return True
        try:
            handler.send_json(200, services["post_core_feedback"](payload))
        except DashboardError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"error": f"Feedback failed: {type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/alerts/resolve":
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        raw = handler.rfile.read(max(0, min(length, 50_000)))
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            handler.send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
            return True
        if not isinstance(payload, dict):
            payload = {}
        try:
            handler.send_json(200, services["resolve_core_alert_api"](payload))
        except DashboardError as exc:
            handler.send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/core/maintenance":
        try:
            length = int(handler.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        raw = handler.rfile.read(max(0, min(length, 20_000)))
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        try:
            handler.send_json(200, services["maintenance_api"](payload))
        except DashboardError as exc:
            handler.send_json(400, {"error": str(exc)})
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True
    return False
