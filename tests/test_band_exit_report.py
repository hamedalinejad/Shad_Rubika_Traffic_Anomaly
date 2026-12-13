"""Focused tests for the read-only Formula V4 band-exit report."""
from band_exit_report import analyse_points


def test_candidate_multiplier_reports_exit_rate_and_twenty_percent_tradeoff():
    rows = [
        {"timestamp_ms": 60_000, "actual": 100.0, "expected": 100.0, "score_ratio": 0.5},
        {"timestamp_ms": 180_000, "actual": 100.0, "expected": 100.0, "score_ratio": 0.8},
        {"timestamp_ms": 300_000, "actual": 125.0, "expected": 100.0, "score_ratio": 1.2},
        {"timestamp_ms": 420_000, "actual": 130.0, "expected": 100.0, "score_ratio": 1.5},
        {"timestamp_ms": 540_000, "actual": 122.0, "expected": 100.0, "score_ratio": 2.0},
    ]
    report = analyse_points(rows, target_pct=20.0)

    assert report["candidate_factor"] == 1.5
    assert report["current_exits"] == 3
    assert report["candidate_exits"] == 1
    assert report["large_deviation_count"] == 3
    assert report["large_deviation_covered"] == 2
