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
