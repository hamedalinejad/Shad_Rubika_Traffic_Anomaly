from __future__ import annotations

from core.stores import AlertStore


def test_processing_failure_attempts_quarantine_at_configured_limit(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")

    first = store.record_processing_failure(
        "points_a", 17, "SERIES_A", "ValueError: malformed metric", max_attempts=3
    )
    second = store.record_processing_failure(
        "points_a", 17, "SERIES_A", "ValueError: malformed metric", max_attempts=3
    )
    third = store.record_processing_failure(
        "points_a", 17, "SERIES_A", "ValueError: malformed metric", max_attempts=3
    )

    assert (first["attempts"], first["status"], first["quarantined"]) == (1, "RETRYING", False)
    assert (second["attempts"], second["status"], second["quarantined"]) == (2, "RETRYING", False)
    assert (third["attempts"], third["status"], third["quarantined"]) == (3, "QUARANTINED", True)

    rows = store.processing_failures(status="QUARANTINED")
    assert len(rows) == 1
    assert rows[0]["bus_table"] == "points_a"
    assert rows[0]["bus_id"] == 17
    assert rows[0]["attempts"] == 3
    assert "malformed metric" in rows[0]["last_error"]


def test_processing_failure_can_be_marked_recovered_after_retry(tmp_path):
    store = AlertStore(tmp_path / "alerts.sqlite")
    store.record_processing_failure(
        "points_b", 29, "SERIES_B", "temporary database lock", max_attempts=5
    )

    changed = store.mark_processing_recovered([("points_b", 29)])

    assert changed == 1
    rows = store.processing_failures(status="RECOVERED")
    assert len(rows) == 1
    assert rows[0]["attempts"] == 1
    assert rows[0]["recovered_at_utc"]


def test_worker_retries_poison_point_then_quarantines_without_blocking_queue(tmp_path, monkeypatch):
    import core.worker as worker_module

    class FakeBus:
        table = "points_a"

        def __init__(self):
            self.processed = False

        def fetch_pending(self, limit, *, tables=None):
            if self.processed:
                return []
            return [{
                "id": 41,
                "series_id": "BROKEN_SERIES",
                "timestamp_ms": 1_800_000_000_000,
                "value": float("nan"),
                "_table": self.table,
            }]

        def mark_processed_grouped(self, items):
            if ("points_a", 41) in items:
                self.processed = True

        def stats(self):
            return {"pending": 0 if self.processed else 1, "total": 1, "processed": int(self.processed)}

    class BrokenOps:
        def snapshot(self, series_id):
            return None

        def on_point(self, *args, **kwargs):
            raise ValueError("non-finite source value")

        def restore(self, series_id, snapshot):
            return None

    worker = worker_module.CoreWorker.__new__(worker_module.CoreWorker)
    worker.cfg = {"worker": {"max_processing_attempts": 3}}
    worker.batch_size = 1
    worker.max_processing_attempts = 3
    worker.bus = FakeBus()
    worker.alerts = AlertStore(tmp_path / "worker-alerts.sqlite")
    worker.ops = BrokenOps()
    worker._catalog = []
    worker.reload_config_if_changed = lambda: False
    worker.reload_baseline_if_changed = lambda: False
    worker.run_scheduled_maintenance = lambda: {"ran": False}

    monkeypatch.setattr(worker_module, "_monitored_catalog", lambda cfg: [])

    import core.reports
    monkeypatch.setattr(core.reports, "write_core_cycle_report", lambda *args, **kwargs: "")

    first = worker.run_once()
    second = worker.run_once()
    assert worker.bus.processed is False
    assert first["retrying_points"] == 1
    assert second["retrying_points"] == 1
    assert worker.alerts.processing_failures(status="RETRYING")[0]["attempts"] == 2

    third = worker.run_once()
    assert worker.bus.processed is True
    assert third["quarantined_points"] == 1
    assert third["processed"] == 0
    quarantined = worker.alerts.processing_failures(status="QUARANTINED")
    assert len(quarantined) == 1
    assert quarantined[0]["bus_id"] == 41
    assert quarantined[0]["attempts"] == 3

    # Once acknowledged as quarantined, the poisonous head row no longer
    # occupies a slot in this source table on subsequent polling cycles.
    fourth = worker.run_once()
    assert fourth["fetched"] == 0
    assert fourth["quarantined_points"] == 0


def test_core_writer_lock_blocks_a_second_worker_and_allows_nested_same_thread(tmp_path):
    from types import SimpleNamespace

    import pytest
    from core.worker import CoreWorker

    db_path = tmp_path / "alerts.sqlite"
    first = CoreWorker.__new__(CoreWorker)
    second = CoreWorker.__new__(CoreWorker)
    first.alerts = SimpleNamespace(db_path=db_path)
    second.alerts = SimpleNamespace(db_path=db_path)

    with first.exclusive_service_lock():
        # run_once/exclusive_service_lock may safely nest on the owning thread.
        with first._exclusive_cycle_lock():
            assert first._cycle_lock_depth == 2
        with pytest.raises(RuntimeError, match="Another Core process is already active"):
            with second.exclusive_service_lock():
                pass

    assert first._cycle_lock_depth == 0
    assert not db_path.with_name(db_path.name + ".cycle.lock").exists()


def test_core_writer_lock_recovers_a_stale_pid_lock(tmp_path):
    from types import SimpleNamespace

    from core.worker import CoreWorker

    db_path = tmp_path / "alerts.sqlite"
    lock_path = db_path.with_name(db_path.name + ".cycle.lock")
    lock_path.write_text("2147483647\\tdead-owner\\t0\\n", encoding="utf-8")
    worker = CoreWorker.__new__(CoreWorker)
    worker.alerts = SimpleNamespace(db_path=db_path)

    with worker.exclusive_service_lock():
        assert lock_path.exists()

    assert not lock_path.exists()
