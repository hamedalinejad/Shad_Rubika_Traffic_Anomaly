from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from core.baseline_store import BaselineStore
from src.baseline import BaselineBuilder
from src.baseline_creator import _build_panel_specs
from src.config import MIN_SAMPLES_READY, BASELINE_COLUMNS
from core.baseline_contract import minimum_ready_samples_from_config
from src.panel_context import PanelContext
import src.panel_context as panel_context_module
from src.prepare_historical import HistoricalDataPreparer
from src.utils import WEEKDAY_MAP


def test_panel_specs_use_core_folder_map_not_query_filename(tmp_path: Path):
    queries = tmp_path / "queries"
    queries.mkdir()
    (queries / "shad_traffic_query.json").write_text(
        json.dumps({"queries": [{"rawSql": "SELECT 1"}]}), encoding="utf-8"
    )
    history_config = {
        "source": {
            "queries_dir": str(queries),
            "panel_files": ["shad_traffic_query.json"],
            "series_catalog": [{
                "query_file": "shad_traffic_query.json",
                "series_id": "SHAD_RUBIKA_TRAFFIC",
                "panel_title": "SHAD-Traffic",
            }],
        }
    }
    core_config = {
        "baseline": {"panel_map": {"SHAD_RUBIKA_TRAFFIC": "shad_traffic"}}
    }

    assert _build_panel_specs(history_config, core_config) == [{
        "query_file": "shad_traffic_query.json",
        "series_id": "SHAD_RUBIKA_TRAFFIC",
        "panel_folder": "shad_traffic",
        "panel_title": "SHAD-Traffic",
    }]


def test_panel_specs_reject_active_series_without_core_mapping(tmp_path: Path):
    queries = tmp_path / "queries"
    queries.mkdir()
    (queries / "panel.json").write_text("{}", encoding="utf-8")
    history_config = {
        "source": {
            "queries_dir": str(queries),
            "panel_files": ["panel.json"],
            "series_catalog": [{
                "query_file": "panel.json",
                "series_id": "UNMAPPED_SERIES",
            }],
        }
    }

    try:
        _build_panel_specs(history_config, {"baseline": {"panel_map": {}}})
    except RuntimeError as exc:
        assert "panel_map" in str(exc)
    else:
        raise AssertionError("Missing Core panel mapping must be rejected")


def test_noninteractive_date_range_uses_actual_latest_historical_date():
    preparer = object.__new__(HistoricalDataPreparer)
    preparer.df = pd.DataFrame({
        "timestamp_ms": [1, 2, 3],
        "value": [10, 20, 30],
        "datetime_iran": pd.to_datetime([
            "2026-01-01T00:01:00+03:30",
            "2026-03-02T12:01:00+03:30",
            "2026-10-30T23:59:00+03:30",
        ]),
        "date": ["2026-01-01", "2026-03-02", "2026-10-30"],
    })
    preparer.quality_report = {}

    result = preparer.stage4_filter_range(
        start_date="2026-01-01", end_date=None, interactive=False
    )

    assert result["date"].min() == "2026-01-01"
    assert result["date"].max() == "2026-10-30"
    assert preparer.quality_report["filter_start"] == "2026-01-01"
    assert preparer.quality_report["filter_end"] == "2026-10-30"


