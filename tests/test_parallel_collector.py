from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from collector.bus import PointBus
from collector.events import EventStore
from collector.grafana_client import GrafanaClientError
from collector.resilience import EndpointCircuitBreaker, reset_endpoint_circuits_for_tests
from collector.schema import TrafficPoint


def test_point_bus_parallel_duplicate_writes_insert_exactly_once(tmp_path):
    bus = PointBus(tmp_path / "points.sqlite", table="points")
    point = TrafficPoint(
        series_id="PARALLEL_TEST",
        source_timestamp_ms=1_783_197_070_000,
        value_raw=1_127_457_335_784,
    )

    with ThreadPoolExecutor(max_workers=16) as executor:
        outcomes = list(executor.map(lambda _: bus.publish(point), range(48)))

    assert sum(outcomes) == 1
    recent = bus.recent(10)
    assert len([row for row in recent if row["series_id"] == "PARALLEL_TEST"]) == 1


def test_point_bus_does_not_hide_non_duplicate_integrity_errors(tmp_path):
    bus = PointBus(tmp_path / "points.sqlite", table="points")
    existing = TrafficPoint(
        series_id="INVALID",
        source_timestamp_ms=1_783_197_070_000,
        value_raw=100,
    )
    assert bus.publish(existing) is True

    # Same key already exists, but this failure is NOT a UNIQUE conflict; do not
    # hide the NOT NULL violation behind the duplicate check.
    class InvalidPoint:
        series_id = "INVALID"
        timestamp_ms = 1_783_197_070_000
        value = None
        source = "test"
        collected_at_utc = "2026-01-01T00:00:00Z"

    with pytest.raises(Exception):
        bus.publish(InvalidPoint())  # type: ignore[arg-type]


def test_point_bus_detects_conflicting_values_for_duplicate_timestamp(tmp_path):
    bus = PointBus(tmp_path / "points.sqlite", table="points")
    first = TrafficPoint("CONFLICT_TEST", 1_783_197_070_000, 100)
    second = TrafficPoint("CONFLICT_TEST", 1_783_197_070_000, 101)

    assert bus.publish(first) is True
    inserted, conflict, stored_value = bus.publish_detailed(second)

    assert inserted is False
    assert conflict is True
    assert stored_value == 100
    rows = [row for row in bus.recent(10) if row["series_id"] == "CONFLICT_TEST"]
    assert len(rows) == 1
    assert rows[0]["value"] == 100


def test_event_store_parallel_emits_are_serialized_and_preserved(tmp_path):
    store = EventStore(tmp_path / "events.sqlite")

    def emit(index: int) -> None:
        store.emit("info", "parallel_test", f"worker {index}", series_id=f"S{index}")

    with ThreadPoolExecutor(max_workers=12) as executor:
        list(executor.map(emit, range(60)))

    assert dict(store.count_by_type()).get("parallel_test") == 60
    assert len([row for row in store.recent(100) if row["event_type"] == "parallel_test"]) == 60


def test_endpoint_circuit_opens_and_allows_one_recovery_probe():
    breaker = EndpointCircuitBreaker(
        failure_threshold=2,
        cooldown_seconds=1,
        max_cooldown_seconds=2,
    )

    assert breaker.allow_request()[0] is True
    assert breaker.record_failure("first timeout") is False
    assert breaker.record_failure("second timeout") is True
    assert breaker.snapshot()["state"] == "open"
    assert breaker.allow_request()[0] is False

    time.sleep(1.05)
    allowed, reason, _remaining = breaker.allow_request()
    assert allowed is True
    assert reason is None
    assert breaker.snapshot()["state"] == "half_open"
    assert breaker.allow_request()[0] is False  # at most one probe at a time

    breaker.record_success()
    assert breaker.snapshot()["state"] == "closed"
    assert breaker.snapshot()["consecutive_failures"] == 0


def test_authentication_failure_opens_endpoint_circuit_immediately():
    breaker = EndpointCircuitBreaker(
        failure_threshold=4,
        cooldown_seconds=10,
        max_cooldown_seconds=20,
    )
    opened = breaker.record_failure("HTTP 401", force_open=True, cooldown_override_seconds=5)
    assert opened is True
    assert breaker.snapshot()["state"] == "open"
    assert breaker.allow_request()[0] is False


