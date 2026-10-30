from __future__ import annotations

import pandas as pd

from core.baseline_store import BaselineStore


def test_baseline_store_skips_non_finite_and_inconsistent_statistics(tmp_path):
    root = tmp_path / "baseline"
    panel = root / "panel_a"
    panel.mkdir(parents=True)
    path = panel / "baseline_current.csv"
    pd.DataFrame([
        {"weekday_index": 0, "slot_index": 1, "median": 100, "mad": 5, "p10": 80, "p25": 90, "p75": 110, "p90": 120, "min": 70, "max": 130, "count": 20, "status": "READY"},
        {"weekday_index": 0, "slot_index": 2, "median": float("inf"), "mad": 5, "p10": 80, "p90": 120, "count": 20, "status": "READY"},
        {"weekday_index": 0, "slot_index": 3, "median": 100, "mad": -1, "p10": 80, "p90": 120, "count": 20, "status": "READY"},
        {"weekday_index": 0, "slot_index": 4, "median": 100, "mad": 5, "p10": 110, "p90": 120, "count": 20, "status": "READY"},
        {"weekday_index": 0, "slot_index": 5, "median": 100, "mad": 5, "p10": 80, "p90": 120, "count": 20.5, "status": "READY"},
    ]).to_csv(path, index=False)

    store = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"}, auto_discover=False)
    store.load()

    assert store.lookup("SERIES_A", 0, 1)["median"] == 100.0
    assert store.lookup("SERIES_A", 0, 2) is None
    assert store.lookup("SERIES_A", 0, 3) is None
    assert store.lookup("SERIES_A", 0, 4) is None
    assert store.lookup("SERIES_A", 0, 5) is None
    assert store.sources()[0]["rows_indexed"] == 1
    assert store.sources()[0]["invalid_values"] == 4


def test_baseline_store_preserves_missing_optional_statistics_for_detector_skip(tmp_path):
    root = tmp_path / "baseline"
    panel = root / "panel_a"
    panel.mkdir(parents=True)
    pd.DataFrame([
        {"weekday_index": 1, "slot_index": 12, "median": 100, "p10": 80, "p90": 120, "status": "READY"}
    ]).to_csv(panel / "baseline_current.csv", index=False)

    store = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"}, auto_discover=False)
    store.load()
    row = store.lookup("SERIES_A", 1, 12)

    assert row is not None
    assert row["mad"] is None
    assert row["p10"] == 80.0
    assert row["p90"] == 120.0
