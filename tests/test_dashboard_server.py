import importlib.util
import sqlite3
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
