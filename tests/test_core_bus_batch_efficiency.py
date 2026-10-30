from __future__ import annotations

import sqlite3

from core.bus_consumer import BusConsumer


def _make_bus_db(path, table_rows):
    conn = sqlite3.connect(path)
    for table, rows in table_rows.items():
        conn.execute(
            f"""CREATE TABLE {table} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                value INTEGER NOT NULL,
                collected_at_utc TEXT,
                created_at_utc TEXT,
                processed INTEGER NOT NULL DEFAULT 0,
                UNIQUE(series_id, timestamp_ms)
            )"""
        )
        conn.execute(f"CREATE INDEX idx_{table}_pending ON {table}(processed, id)")
        conn.execute(
            f"CREATE INDEX idx_{table}_series_ts ON {table}(series_id, timestamp_ms)"
        )
        for series_id, timestamp, value, processed in rows:
            conn.execute(
                f"""INSERT INTO {table}
                    (series_id, timestamp_ms, value, processed)
                    VALUES (?, ?, ?, ?)""",
                (series_id, timestamp, value, processed),
            )
    conn.commit()
    conn.close()


def test_pending_batch_reclaims_unused_quota_from_idle_tables(tmp_path):
    db = tmp_path / "bus.sqlite"
    _make_bus_db(db, {
        "points_a": [(f"A{i}", i, i, 0) for i in range(5)],
        "points_b": [("B0", 10, 10, 0)],
        "points_c": [],
    })
    consumer = BusConsumer(db)
    rows = consumer.fetch_pending(6, tables=["points_a", "points_b", "points_c"])

    assert len(rows) == 6
    assert sum(row["_table"] == "points_a" for row in rows) == 5
    assert sum(row["_table"] == "points_b" for row in rows) == 1
    assert sum(row["_table"] == "points_c" for row in rows) == 0


def test_latest_points_by_table_uses_latest_timestamp_per_series(tmp_path):
    db = tmp_path / "bus.sqlite"
    _make_bus_db(db, {
        "points_a": [
            ("SERIES_A", 100, 1, 1),
            ("SERIES_A", 200, 2, 1),
            ("SERIES_B", 150, 3, 1),
        ],
        "points_b": [
            ("SERIES_C", 90, 4, 1),
            ("SERIES_C", 210, 5, 1),
        ],
    })
    consumer = BusConsumer(db)
    rows = consumer.latest_points_by_table({
        "points_a": ["SERIES_A", "SERIES_B", "MISSING"],
        "points_b": ["SERIES_C"],
    })

    assert rows[("points_a", "SERIES_A")]["timestamp_ms"] == 200
    assert rows[("points_a", "SERIES_B")]["value"] == 3
    assert rows[("points_b", "SERIES_C")]["timestamp_ms"] == 210
    assert ("points_a", "MISSING") not in rows


def test_stats_many_aggregates_tables_and_labels_fast_total_as_approximate(tmp_path):
    db = tmp_path / "bus.sqlite"
    _make_bus_db(db, {
        "points_a": [("A", 10, 1, 1), ("B", 20, 2, 0)],
        "points_b": [("C", 30, 3, 1)],
    })
    consumer = BusConsumer(db)

    exact = consumer.stats_many(["points_a", "points_b"], exact_total=True)
    fast = consumer.stats_many(["points_a", "points_b"], exact_total=False)

    assert exact == {"pending": 1, "total": 3, "processed": 2}
    assert fast["pending"] == 1
    assert fast["total"] == 3
    assert fast["processed"] == 2
    assert fast["total_exact"] is False
