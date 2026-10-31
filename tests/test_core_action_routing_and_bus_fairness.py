from __future__ import annotations

import sqlite3

from core.bus_consumer import BusConsumer
from core.ops_monitor import apply_ops_actions
from core.stores import AlertStore


def test_atomic_store_accepts_all_open_action_aliases_and_notifies_after_commit(tmp_path, monkeypatch):
    store = AlertStore(tmp_path / "alerts.sqlite")
    delivered = []

    def fake_notify(cfg, **event):
        # All three state transitions must be durable before delivery starts.
        assert len(store.open_alerts(20)) == 3
        delivered.append((cfg, event))
        return {"ok": True}

    import core.notify
    monkeypatch.setattr(core.notify, "notify_alert_event", fake_notify)

    actions = [
        {
            "action": action,
            "series_id": f"SERIES_{index}",
            "direction": "HARD_ZERO" if index == 0 else "DRIFT_UP",
            "severity": "critical",
            "title": f"alert {index}",
            "detail": {"source": action},
        }
        for index, action in enumerate(("open", "open_or_touch", "touch"))
    ]
    counts = apply_ops_actions(
        store,
        actions,
        state_updates={"SERIES_0": {"last_timestamp_ms": 100}},
        core_cfg={"notify": {"webhook": {"enabled": True}}},
    )

    assert counts == {"opened": 3, "updated": 0, "resolved": 0}
    assert len(store.open_alerts(20)) == 3
    assert len(delivered) == 3
    assert [item[1]["event"] for item in delivered] == ["opened"] * 3
    assert store.load_ops_states()["SERIES_0"]["last_timestamp_ms"] == 100


def test_atomic_resolve_does_not_send_webhook(tmp_path, monkeypatch):
    store = AlertStore(tmp_path / "alerts.sqlite")
    store.open_or_touch("S", "DRIFT_UP", "warning", "drift")
    delivered = []

    import core.notify
    monkeypatch.setattr(core.notify, "notify_alert_event", lambda *a, **k: delivered.append(k))

    result = apply_ops_actions(
        store,
        [{"action": "resolve", "series_id": "S", "direction": "DRIFT_UP"}],
        state_updates={},
        core_cfg={"notify": {"webhook": {"enabled": True}}},
    )
    assert result["resolved"] == 1
    assert delivered == []


def test_bus_fetch_pending_rotates_fairly_when_tables_exceed_batch_size(tmp_path):
    db = tmp_path / "points.sqlite"
    conn = sqlite3.connect(db)
    tables = ("points_a", "points_b", "points_c", "points_d")
    for index, table in enumerate(tables):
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
        conn.execute(
            f"INSERT INTO {table} (series_id, timestamp_ms, value) VALUES (?, ?, ?)",
            (f"S{index}", 1000 + index, 1.0),
        )
    conn.commit()
    conn.close()

    consumer = BusConsumer(db, table="points")
    first = consumer.fetch_pending(2, tables=list(tables))
    second = consumer.fetch_pending(2, tables=list(tables))

    assert {row["_table"] for row in first} == {"points_a", "points_b"}
    assert {row["_table"] for row in second} == {"points_c", "points_d"}
    assert len(first) == len(second) == 2


def test_rule_aware_fingerprints_keep_same_direction_alerts_independent(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    first = store.open_or_touch(
        "SERIES", "SPIKE_UP", "warning", "point change",
        detail={"rule": "point_change"},
    )
    second = store.open_or_touch(
        "SERIES", "SPIKE_UP", "critical", "hard clip",
        detail={"rule": "hard_clip"},
    )

    assert first == second == "opened"
    open_rows = store.open_alerts(20)
    assert len(open_rows) == 2
    assert {row["fingerprint"] for row in open_rows} == {
        "SERIES:SPIKE_UP:point_change",
        "SERIES:SPIKE_UP:hard_clip",
    }

    assert store.resolve_if_open(
        "SERIES", "SPIKE_UP", rule="point_change",
        detail={"rule": "point_change", "reason": "recovered"},
    ) == 1
    remaining = store.open_alerts(20)
    assert len(remaining) == 1
    assert remaining[0]["detail_json"].find("hard_clip") >= 0


def test_legacy_rule_alert_migrates_only_when_rule_matches(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    alert_id = None
    with store._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO alerts
               (fingerprint, series_id, direction, severity, status, title, detail_json)
               VALUES (?, ?, ?, ?, 'OPEN', ?, ?)""",
            (
                "SERIES:SPIKE_UP", "SERIES", "SPIKE_UP", "warning",
                "legacy point alert", '{"rule":"point_change"}',
            ),
        )
        alert_id = int(cursor.lastrowid)
        conn.commit()

    assert store.open_or_touch(
        "SERIES", "SPIKE_UP", "warning", "point alert",
        detail={"rule": "point_change"},
    ) == "updated"
    with store._connect() as conn:
        migrated = conn.execute(
            "SELECT fingerprint FROM alerts WHERE id = ?", (alert_id,)
        ).fetchone()
    assert migrated["fingerprint"] == "SERIES:SPIKE_UP:point_change"

    assert store.open_or_touch(
        "SERIES", "SPIKE_UP", "critical", "hard alert",
        detail={"rule": "hard_clip"},
    ) == "opened"
    assert len(store.open_alerts(20)) == 2


def test_resolve_by_alert_id_closes_only_selected_alert(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    store.open_or_touch("SERIES", "SPIKE_UP", "warning", "first", detail={"rule": "point_change"})
    store.open_or_touch("SERIES", "SPIKE_UP", "warning", "second", detail={"rule": "hard_clip"})
    rows = store.open_alerts(20)
    target = next(row for row in rows if row["title"] == "first")

    assert store.resolve_if_open("", alert_id=int(target["id"])) == 1
    remaining = store.open_alerts(20)
    assert len(remaining) == 1
    assert remaining[0]["title"] == "second"


def test_feedback_store_migrates_weak_unique_and_supports_explicit_idempotency(tmp_path):
    from core.feedback import FeedbackStore

    db = tmp_path / "feedback.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE alert_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_id INTEGER,
                fingerprint TEXT,
                series_id TEXT NOT NULL,
                direction TEXT,
                severity TEXT,
                label TEXT NOT NULL,
                note TEXT,
                source TEXT DEFAULT 'cli',
                operator TEXT,
                alert_title TEXT,
                alert_detail_json TEXT,
                created_at_utc TEXT NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                UNIQUE(alert_id, label, created_at_utc)
            )
            """
        )
        conn.execute(
            "INSERT INTO alert_feedback(alert_id, series_id, label) VALUES (7, 'S', 'false_positive')"
        )

    store = FeedbackStore(db)
    with store._connect() as conn:
        old = conn.execute(
            "SELECT series_id, label FROM alert_feedback WHERE alert_id = 7"
        ).fetchone()
        table_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='alert_feedback'"
        ).fetchone()["sql"]
    assert old["series_id"] == "S"
    assert "UNIQUE(alert_id, label, created_at_utc)" not in table_sql

    first = store.record(
        series_id="S", label="false_positive", alert_id=7, idempotency_key="request-1"
    )
    retry = store.record(
        series_id="S", label="false_positive", alert_id=7, idempotency_key="request-1"
    )
    assert first == retry

    append_a = store.record(series_id="S", label="true_positive", alert_id=7)
    append_b = store.record(series_id="S", label="true_positive", alert_id=7)
    assert append_a != append_b
    assert store.stats()["total"] == 4  # preserved legacy row + 1 retry-safe + 2 append-only rows


