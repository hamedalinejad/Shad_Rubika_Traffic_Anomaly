from __future__ import annotations

import pandas as pd

from core.baseline_store import MIN_BASELINE_READY_SAMPLES, BaselineStore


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
        {"weekday_index": 1, "slot_index": 12, "median": 100, "p10": 80, "p90": 120, "count": 7, "status": "READY"}
    ]).to_csv(panel / "baseline_current.csv", index=False)

    store = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"}, auto_discover=False)
    store.load()
    row = store.lookup("SERIES_A", 1, 12)

    assert row is not None
    assert row["mad"] is None
    assert row["p10"] == 80.0
    assert row["p90"] == 120.0



def test_baseline_store_infers_legacy_status_but_downgrades_unproven_ready_rows(tmp_path):
    root = tmp_path / "baseline"
    panel = root / "panel_a"
    panel.mkdir(parents=True)
    pd.DataFrame([
        # A legacy row without status is READY only when its count proves it.
        {"weekday_index": 0, "slot_index": 1, "median": 100, "mad": 3, "p10": 80, "p90": 120, "count": 7},
        {"weekday_index": 0, "slot_index": 2, "median": 100, "mad": 3, "p10": 80, "p90": 120, "count": 3},
        # A falsely-labelled READY row is downgraded when it lacks enough samples.
        {"weekday_index": 0, "slot_index": 3, "median": 100, "mad": 3, "p10": 80, "p90": 120, "count": 6, "status": "READY"},
    ]).to_csv(panel / "baseline_current.csv", index=False)

    store = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"}, auto_discover=False)
    store.load()

    ready = store.lookup("SERIES_A", 0, 1)
    insufficient_legacy = store.lookup("SERIES_A", 0, 2)
    insufficient_labelled = store.lookup("SERIES_A", 0, 3)

    assert ready["status"] == "READY"
    assert ready["status_inferred"] is True
    assert insufficient_legacy["status"] == "INSUFFICIENT"
    assert insufficient_legacy["status_inferred"] is True
    assert insufficient_labelled["status"] == "INSUFFICIENT"
    assert insufficient_labelled["status_downgrade_reason"] == "ready_below_min_samples"
    source = store.sources()[0]
    assert source["status_inferred_rows"] == 2
    assert source["status_downgraded_rows"] == 1
    assert source["insufficient_rows"] == 2
    assert source["min_samples_ready"] == 7



def test_core_and_builder_share_configured_minimum_ready_samples():
    import json
    from pathlib import Path

    from src.config import MIN_SAMPLES_READY

    config_path = Path(__file__).resolve().parents[1] / "config" / "baseline.json"
    configured = json.loads(config_path.read_text(encoding="utf-8"))["min_samples_ready"]
    assert MIN_BASELINE_READY_SAMPLES == MIN_SAMPLES_READY == configured