def test_gap_filler_fills_only_one_or_two_missing_samples(tmp_path: Path):
    folder = "panel_a"
    context = PanelContext(
        panel_key=folder,
        series_id="PANEL_A",
        raw_dir=tmp_path / "raw" / folder,
        historical_dir=tmp_path / "historical" / folder,
        baseline_dir=tmp_path / "baseline" / folder,
        reports_dir=tmp_path / "reports" / folder,
    )
    context.ensure_output_dirs()
    preparer = HistoricalDataPreparer(panel=context)
    path = context.historical_parquet()

    # Three separate, bounded gaps: 1, 2, and 3 absent grid points.
    start = (1_783_197_000_000 // 120_000) * 120_000
    timestamps = [
        start,
        start + 120_000,
        start + 360_000,   # 1 missing sample
        start + 720_000,   # 2 missing samples
        start + 1_200_000, # 3 missing samples — must remain untouched
    ]
    pd.DataFrame({
        "series_id": ["PANEL_A"] * len(timestamps),
        "timestamp_ms": timestamps,
        "value": [100, 110, 130, 160, 200],
    }).to_parquet(path, index=False)

    result = preparer.fill_gaps(method="linear", max_missing_points=2)
    actual = set(result["timestamp_ms"].astype("int64").tolist())

    assert len(result) == 8
    assert start + 240_000 in actual
    assert start + 480_000 in actual
    assert start + 600_000 in actual
    assert start + 840_000 not in actual
    assert start + 960_000 not in actual
    assert start + 1_080_000 not in actual
    assert result["timestamp_ms"].is_monotonic_increasing


def test_automatic_baseline_window_is_last_120_days(tmp_path: Path):
    folder = "panel_a"
    context = PanelContext(
        panel_key=folder,
        series_id="PANEL_A",
        raw_dir=tmp_path / "raw" / folder,
        historical_dir=tmp_path / "historical" / folder,
        baseline_dir=tmp_path / "baseline" / folder,
        reports_dir=tmp_path / "reports" / folder,
    )
    context.ensure_output_dirs()

    iran = timezone(timedelta(hours=3, minutes=30))
    first = datetime(2026, 1, 1, 0, 1, tzinfo=iran)
    rows = []
    for offset in range(150):
        local = first + timedelta(days=offset)
        rows.append({
            "series_id": "PANEL_A",
            "timestamp_ms": int(local.timestamp() * 1000),
            "value": 1000 + offset,
            "year": local.year,
            "month": local.month,
            "date": local.strftime("%Y-%m-%d"),
            "weekday_index": WEEKDAY_MAP[local.weekday()],
            "slot_index": 0,
        })
    pd.DataFrame(rows).to_parquet(context.historical_parquet(), index=False)

    builder = BaselineBuilder(panel=context, window_days=120)
    builder.load_historical()
    builder.apply_window()
    table = builder.compute_baseline()

    expected_start = rows[-1]["timestamp_ms"] - 120 * 86_400_000
    assert builder.meta["window_days"] == 120
    assert int(builder.meta["window_start_ts"]) >= expected_start
    assert builder.meta["window_end"] == rows[-1]["date"]
    assert not table.empty
    assert builder.meta["ready_slots"] > 0


def test_core_baseline_store_loads_creator_output_using_core_panel_map(tmp_path: Path):
    root = tmp_path / "data" / "baseline"
    panel_dir = root / "shad_traffic"
    panel_dir.mkdir(parents=True)
    pd.DataFrame([{
        "series_id": "SHAD_RUBIKA_TRAFFIC",
        "weekday_index": 0,
        "slot_index": 10,
        "count": 18,
        "median": 100,
        "mad": 5,
        "mean": 101,
        "std": 8,
        "p10": 90,
        "p25": 95,
        "p75": 105,
        "p90": 110,
        "iqr": 10,
        "min": 80,
        "max": 120,
        "status": "READY",
    }]).to_parquet(panel_dir / "baseline_current.parquet", index=False)

    store = BaselineStore(
        root=str(root),
        panel_map={"SHAD_RUBIKA_TRAFFIC": "shad_traffic"},
        auto_discover=False,
    )
    store.load()

    row = store.lookup("SHAD_RUBIKA_TRAFFIC", 0, 10)
    assert row is not None
    assert row["median"] == 100.0
    assert row["status"] == "READY"


def test_baseline_ready_threshold_is_three_from_canonical_config():
    config_path = Path(__file__).resolve().parents[1] / "config" / "baseline.json"
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    assert payload["min_samples_ready"] == 3
    assert minimum_ready_samples_from_config(payload) == 3
    assert MIN_SAMPLES_READY == 3


def test_baseline_builder_uses_configured_schema_without_legacy_mean_columns(tmp_path: Path):
    folder = "panel_schema"
    context = PanelContext(
        panel_key=folder,
        series_id="PANEL_SCHEMA",
        raw_dir=tmp_path / "raw" / folder,
        historical_dir=tmp_path / "historical" / folder,
        baseline_dir=tmp_path / "baseline" / folder,
        reports_dir=tmp_path / "reports" / folder,
    )
    context.ensure_output_dirs()
    iran = timezone(timedelta(hours=3, minutes=30))
    dates = [datetime(2026, 9, 5 + 7 * index, 0, 1, tzinfo=iran) for index in range(3)]
    rows = [{
        "series_id": "PANEL_SCHEMA",
        "timestamp_ms": int(value.timestamp() * 1000),
        "value": 100 + index * 10,
        "year": value.year,
        "month": value.month,
        "date": value.strftime("%Y-%m-%d"),
        "weekday_index": WEEKDAY_MAP[value.weekday()],
        "slot_index": 0,
    } for index, value in enumerate(dates)]
    pd.DataFrame(rows).to_parquet(context.historical_parquet(), index=False)

    builder = BaselineBuilder(panel=context, window_days=60, min_samples=3)
    builder.load_historical()
    builder.apply_window()
    baseline = builder.compute_baseline()

    assert not baseline.empty
    assert baseline.columns.tolist() == BASELINE_COLUMNS
    assert "mean" not in baseline.columns
    assert "std" not in baseline.columns
    assert int(baseline.iloc[0]["count"]) == 3
    assert baseline.iloc[0]["status"] == "READY"


def test_panel_context_resolves_series_id_from_canonical_registry_folder(monkeypatch):
    monkeypatch.setattr(
        panel_context_module,
        "list_registered_baseline_folders",
        lambda enabled_only=True: [{
            "panel_folder": "shad_traffic",
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "panel_title": "SHAD-Traffic",
            "axis_name": "Traffic",
            "query_file": "shad_traffic_query.json",
        }],
    )
    context = panel_context_module.build_panel_context("SHAD_TRAFFIC", require_raw=False)
    assert context.panel_key == "shad_traffic"
    assert context.series_id == "SHAD_RUBIKA_TRAFFIC"
