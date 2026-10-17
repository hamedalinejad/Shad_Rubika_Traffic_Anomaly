from types import SimpleNamespace

import numpy as np

from src.detect import _baseline_ready, _label_z, _robust_z


def test_zero_mad_does_not_hide_a_nonzero_deviation():
    high_z = _robust_z(110.0, 100.0, 0.0)
    low_z = _robust_z(90.0, 100.0, 0.0)

    assert np.isinf(high_z)
    assert np.isinf(low_z)
    assert _label_z(110.0, 100.0, high_z, 2.5) == "HIGH"
    assert _label_z(90.0, 100.0, low_z, 2.5) == "LOW"


def test_zero_mad_at_the_median_is_zero_deviation():
    assert _robust_z(100.0, 100.0, 0.0) == 0.0


def test_invalid_mad_is_not_reported_as_normal():
    score = _robust_z(110.0, 100.0, float("nan"))

    assert np.isnan(score)
    assert _label_z(110.0, 100.0, score, 2.5) == "INSUFFICIENT"


def test_detector_respects_baseline_readiness_status():
    assert _baseline_ready(SimpleNamespace(status="READY"))
    assert not _baseline_ready(SimpleNamespace(status="INSUFFICIENT"))
    assert not _baseline_ready(None)


def test_baseline_lookup_isolated_by_series_id():
    from src.detect import QuickDetector

    detector = QuickDetector(series_id="SERIES_A")
    row_a = SimpleNamespace(series_id="SERIES_A", weekday_index=2, slot_index=10)
    row_b = SimpleNamespace(series_id="SERIES_B", weekday_index=2, slot_index=10)
    detector.lookup = {
        ("SERIES_A", 2, 10): row_a,
        ("SERIES_B", 2, 10): row_b,
    }

    assert detector._ref({
        "series_id": "SERIES_A",
        "weekday_index": 2,
        "slot_index": 10,
    }) is row_a
    assert detector._ref({
        "series_id": "SERIES_B",
        "weekday_index": 2,
        "slot_index": 10,
    }) is row_b
    assert detector._ref({
        "weekday_index": 2,
        "slot_index": 10,
    }) is row_a