def test_worker_reindexes_baseline_when_panel_parquet_or_csv_appears(tmp_path):
    from core.baseline_store import BaselineStore
    from core.worker import CoreWorker

    root = tmp_path / "baseline"
    root.mkdir()
    worker = object.__new__(CoreWorker)
    worker.cfg = {
        "baseline": {
            "root": str(root),
            "auto_discover": True,
            "panel_map": {"SERIES_A": "panel_a"},
        }
    }
    worker.baseline = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"})
    worker.baseline.load()
    worker._baseline_signature = worker._baseline_file_signature()
    assert worker.baseline.lookup("SERIES_A", 0, 0) is None

    panel = root / "panel_a"
    panel.mkdir()
    (panel / "baseline_current.csv").write_text(
        "weekday_index,slot_index,median,status,count\n0,0,100,READY,10\n",
        encoding="utf-8",
    )

    assert worker.reload_baseline_if_changed() is True
    assert worker.baseline.lookup("SERIES_A", 0, 0)["median"] == 100
    assert worker.reload_baseline_if_changed() is False


def test_baseline_reload_keeps_previous_index_if_replacement_is_invalid(tmp_path):
    from core.baseline_store import BaselineStore

    root = tmp_path / "baseline"
    panel = root / "panel_a"
    panel.mkdir(parents=True)
    path = panel / "baseline_current.csv"
    path.write_text(
        "weekday_index,slot_index,median,status,count\n0,0,100,READY,10\n",
        encoding="utf-8",
    )
    store = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"})
    store.load()
    assert store.lookup("SERIES_A", 0, 0)["median"] == 100

    path.write_text("bad,columns\n1,2\n", encoding="utf-8")
    store.reload()
    assert store.lookup("SERIES_A", 0, 0)["median"] == 100


def test_regression_comparison_uses_captured_snapshot_points(tmp_path, monkeypatch):
    import core.regression as regression

    snapshot_rows = [{"id": 1, "series_id": "SERIES_A", "timestamp_ms": 1000, "value": 123.0, "_table": "points"}]
    replay_report = {
        "points_scanned": 1,
        "by_series": {
            "SERIES_A": {
                "ops_open_actions": 1,
                "baseline_labels": {"OK": 1},
            }
        },
        "ops_action_samples": [
            {"series_id": "SERIES_A", "direction": "SPIKE_UP", "title": "captured"}
        ],
        "baseline_samples": [],
        "input_points": snapshot_rows,
        "input_source": "live_bus",
        "initial_ops_state": {"SERIES_A": {"last_timestamp_ms": 900, "last_value": 100.0}},
        "tables": ["points"],
    }
    calls = []

    def fake_replay(cfg, *, series_id=None, limit=200, points_override=None, state_override=None):
        calls.append((points_override, state_override))
        return {
            **replay_report,
            "input_points": list(points_override) if points_override is not None else snapshot_rows,
            "input_source": "provided_snapshot" if points_override is not None else "live_bus",
        }

    monkeypatch.setattr(regression, "replay_recent", fake_replay)
    cfg = {
        "regression": {
            "enabled": True,
            "dir": str(tmp_path),
            "default_tag": "immutable",
            "default_limit": 10,
        }
    }
    regression.take_snapshot(cfg, tag="immutable", limit=10)
    result = regression.compare_to_snapshot(cfg, tag="immutable")

    assert calls[0] == (None, None)
    assert calls[1] == (snapshot_rows, replay_report["initial_ops_state"])
    assert result["comparison_input_source"] == "snapshot"
    assert result["comparison_state_source"] == "snapshot"
    assert result["environment_match"] is True
    assert result["gold_ops_actions"] == result["current_ops_actions"] == 1


def test_json_log_formatter_emits_utc_json_and_extra_context():
    import json
    import logging
    from core.logging_util import JsonLogFormatter

    record = logging.LogRecord(
        "core.worker", logging.WARNING, "worker.py", 12,
        "processing failed for %s", ("SERIES_A",), None,
    )
    record.series_id = "SERIES_A"
    record.batch_id = "batch-42"
    payload = json.loads(JsonLogFormatter().format(record))

    assert payload["level"] == "WARNING"
    assert payload["logger"] == "core.worker"
    assert payload["message"] == "processing failed for SERIES_A"
    assert payload["series_id"] == "SERIES_A"
    assert payload["batch_id"] == "batch-42"
    assert payload["timestamp_utc"].endswith("Z")


