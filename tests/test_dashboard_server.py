import importlib.util
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _load_dashboard_server():
    server_path = Path(__file__).resolve().parents[1] / "web-dashboard" / "server.py"
    spec = importlib.util.spec_from_file_location("dashboard_server", server_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_store_health_reports_readable_sqlite_table(tmp_path):
    server = _load_dashboard_server()
    database = tmp_path / "events.sqlite"

    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE collector_events (id INTEGER PRIMARY KEY)")

    result = server.check_store_health(database, "collector_events")

    assert result["exists"] is True
    assert result["readable"] is True
    assert result["error"] is None


def test_store_health_reports_missing_table_without_modifying_database(tmp_path):
    server = _load_dashboard_server()
    database = tmp_path / "events.sqlite"

    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE collector_events (id INTEGER PRIMARY KEY)")

    result = server.check_store_health(database, "missing_table")

    assert result["exists"] is True
    assert result["readable"] is False
    assert "no such table" in result["error"].lower()



def test_core_monitor_status_subtracts_expected_source_lag_and_lists_all_enabled_series(tmp_path, monkeypatch):
    server = _load_dashboard_server()
    points_db = tmp_path / "points.sqlite"
    alerts_db = tmp_path / "alerts.sqlite"
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    with sqlite3.connect(points_db) as connection:
        connection.execute("""
            CREATE TABLE points_a (
                id INTEGER PRIMARY KEY,
                series_id TEXT,
                timestamp_ms INTEGER,
                value INTEGER,
                collected_at_utc TEXT,
                created_at_utc TEXT
            )
        """)
        connection.execute("""
            CREATE TABLE points_b (
                id INTEGER PRIMARY KEY,
                series_id TEXT,
                timestamp_ms INTEGER,
                value INTEGER,
                collected_at_utc TEXT,
                created_at_utc TEXT
            )
        """)
        connection.execute(
            "INSERT INTO points_a VALUES(1, 'A', ?, 1000, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (now_ms - 300_000,),
        )
        connection.execute(
            "INSERT INTO points_b VALUES(1, 'B', ?, 2000, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (now_ms - 540_000,),
        )

    with sqlite3.connect(alerts_db) as connection:
        connection.execute("""
            CREATE TABLE ops_series_state (
                series_id TEXT PRIMARY KEY,
                state_json TEXT NOT NULL,
                updated_at_utc TEXT
            )
        """)
        connection.execute(
            "INSERT INTO ops_series_state(series_id, state_json, updated_at_utc) VALUES(?,?,?)",
            ("A", json.dumps({"last_timestamp_ms": now_ms - 300_000, "last_value": 1000, "monitored_since_ms": now_ms - 600_000}), "2026-01-01T00:00:00Z"),
        )
        connection.execute("""
            CREATE TABLE alerts (
                id INTEGER PRIMARY KEY,
                series_id TEXT,
                direction TEXT,
                severity TEXT,
                status TEXT,
                title TEXT,
                detail_json TEXT,
                first_seen_utc TEXT,
                last_seen_utc TEXT
            )
        """)
        connection.execute(
            "INSERT INTO alerts VALUES(1,'B','SPIKE_UP','critical','OPEN','B spike','{}','2026-01-01T00:00:00Z','2026-01-01T00:01:00Z')"
        )

    collector_config = {
        "bus": {"sqlite_path": "data/bus/points.sqlite", "table": "points"},
        "series": [
            {"series_id": "A", "enabled": True, "bus_table": "points_a", "panel_title": "Router A RX", "axis_name": "RX", "schedule": {"expected_lag_seconds": 300}},
            {"series_id": "B", "enabled": True, "bus_table": "points_b", "panel_title": "Router B TX", "axis_name": "TX", "schedule": {"expected_lag_seconds": 300}},
            {"series_id": "OFF", "enabled": False, "bus_table": "points_off"},
        ],
    }
    core_config = {
        "bus": {"sqlite_path": "data/bus/points.sqlite", "table": "points"},
        "stores": {"alerts_sqlite": "data/core/alerts.sqlite"},
        "time": {"slot_minutes": 2},
        "ops_monitor": {
            "expected_lag_seconds": 300,
            "missing_data": {
                "warn_after_missed_slots": 1,
                "critical_after_missed_slots": 2,
                "never_seen_warn_after_seconds": 420,
                "never_seen_critical_after_seconds": 540,
            },
            "point_change": {"high_pct": 20.0, "low_pct": -20.0, "warn_after_hits": 1, "critical_after_hits": 2},
            "series_overrides": {
                "A": {
                    "interval_seconds": 60,
                    "expected_lag_seconds": 360,
                    "point_change": {"high_pct": 40.0, "low_pct": -35.0},
                    "missing_data": {"warn_after_missed_slots": 2, "critical_after_missed_slots": 3},
                }
            },
        },
        "series": {},
    }
    monkeypatch.setattr(server, "load_config", lambda: collector_config)
    monkeypatch.setattr(server, "load_core_config", lambda: core_config)
    resolved_paths = {
        "data/bus/points.sqlite": points_db,
        "data/core/alerts.sqlite": alerts_db,
        "data/baseline": tmp_path / "baseline",
    }
    monkeypatch.setattr(server, "_resolve", lambda relative: resolved_paths.get(relative, tmp_path / relative))

    result = server.read_core_monitor_status()
    from dashboard_api import monitor as monitor_module
    assert monitor_module.IDENTIFIER_RE is server.IDENTIFIER_RE
    by_id = {row["series_id"]: row for row in result["series"]}

    assert result["summary"]["total"] == 2
    assert by_id["A"]["status"] == "healthy"
    assert by_id["A"]["effective_age_seconds"] < 2
    assert by_id["A"]["panel_title"] == "Router A RX"
    assert by_id["A"]["rule_thresholds"]["point_change"]["high_pct"] == 40.0
    assert by_id["A"]["rule_thresholds"]["point_change"]["low_pct"] == -35.0
    assert by_id["A"]["rule_thresholds"]["missing_data"]["warn_after_missed_slots"] == 2
    assert by_id["A"]["expected_lag_seconds"] == 360
    assert by_id["A"]["interval_seconds"] == 60
    assert by_id["B"]["rule_thresholds"]["point_change"]["high_pct"] == 20.0
    assert by_id["B"]["status"] == "critical"
    assert by_id["B"]["missed_slots"] == 2
    assert by_id["B"]["active_alerts"][0]["direction"] == "SPIKE_UP"
    assert "OFF" not in by_id


def test_core_alert_api_returns_structured_evidence_and_transition_history(tmp_path, monkeypatch):
    server = _load_dashboard_server()
    detections_db = tmp_path / "detections.sqlite"
    alerts_db = tmp_path / "alerts.sqlite"
    with sqlite3.connect(alerts_db) as connection:
        connection.execute("""
            CREATE TABLE alerts (
                id INTEGER PRIMARY KEY, fingerprint TEXT, series_id TEXT, direction TEXT,
                severity TEXT, status TEXT, title TEXT, detail_json TEXT,
                first_seen_utc TEXT, last_seen_utc TEXT, resolved_at_utc TEXT
            )
        """)
        connection.execute(
            "INSERT INTO alerts VALUES(1,'A:SPIKE_UP','A','SPIKE_UP','warning','OPEN','A spike',?,"
            "'2026-01-01T00:00:00Z','2026-01-01T00:01:00Z',NULL)",
            (json.dumps({"rule": "point_change", "percent_change": 25.0, "axis_name": "RX"}),),
        )
        connection.execute("""
            CREATE TABLE alert_history (
                id INTEGER PRIMARY KEY, alert_id INTEGER, fingerprint TEXT, series_id TEXT,
                direction TEXT, event_type TEXT, severity TEXT, status TEXT, title TEXT,
                detail_json TEXT, created_at_utc TEXT
            )
        """)
        connection.execute(
            "INSERT INTO alert_history VALUES(1,1,'A:SPIKE_UP','A','SPIKE_UP','OPENED','warning','OPEN','A spike',?,'2026-01-01T00:00:00Z')",
            (json.dumps({"rule": "point_change", "percent_change": 25.0}),),
        )
    core_config = {
        "stores": {
            "detections_sqlite": "data/core/detections.sqlite",
            "alerts_sqlite": "data/core/alerts.sqlite",
        }
    }
    monkeypatch.setattr(server, "load_core_config", lambda: core_config)
    monkeypatch.setattr(server, "_resolve", lambda relative: {
        "data/core/detections.sqlite": detections_db,
        "data/core/alerts.sqlite": alerts_db,
    }[relative])

    alerts = server.read_core_alerts(10)
    history = server.read_core_alert_history(10)
    assert alerts["alerts"][0]["detail"]["percent_change"] == 25.0
    assert alerts["alerts"][0]["detail"]["axis_name"] == "RX"
    assert history["history"][0]["event_type"] == "OPENED"
    assert history["history"][0]["detail"]["percent_change"] == 25.0


def test_shad_rubika_dashboard_keeps_source_diagnostics_when_points_table_is_empty(tmp_path, monkeypatch):
    server = _load_dashboard_server()
    points_db = tmp_path / "points.sqlite"

    with sqlite3.connect(points_db) as connection:
        connection.execute("""
            CREATE TABLE points (
                id INTEGER PRIMARY KEY,
                series_id TEXT,
                timestamp_ms INTEGER,
                value INTEGER,
                source TEXT,
                collected_at_utc TEXT,
                processed INTEGER
            )
        """)

    collector_config = {
        "bus": {"sqlite_path": "data/bus/points.sqlite", "table": "points"},
        "series": [
            {
                "series_id": server.SHAD_RUBIKA_SERIES_ID,
                "enabled": True,
                "bus_table": "points",
                "schedule": {"expected_lag_seconds": 300},
            }
        ],
    }
    monkeypatch.setattr(server, "load_config", lambda: collector_config)
    monkeypatch.setattr(server, "load_core_config", lambda: {"series": {}})
    monkeypatch.setattr(
        server, "_resolve",
        lambda relative: points_db if relative == "data/bus/points.sqlite" else tmp_path / relative,
    )
    monkeypatch.setattr(
        server, "_load_baseline_csv",
        lambda: ({}, {"available": False, "path": "baseline.csv", "rows": 0, "error": None}),
    )
    monkeypatch.setattr(server, "read_core_alerts", lambda *args, **kwargs: {"exists": True, "alerts": []})
    monkeypatch.setattr(server, "read_recent_events", lambda *args, **kwargs: {"events": []})
    monkeypatch.setattr(
        server, "_historical_weekday_comparison",
        lambda points: {
            "available": False, "path": "history.csv", "rows": 0,
            "coverage_start": None, "coverage_end": None, "reference_date": None,
            "reference_weekday": None, "reference_dates": [], "matching_points": 0,
            "points": [], "message": "No historical records available.", "error": None,
        },
    )

    result = server.read_shad_rubika_dashboard(180)

    assert result["points"] == []
    assert result["source"]["database"] == "points.sqlite"
    assert result["source"]["table"] == "points"
    assert result["source"]["series_id"] == server.SHAD_RUBIKA_SERIES_ID
    assert result["source"]["match_mode"] == "none"
    assert result["source"]["rows_raw"] == 0
    assert result["source"]["rows_prepared"] == 0
    assert result["source"]["status"] == "empty"


def test_dashboard_core_api_requires_bearer_token_and_post_origin(monkeypatch):
    server = _load_dashboard_server()
    server.API_TOKEN = "unit-test-secret"
    server.HOST = "0.0.0.0"
    server.ALLOWED_ORIGINS = {"https://noc.example"}

    class FakeHandler:
        def __init__(self, headers, client=("10.0.0.5", 1234)):
            self.headers = headers
            self.client_address = client
            self.responses = []

        def send_json(self, status, payload):
            self.responses.append((status, payload))

    unauthorized = FakeHandler({})
    assert server.DashboardHandler._authorize_api_request(
        unauthorized, "/api/core/config"
    ) is False
    assert unauthorized.responses[0][0] == 401

    wrong_origin = FakeHandler({
        "Authorization": "Bearer unit-test-secret",
        "Content-Type": "application/json",
        "Origin": "https://attacker.example",
        "Host": "noc.example",
    })
    assert server.DashboardHandler._authorize_api_request(
        wrong_origin, "/api/core/config", write=True
    ) is False
    assert wrong_origin.responses[0][0] == 403

    allowed = FakeHandler({
        "Authorization": "Bearer unit-test-secret",
        "Content-Type": "application/json",
        "Origin": "https://noc.example",
        "Host": "noc.example",
    })
    assert server.DashboardHandler._authorize_api_request(
        allowed, "/api/core/config", write=True
    ) is True
    assert allowed.responses == []


def test_notify_log_api_filters_and_paginates(tmp_path, monkeypatch):
    import core.config as core_config

    server = _load_dashboard_server()
    database = tmp_path / "notify.sqlite"
    with sqlite3.connect(database) as conn:
        conn.execute(
            """
            CREATE TABLE notify_log (
                id INTEGER PRIMARY KEY,
                event TEXT,
                series_id TEXT,
                severity TEXT,
                ok INTEGER,
                status_code INTEGER,
                created_at_utc TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO notify_log(event,series_id,severity,ok,status_code,created_at_utc) VALUES(?,?,?,?,?,?)",
            [
                ("opened", "A", "critical", 1, 200, "2026-01-01T00:00:00Z"),
                ("updated", "A", "warning", 0, 500, "2026-01-01T00:01:00Z"),
                ("opened", "B", "critical", 1, 202, "2026-01-01T00:02:00Z"),
                ("opened", "A", "warning", 1, 200, "2026-01-01T00:03:00Z"),
            ],
        )
    monkeypatch.setattr(core_config, "load_core_config", lambda: {"notify": {"log_path": str(database)}})
    monkeypatch.setattr(core_config, "resolve_path", lambda path: database)

    first = server.notify_log_api(1, 0, event="opened", series_id="A", ok=True)
    second = server.notify_log_api(1, 1, event="opened", series_id="A", ok=True)

    assert first["total"] == 2
    assert first["count"] == 1
    assert first["has_more"] is True
    assert first["rows"][0]["id"] == 4
    assert second["has_more"] is False
    assert second["rows"][0]["id"] == 1


def test_dashboard_route_modules_dispatch_core_config_and_collector_points(monkeypatch):
    server = _load_dashboard_server()
    monkeypatch.setattr(server.DashboardHandler, "_authorize_api_request", lambda *args, **kwargs: True)
    monkeypatch.setattr(server, "read_core_config_api", lambda: {"ok": True, "route": "core"})
    monkeypatch.setattr(server, "read_recent_points", lambda limit: {"limit": limit, "route": "collector"})

    def handler_for(path):
        handler = object.__new__(server.DashboardHandler)
        handler.path = path
        handler.headers = {}
        handler.client_address = ("127.0.0.1", 0)
        handler.responses = []
        handler.send_json = lambda status, payload: handler.responses.append((status, payload))
        return handler

    core_handler = handler_for("/api/core/config")
    server.DashboardHandler.do_GET(core_handler)
    assert core_handler.responses == [(200, {"ok": True, "route": "core"})]

    collector_handler = handler_for("/api/points?limit=3")
    server.DashboardHandler.do_GET(collector_handler)
    assert collector_handler.responses == [(200, {"limit": 3, "route": "collector"})]


def test_dashboard_core_post_route_is_delegated_to_api_module(monkeypatch):
    import io

    server = _load_dashboard_server()
    monkeypatch.setattr(server.DashboardHandler, "_authorize_api_request", lambda *args, **kwargs: True)
    monkeypatch.setattr(server, "save_core_config_api", lambda payload: {"ok": True, "saved": payload})
    body = b'{"enabled":1}'
    handler = object.__new__(server.DashboardHandler)
    handler.path = "/api/core/config"
    handler.headers = {"Content-Length": str(len(body))}
    handler.client_address = ("127.0.0.1", 0)
    handler.rfile = io.BytesIO(body)
    handler.responses = []
    handler.send_json = lambda status, payload: handler.responses.append((status, payload))

    server.DashboardHandler.do_POST(handler)
    assert handler.responses == [(200, {"ok": True, "saved": {"enabled": 1}})]


def test_table_identifier_validation_is_shared_and_rejects_sql_fragments(monkeypatch):
    server = _load_dashboard_server()

    assert server.IDENTIFIER_RE.fullmatch("points_2026")
    assert server.IDENTIFIER_RE.fullmatch("collector_events")

    monkeypatch.setattr(
        server,
        "load_config",
        lambda: {"bus": {"sqlite_path": "data/bus/points.sqlite", "table": "points; DROP TABLE alerts"}},
    )
    try:
        server.load_points_settings()
    except server.DashboardError as exc:
        assert "Invalid points table name" in str(exc)
    else:
        raise AssertionError("Unsafe SQLite table identifier was accepted")





def test_config_save_serializes_concurrent_writes_with_revision_check(tmp_path, monkeypatch):
    import hashlib
    from concurrent.futures import ThreadPoolExecutor

    server = _load_dashboard_server()
    config_path = tmp_path / "core.json"
    original = {"version": "3.0", "ops_monitor": {}, "defaults": {}, "series": {}}
    config_path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(server, "CORE_CONFIG_PATH", config_path)
    monkeypatch.setattr(server, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        server,
        "load_core_config",
        lambda: json.loads(config_path.read_text(encoding="utf-8")),
    )
    revision = hashlib.sha256(config_path.read_bytes()).hexdigest()

    def save(description):
        document = {**original, "description": description}
        try:
            return server.save_core_config_api({
                "expected_revision": revision,
                "document": document,
            })
        except server.ConfigConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(save, ("operator-A", "operator-B")))

    assert sum(isinstance(result, dict) and result.get("ok") is True for result in results) == 1
    assert results.count("conflict") == 1
    final = json.loads(config_path.read_text(encoding="utf-8"))
    assert final["description"] in {"operator-A", "operator-B"}
    backups = list(tmp_path.glob("core.json.bak.*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == original
