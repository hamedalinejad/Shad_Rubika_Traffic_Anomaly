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


def _create_bus_table(db_path: Path, table: str) -> None:
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            f"""
            CREATE TABLE {table} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                value REAL NOT NULL,
                source TEXT,
                collected_at_utc TEXT,
                created_at_utc TEXT,
                processed INTEGER NOT NULL DEFAULT 0
            )
            """
        )


def _insert_bus_points(db_path: Path, table: str, series_id: str, values: list[float]) -> None:
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            f"INSERT INTO {table} (series_id, timestamp_ms, value, processed) VALUES (?, ?, ?, 0)",
            [(series_id, 1_800_000_000_000 + index * 120_000, value) for index, value in enumerate(values)],
        )


def test_bus_consumer_fairly_interleaves_rows_across_tables(tmp_path):
    from core.bus_consumer import BusConsumer

    db = tmp_path / "bus.sqlite"
    _create_bus_table(db, "points_a")
    _create_bus_table(db, "points_b")
    _insert_bus_points(db, "points_a", "A", [1, 2, 3])
    _insert_bus_points(db, "points_b", "B", [10, 20, 30])
    bus = BusConsumer(db)

    rows = bus.fetch_pending(4, ["points_a", "points_b"])

    assert [(row["_table"], row["id"]) for row in rows] == [
        ("points_a", 1), ("points_b", 1), ("points_a", 2), ("points_b", 2)
    ]


def test_bus_consumer_rotates_tables_when_table_count_exceeds_batch_size(tmp_path):
    from core.bus_consumer import BusConsumer

    db = tmp_path / "bus.sqlite"
    for table in ("points_a", "points_b", "points_c"):
        _create_bus_table(db, table)
        _insert_bus_points(db, table, table.upper(), [1])
    bus = BusConsumer(db)

    first = bus.fetch_pending(2, ["points_a", "points_b", "points_c"])
    second = bus.fetch_pending(2, ["points_a", "points_b", "points_c"])

    first_tables = {row["_table"] for row in first}
    second_tables = {row["_table"] for row in second}
    assert first_tables == {"points_a", "points_b"}
    assert second_tables == {"points_a", "points_c"}
    assert len(first) == 2 and len(second) == 2


def test_bus_consumer_batches_latest_points_and_stats_for_multiple_tables(tmp_path):
    from core.bus_consumer import BusConsumer

    db = tmp_path / "bus.sqlite"
    _create_bus_table(db, "points_a")
    _create_bus_table(db, "points_b")
    _insert_bus_points(db, "points_a", "A", [1, 2, 3])
    _insert_bus_points(db, "points_b", "B", [10, 20])
    bus = BusConsumer(db)

    latest = bus.latest_points_by_table({"points_a": ["A", "MISSING"], "points_b": ["B"]})
    stats = bus.stats_many(["points_a", "points_b"])

    assert latest[("points_a", "A")]["value"] == 3
    assert ("points_a", "MISSING") not in latest
    assert latest[("points_b", "B")]["value"] == 20
    assert stats == {"pending": 5, "total": 5, "processed": 0}

    bus.mark_processed_grouped([("points_a", 1), ("points_b", 1)])
    assert bus.stats_many(["points_a", "points_b"]) == {
        "pending": 3, "total": 5, "processed": 2
    }


def test_detection_store_ignores_only_duplicate_idempotency_key(tmp_path):
    import sqlite3

    from core.stores import DetectionStore

    store = DetectionStore(tmp_path / "detections.sqlite")
    row = {
        "bus_id": 1,
        "series_id": "S",
        "timestamp_ms": 1_800_000_000_000,
        "value": 100.0,
        "label": "NORMAL",
        "severity": "none",
        "agree": 0,
        "detail": {},
    }
    assert store.save(row) is True
    assert store.save({**row, "bus_id": 2}) is False

    with pytest.raises(sqlite3.IntegrityError):
        store.save({**row, "series_id": None})


