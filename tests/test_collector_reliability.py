"""Regression tests for the production Collector's intake and runtime safeguards.

Run with:
    python -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from collector.bus import PointBus
from collector.events import EventStore
from collector.runner import _collect_series_once
from collector.extract import (
    DataSourceQueryError,
    EmptyResultError,
    ExtractError,
    FieldMappingError,
    _to_ms,
    extract_last_point,
    extract_points,
)
from collector.resilience import EndpointCircuitBreaker
from collector.schedule import IRAN, SeriesSchedule, next_collect_at
from collector.schema import TrafficPoint
from process_utils import is_process_alive


class GrafanaFrameExtractionTests(unittest.TestCase):
    def test_extracts_alias_and_latest_timestamp_from_schema_frame(self) -> None:
        payload = {
            "results": {
                "I": {
                    "frames": [{
                        "schema": {
                            "fields": [
                                {"name": "clock*1000", "type": "number"},
                                {"name": "Secure-1-IN", "type": "number"},
                            ]
                        },
                        "data": {
                            "values": [
                                [1_800_000_000_000, 1_800_000_120_000],
                                [100, 250],
                            ]
                        },
                    }]
                }
            }
        }
        self.assertEqual(
            extract_last_point(
                payload,
                time_field_names=["time", "clock*1000", "timestamp_ms"],
                value_field_names=["Secure-1-IN", "value", "Value"],
            ),
            (1_800_000_120_000, 250.0),
        )

    def test_extracts_all_ten_samples_in_ascending_timestamp_order(self) -> None:
        oldest = 1_800_000_000_000
        timestamps = [oldest + index * 120_000 for index in range(10)]
        values = [100 + index for index in range(10)]
        payload = {"results": {"A": {"frames": [{
            "schema": {"fields": [{"name": "time", "type": "time"}, {"name": "Metric", "type": "number"}]},
            "data": {"values": [list(reversed(timestamps)), list(reversed(values))]},
        }]}}}
        expected = list(zip(timestamps, [float(value) for value in values]))
        self.assertEqual(extract_points(payload, ["time"], ["Metric"]), expected)
        self.assertEqual(extract_last_point(payload, ["time"], ["Metric"]), expected[-1])

    def test_accepts_time_typed_iso_field_and_unaliased_numeric_value(self) -> None:
        payload = {
            "results": {
                "I": {
                    "frames": [{
                        "schema": {
                            "fields": [
                                {"name": "source_time", "type": "time"},
                                {"name": "column_2", "type": "number"},
                            ]
                        },
                        "data": {
                            "values": [
                                ["2026-11-07T12:00:00.000Z"],
                                ["9876"],
                            ]
                        },
                    }]
                }
            }
        }
        timestamp = int(
            datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc).timestamp() * 1000
        )
        self.assertEqual(
            extract_last_point(
                payload,
                time_field_names=["time", "clock*1000"],
                value_field_names=["Secure-1-IN", "value"],
            ),
            (timestamp, 9876.0),
        )

    def test_timestamp_parser_accepts_epoch_seconds_and_iso(self) -> None:
        self.assertEqual(_to_ms("1783197060"), 1_783_197_060_000)
        expected = int(
            datetime(2026, 7, 5, 0, 1, tzinfo=timezone.utc).timestamp() * 1000
        )
        self.assertEqual(_to_ms("2026-07-05T00:01:00.000Z"), expected)
        self.assertIsNone(_to_ms(True))

    def test_nonempty_frame_with_unmapped_fields_reports_field_mapping_error(self) -> None:
        payload = {
            "results": {
                "I": {
                    "frames": [{
                        "schema": {"fields": [{"name": "mystery"}]},
                        "data": {"values": [[1_800_000_000_000], [45]]},
                    }]
                }
            }
        }
        with self.assertRaisesRegex(FieldMappingError, "frame_shapes"):
            extract_last_point(payload, ["time"], ["Secure-1-IN"])

    def test_empty_grafana_frame_is_classified_as_empty_result(self) -> None:
        payload = {
            "results": {
                "I": {
                    "frames": [{
                        "schema": {"fields": []},
                        "data": {"values": []},
                    }]
                }
            }
        }
        with self.assertRaisesRegex(EmptyResultError, "no sample rows"):
            extract_last_point(payload, ["time"], ["Secure-1-IN"])

    def test_datasource_sql_error_is_not_misclassified_as_empty_or_field_mapping(self) -> None:
        payload = {
            "results": {
                "I": {
                    "error": "query failed: Incorrect syntax near ')'.",
                    "frames": [],
                }
            }
        }
        with self.assertRaisesRegex(DataSourceQueryError, "Incorrect syntax"):
            extract_last_point(payload, ["time"], ["Secure-1-IN"])


class PointBusPersistenceTests(unittest.TestCase):
    def test_insert_is_idempotent_and_tables_share_one_database_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "points.sqlite"
            first = PointBus(database, "points_secure_in")
            second = first.for_table("points_secure_out")

            point_in = TrafficPoint(
                series_id="DCN_819522_SECURE_1_IN",
                source_timestamp_ms=1_800_000_000_000,
                value_raw=12345,
                source="grafana_ds_query",
            )
            point_out = TrafficPoint(
                series_id="DCN_819522_SECURE_1_OUT",
                source_timestamp_ms=1_800_000_000_000,
                value_raw=67890,
                source="grafana_ds_query",
            )

            self.assertEqual(first.publish_detailed(point_in), (True, False, None))
            inserted, conflict, stored = first.publish_detailed(point_in)
            self.assertFalse(inserted)
            self.assertFalse(conflict)
            self.assertEqual(stored, 12345.0)

            self.assertEqual(second.publish_detailed(point_out), (True, False, None))
            self.assertEqual(first.stats()["total"], 1)
            self.assertEqual(second.stats()["total"], 1)



class MultiPointCollectionTests(unittest.TestCase):
    def test_collect_persists_all_rows_oldest_first_and_overlap_is_idempotent(self) -> None:
        now_ms = time.time_ns() // 1_000_000
        latest_ms = (now_ms // 120_000) * 120_000 + 60_000
        if latest_ms > now_ms:
            latest_ms -= 120_000
        timestamps = [latest_ms - (9 - i) * 120_000 for i in range(10)]
        values = [float(1000 + i) for i in range(10)]
        payload = {"results": {"A": {"frames": [{
            "schema": {"fields": [{"name": "time", "type": "time"}, {"name": "Metric", "type": "number"}]},
            "data": {"values": [list(reversed(timestamps)), list(reversed(values))]},
        }]}}}
        class FakeGrafanaClient:
            endpoint_name = "main"
            def query(self, _body):
                return payload
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bus = PointBus(root / "bus.sqlite", "points_multi")
            events = EventStore(root / "events.sqlite")
            cfg = {"defaults": {"time_field_names": ["time"], "value_field_names": ["Metric"]}}
            series = {
                "series_id": "TEST_MULTI_POINT", "bus_table": "points_multi",
                "query_file": "test_multi.json", "time_field_names": ["time"],
                "value_field_names": ["Metric"],
                "schedule": {"expected_lag_seconds": 300, "stale_slack_seconds": 120, "stale_error_slack_seconds": 300},
            }
            _client, first = _collect_series_once(cfg, FakeGrafanaClient(), bus, events, series, 60, query_body={})
            self.assertEqual((first["row_count"], first["inserted_count"], first["duplicate_count"]), (10,10,0))
            self.assertTrue(first["inserted"])
            with sqlite3.connect(bus.db_path) as conn:
                rows=conn.execute("SELECT timestamp_ms,value FROM points_multi ORDER BY id").fetchall()
            self.assertEqual([r[0] for r in rows],timestamps)
            self.assertEqual([r[1] for r in rows],values)
            _client, second = _collect_series_once(cfg, FakeGrafanaClient(), bus, events, series, 60, query_body={})
            self.assertEqual((second["row_count"], second["inserted_count"], second["duplicate_count"]), (10,0,10))
            self.assertFalse(second["inserted"])
            self.assertEqual(bus.stats()["total"],10)


class CircuitBreakerConcurrencyTests(unittest.TestCase):
    def test_late_success_cannot_close_a_newer_open_generation(self) -> None:
        breaker = EndpointCircuitBreaker(failure_threshold=1, cooldown_seconds=30)
        allowed_a, _, _, permit_a = breaker.acquire_permit()
        allowed_b, _, _, permit_b = breaker.acquire_permit()
        self.assertTrue(allowed_a)
        self.assertTrue(allowed_b)
        self.assertIsNotNone(permit_a)
        self.assertIsNotNone(permit_b)

        breaker.record_failure("endpoint unavailable", permit=permit_b)
        breaker.record_success(permit=permit_a)
        self.assertEqual(breaker.snapshot()["state"], "open")

    def test_only_one_half_open_probe_is_admitted(self) -> None:
        breaker = EndpointCircuitBreaker(
            failure_threshold=1,
            cooldown_seconds=1,
            probe_timeout_seconds=10,
        )
        allowed, _, _, permit = breaker.acquire_permit()
        self.assertTrue(allowed)
        breaker.record_failure("temporary outage", permit=permit)
        breaker._opened_until = time.monotonic() - 0.01

        probe_allowed, _, _, probe_permit = breaker.acquire_permit()
        second_allowed, reason, _, second_permit = breaker.acquire_permit()
        self.assertTrue(probe_allowed)
        self.assertIsNotNone(probe_permit)
        self.assertFalse(second_allowed)
        self.assertIsNone(second_permit)
        self.assertIn("probe", str(reason))
        breaker.record_success(permit=probe_permit)
        self.assertEqual(breaker.snapshot()["state"], "closed")

    def test_inconclusive_half_open_timeout_keeps_circuit_open(self) -> None:
        breaker = EndpointCircuitBreaker(failure_threshold=1, cooldown_seconds=30)
        allowed, _, _, permit = breaker.acquire_permit()
        self.assertTrue(allowed)
        breaker.record_failure("endpoint unavailable", permit=permit)
        breaker._opened_until = time.monotonic() - 0.01

        probe_allowed, _, _, probe_permit = breaker.acquire_permit()
        self.assertTrue(probe_allowed)
        breaker.record_neutral(probe_permit, reason="panel query timed out")
        self.assertEqual(breaker.snapshot()["state"], "open")
        retry_allowed, reason, _, _ = breaker.acquire_permit()
        self.assertFalse(retry_allowed)
        self.assertIn("timed out", str(reason))


class ProcessAndScheduleTests(unittest.TestCase):
    def test_pid_validation_and_current_process(self) -> None:
        self.assertTrue(is_process_alive(os.getpid()))
        self.assertFalse(is_process_alive(0))
        self.assertFalse(is_process_alive(-1))
        self.assertFalse(is_process_alive(True))
        self.assertFalse(is_process_alive("not-a-pid"))

    @unittest.skipUnless(os.name == "nt", "Windows process creation identity is Win32-specific")
    def test_recycled_pid_is_not_mistaken_for_the_original_owner(self) -> None:
        # This process necessarily started after a timestamp one day in the past.
        self.assertFalse(
            is_process_alive(os.getpid(), expected_started_at=time.time() - 86_400)
        )

    def test_schedule_stays_on_even_minute_plus_configured_delay(self) -> None:
        schedule = SeriesSchedule(collect_delay_seconds=25)
        now = datetime(2026, 11, 7, 12, 0, 10, tzinfo=IRAN)
        self.assertEqual(
            next_collect_at(schedule, now, safety_margin_seconds=0),
            datetime(2026, 11, 7, 12, 0, 25, tzinfo=IRAN),
        )


if __name__ == "__main__":
    unittest.main()