def test_scheduled_maintenance_runs_once_and_persists_last_success(tmp_path, monkeypatch):
    import json
    from core import maintenance
    from core.worker import CoreWorker

    state_path = tmp_path / "maintenance_state.json"
    worker = object.__new__(CoreWorker)
    worker.cfg = {
        "maintenance": {
            "enabled": True,
            "auto_run": True,
            "interval_hours": 12,
            "state_path": str(state_path),
        }
    }
    calls = []

    def fake_run(cfg, *, dry_run):
        calls.append(dry_run)
        return {"ok": True, "dry_run": dry_run, "actions": [{"deleted": 3}, {"deleted": 2}]}

    monkeypatch.setattr(maintenance, "run_maintenance", fake_run)
    first = worker.run_scheduled_maintenance()
    second = worker.run_scheduled_maintenance()

    assert first["ran"] is True
    assert first["deleted_rows"] == 5
    assert second["ran"] is False
    assert second["reason"] == "interval not elapsed"
    assert calls == [False]
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["deleted_rows"] == 5
    assert saved["interval_hours"] == 12


def test_scheduled_maintenance_is_opt_in_by_default(tmp_path, monkeypatch):
    from core import maintenance
    from core.worker import CoreWorker

    worker = object.__new__(CoreWorker)
    worker.cfg = {"maintenance": {"enabled": True, "auto_run": False}}
    monkeypatch.setattr(
        maintenance, "run_maintenance",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not run")),
    )

    result = worker.run_scheduled_maintenance()
    assert result == {"ran": False, "reason": "automatic maintenance disabled"}


def test_feedback_tune_widens_and_tightens_negative_low_threshold_correctly(monkeypatch):
    import core.feedback_tune as tune

    class FakeFeedback:
        def __init__(self, labels):
            self.labels = labels

        def counts_by_series_and_label(self):
            counts = {}
            for label in self.labels:
                counts[label] = counts.get(label, 0) + 1
            return [
                {"series_id": "S", "label": label, "n": count}
                for label, count in sorted(counts.items())
            ]

    common = {
        "feedback_tune": {
            "enabled": True,
            "min_labels": 5,
            "fp_rate_widen": 0.4,
            "fp_rate_tighten": 0.1,
            "tp_rate_tighten_min": 0.7,
            "widen_factor": 1.25,
            "tighten_factor": 0.9,
            "min_low_pct": -80,
            "max_low_pct": -10,
        },
        "ops_monitor": {
            "point_change": {
                "high_pct": 20,
                "low_pct": -20,
                "critical_pct": 30,
                "warn_after_hits": 1,
                "critical_after_hits": 2,
            }
        },
    }

    monkeypatch.setattr(tune, "open_feedback_store", lambda cfg: FakeFeedback(
        ["false_positive", "false_positive", "false_positive", "true_positive", "expected"]
    ))
    widened = tune.build_tune_plan(common)
    assert widened["changes"][0]["action"] == "widen"
    assert widened["changes"][0]["from"]["low_pct"] == -20.0
    assert widened["changes"][0]["to"]["low_pct"] == -25.0

    monkeypatch.setattr(tune, "open_feedback_store", lambda cfg: FakeFeedback(
        ["true_positive"] * 5
    ))
    tightened = tune.build_tune_plan(common)
    assert tightened["changes"][0]["action"] == "tighten"
    assert tightened["changes"][0]["from"]["low_pct"] == -20.0
    assert tightened["changes"][0]["to"]["low_pct"] == -18.0


def test_drift_checkpoint_restores_and_ignores_duplicate_source_timestamp():
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "mad": 1.0, "status": "READY"}

    cfg = {
        "drift": {
            "enabled": True,
            "method": "ewma",
            "alpha": 0.2,
            "z_threshold": 1.0,
            "warn_after_hits": 1,
            "critical_after_hits": 2,
            "min_median": 1.0,
            "scale_floor_ratio": 0.02,
        }
    }
    engine = DriftEngine(cfg, baseline=Baseline())
    first = engine.evaluate_point(
        series_id="S", value=200.0, weekday_index=0, slot_index=0,
        timestamp_ms=1000,
    )
    assert first[0]["severity"] == "warning"
    snapshot = engine.export_state()

    restarted = DriftEngine(cfg, baseline=Baseline())
    restarted.load_state(snapshot)
    assert restarted.evaluate_point(
        series_id="S", value=200.0, weekday_index=0, slot_index=0,
        timestamp_ms=1000,
    ) == []
    second = restarted.evaluate_point(
        series_id="S", value=200.0, weekday_index=0, slot_index=0,
        timestamp_ms=1120,
    )
    assert second[0]["severity"] == "critical"
    assert restarted.export_state()["S"]["streak"] == 2


def test_multi_window_checkpoint_restores_and_deduplicates_timestamps():
    from core.rules.multi_window import MultiWindowGate

    cfg = {
        "multi_window": {
            "enabled": True,
            "short_slots": 2,
            "long_slots": 3,
            "min_short_breaches": 2,
            "min_long_breaches": 3,
        }
    }
    gate = MultiWindowGate(cfg)

    def action():
        return [{
            "action": "open_or_touch",
            "series_id": "S",
            "direction": "SPIKE_UP",
            "severity": "critical",
            "title": "test",
            "detail": {"rule": "test"},
        }]

    first = gate.filter_actions(action(), timestamp_ms=1000)
    assert first[0]["severity"] == "warning"
    restarted = MultiWindowGate(cfg)
    restarted.load_state(gate.export_state())

    duplicate = restarted.filter_actions(action(), timestamp_ms=1000)
    assert duplicate[0]["severity"] == "warning"
    assert len(restarted.export_state()["history"]["S|SPIKE_UP"]) == 1

    restarted.filter_actions(action(), timestamp_ms=1120)
    third = restarted.filter_actions(action(), timestamp_ms=1240)
    assert third[0]["severity"] == "critical"
    assert len(restarted.export_state()["history"]["S|SPIKE_UP"]) == 3