def test_worker_commits_all_point_alerts_and_states_once_per_cycle(tmp_path, monkeypatch):
    import time

    from core import worker as worker_module
    from core.worker import CoreWorker

    db = tmp_path / "bus.sqlite"
    _create_bus_table(db, "points_a")
    now_ms = int(time.time() * 1000)
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO points_a (series_id, timestamp_ms, value, processed) VALUES (?, ?, ?, 0)",
            [
                ("S", now_ms - 241_000, 100.0),
                ("S", now_ms - 121_000, 130.0),
                ("S", now_ms - 1_000, 170.0),
            ],
        )

    monkeypatch.setattr(worker_module, "_monitored_catalog", lambda _cfg: [
        {
            "series_id": "S",
            "bus_table": "points_a",
            "interval_seconds": 120,
            "expected_lag_seconds": 600,
            "panel_title": "Test metric",
            "priority": 1,
        }
    ])
    cfg = {
        "bus": {"sqlite_path": str(db), "table": "points_a", "batch_size": 10},
        "baseline": {"path": str(tmp_path / "missing.parquet")},
        "stores": {
            "detections_sqlite": str(tmp_path / "detections.sqlite"),
            "alerts_sqlite": str(tmp_path / "alerts.sqlite"),
            "reports_dir": str(tmp_path / "reports"),
        },
        "worker": {"batch_size": 10, "poll_seconds": 1, "max_processing_attempts": 3},
        "time": {"slot_minutes": 2},
        "series": {},
        "baseline_detect": {"enabled": False},
        "ops_monitor": {
            "enabled": True,
            "expected_lag_seconds": 0,
            "point_change": {
                "enabled": True,
                "high_pct": 20,
                "low_pct": -20,
                "warn_after_hits": 1,
                "critical_after_hits": 2,
                "max_comparison_gap_slots": 1.5,
            },
            "missing_data": {
                "enabled": True,
                "warn_after_missed_slots": 2,
                "critical_after_missed_slots": 3,
                "never_seen_warn_after_seconds": 600,
                "never_seen_critical_after_seconds": 900,
                "lag_slack_seconds": 120,
            },
            "flatline": {"enabled": False},
        },
    }
    core = CoreWorker(cfg)

    # A single service loop can re-enter its own lock for each cycle, but
    # another CoreWorker object targeting that same database must be rejected.
    lock_path = core.alerts.db_path.with_name(core.alerts.db_path.name + ".cycle.lock")
    second_worker = CoreWorker(cfg)
    with core.exclusive_service_lock():
        assert lock_path.exists()
        with core._exclusive_cycle_lock():
            assert lock_path.exists()
        with pytest.raises(RuntimeError, match="Another Core process is already active"):
            with second_worker._exclusive_cycle_lock():
                pass
    assert not lock_path.exists()

    calls = []
    original = core.alerts.apply_ops_actions_with_state

    def counted_batch(actions, state_updates):
        calls.append((list(actions), dict(state_updates)))
        return original(actions, state_updates)

    core.alerts.apply_ops_actions_with_state = counted_batch
    stats = core.run_once()

    assert stats["processed"] == 3
    assert stats["bus"]["pending"] == 0
    assert stats["processing_seconds"] >= 0
    assert stats["throughput_points_per_second"] >= 0
    assert stats["batch_capacity_utilization"] == 0.3
    assert stats["batch_full"] is False
    assert stats["cycle_seconds"] >= stats["processing_seconds"]
    assert len(calls) == 1
    alert = core.alerts.open_alerts(10)[0]
    assert alert["series_id"] == "S"
    assert alert["direction"] == "SPIKE_UP"
    assert alert["severity"] == "critical"
    assert core.alerts.load_ops_states()["S"]["last_value"] == 170.0


def test_repository_core_config_passes_startup_validation():
    from core.config import load_core_config

    cfg = load_core_config()
    assert cfg["worker"]["max_processing_attempts"] == 5
    assert cfg["ops_monitor"]["point_change"]["critical_after_hits"] == 2


def test_core_config_rejects_impossible_escalation_thresholds(tmp_path):
    import json

    from core.config import load_core_config

    path = tmp_path / "core.json"
    path.write_text(json.dumps({
        "worker": {"batch_size": 10, "poll_seconds": 1},
        "ops_monitor": {
            "point_change": {
                "enabled": True,
                "warn_after_hits": 4,
                "critical_after_hits": 2,
            }
        },
    }), encoding="utf-8")

    with pytest.raises(ValueError, match="critical_after_hits must be >= warn_after_hits"):
        load_core_config(path)


