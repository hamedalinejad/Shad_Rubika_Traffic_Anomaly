from __future__ import annotations

import sqlite3
from pathlib import Path

from collector_v4.baseline_source import read_graph_raw_points_for_analysis
from collector_v4.storage import GraphStore


def test_raw_analysis_reader_keeps_hot_cold_and_excluded_rows(tmp_path):
    graph = {
        "graph_id": "TEST_RAW_ANALYSIS",
        "series_id": "SHAD_RUBIKA_SESSIONS",
        "display_name": "Test Sessions",
        "query_file": "unused.sql",
        "itemid": 123,
    }
    store = GraphStore(graph, root=tmp_path / "data" / "graphs", initialize=True)
    for path, value, quality in (
        (store.hot_path, 10.0, "accepted"),
        (store.cold_path, 11.0, "conflict"),
    ):
        with sqlite3.connect(path) as connection:
            connection.execute(
                """INSERT INTO raw_points(
                    timestamp_ms,value,value_raw,collected_at_utc,
                    source_lag_seconds,grid_status,query_hash
                ) VALUES(?,?,?,?,?,?,?)""",
                (1_700_000_000_000, value, value, "2026-01-01T00:00:00Z", 2.0, quality, "q"),
            )
            connection.commit()

    rows, audit = read_graph_raw_points_for_analysis(
        graph,
        project_root=tmp_path,
        lower_ms=1_699_999_000_000,
        upper_ms=1_700_001_000_000,
    )
    assert len(rows) == 2
    assert {row["source_store"] for row in rows} == {"hot", "cold"}
    assert audit["quality_counts"] == {"accepted": 1, "conflict": 1}
    assert audit["read_only"] is True
