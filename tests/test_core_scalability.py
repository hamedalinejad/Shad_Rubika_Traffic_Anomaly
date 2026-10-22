from __future__ import annotations

import csv
from pathlib import Path

import pytest

from core.baseline_store import BaselineStore
from core.reports import _prune_snapshots, _stamp
from core.stores import AlertStore


def _write_baseline(path: Path, rows: list[dict]) -> None:
    fields = ["series_id", "weekday_index", "slot_index", "median", "mad", "p10", "p90"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_baseline_lookup_uses_series_weekday_slot_key_and_returns_copy(tmp_path):
    source = tmp_path / "baseline.csv"
    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 1, "slot_index": 2, "median": 10, "mad": 2, "p10": 5, "p90": 20},
        {"series_id": "B", "weekday_index": 1, "slot_index": 2, "median": 90, "mad": 4, "p10": 50, "p90": 120},
    ])
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(source))

    row_a = store.lookup("A", 1, 2)
    row_b = store.lookup("B", 1, 2)

    assert row_a is not None and row_a["median"] == 10
    assert row_b is not None and row_b["median"] == 90
    assert store.index_size == 2
    row_a["median"] = -1
    assert store.lookup("A", 1, 2)["median"] == 10


def test_baseline_duplicate_keys_keep_first_row_for_compatibility(tmp_path):
    source = tmp_path / "baseline.csv"
    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 1, "slot_index": 2, "median": 10, "mad": 2, "p10": 5, "p90": 20},
        {"series_id": "A", "weekday_index": 1, "slot_index": 2, "median": 99, "mad": 9, "p10": 1, "p90": 100},
    ])
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(source))

    assert store.lookup("A", 1, 2)["median"] == 10
    assert store.index_size == 1


def test_baseline_reload_rebuilds_index_from_updated_file(tmp_path):
    source = tmp_path / "baseline.csv"
    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 0, "slot_index": 3, "median": 10, "mad": 2, "p10": 5, "p90": 20},
    ])
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(source))
    assert store.lookup("A", 0, 3)["median"] == 10

    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 0, "slot_index": 3, "median": 42, "mad": 5, "p10": 10, "p90": 60},
    ])
    store.reload()
    assert store.lookup("A", 0, 3)["median"] == 42


def test_baseline_rejects_missing_key_columns(tmp_path):
    source = tmp_path / "bad.csv"
    source.write_text("series_id,median\nA,10\n", encoding="utf-8")
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(source))

    with pytest.raises(ValueError, match="required columns"):
        store.lookup("A", 0, 0)


def test_processing_failure_ledger_retries_then_quarantines(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    key = ("points_axis_a", 42)

    first = store.record_processing_failure(*key, "AXIS_A", "ValueError: bad sample", max_attempts=3)
    assert first == {"attempts": 1, "max_attempts": 3, "quarantined": False, "status": "RETRYING"}
    store.mark_processing_recovered([key])
    assert store.processing_failures(status="RECOVERED")[0]["bus_id"] == 42

    second = store.record_processing_failure(*key, "AXIS_A", "ValueError: still bad", max_attempts=3)
    third = store.record_processing_failure(*key, "AXIS_A", "ValueError: permanently bad", max_attempts=3)

    assert second["attempts"] == 2 and not second["quarantined"]
    assert third["attempts"] == 3 and third["quarantined"]
    quarantined = store.processing_failures(status="QUARANTINED")
    assert len(quarantined) == 1
    assert quarantined[0]["last_error"] == "ValueError: permanently bad"


def test_report_snapshots_are_hourly_and_old_files_are_pruned(tmp_path):
    assert len(_stamp()) == 11  # YYYYMMDDTHH, so frequent poll cycles overwrite one hourly snapshot.

    old = tmp_path / "alerts_20000101T00.json"
    latest = tmp_path / "alerts_latest.json"
    current = tmp_path / f"summary_{_stamp()}.json"
    old.write_text("{}", encoding="utf-8")
    latest.write_text("{}", encoding="utf-8")
    current.write_text("{}", encoding="utf-8")

    removed = _prune_snapshots(tmp_path, retention_days=7)

    assert removed == 1
    assert not old.exists()
    assert latest.exists()
    assert current.exists()


def test_stale_baseline_point_cannot_resolve_newer_alert(tmp_path):
    from core.pipeline import process_point
    from core.stores import DetectionStore

    class BaselineMustNotBeRead:
        def lookup(self, *_args, **_kwargs):
            raise AssertionError("stale sample should be ignored before baseline lookup")

    class AlertsMustNotBeTouched:
        def resolve_if_open(self, *_args, **_kwargs):
            raise AssertionError("stale sample must not resolve active alerts")

        def open_or_touch(self, *_args, **_kwargs):
            raise AssertionError("stale sample must not create/update alerts")

    store = DetectionStore(tmp_path / "detections.sqlite")
    earlier = 1_800_000_000_000
    later = earlier + 120_000
    assert store.save({
        "bus_id": 2,
        "series_id": "S",
        "timestamp_ms": later,
        "value": 140.0,
        "label": "ANOMALY_HIGH",
        "severity": "warning",
        "agree": 2,
        "detail": {},
    })

    result = process_point(
        {"id": 1, "series_id": "S", "timestamp_ms": earlier, "value": 100.0},
        {"detectors": {}, "alert_policy": {"enabled": True, "min_methods_agree": 1}},
        BaselineMustNotBeRead(),
        store,
        AlertsMustNotBeTouched(),
    )

    assert result["label"] == "STALE_SAMPLE"
    assert result["skip_reason"] == "duplicate_or_out_of_order_timestamp"