def test_core_config_rejects_non_finite_and_non_positive_worker_values(tmp_path):
    import json

    from core.config import load_core_config

    path = tmp_path / "core.json"
    path.write_text(json.dumps({
        "worker": {"batch_size": 0, "poll_seconds": float("nan")},
    }), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid Core configuration"):
        load_core_config(path)


def test_bus_consumer_refills_batch_capacity_from_active_tables(tmp_path):
    from core.bus_consumer import BusConsumer

    db = tmp_path / "bus.sqlite"
    _create_bus_table(db, "points_busy")
    _create_bus_table(db, "points_idle")
    _insert_bus_points(db, "points_busy", "BUSY", list(range(1, 9)))
    bus = BusConsumer(db)

    rows = bus.fetch_pending(4, ["points_busy", "points_idle"])

    assert len(rows) == 4
    assert [row["id"] for row in rows] == [1, 2, 3, 4]
    assert all(row["_table"] == "points_busy" for row in rows)


def test_report_json_snapshots_are_atomic_valid_and_use_exact_alert_counts(tmp_path):
    import json

    from core.reports import write_core_cycle_report
    from core.stores import AlertStore

    alerts_db = tmp_path / "alerts.sqlite"
    reports_dir = tmp_path / "reports"
    alerts = AlertStore(alerts_db)
    alerts.open_or_touch("S1", "SPIKE_UP", "warning", "High traffic", {"value": 130})
    alerts.open_or_touch("S2", "MISSING", "critical", "No data", {"missed_slots": 3})
    alerts.open_or_touch("S3", "OTHER", "warning", "Other warning", {})
    alerts.resolve_if_open("S3", "OTHER", detail={"reason": "test"})

    cfg = {"stores": {
        "alerts_sqlite": str(alerts_db),
        "reports_dir": str(reports_dir),
        "ledger_batch_size": 10,
        "snapshot_retention_days": 7,
    }}
    write_core_cycle_report(cfg, alerts, {
        "fetched": 0, "processed": 0, "errors": 0, "ops_actions": 0,
        "monitored_series": 2, "bus": {"total": 100, "total_exact": False},
    })

    latest = json.loads((reports_dir / "alerts_latest.json").read_text(encoding="utf-8"))
    summary = json.loads((reports_dir / "summary_latest.json").read_text(encoding="utf-8"))

    assert latest["open_count"] == 2
    assert latest["critical_count"] == 1
    assert latest["warning_count"] == 1
    assert latest["critical_signal_count"] == 2
    assert latest["truncated"] is False
    assert summary["stats"]["open_alerts"] == 2
    assert summary["stats"]["critical_alerts"] == 1
    assert (reports_dir / "alerts_ledger.csv").is_file()
    assert (reports_dir / f"alerts_{_stamp()}.json").is_file()
    assert (reports_dir / f"summary_{_stamp()}.json").is_file()


def test_baseline_store_automatically_reloads_changed_file(tmp_path):
    import os

    source = tmp_path / "baseline.csv"
    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 1, "slot_index": 2, "median": 10, "mad": 2, "p10": 5, "p90": 20},
    ])
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(source))
    assert store.lookup("A", 1, 2)["median"] == 10
    assert store.reload_if_changed() is False

    old_stat = source.stat()
    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 1, "slot_index": 2, "median": 42, "mad": 5, "p10": 10, "p90": 60},
    ])
    os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))

    assert store.reload_if_changed() is True
    assert store.lookup("A", 1, 2)["median"] == 42


def test_baseline_store_keeps_last_good_index_when_hot_reload_fails(tmp_path):
    source = tmp_path / "baseline.csv"
    _write_baseline(source, [
        {"series_id": "A", "weekday_index": 1, "slot_index": 2, "median": 10, "mad": 2, "p10": 5, "p90": 20},
    ])
    store = BaselineStore(str(tmp_path / "missing.parquet"), str(source))
    assert store.lookup("A", 1, 2)["median"] == 10

    source.write_text("series_id,median\nA,10\n", encoding="utf-8")
    with pytest.raises(ValueError, match="required columns"):
        store.reload_if_changed()
    assert store.lookup("A", 1, 2)["median"] == 10