def test_alert_store_persists_engine_state_checkpoints_atomically(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    store.save_engine_states({
        "drift": {"S": {"streak": 4, "last_timestamp_ms": 123}},
        "multi_window": {"history": {"S|SPIKE_UP": [True, False]}},
    })

    assert store.load_engine_state("drift")["S"]["streak"] == 4
    assert store.load_engine_state("drift")["S"]["last_timestamp_ms"] == 123
    assert store.load_engine_state("multi_window")["history"]["S|SPIKE_UP"] == [True, False]



def test_replay_advances_ops_state_sequentially_and_uses_real_on_point_signature(tmp_path, monkeypatch):
    import core.replay as replay

    monkeypatch.setattr(
        replay,
        "build_series_catalog",
        lambda cfg: {"SERIES_A": {"series_id": "SERIES_A", "interval_seconds": 120}},
    )
    cfg = {
        "bus": {"sqlite_path": str(tmp_path / "missing-points.sqlite"), "table": "points"},
        "stores": {"alerts_sqlite": str(tmp_path / "alerts.sqlite")},
        "time": {"slot_minutes": 2},
        "ops_monitor": {
            "enabled": True,
            "point_change": {
                "enabled": True,
                "high_pct": 20,
                "low_pct": -20,
                "warn_after_hits": 1,
                "critical_after_hits": 2,
                "resolve_after_hits": 2,
            },
        },
        "baseline": {
            "path": str(tmp_path / "missing-baseline.parquet"),
            "csv_fallback": str(tmp_path / "missing-baseline.csv"),
            "root": str(tmp_path / "baseline"),
            "auto_discover": False,
        },
    }
    rows = [
        {"id": 1, "series_id": "SERIES_A", "timestamp_ms": 1_000, "value": 100.0},
        {"id": 2, "series_id": "SERIES_A", "timestamp_ms": 121_000, "value": 125.0},
        {"id": 3, "series_id": "SERIES_A", "timestamp_ms": 241_000, "value": 155.0},
    ]

    report = replay.replay_recent(cfg, points_override=rows, state_override={})
    samples = report["ops_action_samples"]

    assert report["points_scanned"] == 3
    assert "ops_error" not in report["by_series"]["SERIES_A"]
    assert [sample["severity"] for sample in samples] == ["warning", "critical"]
    assert report["initial_ops_state"] == {}
    assert report["input_source"] == "provided_snapshot"


def test_feedback_migration_preserves_existing_idempotency_keys_when_rebuilding(tmp_path):
    from core.feedback import FeedbackStore

    db = tmp_path / "feedback-with-key.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE alert_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_id INTEGER,
                fingerprint TEXT,
                series_id TEXT NOT NULL,
                direction TEXT,
                severity TEXT,
                label TEXT NOT NULL,
                note TEXT,
                source TEXT DEFAULT 'cli',
                operator TEXT,
                alert_title TEXT,
                alert_detail_json TEXT,
                created_at_utc TEXT NOT NULL,
                idempotency_key TEXT,
                UNIQUE(alert_id, label, created_at_utc)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO alert_feedback(
                id, alert_id, series_id, label, created_at_utc, idempotency_key
            ) VALUES (11, 9, 'S', 'false_positive', '2026-01-01T00:00:00Z', 'persist-this-key')
            """
        )

    store = FeedbackStore(db)
    with store._connect() as conn:
        row = conn.execute(
            "SELECT id, idempotency_key FROM alert_feedback WHERE id = 11"
        ).fetchone()
    assert row["idempotency_key"] == "persist-this-key"
    retry_id = store.record(
        series_id="S", label="false_positive", alert_id=9,
        idempotency_key="persist-this-key",
    )
    assert retry_id == 11



def test_regression_environment_fingerprint_detects_baseline_content_and_ignores_secrets(tmp_path):
    import core.regression as regression

    baseline_root = tmp_path / "baseline"
    baseline_root.mkdir()
    baseline_file = baseline_root / "baseline_current.csv"
    baseline_file.write_text("weekday_index,slot_index,median\\n0,0,100\\n", encoding="utf-8")
    cfg = {
        "baseline": {"root": str(baseline_root), "auto_discover": True},
        "notify": {"webhook_token": "never-hash-this-raw-secret"},
        "regression": {"dir": str(tmp_path / "reports")},
    }

    first = regression._environment_fingerprint(cfg)
    same = regression._environment_fingerprint({**cfg, "notify": {"webhook_token": "changed-secret"}})
    assert first["config_sha256"] == same["config_sha256"]
    assert first["baseline_manifest_sha256"] == same["baseline_manifest_sha256"]

    baseline_file.write_text("weekday_index,slot_index,median\\n0,0,200\\n", encoding="utf-8")
    changed = regression._environment_fingerprint(cfg)
    assert changed["baseline_manifest_sha256"] != first["baseline_manifest_sha256"]


def test_regression_can_fail_on_environment_change_when_configured(tmp_path, monkeypatch):
    import core.regression as regression

    snapshot_rows = [{"id": 1, "series_id": "S", "timestamp_ms": 1000, "value": 100.0}]

    def fake_replay(cfg, *, series_id=None, limit=200, points_override=None, state_override=None):
        return {
            "points_scanned": 1,
            "by_series": {"S": {"ops_open_actions": 0, "baseline_labels": {"OK": 1}}},
            "ops_action_samples": [],
            "baseline_samples": [],
            "input_points": list(points_override) if points_override is not None else snapshot_rows,
            "initial_ops_state": {},
        }

    monkeypatch.setattr(regression, "replay_recent", fake_replay)
    baseline_root = tmp_path / "baseline"
    baseline_root.mkdir()
    baseline_file = baseline_root / "baseline_current.csv"
    baseline_file.write_text("median\\n100\\n", encoding="utf-8")
    cfg = {
        "baseline": {"root": str(baseline_root), "auto_discover": True},
        "regression": {
            "enabled": True, "dir": str(tmp_path / "reports"),
            "default_tag": "strict-env", "default_limit": 10,
            "fail_on_environment_change": True,
        },
    }
    regression.take_snapshot(cfg, tag="strict-env", limit=10)
    baseline_file.write_text("median\\n200\\n", encoding="utf-8")

    result = regression.compare_to_snapshot(cfg, tag="strict-env")
    assert result["environment_match"] is False
    assert any("Baseline files" in item for item in result["environment_changes"])
    assert result["fail"] is True
    assert result["pass"] is False



def test_hard_rule_resolve_actions_include_rule_scope():
    from core import constants as C
    from core.rules.hard import HardRulesEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "max": 1000.0, "p90": 900.0}

    engine = HardRulesEngine(
        {
            "hard_rules": {
                "enabled": True,
                "zero": {"enabled": True, "min_median": 50, "abs_epsilon": 1},
                "clip": {"enabled": True, "max_multiplier": 3},
            }
        },
        baseline=Baseline(),
    )

    zero_actions = engine.evaluate_point(
        series_id="S", value=0, weekday_index=0, slot_index=1, timestamp_ms=120_000
    )
    clip_resolve = next(
        action for action in zero_actions
        if action["action"] == "resolve" and action["direction"] == C.DIR_HARD_CLIP
    )
    assert clip_resolve["detail"]["rule"] == C.RULE_HARD_CLIP

    clip_actions = engine.evaluate_point(
        series_id="S", value=5000, weekday_index=0, slot_index=2, timestamp_ms=240_000
    )
    zero_resolve = next(
        action for action in clip_actions
        if action["action"] == "resolve" and action["direction"] == C.DIR_HARD_ZERO
    )
    assert zero_resolve["detail"]["rule"] == C.RULE_HARD_ZERO


def test_drift_resolve_actions_include_rule_scope():
    from core import constants as C
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "mad": 1.0}

    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "ewma",
                "alpha": 0.5,
                "z_threshold": 3.0,
                "warn_after_hits": 1,
                "resolve_after_ok_hits": 1,
            }
        },
        baseline=Baseline(),
    )
    actions = engine.evaluate_point(
        series_id="S", value=100, weekday_index=0, slot_index=1, timestamp_ms=120_000
    )
    resolves = [
        action for action in actions
        if action["action"] == "resolve"
    ]
    assert {action["direction"] for action in resolves} == {
        C.DIR_DRIFT_UP, C.DIR_DRIFT_DOWN
    }
    assert all(action["detail"]["rule"] == C.RULE_DRIFT_EWMA for action in resolves)


def test_atomic_rule_scoped_resolve_does_not_close_same_direction_other_rule(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    store.open_or_touch(
        "S", "DRIFT_UP", "warning", "EWMA",
        detail={"rule": "drift_ewma"},
    )
    store.open_or_touch(
        "S", "DRIFT_UP", "warning", "other detector",
        detail={"rule": "other_detector"},
    )

    counts = apply_ops_actions(
        store,
        [{
            "action": "resolve",
            "series_id": "S",
            "direction": "DRIFT_UP",
            "detail": {"rule": "drift_ewma", "reason": "recovered"},
        }],
        state_updates={},
    )

    assert counts["resolved"] == 1
    remaining = store.open_alerts(20)
    assert len(remaining) == 1
    assert remaining[0]["title"] == "other detector"



def test_drift_both_mode_resolves_both_detector_fingerprints_on_recovery(tmp_path):
    from core import constants as C
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "mad": 1.0}

    store = AlertStore(tmp_path / "alerts.sqlite")
    store.open_or_touch(
        "S", C.DIR_DRIFT_UP, "warning", "EWMA",
        detail={"rule": C.RULE_DRIFT_EWMA},
    )
    store.open_or_touch(
        "S", C.DIR_DRIFT_UP, "warning", "CUSUM",
        detail={"rule": C.RULE_DRIFT_CUSUM},
    )
    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "both",
                "alpha": 0.5,
                "z_threshold": 3.0,
                "cusum_k": 0.5,
                "cusum_h": 5.0,
                "warn_after_hits": 1,
                "resolve_after_ok_hits": 3,
            }
        },
        baseline=Baseline(),
    )

    for index in range(1, 3):
        interim = engine.evaluate_point(
            series_id="S", value=100, weekday_index=0, slot_index=index,
            timestamp_ms=index * 120_000,
        )
        assert not any(action["action"] == "resolve" for action in interim)
        assert len(store.open_alerts(20)) == 2

    actions = engine.evaluate_point(
        series_id="S", value=100, weekday_index=0, slot_index=3, timestamp_ms=360_000
    )
    assert {
        action["detail"]["rule"]
        for action in actions
        if action["action"] == "resolve"
    } == {C.RULE_DRIFT_EWMA, C.RULE_DRIFT_CUSUM}

    counts = apply_ops_actions(store, actions, state_updates={})
    assert counts["resolved"] == 2
    assert store.open_alerts(20) == []


def test_drift_both_mode_attributes_signal_to_detector_that_triggered(tmp_path):
    from core import constants as C
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "mad": 1.0}

    store = AlertStore(tmp_path / "alerts.sqlite")
    store.open_or_touch(
        "S", C.DIR_DRIFT_UP, "warning", "stale CUSUM",
        detail={"rule": C.RULE_DRIFT_CUSUM},
    )
    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "both",
                "alpha": 0.5,
                "z_threshold": 3.0,
                "cusum_k": 0.5,
                "cusum_h": 10_000.0,
                "warn_after_hits": 1,
            }
        },
        baseline=Baseline(),
    )

    actions = engine.evaluate_point(
        series_id="S", value=110, weekday_index=0, slot_index=1, timestamp_ms=120_000
    )
    opened = next(action for action in actions if action["action"] == "open_or_touch")
    assert opened["detail"]["rule"] == C.RULE_DRIFT_EWMA
    assert any(
        action["action"] == "resolve"
        and action["direction"] == C.DIR_DRIFT_UP
        and action["detail"]["rule"] == C.RULE_DRIFT_CUSUM
        for action in actions
    )

    counts = apply_ops_actions(store, actions, state_updates={})
    assert counts["resolved"] == 1
    current = store.open_alerts(20)
    assert len(current) == 1
    assert current[0]["detail_json"].find(C.RULE_DRIFT_EWMA) >= 0



def test_drift_recovery_streak_survives_restart(tmp_path):
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "mad": 1.0}

    cfg = {
        "drift": {
            "enabled": True,
            "method": "ewma",
            "alpha": 0.5,
            "z_threshold": 3.0,
            "warn_after_hits": 1,
            "resolve_after_ok_hits": 3,
        }
    }
    engine = DriftEngine(cfg, baseline=Baseline())
    signal = engine.evaluate_point(
        series_id="S", value=110, weekday_index=0, slot_index=0, timestamp_ms=1000
    )
    assert any(action["action"] == "open_or_touch" for action in signal)

    neutral = engine.evaluate_point(
        series_id="S", value=100, weekday_index=0, slot_index=1, timestamp_ms=1120
    )
    assert neutral == []
    assert engine.export_state()["S"]["ok_streak"] == 1

    restarted = DriftEngine(cfg, baseline=Baseline())
    restarted.load_state(engine.export_state())
    neutral = restarted.evaluate_point(
        series_id="S", value=100, weekday_index=0, slot_index=2, timestamp_ms=1240
    )
    assert neutral == []
    assert restarted.export_state()["S"]["ok_streak"] == 2

    recovered = restarted.evaluate_point(
        series_id="S", value=100, weekday_index=0, slot_index=3, timestamp_ms=1360
    )
    resolves = [action for action in recovered if action["action"] == "resolve"]
    assert len(resolves) == 4
    assert restarted.export_state()["S"]["ok_streak"] == 3


def test_drift_shadow_mode_applies_only_to_selected_rule():
    from core import constants as C
    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, series_id, weekday_index, slot_index):
            return {"median": 100.0, "mad": 1.0}

    engine = DriftEngine(
        {
            "drift": {
                "enabled": True,
                "method": "both",
                "alpha": 0.5,
                "z_threshold": 3.0,
                "cusum_k": 0.5,
                "cusum_h": 10_000.0,
                "warn_after_hits": 1,
            },
            "shadow_mode": {
                "enabled": True,
                "apply_to_rules": [C.RULE_DRIFT_EWMA],
            },
        },
        baseline=Baseline(),
    )
    actions = engine.evaluate_point(
        series_id="S", value=110, weekday_index=0, slot_index=1, timestamp_ms=120_000
    )
    opened = next(action for action in actions if action["action"] == "open_or_touch")
    assert opened["detail"]["rule"] == C.RULE_DRIFT_EWMA
    assert opened["severity"] == C.SEV_INFO


def test_detection_store_latest_timestamp_cache_tracks_successful_inserts(tmp_path, monkeypatch):
    from core.stores import DetectionStore

    store = DetectionStore(tmp_path / "detections.sqlite")
    assert store.latest_timestamp("S") is None
    monkeypatch.setattr(
        store,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("cached lookup opened SQLite")),
    )
    assert store.latest_timestamp("S") is None

    # Use a fresh instance to verify successful inserts advance the cache.
    store = DetectionStore(tmp_path / "other-detections.sqlite")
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
    assert store.latest_timestamp("S") == 1_800_000_000_000
    assert store.save({**row, "bus_id": 2, "timestamp_ms": 1_800_000_120_000}) is True
    assert store.latest_timestamp("S") == 1_800_000_120_000
    assert store.save({**row, "bus_id": 3, "timestamp_ms": 1_800_000_060_000}) is True
    assert store.latest_timestamp("S") == 1_800_000_120_000


def test_baseline_pipeline_rejects_out_of_order_samples_before_lookup(tmp_path):
    from core.pipeline import process_point
    from core.stores import AlertStore, DetectionStore

    class BaselineMustNotBeRead:
        def lookup(self, *_args, **_kwargs):
            raise AssertionError("stale sample should be rejected before baseline lookup")

    detections = DetectionStore(tmp_path / "detections.sqlite")
    alerts = AlertStore(tmp_path / "alerts.sqlite")
    latest = 1_800_000_120_000
    assert detections.save({
        "bus_id": 2,
        "series_id": "S",
        "timestamp_ms": latest,
        "value": 140.0,
        "label": "ANOMALY_HIGH",
        "severity": "warning",
        "agree": 2,
        "detail": {},
    })

    result = process_point(
        {"id": 1, "series_id": "S", "timestamp_ms": latest - 120_000, "value": 100.0},
        {"detectors": {}, "alert_policy": {"enabled": True, "min_methods_agree": 1}},
        BaselineMustNotBeRead(),
        detections,
        alerts,
    )

    assert result["label"] == "STALE_SAMPLE"
    assert result["skip_reason"] == "duplicate_or_out_of_order_timestamp"
    assert alerts.open_alerts(20) == []


def test_report_streams_all_open_alerts_and_caps_json_payload(tmp_path):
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
            f"fp-{index}",
            f"S{index}",
            "SPIKE_UP" if critical else "OTHER",
            "critical" if critical else "warning",
            "OPEN",
            f"Alert {index}",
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
    assert latest["critical_count"] == 13
    assert latest["warning_count"] == 1192
    assert latest["truncated"] is True
    assert len(latest["alerts"]) == 500
    assert len(open_rows) == 1205
    assert len(critical_rows) == 13


def test_report_snapshot_retention_preserves_latest_files(tmp_path):
    from core.reports import _prune_snapshots, _stamp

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


def test_baseline_pipeline_rejects_non_finite_observation_before_storage(tmp_path):
    import math

    from core.pipeline import process_point
    from core.stores import AlertStore, DetectionStore

    class BaselineMustNotBeRead:
        def lookup(self, *_args, **_kwargs):
            raise AssertionError("non-finite observation reached baseline lookup")

    detections = DetectionStore(tmp_path / "detections.sqlite")
    alerts = AlertStore(tmp_path / "alerts.sqlite")
    result = process_point(
        {"id": 1, "series_id": "S", "timestamp_ms": 1_800_000_000_000, "value": math.nan},
        {"detectors": {}, "alert_policy": {"enabled": True, "min_methods_agree": 1}},
        BaselineMustNotBeRead(), detections, alerts,
    )

    assert result["label"] == "INVALID_SAMPLE"
    assert result["skip_reason"] == "non_finite_sample_value"
    assert detections.recent(10) == []
    assert alerts.open_alerts(10) == []


def test_drift_engine_does_not_store_non_finite_residuals():
    import math

    from core.rules.drift import DriftEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {"median": 100.0, "mad": 2.0}

    engine = DriftEngine(
        {"drift": {"enabled": True, "method": "ewma", "alpha": 0.2, "z_threshold": 2.5}},
        baseline=Baseline(),
    )
    actions = engine.evaluate_point(
        series_id="S", value=math.nan, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000,
    )

    assert actions == []
    assert engine.export_state() == {}


def test_hard_rules_ignore_non_finite_observations():
    import math

    from core.rules.hard import HardRulesEngine

    class Baseline:
        def lookup(self, *_args, **_kwargs):
            return {"median": 1000.0, "max": 2000.0, "p99": 1800.0}

    engine = HardRulesEngine({"hard_rules": {"enabled": True}}, baseline=Baseline())
    assert engine.evaluate_point(
        series_id="S", value=math.inf, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000,
    ) == []

def test_drift_rejects_non_finite_baseline_statistics():
    import math

    from core.rules.drift import DriftEngine

    class Baseline:
        def __init__(self, median, mad):
            self.median = median
            self.mad = mad

        def lookup(self, *_args, **_kwargs):
            return {"median": self.median, "mad": self.mad}

    cfg = {"drift": {"enabled": True, "method": "ewma", "alpha": 0.2, "z_threshold": 2.5}}
    for median, mad in ((math.nan, 2.0), (math.inf, 2.0), (100.0, math.nan), (100.0, math.inf), (100.0, -1.0)):
        engine = DriftEngine(cfg, baseline=Baseline(median, mad))
        actions = engine.evaluate_point(
            series_id="S", value=120.0, weekday_index=0, slot_index=0, timestamp_ms=1_800_000_000_000,
        )
        assert actions == []
        assert engine.export_state() == {}

def test_regression_fails_when_collector_configuration_changes(tmp_path, monkeypatch):
    import json
    import core.regression as regression

    collector_path = tmp_path / "collector.json"
    monkeypatch.setattr(regression, "COLLECTOR_CONFIG_PATH", collector_path)
    points = [{"id": 1, "series_id": "S", "timestamp_ms": 1_800_000_000_000, "value": 100.0}]

    def fake_replay(cfg, *, series_id=None, limit=200, points_override=None, state_override=None):
        return {
            "points_scanned": 1,
            "by_series": {"S": {"ops_open_actions": 0, "baseline_labels": {"OK": 1}}},
            "ops_action_samples": [],
            "baseline_samples": [],
            "input_points": list(points_override) if points_override is not None else points,
            "initial_ops_state": {},
        }

    monkeypatch.setattr(regression, "replay_recent", fake_replay)
    cfg = {
        "baseline": {"root": str(tmp_path / "baseline")},
        "regression": {
            "dir": str(tmp_path / "reports"),
            "default_tag": "collector-env",
            "default_limit": 5,
            "fail_on_environment_change": True,
        },
    }
    collector_path.write_text(json.dumps({"series": [{"series_id": "S", "enabled": True}]}), encoding="utf-8")
    regression.take_snapshot(cfg, tag="collector-env", limit=5)

    collector_path.write_text(json.dumps({"series": [{"series_id": "S", "enabled": False}]}), encoding="utf-8")
    result = regression.compare_to_snapshot(cfg, tag="collector-env")

    assert result["environment_match"] is False
    assert "Collector configuration changed since snapshot" in result["environment_changes"]
    assert result["fail"] is True
    assert result["pass"] is False



def test_baseline_explicit_panel_mapping_has_precedence_over_legacy_root_file(tmp_path):
    from core.baseline_store import BaselineStore

    root = tmp_path / "baseline"
    panel = root / "panel_a"
    panel.mkdir(parents=True)
    (panel / "baseline_current.csv").write_text(
        "weekday_index,slot_index,median,status,count\n0,0,100,READY,20\n",
        encoding="utf-8",
    )
    root.mkdir(exist_ok=True)
    (root / "baseline_current.csv").write_text(
        "series_id,weekday_index,slot_index,median,status,count\nSERIES_A,0,0,999,READY,99\n",
        encoding="utf-8",
    )

    store = BaselineStore(root=str(root), panel_map={"SERIES_A": "panel_a"})
    store.load()

    # Explicit panel_map is loaded before legacy root fallback and must win.
    assert store.lookup("SERIES_A", 0, 0)["median"] == 100


def test_baseline_store_rejects_invalid_slot_keys_and_keeps_valid_rows(tmp_path):
    from core.baseline_store import BaselineStore

    root = tmp_path / "baseline"
    root.mkdir()
    (root / "baseline_current.csv").write_text(
        "series_id,weekday_index,slot_index,median,status,count\n"
        "S,0,0,100,READY,10\n"
        "S,7,1,200,READY,10\n"
        "S,1,1440,300,READY,10\n"
        "S,1,1.5,400,READY,10\n"
        "S,1.0,2.0,500,READY,10\n",
        encoding="utf-8",
    )

    store = BaselineStore(root=str(root), auto_discover=False)
    store.load()

    assert store.lookup("S", 0, 0)["median"] == 100
    assert store.lookup("S", 1, 2)["median"] == 500
    assert store.lookup("S", 7, 1) is None
    assert store.lookup("S", 1, 1440) is None
    assert store.lookup("S", 1, 1) is None
    source = store.sources()[0]
    assert source["rows_indexed"] == 2
    assert source["invalid_keys"] == 3


def test_baseline_store_duplicate_keys_are_first_write_wins(tmp_path):
    from core.baseline_store import BaselineStore

    root = tmp_path / "baseline"
    root.mkdir()
    (root / "baseline_current.csv").write_text(
        "series_id,weekday_index,slot_index,median,status,count\n"
        "S,0,0,100,READY,10\n"
        "S,0,0,999,READY,99\n",
        encoding="utf-8",
    )

    store = BaselineStore(root=str(root), auto_discover=False)
    store.load()

    assert store.lookup("S", 0, 0)["median"] == 100
    assert store.sources()[0]["duplicates_skipped"] == 1



def test_dashboard_core_detections_preserve_fractional_measurement_values(tmp_path, monkeypatch):
    import sqlite3
    import sys
    from datetime import datetime, timezone
    from pathlib import Path

    dashboard_root = Path(__file__).resolve().parents[1] / "web-dashboard"
    if str(dashboard_root) not in sys.path:
        sys.path.insert(0, str(dashboard_root))
    from dashboard_api import core_services

    # core_services is invoked by server.py with its runtime dependencies injected.
    # Supply the same narrow bindings for this direct service-level test.
    monkeypatch.setattr(core_services, "sqlite3", sqlite3, raising=False)
    monkeypatch.setattr(core_services, "datetime", datetime, raising=False)
    monkeypatch.setattr(core_services, "IRAN", timezone.utc, raising=False)
    monkeypatch.setattr(core_services, "DashboardError", RuntimeError, raising=False)
    monkeypatch.setattr(core_services, "utc_now", lambda: "2026-10-30T00:00:00Z", raising=False)

    db = tmp_path / "detections.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE detections (
                id INTEGER PRIMARY KEY,
                bus_id INTEGER,
                series_id TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                value REAL NOT NULL,
                weekday_index INTEGER,
                slot_index INTEGER,
                label TEXT NOT NULL,
                severity TEXT NOT NULL,
                agree INTEGER NOT NULL,
                baseline_status TEXT,
                detail_json TEXT,
                created_at_utc TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO detections (
                id, series_id, timestamp_ms, value, label, severity,
                agree, created_at_utc
            ) VALUES (1, 'S', 1800000000000, 12.75, 'ANOMALY_HIGH',
                      'warning', 2, '2026-10-30T00:00:00Z')
            """
        )
    monkeypatch.setattr(core_services, "core_store_paths", lambda: (db, db))

    result = core_services.read_core_detections(10)

    assert result["count"] == 1
    assert result["detections"][0]["value"] == 12.75


