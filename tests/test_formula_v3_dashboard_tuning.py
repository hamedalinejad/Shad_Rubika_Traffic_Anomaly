"""Regression checks for the conservative Shad/Rubika Formula V3 dashboard tuning."""
from __future__ import annotations

import json
from pathlib import Path
import re
import unittest

import numpy as np
import pandas as pd

from src.baseline_v3_model import build_formula_v3_walk_forward

ROOT = Path(__file__).resolve().parents[1]


def built_asset_path(kind: str) -> Path:
    html = (ROOT / "web-dashboard" / "dist" / "index.html").read_text(encoding="utf-8")
    if kind == "js":
        match = re.search(r'<script[^>]+src="([^"]+\.js)"', html)
    elif kind == "css":
        match = re.search(r'<link[^>]+href="([^"]+\.css)"', html)
    else:
        raise ValueError(f"Unsupported built asset type: {kind}")
    if not match:
        raise AssertionError(f"Could not find the generated {kind.upper()} asset in dist/index.html")
    relative = match.group(1).lstrip("/")
    return ROOT / "web-dashboard" / "dist" / relative


class FormulaV3DashboardTuningTests(unittest.TestCase):
    def test_only_the_outer_band_multiplier_is_widened_for_both_shad_rubika_series(self):
        config = json.loads((ROOT / "config" / "baseline.json").read_text(encoding="utf-8"))
        overrides = config["algorithm"]["formula_v3"]["series_overrides"]
        for series_id in ("SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"):
            with self.subTest(series_id=series_id):
                self.assertEqual(overrides[series_id]["outer_band_multiplier"], 1.10)
                self.assertEqual(overrides[series_id]["level_window_hours"], 1)
                self.assertEqual(overrides[series_id]["level_exclusion_hours"], 0.25)
                self.assertEqual(overrides[series_id]["minimum_level_samples"], 20)

    def test_110_percent_multiplier_changes_only_effective_outer_band(self):
        grid_ms = 120_000
        day_ms = 86_400_000
        count = 70 * day_ms // grid_ms
        timestamps = 60_000 + np.arange(count, dtype=np.int64) * grid_ms
        rng = np.random.default_rng(20261213)
        values = 1_000.0 * np.exp(rng.normal(0.0, 0.018, size=count))
        frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
        })
        common = {
            "history_weeks": 6,
            "window_radius_slots": 3,
            "minimum_reference_samples": 18,
            "minimum_reference_weeks": 4,
            "minimum_level_samples": 20,
            "sigma_floor": 0.07,
            "level_window_hours": 1,
            "level_exclusion_hours": 0.25,
            "calibration_days": 14,
            "minimum_calibration_coverage_ratio": 0.95,
            "reference_workers": 1,
            "reference_chunk_rows": 10_000,
        }
        base, _ = build_formula_v3_walk_forward(
            frame, config={**common, "series_overrides": {
                "SHAD_RUBIKA_TRAFFIC": {"outer_band_multiplier": 1.0}
            }}
        )
        widened, metadata = build_formula_v3_walk_forward(
            frame, config={**common, "series_overrides": {
                "SHAD_RUBIKA_TRAFFIC": {"outer_band_multiplier": 1.10}
            }}
        )

        self.assertListEqual(base["status"].tolist(), widened["status"].tolist())
        for column in ("base", "level", "sigma", "expected", "expected_log1p", "z", "m50", "lower_50", "upper_50"):
            np.testing.assert_allclose(
                widened[column].to_numpy(dtype=np.float64),
                base[column].to_numpy(dtype=np.float64),
                rtol=0.0,
                atol=1e-12,
                equal_nan=True,
                err_msg=f"outer widening must not change {column}",
            )
        ready = widened["status"].eq("READY")
        self.assertGreater(int(ready.sum()), 0)
        np.testing.assert_allclose(
            widened.loc[ready, "m80"].to_numpy(dtype=np.float64),
            base.loc[ready, "m80"].to_numpy(dtype=np.float64) * 1.10,
            rtol=1e-10,
            atol=1e-12,
        )
        self.assertTrue((widened.loc[ready, "lower_80"] <= base.loc[ready, "lower_80"]).all())
        self.assertTrue((widened.loc[ready, "upper_80"] >= base.loc[ready, "upper_80"]).all())
        self.assertEqual(metadata["diagnostics"]["outer_band_multiplier"], 1.10)

    def test_expected_and_observed_chart_axis_titles_are_removed_but_legend_remains(self):
        source = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        self.assertNotIn('title: "Expected"', source)
        self.assertNotIn('title: "Observed"', source)
        self.assertIn('Observed</button>', source)
        self.assertIn('Expected</button>', source)

    def test_z_chart_is_larger_and_linked_zoom_controls_are_present(self):
        source = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        css = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.css").read_text(encoding="utf-8")
        self.assertIn("height: 180", source)
        self.assertIn("height:180px", css)
        self.assertIn("const zoomTime =", source)
        self.assertIn("Zoom −", source)
        self.assertIn("Zoom +", source)
        self.assertIn("Fit Y", source)

    def test_pointer_updates_do_not_rebuild_chart_data_or_validation_metrics(self):
        source = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        self.assertIn("const drawable = useMemo", source)
        self.assertIn("const validation = useMemo", source)
        self.assertIn("const canUseLogScale = useMemo", source)


    def test_z_diagnostic_mismatch_counts_are_returned_and_destructured(self):
        source = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        validation_start = source.index("const validation = useMemo")
        return_start = source.index("return {", validation_start)
        return_end = source.index("}, [chartRows, frozenMode])", return_start)
        returned = source[return_start:return_end]
        destructure_start = source.index("const {", return_end)
        destructure_end = source.index("} = validation", destructure_start)
        destructured = source[destructure_start:destructure_end]

        for field in ("zRecomputeMismatches", "zBand80ParityMismatches"):
            with self.subTest(field=field):
                self.assertIn(field, returned)
                self.assertIn(field, destructured)

    def test_chart_toolbar_exposes_safe_time_pan_and_grouped_controls(self):
        source = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        self.assertIn("const panTime =", source)
        self.assertIn('aria-label="Pan time window left"', source)
        self.assertIn('aria-label="Pan time window right"', source)
        self.assertIn('role="toolbar"', source)
        self.assertIn('className="formula-v3-control-group"', source)


    def test_six_hour_live_window_is_requested_and_raw_points_are_not_hidden_by_model_warmup(self):
        page = (ROOT / "web-dashboard" / "src" / "SourceDashboardPage.tsx").read_text(encoding="utf-8")
        api = (ROOT / "web-dashboard" / "dashboard_api" / "phase_d_api.py").read_text(encoding="utf-8")
        chart = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")

        self.assertIn('useState("6")', page)
        self.assertIn("const rangeToMs = rangeEndMs ?? Date.now();", page)
        self.assertIn("const rangeFromMs = rangeToMs - rangeDurationMs;", page)
        self.assertIn("isShadRubika ? rangeFromMs : undefined", page)
        self.assertIn("isShadRubika ? rangeToMs : undefined", page)
        self.assertIn("lower_ms=from_ms, upper_ms=to_ms", api)
        self.assertIn("...liveByTime.keys()", chart)
        self.assertIn("observed: chartRows.filter((row) => finite(row.actual))", chart)
        self.assertIn("livePoints.length === 0 &&", chart)
        self.assertIn("!hasLiveObservations && historicalPoints.length > 0", chart)
        self.assertIn('frozenMode ? row.point.status === "FROZEN_TEST" : row.point.status === "READY"', chart)

    def test_sessions_have_separate_short_term_impulse_signal_without_replacing_baseline_z(self):
        live = (ROOT / "web-dashboard" / "dashboard_api" / "web_dashboard_live_formula_v3.py").read_text(encoding="utf-8")
        chart = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        helper = (ROOT / "src" / "session_spike.py").read_text(encoding="utf-8")

        self.assertIn('series_id == "SHAD_RUBIKA_SESSIONS"', live)
        self.assertIn("_CACHE_MODEL_REVISION = 16", live)
        self.assertIn("compute_session_spike_signal", live)
        self.assertIn("spike_detected", live)
        self.assertIn('const isSessionsSeries = series.series_id === "SHAD_RUBIKA_SESSIONS"', chart)
        self.assertIn("spikeScore: isSessionsSeries", chart)
        self.assertIn("spikeUp.setData(chartInput.spikeUp)", chart)
        self.assertIn("spikeDown.setData(chartInput.spikeDown)", chart)
        self.assertIn("zSpike.setData(chartInput.spikeScore)", chart)
        self.assertIn("prior_steps.append(current_step)", helper)
        self.assertIn('"lookback_steps": 7', live)
        self.assertIn('"lookback_minutes": 14', live)
        self.assertIn('"minimum_history_steps": 5', live)

    def test_sessions_impulse_line_is_smoothed_for_display_only_and_preserves_strong_events(self):
        chart = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")

        self.assertIn("const IMPULSE_DISPLAY_ALPHA = 0.45", chart)
        self.assertIn("const IMPULSE_DISPLAY_PEAK_THRESHOLD = 5", chart)
        self.assertIn("const IMPULSE_DISPLAY_MAX_GAP_MS = 180_000", chart)
        self.assertIn("smoothImpulseForDisplay(chartRows)", chart)
        self.assertIn("row.point.spike_detected === true", chart)
        self.assertIn("Math.abs(raw) >= IMPULSE_DISPLAY_PEAK_THRESHOLD", chart)
        self.assertIn("selected?.spike_score", chart)
        self.assertIn("const spikeRows = chartRows.filter((row) => row.point.spike_detected === true)", chart)
        self.assertIn("spikeUp.setData(chartInput.spikeUp)", chart)
        self.assertIn("spikeDown.setData(chartInput.spikeDown)", chart)

    def test_chart_time_presets_and_edge_pan_request_a_new_collector_window(self):
        page = (ROOT / "web-dashboard" / "src" / "SourceDashboardPage.tsx").read_text(encoding="utf-8")
        chart = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        api = (ROOT / "web-dashboard" / "dashboard_api" / "phase_d_api.py").read_text(encoding="utf-8")
        live = (ROOT / "web-dashboard" / "dashboard_api" / "web_dashboard_live_formula_v3.py").read_text(encoding="utf-8")

        self.assertIn("onRequestWindowHours(requestedHours)", chart)
        self.assertIn("onNavigateWindow(direction)", chart)
        self.assertIn("range.from <= 0.5", chart)
        self.assertIn("range.to >= maxIndex - 0.5", chart)
        self.assertIn("requestedWindowHours?: number;", page)
        self.assertIn("onRequestWindowHours?: (hours: number) => void;", page)
        self.assertIn("onNavigateWindow?: (direction: -1 | 1) => void;", page)
        self.assertIn('requestedWindowHours={dashboardType === "shad-rubika" ? Number(rangeHours) : undefined}', page)
        self.assertIn('onRequestWindowHours={dashboardType === "shad-rubika" ? requestShadWindowHours : undefined}', page)
        self.assertIn('onNavigateWindow={dashboardType === "shad-rubika" ? navigateShadWindow : undefined}', page)
        self.assertIn("chartRangeKey={chartRangeKey}", page)
        self.assertIn('setRangeHours(event.target.value)', page)
        self.assertNotIn('setRangeHours(event.target.value); setRangeEndMs(null)', page)
        self.assertIn("requestedWindowHours === requestedHours", chart)
        self.assertIn('title="Fit the complete selected source window in the chart"', chart)
        self.assertIn('option value="48">Last 2 days', page)
        self.assertIn('option value="72">Last 3 days', page)
        self.assertIn("{rangeWindowLabel} SOURCE WINDOW", page)
        self.assertIn("to_ms - from_ms > 7 * 86_400_000", api)
        self.assertIn("lower_ms = min(timestamps) - _HISTORY_MS", live)
        self.assertIn("upper_ms = max(_slot(timestamp) for timestamp in timestamps) + _GRID_MS // 2", live)
        self.assertIn("_CACHE_TAIL_ROWS = 6_000", live)

    def test_drag_selection_uses_plot_width_not_the_price_scale_width(self):
        source = (ROOT / "web-dashboard" / "src" / "FormulaV3AnalysisChart.tsx").read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count("timeScale().width()"), 2)

    def test_dist_references_existing_generated_assets(self):
        self.assertTrue(built_asset_path("js").is_file())
        self.assertTrue(built_asset_path("css").is_file())