def test_latest_points_lookup_chunks_large_series_catalog(tmp_path):
    from core.bus_consumer import BusConsumer

    db = tmp_path / "bus.sqlite"
    _create_bus_table(db, "points_large")
    _insert_bus_points(db, "points_large", "SERIES_0", [1, 2])
    bus = BusConsumer(db)
    series_ids = [f"SERIES_{i}" for i in range(1100)]

    latest = bus.latest_points_by_table({"points_large": series_ids})

    assert latest[("points_large", "SERIES_0")]["value"] == 2
    assert len(latest) == 1


def test_report_streams_full_open_set_but_caps_json_payload(tmp_path):
    import csv
    import json
    import sqlite3

    from core.reports import write_core_cycle_report
    from core.stores import AlertStore

    alerts_db = tmp_path / "alerts.sqlite"
    reports_dir = tmp_path / "reports"
    store = AlertStore(alerts_db)
    rows = []
    for index in range(1205):
        critical = index % 100 == 0
        rows.append((
            f"fp-{index}", f"S{index}", "SPIKE_UP" if critical else "OTHER",
            "critical" if critical else "warning", "OPEN", f"Alert {index}",
        ))
    with sqlite3.connect(alerts_db) as conn:
        conn.executemany(
            """
            INSERT INTO alerts (fingerprint, series_id, direction, severity, status, title)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    write_core_cycle_report(
        {
            "stores": {
                "alerts_sqlite": str(alerts_db),
                "reports_dir": str(reports_dir),
                "ledger_batch_size": 5000,
                "snapshot_retention_days": 7,
            }
        },
        store,
        {"fetched": 0, "processed": 0, "errors": 0, "ops_actions": 0},
    )

    latest = json.loads((reports_dir / "alerts_latest.json").read_text(encoding="utf-8"))
    with (reports_dir / "alerts_open.csv").open(encoding="utf-8", newline="") as handle:
        open_rows = list(csv.DictReader(handle))
    with (reports_dir / "alerts_critical.csv").open(encoding="utf-8", newline="") as handle:
        critical_rows = list(csv.DictReader(handle))

    assert latest["open_count"] == 1205
    assert latest["truncated"] is True
    assert len(latest["alerts"]) == 500
    assert len(open_rows) == 1205
    assert len(critical_rows) == 13


def test_detection_store_caches_latest_timestamp_and_updates_cache_on_save(tmp_path, monkeypatch):
    from core.stores import DetectionStore

    store = DetectionStore(tmp_path / "detections.sqlite")
    assert store.latest_timestamp("S") is None

    # After the first read, an already-known series should not need another SQL connection.
    monkeypatch.setattr(store, "_connect", lambda: (_ for _ in ()).throw(AssertionError("unexpected database lookup")))
    assert store.latest_timestamp("S") is None

    # Restore a fresh instance to verify successful inserts advance its hot-path cache.
    store = DetectionStore(tmp_path / "other-detections.sqlite")
    assert store.save({
        "bus_id": 1, "series_id": "S", "timestamp_ms": 1_800_000_000_000,
        "value": 10.0, "label": "NORMAL", "severity": "none", "agree": 0, "detail": {},
    })
    assert store.latest_timestamp("S") == 1_800_000_000_000
    assert store.save({
        "bus_id": 2, "series_id": "S", "timestamp_ms": 1_800_000_120_000,
        "value": 12.0, "label": "NORMAL", "severity": "none", "agree": 0, "detail": {},
    })
    assert store.latest_timestamp("S") == 1_800_000_120_000


def test_core_config_rejects_unknown_detector_and_invalid_robust_threshold(tmp_path):
    import json

    from core.config import load_core_config

    path = tmp_path / "core.json"
    path.write_text(json.dumps({
        "defaults": {
            "detectors": {
                "l2_robust_z": {"enabled": True, "z_threshold": 0},
                "l2_robust": {"enabled": True},
            },
            "alert_policy": {"enabled": True, "min_methods_agree": 1},
        }
    }), encoding="utf-8")

    with pytest.raises(ValueError) as exc:
        load_core_config(path)
    assert "z_threshold must be > 0" in str(exc.value)
    assert "l2_robust is not registered" in str(exc.value)


def test_core_config_rejects_numeric_prefix_table_name(tmp_path):
    import json

    from core.config import load_core_config

    path = tmp_path / "core.json"
    path.write_text(json.dumps({"bus": {"table": "123points"}}), encoding="utf-8")

    with pytest.raises(ValueError, match="bus.table must start with"):
        load_core_config(path)
