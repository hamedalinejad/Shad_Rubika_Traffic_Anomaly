import importlib.util
from pathlib import Path


def _load_dashboard_server():
    server_path = Path(__file__).resolve().parents[1] / "web-dashboard" / "server.py"
    spec = importlib.util.spec_from_file_location("dashboard_server_for_shad", server_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _reference():
    return {
        "count": 30,
        "status": "READY",
        "median": 100.0,
        "mad": 5.0,
        "p10": 80.0,
        "p90": 120.0,
    }


def test_dashboard_detection_marks_clear_three_method_spike_critical():
    server = _load_dashboard_server()
    decision = server._live_detection(150.0, _reference(), server.load_core_config())

    assert decision["alert"] is True
    assert decision["label"] == "ANOMALY_HIGH"
    assert decision["severity"] == "critical"
    assert decision["agree"] == 3
    assert all(decision["detectors"][name]["status"] == "HIGH" for name in (
        "l1_pct", "l2_robust_z", "l3_quantile"
    ))
    assert len(decision["reasons"]) == 3


def test_dashboard_detection_does_not_alarm_on_matching_median():
    server = _load_dashboard_server()
    decision = server._live_detection(100.0, _reference(), server.load_core_config())

    assert decision["alert"] is False
    assert decision["label"] == "NORMAL"
    assert decision["severity"] == "none"
    assert decision["agree"] == 0


def test_zero_mad_follows_core_skip_policy_and_does_not_create_false_alarm():
    server = _load_dashboard_server()
    ref = _reference()
    ref.update({"median": 100.0, "mad": 0.0, "p10": 100.0, "p90": 100.0})
    decision = server._live_detection(101.0, ref, server.load_core_config())

    assert decision["alert"] is False
    assert decision["agree"] == 1
    assert decision["severity"] == "none"
    assert decision["detectors"]["l2_robust_z"]["status"] == "SKIP"
    assert decision["detectors"]["l3_quantile"]["status"] == "HIGH"
