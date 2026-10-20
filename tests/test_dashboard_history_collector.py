from __future__ import annotations

import importlib.util
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _load_dashboard_server():
    server_path = Path(__file__).resolve().parents[1] / "web-dashboard" / "server.py"
    spec = importlib.util.spec_from_file_location("dashboard_server_history_collector_tests", server_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ms(local_datetime):
    return int(local_datetime.timestamp() * 1000)


def _historical_record(server, date_text, slot_index, value):
    local = datetime.strptime(date_text, "%Y-%m-%d").replace(
        hour=(slot_index * 2) // 60,
        minute=(slot_index * 2) % 60,
        tzinfo=server.IRAN,
    )
    return {
        "timestamp_ms": _ms(local),
        "value": value,
        "date": date_text,
        "time": local.strftime("%H:%M"),
        "weekday_index_python": local.weekday(),
        "slot_index": slot_index,
        "label_iran": local.strftime("%H:%M"),
        "datetime_iran": local.strftime("%Y-%m-%d %H:%M:%S"),
    }


def test_historical_comparison_uses_latest_prior_same_weekday_and_slot(monkeypatch):
    server = _load_dashboard_server()
    slot = 270  # 09:00 Iran local time
    records = [
        _historical_record(server, "2026-10-05", slot, 100),
        _historical_record(server, "2026-10-12", slot, 120),
        _historical_record(server, "2026-10-12", slot + 1, 125),
        _historical_record(server, "2026-10-19", slot, 999),  # must not leak into the Monday 19th comparison
    ]
    monkeypatch.setattr(server, "_load_historical_records", lambda: {
        "available": True,
        "path": "data/historical/shad_rubika_traffic_historical.parquet",
        "rows": len(records),
        "coverage_start": records[0]["datetime_iran"],
        "coverage_end": records[-1]["datetime_iran"],
        "error": None,
        "records": records,
    })
    live_dt = datetime(2026, 10, 19, 9, 0, tzinfo=server.IRAN)
    live = [{"timestamp_ms": _ms(live_dt), "slot_index": slot, "value": 130}]

    result = server._historical_weekday_comparison(live)

    assert result["available"] is True
    assert result["reference_date"] == "2026-10-12"
    assert result["reference_weekday"] == "Monday"
    assert result["matching_points"] == 1
    assert result["points"][0]["value"] == 120
    assert result["points"][0]["reference_date"] == "2026-10-12"
    assert result["points"][0]["live_timestamp_ms"] == live[0]["timestamp_ms"]


def test_historical_comparison_reports_missing_parquet_without_crashing(monkeypatch):
    server = _load_dashboard_server()
    monkeypatch.setattr(server, "_load_historical_records", lambda: {
        "available": False,
        "path": "data/historical/shad_rubika_traffic_historical.parquet",
        "rows": 0,
        "coverage_start": None,
        "coverage_end": None,
        "error": "Historical parquet was not found.",
        "records": [],
    })

    result = server._historical_weekday_comparison([])

    assert result["available"] is False
    assert result["points"] == []
    assert result["error"] == "Historical parquet was not found."


def test_collector_status_reports_fresh_persisted_telemetry_and_no_fake_heartbeat(tmp_path, monkeypatch):
    server = _load_dashboard_server()
    points_db = tmp_path / "points.sqlite"
    events_db = tmp_path / "events.sqlite"

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with sqlite3.connect(points_db) as connection:
        connection.execute(
            """
            CREATE TABLE points (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                value INTEGER NOT NULL,
                source TEXT,
                collected_at_utc TEXT,
                processed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        connection.execute(
            "INSERT INTO points(series_id, timestamp_ms, value, source, collected_at_utc, processed) "
            "VALUES(?,?,?,?,?,?)",
            ("SHAD_RUBIKA_TRAFFIC", now_ms - 30_000, 1127457335784, "grafana", now_utc, 1),
        )

    with sqlite3.connect(events_db) as connection:
        connection.execute(
            """
            CREATE TABLE collector_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL,
                event_type TEXT NOT NULL,
                series_id TEXT,
                message TEXT NOT NULL,
                detail_json TEXT,
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO collector_events(level,event_type,series_id,message,detail_json,created_at_utc) "
            "VALUES(?,?,?,?,?,?)",
            ("info", "ping_ok", "SHAD_RUBIKA_TRAFFIC", "Grafana source reachable", "{}", now_utc),
        )

    config = {
        "bus": {"sqlite_path": "data/bus/points.sqlite", "table": "points"},
        "events_store": {"sqlite_path": "data/events/collector_events.sqlite", "table": "collector_events"},
        "poll": {"interval_seconds": 120},
        "series": [{
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "enabled": True,
            "endpoint": "main",
            "schedule": {"expected_lag_seconds": 300, "retry_lag_tolerance_seconds": 60},
        }],
    }
    monkeypatch.setattr(server, "load_config", lambda: config)

    def resolve(relative):
        if relative == "data/bus/points.sqlite":
            return points_db
        if relative == "data/events/collector_events.sqlite":
            return events_db
        raise AssertionError(f"Unexpected configured path: {relative}")

    monkeypatch.setattr(server, "_resolve", resolve)

    result = server._collector_status_payload()

    assert result["overall_state"] == "active"
    assert result["stores"]["points"]["readable"] is True
    assert result["stores"]["events"]["readable"] is True
    assert result["summary"]["points_total"] == 1
    assert result["summary"]["points_pending"] == 0
    assert result["summary"]["points_processed"] == 1
    assert result["series"][0]["series_id"] == "SHAD_RUBIKA_TRAFFIC"
    assert result["series"][0]["status"] == "fresh"
    assert result["process_heartbeat"] == {"available": False, "status": "not_instrumented"}