def test_late_success_does_not_close_an_open_endpoint_circuit():
    breaker = EndpointCircuitBreaker(
        failure_threshold=1,
        cooldown_seconds=10,
        max_cooldown_seconds=20,
    )
    assert breaker.record_failure("Grafana unavailable") is True
    # A request that was already in flight can return after another worker
    # opened the circuit. That late success must not reopen the request flood.
    breaker.record_success()
    snapshot = breaker.snapshot()
    assert snapshot["state"] == "open"
    assert breaker.allow_request()[0] is False


def test_old_generation_success_cannot_close_half_open_recovery_probe():
    breaker = EndpointCircuitBreaker(
        failure_threshold=1,
        cooldown_seconds=1,
        max_cooldown_seconds=2,
    )
    allowed, _reason, _remaining, old_permit = breaker.acquire_permit()
    assert allowed and old_permit is not None
    assert breaker.record_failure("Grafana unavailable", permit=old_permit) is True

    # Simulate an in-flight request outliving the cooldown. Its old success
    # must not impersonate the newly admitted half-open recovery probe.
    time.sleep(1.05)
    allowed, _reason, _remaining, probe_permit = breaker.acquire_permit()
    assert allowed and probe_permit is not None and probe_permit[1] is True
    breaker.record_success(permit=old_permit)
    assert breaker.snapshot()["state"] == "half_open"
    assert breaker.allow_request()[0] is False

    breaker.record_success(permit=probe_permit)
    assert breaker.snapshot()["state"] == "closed"


class RecordingEvents:
    def __init__(self):
        self.rows = []
        self.lock = threading.Lock()

    def emit(self, level, event_type, message, series_id=None, detail=None):
        with self.lock:
            self.rows.append((level, event_type, message, series_id, detail))


class FakeBus:
    def __init__(self, table="points"):
        self.table = table

    def for_table(self, table):
        return FakeBus(table)

    def stats(self):
        return {"total": 0, "pending": 0, "processed": 0}


class FakeProgress:
    def __init__(self, series_ids, *, max_workers):
        self.series_ids = list(series_ids)
        self.states = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def update(self, series_id, *, endpoint=None, state=None, attempt=None, detail=None):
        current = self.states.setdefault(series_id, {})
        if endpoint is not None:
            current["endpoint"] = endpoint
        if state is not None:
            current["state"] = state
        if attempt is not None:
            current["attempt"] = str(attempt)
        if detail is not None:
            current["detail"] = detail

    def final_table(self):
        return None


def _fake_config(tmp_path: Path, *, panel_count=4, endpoint_limit=2, worker_count=4, retry_count=1):
    return {
        "version": "test",
        "series": [
            {
                "series_id": f"SERIES_{index:02d}",
                "enabled": True,
                "endpoint": "main",
                "query_file": f"config/queries/series_{index:02d}.json",
                "bus_table": "points",
                "time_field_names": ["clock*1000"],
                "value_field_names": ["value"],
            }
            for index in range(panel_count)
        ],
        "endpoints": {
            "main": {
                "base_url": "http://grafana.test",
                "timeout_seconds": 1,
                "verify_tls": True,
            }
        },
        "defaults": {"timeout_seconds": 1},
        "poll": {"retry_count": retry_count, "retry_delay_seconds": 0.01},
        "parallel": {
            "max_workers": worker_count,
            "max_per_endpoint": endpoint_limit,
            "queue_timeout_seconds": 3,
            "retry_backoff_max_seconds": 0.02,
            "retry_jitter_seconds": 0,
        },
        "resilience": {
            "failure_threshold": 2,
            "cooldown_seconds": 10,
            "max_cooldown_seconds": 20,
            "auth_cooldown_seconds": 5,
        },
        "schedule": {
            "expected_lag_seconds": 300,
            "retry_lag_tolerance_seconds": 60,
            "stale_slack_seconds": 120,
            "stale_error_slack_seconds": 300,
        },
        "events": {"policy": {"use_schedule_stale_thresholds": True, "duplicate_streak_warn": 3}},
        "bus": {"sqlite_path": str(tmp_path / "points.sqlite"), "table": "points"},
        "time_grid": {"phase_sec": 60},
    }


