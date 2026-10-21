from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from core.baseline_store import BaselineStore
from core.bus_consumer import BusConsumer
from core.detectors.base import DetectionHit
from core.policy import evaluate_policy


def test_baseline_lookup_uses_validated_key_index_and_missing_returns_none(tmp_path):
    baseline_path = tmp_path / "baseline.csv"
    pd.DataFrame([
        {"series_id": "SERIES_A", "weekday_index": 2, "slot_index": 10,
         "median": 100.0, "mad": 5.0, "p10": 80.0, "p90": 120.0, "status": "READY"},
        {"series_id": "SERIES_A", "weekday_index": 2, "slot_index": 11,
         "median": 110.0, "mad": 6.0, "p10": 90.0, "p90": 130.0, "status": "READY"},
    ]).to_csv(baseline_path, index=False)

    store = BaselineStore(str(tmp_path / "missing.parquet"), str(baseline_path))
    first = store.lookup("SERIES_A", 2, 10)
    second = store.lookup("SERIES_A", 2, 11)

    assert first is not None and first["median"] == 100.0
    assert second is not None and second["median"] == 110.0
    assert store.lookup("SERIES_A", 2, 12) is None
    assert store.load() is store.load()


def test_baseline_duplicate_keys_fail_loudly_instead_of_selecting_arbitrary_row(tmp_path):
    baseline_path = tmp_path / "baseline.csv"
    pd.DataFrame([
        {"series_id": "SERIES_A", "weekday_index": 2, "slot_index": 10, "median": 100},
        {"series_id": "SERIES_A", "weekday_index": 2, "slot_index": 10, "median": 200},
    ]).to_csv(baseline_path, index=False)
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(baseline_path))

    with pytest.raises(ValueError, match="duplicate"):
        store.lookup("SERIES_A", 2, 10)


def test_policy_surfaces_mixed_direction_instead_of_using_registry_order():
    hits = [
        DetectionHit("high_vote", "HIGH", 3.0, "high", {}),
        DetectionHit("low_vote", "LOW", 2.0, "low", {}),
        DetectionHit("normal_vote", "OK", 0.0, "normal", {}),
    ]
    decision = evaluate_policy(
        hits,
        {"enabled": True, "min_methods_agree": 2,
         "severities": {"critical_when": "all_agree", "warning_when": "min_agree"}},
    )

    assert decision["label"] == "ANOMALY_MIXED"
    assert decision["severity"] == "warning"
    assert decision["should_alert"] is True
    assert decision["evidence"]["active_methods"] == 3


def _create_bus_table(conn: sqlite3.Connection, table: str, rows: list[tuple[int, str, int, float]]):
    conn.execute(
        f"""CREATE TABLE {table} (
            id INTEGER PRIMARY KEY, series_id TEXT NOT NULL, timestamp_ms INTEGER NOT NULL,
            value REAL NOT NULL, source TEXT, collected_at_utc TEXT, created_at_utc TEXT,
            processed INTEGER NOT NULL DEFAULT 0
        )"""
    )
    conn.executemany(
        f"INSERT INTO {table}(id,series_id,timestamp_ms,value,processed) VALUES(?,?,?,?,0)",
        rows,
    )


def test_bus_consumer_orders_by_source_timestamp_and_marks_table_local_ids(tmp_path):
    db = tmp_path / "bus.sqlite"
    with sqlite3.connect(db) as conn:
        _create_bus_table(conn, "points_a", [
            (1, "A", 1000, 1.0), (2, "A", 3000, 3.0), (3, "A", 5000, 5.0)
        ])
        _create_bus_table(conn, "points_b", [
            (1, "B", 2000, 2.0), (2, "B", 4000, 4.0), (3, "B", 6000, 6.0)
        ])

    bus = BusConsumer(db, table="points_a")
    batch = bus.fetch_pending(limit=3, tables=["points_a", "points_b"])
    assert [(row["_table"], row["timestamp_ms"]) for row in batch] == [
        ("points_a", 1000), ("points_b", 2000), ("points_a", 3000)
    ]

    bus.mark_processed_grouped([("points_a", 1), ("points_b", 1)])
    assert bus.stats_many(["points_a", "points_b"]) == {
        "pending": 4, "total": 6, "processed": 2
    }


def test_latest_points_reads_latest_per_series_across_tables(tmp_path):
    db = tmp_path / "bus.sqlite"
    with sqlite3.connect(db) as conn:
        _create_bus_table(conn, "points_a", [
            (1, "A", 1000, 1.0), (2, "A", 3000, 3.0), (3, "OTHER", 9000, 9.0)
        ])
        _create_bus_table(conn, "points_b", [
            (1, "B", 2000, 2.0), (2, "B", 4000, 4.0)
        ])

    bus = BusConsumer(db, table="points_a")
    latest = bus.latest_points({"points_a": ["A"], "points_b": ["B", "NEVER"]})
    assert latest[("points_a", "A")]["timestamp_ms"] == 3000
    assert latest[("points_b", "B")]["value"] == 4.0
    assert ("points_b", "NEVER") not in latest
