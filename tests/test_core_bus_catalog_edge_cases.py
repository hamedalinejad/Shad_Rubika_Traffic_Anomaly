from __future__ import annotations

import sqlite3

from core.bus_consumer import BusConsumer
from core import catalog


def _make_bus_table(conn, table, rows):
    conn.execute(
        f"""CREATE TABLE {table} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            series_id TEXT NOT NULL,
            timestamp_ms INTEGER NOT NULL,
            value REAL NOT NULL,
            source TEXT,
            collected_at_utc TEXT,
            created_at_utc TEXT,
            processed INTEGER NOT NULL DEFAULT 0
        )"""
    )
    conn.executemany(
        f"INSERT INTO {table} (series_id, timestamp_ms, value) VALUES (?, ?, ?)",
        rows,
    )


def test_latest_point_uses_highest_id_for_equal_timestamps(tmp_path):
    db = tmp_path / "points.sqlite"
    with sqlite3.connect(db) as conn:
        _make_bus_table(conn, "points", [
            ("SERIES_A", 1000, 10.0),
            ("SERIES_A", 1000, 20.0),
        ])

    consumer = BusConsumer(db)
    assert consumer.latest_point("points", "SERIES_A")["value"] == 20.0


def test_fetch_recent_zero_limit_returns_empty_and_positive_limit_is_filled(tmp_path):
    db = tmp_path / "points.sqlite"
    with sqlite3.connect(db) as conn:
        for index, table in enumerate(("points_a", "points_b")):
            _make_bus_table(conn, table, [
                (f"S{index}", 1000 + n, float(n)) for n in range(4)
            ])

    consumer = BusConsumer(db)
    assert consumer.fetch_recent(0, tables=["points_a", "points_b"]) == []
    assert len(consumer.fetch_recent(5, tables=["points_a", "points_b"])) == 5


def test_catalog_preserves_explicit_zero_lag_and_sanitizes_collector_metadata(monkeypatch):
    monkeypatch.setattr(
        catalog,
        "load_collector_config_soft",
        lambda: {
            "bus": [],
            "series": [{
                "series_id": "SERIES_A",
                "enabled": True,
                "bus_table": "bad-name;DROP",
                "priority": 0,
            }],
        },
    )
    result = catalog.build_series_catalog({
        "bus": {"table": "points"},
        "time": {"slot_minutes": 2},
        "ops_monitor": {"enabled": True, "auto_discover_collector_series": True, "expected_lag_seconds": 0},
        "series": {},
    })

    assert result["SERIES_A"]["expected_lag_seconds"] == 0.0
    assert result["SERIES_A"]["bus_table"] == "points"
    assert result["SERIES_A"]["priority"] == 0


def test_collector_string_false_is_not_treated_as_enabled(monkeypatch):
    monkeypatch.setattr(
        catalog,
        "load_collector_config_soft",
        lambda: {
            "bus": {},
            "series": [{"series_id": "SERIES_DISABLED", "enabled": "false"}],
        },
    )
    result = catalog.build_series_catalog({
        "bus": {"table": "points"},
        "time": {"slot_minutes": 2},
        "ops_monitor": {"enabled": True, "auto_discover_collector_series": True},
        "series": {},
    })
    assert "SERIES_DISABLED" not in result