def _patch_runtime(monkeypatch, runner, cfg, *, collect_fn, events=None):
    events = events or RecordingEvents()
    monkeypatch.setattr(runner, "load_collector_config", lambda: cfg)
    monkeypatch.setattr(runner, "_events", lambda _cfg: events)
    monkeypatch.setattr(runner, "_bus", lambda _cfg: FakeBus())
    monkeypatch.setattr(runner, "ParallelCollectionProgress", FakeProgress)
    monkeypatch.setattr(runner.ui, "header", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner.ui, "kv_table", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner.ui, "dim", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner.ui, "warn", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        runner.GrafanaClient,
        "load_query_body",
        staticmethod(lambda _series: {"queries": [{"refId": "A", "rawSql": "select 1"}]}),
    )

    class FakeClient:
        timeout = 1

    monkeypatch.setattr(
        runner.GrafanaClient,
        "from_endpoint",
        classmethod(lambda _cls, _endpoint: FakeClient()),
    )
    monkeypatch.setattr(runner, "_collect_series_once", collect_fn)
    return events


def test_cmd_once_runs_panels_in_parallel_with_endpoint_limit_and_isolated_panel_error(tmp_path, monkeypatch):
    from collector import runner

    reset_endpoint_circuits_for_tests()
    cfg = _fake_config(tmp_path, panel_count=4, endpoint_limit=2, worker_count=4, retry_count=1)
    lock = threading.Lock()
    active = 0
    maximum_active = 0

    def fake_collect(_cfg, client, _bus, _events, series, _phase_sec, query_body=None, bus_override=None):
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
        try:
            if series["series_id"] == "SERIES_02":
                raise runner.ExtractError("panel frame is malformed")
            time.sleep(0.08)
            return client, {
                "series_id": series["series_id"],
                "timestamp_ms": 1_783_197_070_000 + int(series["series_id"][-2:]) * 120_000,
                "value": 100 + int(series["series_id"][-2:]),
                "inserted": True,
                "snapped": False,
                "offset_sec": 0,
                "lag_seconds": 30,
            }
        finally:
            with lock:
                active -= 1

    _patch_runtime(monkeypatch, runner, cfg, collect_fn=fake_collect)
    summary = runner.cmd_once()

    assert summary["total"] == 4
    assert summary["collected"] == 3
    assert summary["new_points"] == 3
    assert summary["failed"] == 1
    assert maximum_active == 2  # requests never exceed the endpoint-specific semaphore


def test_cmd_once_opens_endpoint_circuit_and_skips_queued_requests_when_grafana_is_down(tmp_path, monkeypatch):
    from collector import runner

    reset_endpoint_circuits_for_tests()
    cfg = _fake_config(tmp_path, panel_count=6, endpoint_limit=1, worker_count=6, retry_count=1)
    cfg["resilience"]["failure_threshold"] = 2
    request_count = 0
    lock = threading.Lock()
    events = RecordingEvents()

    def failed_collect(_cfg, client, _bus, _events, series, _phase_sec, query_body=None, bus_override=None):
        nonlocal request_count
        with lock:
            request_count += 1
        raise GrafanaClientError("server unreachable", kind="network")

    _patch_runtime(monkeypatch, runner, cfg, collect_fn=failed_collect, events=events)

    with pytest.raises(SystemExit):
        runner.cmd_once()

    assert request_count == 2
    assert len([row for row in events.rows if row[1] == "endpoint_circuit_open"]) == 1
    # Only the actual failed requests are transport failures. The remaining
    # panels must be explicitly recorded as skipped, without hitting Grafana.
    assert len([row for row in events.rows if row[1] == "collect_failed"]) == 1
    assert len([row for row in events.rows if row[1] == "endpoint_circuit_skipped"]) == 4


def test_collector_heartbeat_is_atomic_valid_json_and_reports_cycle_counts(tmp_path):
    from collector import runner

    heartbeat_path = tmp_path / "collector_heartbeat.json"
    config = {
        "runtime": {
            "heartbeat_path": str(heartbeat_path),
            "heartbeat_interval_seconds": 10,
        }
    }
    lock = threading.Lock()
    state = {
        "pid": 321,
        "status": "degraded",
        "phase": "waiting",
        "cycle_count": 12,
        "last_cycle_result": "partial",
        "last_cycle_counts": {
            "total": 40,
            "collected": 38,
            "failed": 2,
            "new_points": 36,
            "duplicates": 2,
            "warnings": 0,
            "duration_seconds": 4.75,
        },
    }

    runner._publish_heartbeat(config, state, lock)

    text = heartbeat_path.read_text(encoding="utf-8")
    assert text.endswith("\n")
    payload = json.loads(text)
    assert payload["schema_version"] == 1
    assert payload["pid"] == 321
    assert payload["last_cycle_result"] == "partial"
    assert payload["last_cycle_counts"]["failed"] == 2
    assert payload["last_heartbeat_utc"].endswith("Z")
