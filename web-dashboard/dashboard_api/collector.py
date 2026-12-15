"""Collector, health, and Shad/Rubika read API route dispatch."""
from __future__ import annotations
from urllib.parse import parse_qs

def handle_collector_get(handler, path: str, parsed, services: dict) -> bool:
    if path == "/api/collector/config":
        from dashboard_api.phase_d_api import api_collector_config_get
        try:
            handler.send_json(200, api_collector_config_get())
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/series":
        from dashboard_api.phase_d_api import api_series
        try:
            handler.send_json(200, api_series())
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True
    if path == "/api/mci-wan/dashboard":
        from dashboard_api.phase_d_api import api_mci_wan_dashboard
        query = parse_qs(parsed.query)
        try:
            limit = int((query.get("limit") or ["180"])[0])
        except (TypeError, ValueError):
            limit = 180
        try:
            handler.send_json(200, api_mci_wan_dashboard(limit=limit))
        except Exception as exc:
            handler.send_json(500, {"status": "error", "error": f"{type(exc).__name__}: {exc}", "panels": []})
        return True
    if path == "/api/dcn/dashboard":
        from dashboard_api.phase_d_api import api_dcn_dashboard
        query = parse_qs(parsed.query)
        try:
            limit = int((query.get("limit") or ["180"])[0])
        except (TypeError, ValueError):
            limit = 180
        try:
            handler.send_json(200, api_dcn_dashboard(limit=limit))
        except Exception as exc:
            handler.send_json(500, {"status": "error", "error": f"{type(exc).__name__}: {exc}", "panels": []})
        return True
    if path == "/api/source-dashboard-overview":
        from dashboard_api.phase_d_api import api_source_dashboard_overview
        query = parse_qs(parsed.query)
        source = str((query.get("source") or [""])[0]).strip()
        try:
            days = int((query.get("days") or ["90"])[0])
            maximum_points = int((query.get("maximum_points") or ["1800"])[0])
        except (TypeError, ValueError, OverflowError):
            handler.send_json(400, {"status": "error", "error": "days and maximum_points must be integers", "series": []})
            return True
        try:
            handler.send_json(200, api_source_dashboard_overview(source, days=days, maximum_points=maximum_points))
        except Exception as exc:
            handler.send_json(500, {"status": "error", "error": f"{type(exc).__name__}: {exc}", "series": []})
        return True
    if path == "/api/source-dashboard":
        from dashboard_api.phase_d_api import api_source_dashboard
        query = parse_qs(parsed.query)
        source = str((query.get("source") or [""])[0]).strip()
        try:
            limit = int((query.get("limit") or ["180"])[0])
            from_ms = int(query["from_ms"][0]) if query.get("from_ms") else None
            to_ms = int(query["to_ms"][0]) if query.get("to_ms") else None
            follow_latest = str((query.get("follow_latest") or ["0"])[0]).strip().casefold() in {"1", "true", "yes"}
            window_hours = float((query.get("window_hours") or ["24"])[0])
        except (TypeError, ValueError, OverflowError):
            handler.send_json(400, {"status": "error", "error": "limit, from_ms, to_ms and window_hours must be valid numbers", "panels": []})
            return True
        try:
            handler.send_json(200, api_source_dashboard(
                source,
                limit=limit,
                from_ms=from_ms,
                to_ms=to_ms,
                follow_latest=follow_latest,
                window_hours=window_hours,
            ))
        except Exception as exc:
            handler.send_json(500, {"status": "error", "error": f"{type(exc).__name__}: {exc}", "panels": []})
        return True
    if path == "/api/points":
        from dashboard_api.phase_d_api import api_points
        query = parse_qs(parsed.query)
        series_id = (query.get("series_id") or query.get("series") or [None])[0]
        try:
            limit = int((query.get("limit") or ["200"])[0])
        except Exception:
            limit = 200
        if not series_id:
            handler.send_json(400, {"error": "series_id required"})
            return True
        try:
            handler.send_json(200, api_points(str(series_id), limit=limit))
        except Exception as exc:
            handler.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return True
    DashboardError = services["DashboardError"]
    if path == "/api/health":
        try:
            events_db, events_table = services["load_events_settings"]()
            points_db, points_table = services["load_points_settings"]()
            events_health = services["check_store_health"](events_db, events_table)

            # The live Bus uses one table per enabled Registry series. Checking
            # the legacy default "points" table can report a healthy Bus as down.
            registry = services["load_config"]()
            configured_tables = list(dict.fromkeys(
                str(item.get("bus_table") or "").strip()
                for item in (registry.get("series") or [])
                if isinstance(item, dict)
                and item.get("enabled") is True
                and str(item.get("bus_table") or "").strip()
            ))
            if not configured_tables:
                configured_tables = [points_table]

            from dashboard_api.collector_services import check_bus_store_health
            points_health = check_bus_store_health(points_db, configured_tables)
            stores_ok = events_health["readable"] and points_health["readable"]
            handler.send_json(200 if stores_ok else 503, {
                "ok": stores_ok, "database": events_db.name, "table": events_table,
                "events": events_health, "points": points_health, "time_utc": services["utc_now"](),
            })
        except DashboardError as exc:
            handler.send_json(503, {"ok": False, "error": str(exc)})
        return True
    if path == "/api/events":
        query = parse_qs(parsed.query)
        try:
            requested_limit = int(query.get("limit", [str(services["DEFAULT_LIMIT"])])[0])
        except (ValueError, TypeError):
            handler.send_json(400, {"error": "The limit parameter must be an integer."})
            return True
        try:
            handler.send_json(200, services["read_recent_events"](max(1, min(requested_limit, services["MAX_LIMIT"]))))
        except DashboardError as exc:
            handler.send_json(503, {"error": str(exc)})
        return True
    if path == "/api/collector/status":
        try:
            handler.send_json(200, services["_collector_status_payload"]())
        except DashboardError as exc:
            handler.send_json(503, {"error": str(exc)})
        except Exception as exc:
            handler.send_json(503, {"error": "Collector telemetry unavailable: " + str(exc)})
        return True
    return False


def handle_collector_post(handler, path: str, parsed, services: dict) -> bool:
    if path != "/api/collector/config":
        return False
    import json
    from dashboard_api.phase_d_api import api_collector_config_post
    try:
        length = int(handler.headers.get("Content-Length") or 0)
        if length <= 0 or length > 2_000_000:
            handler.send_json(400, {"ok": False, "error": "invalid_request_body_size"})
            return True
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise ValueError("request_body_incomplete")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("request_body_must_be_valid_utf8_json") from exc
        if not isinstance(payload, dict):
            handler.send_json(400, {"ok": False, "error": "request_body_must_be_object"})
            return True
        result = api_collector_config_post(payload)
        status = int(result.get("status") or (200 if result.get("ok") else 400))
        handler.send_json(status, result)
    except ValueError as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    except Exception as exc:
        handler.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return True
