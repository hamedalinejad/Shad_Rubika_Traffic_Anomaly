from __future__ import annotations

import json
from pathlib import Path

from core.model_analysis_telemetry import ModelAnalysisTelemetry


def _records(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_history_snapshot_is_compact_and_written_once(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    rows = [
        {
            "timestamp_ms": 120_000 + i * 120_000,
            "value": 10.0 + i,
            "value_raw": 10.0 + i,
            "source_quality": "accepted",
            "source_lag_seconds": 2.0,
            "collected_at_utc": "2026-12-21T00:00:00Z",
            "query_hash": "abc",
        }
        for i in range(1200)
    ]
    audit = {
        "series_id": "SHAD_RUBIKA_SESSIONS",
        "data_version_id": "version-1",
        "rows_sha256": "digest",
        "rows_included": 1200,
        "slot_coverage_ratio": 1.0,
    }
    telemetry.record_history_snapshot(
        "SHAD_RUBIKA_SESSIONS",
        rows,
        audit,
        lower_ms=120_000,
        upper_ms=120_000 + 1200 * 120_000,
        formula_config_sha256="cfg",
    )
    telemetry.record_history_snapshot(
        "SHAD_RUBIKA_SESSIONS",
        rows,
        audit,
        lower_ms=120_000,
        upper_ms=120_000 + 1200 * 120_000,
        formula_config_sha256="cfg",
    )
    records = _records(telemetry.log_path)
    assert sum(r.get("record_type") == "source_history_snapshot_start" for r in records) == 1
    chunks = [r for r in records if r.get("record_type") == "source_history_chunk"]
    assert sum(len(r["rows"]) for r in chunks) == 1200
    assert chunks[0]["rows"][0][0] == rows[0]["timestamp_ms"]
    assert telemetry.needs_history_snapshot("SHAD_RUBIKA_SESSIONS") is False
    telemetry.close()


def test_source_delta_logs_new_and_corrected_rows_only(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    audit = {"data_version_id": "v1", "rows_sha256": "h1"}
    row = {
        "timestamp_ms": 1_800_000,
        "value": 100.0,
        "value_raw": 100.0,
        "source_quality": "accepted",
        "source_lag_seconds": 3.0,
        "collected_at_utc": "2026-12-21T00:00:00Z",
        "query_hash": "q",
    }
    telemetry.record_source_delta("SHAD_RUBIKA_TRAFFIC", [row], audit, now_seconds=1000)
    telemetry.record_source_delta("SHAD_RUBIKA_TRAFFIC", [row], audit, now_seconds=1001)
    corrected = dict(row, value=101.0, value_raw=101.0)
    telemetry.record_source_delta(
        "SHAD_RUBIKA_TRAFFIC",
        [corrected],
        {"data_version_id": "v2", "rows_sha256": "h2"},
        now_seconds=1002,
    )
    records = _records(telemetry.log_path)
    deltas = [r for r in records if r.get("record_type") == "source_point_delta"]
    assert len(deltas) == 2
    assert deltas[0]["rows"][0]["revision_kind"] == "new"
    assert deltas[1]["rows"][0]["revision_kind"] == "corrected"
    assert any(r.get("record_type") == "source_revision_change" for r in records)
    telemetry.close()


def test_model_points_are_deduplicated_and_transitions_are_logged(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    point = {
        "timestamp_ms": 1_700_000_000_000,
        "expected": 100.0,
        "lower_95": 90.0,
        "upper_95": 110.0,
        "s95": 0.2,
        "status": "READY",
        "anomaly_status": "NONE",
        "anomaly_direction": "NONE",
        "seasonal_reference_break": False,
        "level_rate_limited": False,
    }
    result = {
        "status": "shadow_ready",
        "source": "collector_v4_sqlite",
        "formula_v3": {"diagnostics": {"formula_config_sha256": "cfg", "source_feed_status": "FRESH"}},
        "points": [point],
    }
    telemetry.record_model_result("SHAD_RUBIKA_TRAFFIC", result, requested_timestamps=[point["timestamp_ms"]], formula_config_sha256="cfg")
    telemetry.record_model_result("SHAD_RUBIKA_TRAFFIC", result, requested_timestamps=[point["timestamp_ms"]], formula_config_sha256="cfg")
    later = dict(point, timestamp_ms=point["timestamp_ms"] + 120_000, anomaly_status="WARNING", anomaly_direction="UP", s95=1.2)
    result2 = dict(result, points=[later])
    telemetry.record_model_result("SHAD_RUBIKA_TRAFFIC", result2, requested_timestamps=[later["timestamp_ms"]], formula_config_sha256="cfg")
    records = _records(telemetry.log_path)
    model_points = [r for r in records if r.get("record_type") == "model_point"]
    assert len(model_points) == 2
    assert any(r.get("event_type") == "anomaly_state_changed" for r in records)
    assert any(r.get("event_type") == "anomaly_active" for r in records)
    telemetry.close()


def test_collector_and_baseline_events_are_captured(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    graph = {"graph_id": "SHAD_SESSIONS", "series_id": "SHAD_RUBIKA_SESSIONS"}
    telemetry.record_collector_cycle(
        graph,
        success=True,
        duration_seconds=1.25,
        storage_summary={"total_points": 500, "first_timestamp_ms": 1, "last_timestamp_ms": 2, "coverage_ratio": 0.98},
        metadata={"initial_collection": {"status": "partial_history"}},
    )
    telemetry.record_collector_cycle(
        graph,
        success=True,
        duration_seconds=1.10,
        storage_summary={"total_points": 502, "first_timestamp_ms": 1, "last_timestamp_ms": 3, "coverage_ratio": 0.98},
        metadata={"initial_collection": {"status": "partial_history"}},
    )
    telemetry.record_baseline_event(
        "completed",
        {"run_id": "run-1", "status": "completed", "summary": {"completed_panels": 2}, "panels": []},
    )
    records = _records(telemetry.log_path)
    assert any(r.get("record_type") == "collector_event" for r in records)
    assert any(r.get("record_type") == "collector_cycle" for r in records)
    assert any(r.get("record_type") == "baseline_event" for r in records)
    telemetry.close()


def test_formula_config_snapshot_is_deduplicated_and_redacts_secrets(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    config = {
        "history_weeks": 6,
        "calibration_primary_days": 56,
        "api_token": "must-not-appear",
    }
    telemetry.record_config("SHAD_RUBIKA_SESSIONS", config, "sha-1")
    telemetry.record_config("SHAD_RUBIKA_SESSIONS", config, "sha-1")
    records = _records(telemetry.log_path)
    config_records = [r for r in records if r.get("record_type") == "formula_config"]
    assert len(config_records) == 1
    assert config_records[0]["formula_config"]["history_weeks"] == 6
    assert "api_token" not in config_records[0]["formula_config"]
    telemetry.close()


def test_core_cycle_records_runtime_and_degraded_events(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    telemetry.record_core_cycle(
        {
            "fetched": 20,
            "processed": 18,
            "errors": 2,
            "evaluation_errors": 1,
            "rule_matches": 3,
            "baseline_errors": 0,
            "cycle_seconds": 1.4,
            "bus": {"pending": 2, "processed": 18},
        },
        duration_seconds=1.6,
    )
    records = _records(telemetry.log_path)
    assert any(r.get("record_type") == "core_cycle" for r in records)
    assert any(r.get("event_type") == "core_cycle_degraded" for r in records)
    telemetry.close()


def test_model_point_revision_is_logged_when_same_timestamp_output_changes(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    ts = 1_700_000_000_000
    base_point = {
        "timestamp_ms": ts, "expected": 100.0, "lower_95": 90.0,
        "upper_95": 110.0, "s95": 0.1, "status": "READY",
        "anomaly_status": "NONE", "anomaly_direction": "NONE",
    }
    result = {
        "status": "shadow_ready",
        "formula_v3": {"diagnostics": {"algorithm_version": 4}},
        "points": [base_point],
    }
    observed = {ts: {"timestamp_ms": ts, "value": 102.0, "value_raw": 102.0, "source_quality": "accepted"}}
    telemetry.record_model_result(
        "SHAD_RUBIKA_SESSIONS", result,
        formula_config_sha256="cfg", source_observations=observed,
    )
    changed = dict(base_point, expected=101.0, upper_95=112.0)
    telemetry.record_model_result(
        "SHAD_RUBIKA_SESSIONS", {**result, "points": [changed]},
        formula_config_sha256="cfg", source_observations=observed,
    )
    records = _records(telemetry.log_path)
    assert sum(r.get("record_type") == "model_point" for r in records) == 1
    revisions = [r for r in records if r.get("record_type") == "model_point_revision"]
    assert len(revisions) == 1
    assert revisions[0]["revision"] == 2
    assert revisions[0]["point"]["observed_value"] == 102.0
    telemetry.close()


def test_research_profile_contains_temporal_autocorrelation_and_window_features(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    start = 1_760_000_000_000
    rows = []
    for index in range(3 * 7 * 24 * 30):
        ts = start + index * 120_000
        value = (
            100.0
            + 20.0 * __import__("math").sin(2 * __import__("math").pi * (index % 720) / 720)
            + 8.0 * __import__("math").sin(2 * __import__("math").pi * (index % 5040) / 5040)
        )
        slot = (ts // 120_000) * 120_000 + 60_000
        rows.append({
            "timestamp_ms": ts, "baseline_slot_timestamp_ms": slot,
            "baseline_slot_offset_ms": ts - slot, "value": value,
            "value_raw": value, "source_quality": "accepted",
            "source_lag_seconds": 2.0,
        })
    profile, temporal = __import__(
        "core.model_analysis_telemetry", fromlist=["_source_research_profile"]
    )._source_research_profile(
        "SHAD_RUBIKA_TRAFFIC", rows,
        window_start_ms=rows[0]["timestamp_ms"],
        window_end_ms=rows[-1]["timestamp_ms"],
    )
    assert profile["autocorrelation"]["2"]["pair_count"] > 1000
    assert profile["autocorrelation"]["1440"]["pearson"] is not None
    assert "42d" in profile["rolling_windows"]
    assert len(temporal["slot_of_week_2m"]) == 5040
    assert profile["time_axis"]["observed_unique_slots"] > 10000
    telemetry.close()


def test_raw_history_snapshot_and_raw_delta_preserve_quality_and_store_identity(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    rows = [
        {
            "source_store": "hot", "row_id": 1, "timestamp_ms": 1_700_000_000_000,
            "value": 10.0, "value_raw": 10.0, "grid_status": "accepted",
            "conflict_marker": False, "source_lag_seconds": 2.0,
            "collected_at_utc": "2026-01-01T00:00:00Z", "query_hash": "h1",
        },
        {
            "source_store": "cold", "row_id": 2, "timestamp_ms": 1_700_000_000_000,
            "value": 11.0, "value_raw": 11.0, "grid_status": "conflict",
            "conflict_marker": True, "source_lag_seconds": 5.0,
            "collected_at_utc": "2026-01-01T00:00:01Z", "query_hash": "h2",
        },
    ]
    telemetry.record_raw_history_snapshot(
        "SHAD_RUBIKA_SESSIONS", rows, {"quality_counts": {"accepted": 1, "conflict": 1}},
        lower_ms=1_699_999_000_000, upper_ms=1_700_001_000_000,
    )
    changed = dict(rows[1], value=12.0, value_raw=12.0)
    telemetry.record_raw_source_delta(
        "SHAD_RUBIKA_SESSIONS", [changed], {"raw_rows_total": 2}, now_seconds=1_800_000_000,
    )
    records = _records(telemetry.log_path)
    assert any(r.get("record_type") == "raw_source_history_chunk" for r in records)
    delta = [r for r in records if r.get("record_type") == "raw_source_point_delta"]
    assert len(delta) == 1
    assert delta[0]["rows"][0]["revision_kind"] == "corrected"
    assert delta[0]["rows"][0]["row"][0] == "cold"
    telemetry.close()


def test_cross_series_profile_captures_level_change_and_lag_relationship(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    start = 1_760_000_000_000
    traffic, sessions = [], []
    for index in range(7 * 24 * 30):
        ts = start + index * 120_000
        value = 200.0 + 30.0 * __import__("math").sin(2 * __import__("math").pi * (index % 720) / 720)
        traffic.append({"timestamp_ms": ts, "baseline_slot_timestamp_ms": ts, "value": value})
        sessions.append({"timestamp_ms": ts, "baseline_slot_timestamp_ms": ts, "value": value * 0.4})
    telemetry.record_cross_series_profile({
        "SHAD_RUBIKA_TRAFFIC": traffic,
        "SHAD_RUBIKA_SESSIONS": sessions,
    })
    records = _records(telemetry.log_path)
    profiles = [r for r in records if r.get("record_type") == "cross_series_research_profile"]
    assert len(profiles) == 1
    assert profiles[0]["profile"]["status"] == "READY"
    assert profiles[0]["profile"]["level_correlation"]["pearson_raw"] > 0.99
    assert "rolling_window_correlations" in profiles[0]["profile"]
    telemetry.close()


def test_full_source_audit_does_not_mislabel_out_of_window_days_as_missing(tmp_path):
    telemetry = ModelAnalysisTelemetry(tmp_path, compact=False)
    start = 1_700_000_000_000
    rows = [
        {"timestamp_ms": start + i * 120_000, "value": 10.0 + i,
         "value_raw": 10.0 + i, "source_quality": "accepted"}
        for i in range(1200)
    ]
    audit = {"data_version_id": "v1", "rows_sha256": "h1"}
    telemetry.record_history_snapshot(
        "SHAD_RUBIKA_TRAFFIC", rows, audit,
        lower_ms=start, upper_ms=start + 1200 * 120_000,
    )
    # New audit window begins later; the previous first day is outside the
    # audited range and must not be reported as a deleted source day.
    later_start = start + 24 * 60 * 60_000
    later_rows = [
        {"timestamp_ms": later_start + i * 120_000, "value": 20.0 + i,
         "value_raw": 20.0 + i, "source_quality": "accepted"}
        for i in range(1200)
    ]
    telemetry.record_full_source_audit(
        "SHAD_RUBIKA_TRAFFIC", later_rows, {"data_version_id": "v2"},
        lower_ms=later_start, upper_ms=later_start + 1200 * 120_000,
    )
    records = _records(telemetry.log_path)
    audits = [r for r in records if r.get("record_type") == "source_full_history_audit"]
    assert audits
    assert audits[-1]["missing_days"] == []
    telemetry.close()