def test_unknown_downstream_action_is_rejected_instead_of_silently_dropped(tmp_path):
    import pytest

    store = AlertStore(tmp_path / "alerts.sqlite")
    action = {
        "action": "open_alert_v2",
        "series_id": "SERIES_A",
        "direction": "SPIKE_UP",
        "severity": "critical",
        "title": "must not disappear",
    }

    with pytest.raises(ValueError, match="Unsupported Core alert action"):
        apply_ops_actions(store, [action], state_updates={"SERIES_A": {"last_timestamp_ms": 1000}})

    assert store.open_alerts(20) == []
    assert store.load_ops_states() == {}


def test_fallback_action_dispatcher_rejects_unknown_action(tmp_path):
    import pytest

    class LegacyStore:
        def open_or_touch(self, *args, **kwargs):
            raise AssertionError("unknown action must not reach the store")

        def resolve_if_open(self, *args, **kwargs):
            raise AssertionError("unknown action must not reach the store")

    with pytest.raises(ValueError, match="Unsupported Core alert action"):
        apply_ops_actions(
            LegacyStore(),
            [{"action": "notify_only", "series_id": "S", "direction": "SPIKE_UP"}],
        )


def test_multi_window_seeds_missed_data_on_unique_wall_clock_buckets_only():
    from core.rules.multi_window import MultiWindowGate

    gate = MultiWindowGate({
        "multi_window": {
            "enabled": True,
            "short_slots": 2,
            "long_slots": 3,
            "min_short_breaches": 2,
            "min_long_breaches": 3,
        }
    })

    # Source observations deliberately do not seed MISSING; that engine uses
    # a wall-clock cadence because there may be no source timestamps to ingest.
    gate.begin_observation("S", 10_000)
    assert "S|MISSING" not in gate.export_state()["history"]

    # Multiple polling cycles in the same source-cadence bucket count once.
    gate.record_missing_observation("S", 120_000, breached=True)
    gate.record_missing_observation("S", 120_000, breached=True)
    history = gate.export_state()["history"]["S|MISSING"]
    assert history == [True]

    # A recovery / healthy observation in a later bucket contributes False.
    gate.record_missing_observation("S", 240_000, breached=False)
    gate.record_missing_observation("S", 360_000, breached=True)
    assert gate.export_state()["history"]["S|MISSING"] == [True, False, True]
    assert gate.confirmed("S", "MISSING") is False
    gate.record_missing_observation("S", 480_000, breached=True)
    assert gate.confirmed("S", "MISSING") is True

    # Replayed wall-clock buckets cannot append a second observation.
    gate.record_missing_observation("S", 480_000, breached=True)
    assert gate.export_state()["history"]["S|MISSING"] == [False, True, True]
