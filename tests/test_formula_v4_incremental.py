"""Incremental Formula V4 equivalence and checkpoint invalidation tests."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
import zlib
from unittest.mock import patch
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web-dashboard"))

from src.baseline_v3_model import build_formula_v3_walk_forward
from src.formula_v4_incremental import append_formula_v4_points
from dashboard_api import web_dashboard_live_formula_v3 as live_formula
from dashboard_api.web_dashboard_live_formula_v3 import (
    _attach_active_core_baseline,
    _checkpoint_prefix_is_unchanged,
    _read_checkpoint,
    _write_checkpoint,
)


GRID_MS = 120_000
DAY_MS = 86_400_000


def _config() -> dict:
    return {
        "history_weeks": 6,
        "window_radius_slots": 3,
        "minimum_reference_samples": 18,
        "minimum_reference_weeks": 4,
        "level_window_hours": 2,
        "level_exclusion_hours": 0.25,
        "minimum_level_samples": 30,
        "adaptation_scale_floor": 0.01,
        "winsor_clip_scale": 4.0,
        "max_level_abs_log": 0.80,
        "max_level_step_log_per_sample": 0.003,
        "calibration_primary_days": 56,
        "calibration_fallback_days": 14,
        "calibration_min_primary_samples": 4,
        "calibration_min_secondary_samples": 7,
        "calibration_min_global_samples": 100,
        "calibration_min_effective_samples": 5,
        "calibration_width_floor_log": 0.01,
        "reference_workers": 1,
        "reference_chunk_rows": 10_000,
    }


def _observations(days: int = 30) -> pd.DataFrame:
    count = days * DAY_MS // GRID_MS
    timestamps = 60_000 + np.arange(count, dtype=np.int64) * GRID_MS
    values = 1_000.0 + 7.0 * np.sin(np.arange(count) / 31.0)
    frame = pd.DataFrame({
        "series_id": "SHAD_RUBIKA_SESSIONS",
        "baseline_slot_timestamp_ms": timestamps,
        "value": values,
        "active_baseline_log1p": np.log1p(1_000.0),
        "active_baseline_sigma_log": 0.08,
        "active_baseline_count": 150,
        "active_baseline_ready": True,
        "active_baseline_source": "validated_candidate_baseline",
    })
    return frame


class FormulaV4IncrementalTests(unittest.TestCase):
    def test_multiple_point_append_matches_full_calibration_bands(self):
        target = pd.Timestamp("2026-12-13 10:31:00", tz="Asia/Tehran")
        last_timestamp = int(target.tz_convert("UTC").timestamp() * 1000)
        count = 60 * DAY_MS // GRID_MS
        timestamps = last_timestamp - np.arange(count - 1, -1, -1, dtype=np.int64) * GRID_MS
        values = 1_000.0 + 7.0 * np.sin(np.arange(count) / 31.0)
        frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_SESSIONS",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
            "active_baseline_log1p": np.log1p(1_000.0),
            "active_baseline_sigma_log": 0.08,
            "active_baseline_count": 150,
            "active_baseline_ready": True,
            "active_baseline_source": "validated_candidate_baseline",
        })
        tail_size = 18
        first_tail_timestamp = int(timestamps[-tail_size])
        calibration_start = first_tail_timestamp - 14 * DAY_MS - GRID_MS
        prefix_model, _ = build_formula_v3_walk_forward(
            frame.iloc[:-tail_size].copy(),
            config=_config(),
            calibration_output_start_ms=calibration_start,
        )
        full_model, _ = build_formula_v3_walk_forward(
            frame,
            config=_config(),
            calibration_output_start_ms=calibration_start,
        )
        tail = frame.iloc[-tail_size:].copy()
        incremental = append_formula_v4_points(
            prefix_model,
            tail,
            config=_config(),
            series_id="SHAD_RUBIKA_SESSIONS",
        )
        self.assertEqual(len(incremental), tail_size)
        expected = full_model.tail(tail_size).reset_index(drop=True)
        actual = incremental.reset_index(drop=True)
        for column in (
            "calibration_primary_count",
            "calibration_secondary_count",
            "calibration_sample_count",
            "calibration_q025",
            "calibration_q975",
            "band_volatility_multiplier",
            "lower_95",
            "upper_95",
            "s95",
        ):
            np.testing.assert_allclose(
                pd.to_numeric(actual[column], errors="coerce").to_numpy(dtype=np.float64),
                pd.to_numeric(expected[column], errors="coerce").to_numpy(dtype=np.float64),
                rtol=1e-10,
                atol=1e-9,
                equal_nan=True,
                err_msg=f"Incremental calibration mismatch in {column}",
            )

    def test_primary_weekday_bucket_does_not_overflow_int8(self):
        # Sunday 10:31 Tehran used to collide with Tuesday 02:31 because
        # weekday (int8) was multiplied by 48 before widening. The collision
        # doubled the primary calibration pool and distorted empirical bands.
        target = pd.Timestamp("2026-12-13 10:31:00", tz="Asia/Tehran")
        last_timestamp = int(target.tz_convert("UTC").timestamp() * 1000)
        self.assertEqual(last_timestamp % GRID_MS, 60_000)
        count = 60 * DAY_MS // GRID_MS
        timestamps = last_timestamp - np.arange(count - 1, -1, -1, dtype=np.int64) * GRID_MS
        values = np.full(count, 1_000_000.0, dtype=np.float64)
        frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_SESSIONS",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
            "active_baseline_log1p": np.log1p(1_000_000.0),
            "active_baseline_sigma_log": 0.08,
            "active_baseline_count": 150,
            "active_baseline_ready": True,
            "active_baseline_source": "validated_candidate_baseline",
        })
        model, _ = build_formula_v3_walk_forward(
            frame,
            config=_config(),
            calibration_output_start_ms=int(timestamps[-1]),
        )
        last = model.iloc[-1]
        local_times = pd.to_datetime(
            model["timestamp_ms"], unit="ms", utc=True
        ).dt.tz_convert("Asia/Tehran")
        last_local = local_times.iloc[-1]
        last_bucket = int(last_local.day_of_week) * 48 + int(
            (last_local.hour * 60 + last_local.minute) // 30
        )
        prior_window = model.loc[
            (model["timestamp_ms"] >= int(timestamps[-1]) - 56 * DAY_MS)
            & (model["timestamp_ms"] < int(timestamps[-1]))
        ].copy()
        prior_local = local_times.loc[prior_window.index]
        prior_buckets = (
            prior_local.dt.day_of_week.to_numpy(dtype=np.int16) * 48
            + (
                (prior_local.dt.hour.to_numpy(dtype=np.int16) * 60
                 + prior_local.dt.minute.to_numpy(dtype=np.int16)) // 30
            )
        )
        eligible = (
            prior_window["calibration_inlier"].fillna(False).to_numpy(dtype=bool)
            & np.isfinite(pd.to_numeric(
                prior_window["forecast_error"], errors="coerce"
            ).to_numpy(dtype=np.float64))
            & (prior_buckets == last_bucket)
        )
        expected_count = int(eligible.sum())
        self.assertGreater(expected_count, 0)
        self.assertEqual(int(last["calibration_primary_count"]), expected_count)

    def test_large_append_is_processed_in_bounded_incremental_batches(self):
        checkpoint = pd.DataFrame({
            "timestamp_ms": [60_000],
            "value_raw": [100.0],
        })
        appended = pd.DataFrame({
            "baseline_slot_timestamp_ms": 180_000 + np.arange(245, dtype=np.int64) * GRID_MS,
            "value": np.arange(245, dtype=np.float64) + 101.0,
        })
        batch_sizes = []

        def fake_append(current, batch, *, config, series_id):
            batch_sizes.append(len(batch))
            return pd.DataFrame({
                "timestamp_ms": batch["baseline_slot_timestamp_ms"].to_numpy(dtype=np.int64),
                "value_raw": batch["value"].to_numpy(dtype=np.float64),
            })

        with patch.object(live_formula, "append_formula_v4_points", side_effect=fake_append):
            result = live_formula._append_formula_v4_in_batches(
                checkpoint, appended, config={}, series_id="SHAD_RUBIKA_SESSIONS", batch_size=120
            )

        self.assertEqual(batch_sizes, [120, 120, 5])
        self.assertEqual(len(result), 245)
        self.assertEqual(int(result["timestamp_ms"].iloc[-1]), int(appended["baseline_slot_timestamp_ms"].iloc[-1]))

    def test_batched_large_append_matches_single_incremental_append(self):
        complete = _observations(days=30)
        split = len(complete) - 245
        initial = complete.iloc[:split].reset_index(drop=True)
        appended = complete.iloc[split:].reset_index(drop=True)
        config = _config()
        checkpoint, _ = build_formula_v3_walk_forward(initial, config=config)

        single = append_formula_v4_points(
            checkpoint, appended, config=config, series_id="SHAD_RUBIKA_SESSIONS"
        )
        batched = live_formula._append_formula_v4_in_batches(
            checkpoint, appended, config=config, series_id="SHAD_RUBIKA_SESSIONS"
        )

        pd.testing.assert_frame_equal(
            batched.reset_index(drop=True),
            single.reset_index(drop=True),
            check_dtype=False,
            check_exact=False,
            rtol=1e-8,
            atol=1e-8,
        )

    def test_append_only_result_matches_full_walk_forward(self):
        complete = _observations()
        split = len(complete) - 6
        initial = complete.iloc[:split].reset_index(drop=True)
        appended = complete.iloc[split:].reset_index(drop=True)
        config = _config()

        config["level_profiles"] = {
            "SHAD_RUBIKA_SESSIONS": {
                "level_window_hours": 2,
                "level_exclusion_hours": 0.25,
                "minimum_level_samples": 30,
                "level_admission_sigma_limit": 2.0,
                "level_admission_sigma_floor_log": 0.07,
            }
        }
        checkpoint, _ = build_formula_v3_walk_forward(
            initial, config=config
        )
        incremental = append_formula_v4_points(
            checkpoint,
            appended,
            config=config,
            series_id="SHAD_RUBIKA_SESSIONS",
        )
        batch, _ = build_formula_v3_walk_forward(
            complete, config=config
        )

        fields = [
            "base", "reference_count", "reference_week_count",
            "sigma", "adaptation_scale", "short_volatility_scale",
            "band_volatility_reference_scale", "band_volatility_multiplier", "local_trend",
            "detrended_residual", "residual", "prior_level",
            "first_winsorized", "preliminary_level", "clean_residual",
            "level_candidate", "level", "level_applied",
            "level_sample_count", "last_level_update_timestamp_ms",
            "level_staleness_ms", "expected", "expected_log1p",
            "forecast_error", "calibration_q025", "calibration_q10",
            "calibration_q25", "calibration_q75", "calibration_q90",
            "calibration_q975", "calibration_effective_n", "s95",
            "lower_50", "upper_50", "lower_80", "upper_80",
            "lower_95", "upper_95", "calibration_coverage95_14d",
            "seasonal_reference_score", "seasonal_reference_break",
            "data_quality_score", "calibration_quality_score",
            "band_efficiency_score", "model_stability_score",
            "confidence_score", "level_rate_limited_fraction_24h",
        ]
        expected = batch.iloc[split:].reset_index(drop=True)
        actual = incremental.reset_index(drop=True)
        self.assertEqual(len(actual), len(expected))
        for field in fields:
            with self.subTest(field=field):
                np.testing.assert_allclose(
                    pd.to_numeric(actual[field], errors="coerce").to_numpy(dtype=float),
                    pd.to_numeric(expected[field], errors="coerce").to_numpy(dtype=float),
                    rtol=1e-8,
                    atol=1e-8,
                    equal_nan=True,
                )
        for field in (
            "status", "anomaly_status", "anomaly_direction",
            "confidence", "data_quality_status", "calibration_source",
            "seasonal_base_source",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    actual[field].astype(str).tolist(),
                    expected[field].astype(str).tolist(),
                )


    def test_incremental_local_volatility_bands_match_full_rebuild(self):
        complete = _observations(days=30)
        values = complete["value"].to_numpy(dtype=np.float64).copy()
        rng = np.random.default_rng(20261212)
        # Inject a three-hour high-volatility period without changing the mean.
        event_start = len(values) - 90
        values[event_start:] *= np.exp(rng.normal(0.0, 0.06, len(values) - event_start))
        complete["value"] = values
        config = _config()
        split = len(complete) - 6
        initial = complete.iloc[:split].reset_index(drop=True)
        appended = complete.iloc[split:].reset_index(drop=True)

        checkpoint, _ = build_formula_v3_walk_forward(initial, config=config)
        incremental = append_formula_v4_points(
            checkpoint, appended, config=config, series_id="SHAD_RUBIKA_SESSIONS"
        ).reset_index(drop=True)
        full, _ = build_formula_v3_walk_forward(complete, config=config)
        expected = full.iloc[split:].reset_index(drop=True)

        for field in (
            "short_volatility_scale", "band_volatility_reference_scale",
            "band_volatility_multiplier", "calibration_q025",
            "calibration_q975", "lower_95", "upper_95", "s95",
        ):
            with self.subTest(field=field):
                np.testing.assert_allclose(
                    pd.to_numeric(incremental[field], errors="coerce").to_numpy(dtype=float),
                    pd.to_numeric(expected[field], errors="coerce").to_numpy(dtype=float),
                    rtol=1e-8, atol=1e-8, equal_nan=True,
                )

    def test_sessions_moderate_ten_percent_shift_is_learned_but_thirty_percent_is_gated(self):
        complete = _observations(days=30)
        values = complete["value"].to_numpy(dtype=np.float64).copy()
        shift_start = len(values) - 4 * 24 * 30
        values[shift_start:] *= 1.10
        complete["value"] = values
        config = _config()
        config["level_profiles"] = {
            "SHAD_RUBIKA_SESSIONS": {
                "level_window_hours": 1,
                "level_exclusion_hours": 0.25,
                "minimum_level_samples": 20,
                "level_admission_sigma_limit": 2.0,
                "level_admission_sigma_floor_log": 0.07,
                "level_winsorization_passes": 1,
                "level_winsor_radius_floor_log": 0.07,
            }
        }
        model, _ = build_formula_v3_walk_forward(complete, config=config)
        final = model.iloc[-1]
        self.assertGreater(float(final["level"]), 0.05)
        self.assertGreater(float(final["expected"]), float(complete["value"].iloc[-1]) * 0.90)
        self.assertFalse(bool(final["seasonal_reference_break"]))

    def test_sessions_persistent_regime_remains_visible_above_seasonal_baseline(self):
        complete = _observations(days=30)
        values = complete["value"].to_numpy(dtype=np.float64).copy()
        # Seed the causal 84-day P99 Level cap with an earlier, temporary
        # elevated regime, then provide enough normal history to return Level
        # to the Seasonal Base. This reproduces the elevated historical cap
        # observed in the operational Sessions diagnostics.
        values[:24 * 30] *= 2.0

        # A later sustained 2x Sessions regime ends only 44 minutes before the
        # final point. While that regime is active, the visual Baseline must
        # remain anchored to the causal seasonal reference and must not absorb
        # the change into Adaptive Level.
        shifted_start = len(values) - 18 * 30
        recovery_start = len(values) - 22
        values[shifted_start:recovery_start] *= 2.0
        complete["value"] = values

        shared_profile = {
            "level_window_hours": 6,
            "level_exclusion_hours": 0.5,
            "minimum_level_samples": 90,
        }
        ungated_config = _config()
        ungated_config["level_profiles"] = {
            "SHAD_RUBIKA_SESSIONS": dict(shared_profile)
        }
        ungated_model, _ = build_formula_v3_walk_forward(
            complete, config=ungated_config
        )
        guarded_config = _config()
        guarded_config["level_profiles"] = {
            "SHAD_RUBIKA_SESSIONS": {
                **shared_profile,
                "level_admission_sigma_limit": 2.0,
                "level_admission_sigma_floor_log": 0.07,
            }
        }
        guarded_model, metadata = build_formula_v3_walk_forward(
            complete, config=guarded_config
        )

        # The prior test inspected the final sample after the 44-minute normal
        # recovery, then incorrectly expected the elevated regime's Level to
        # remain applied. Inspect the last elevated sample instead.
        elevated_index = recovery_start - 1
        ungated_level = float(ungated_model["level"].iloc[elevated_index])
        guarded_level = float(guarded_model["level"].iloc[elevated_index])
        actual = float(complete["value"].iloc[elevated_index])
        ungated_expected = float(ungated_model["expected"].iloc[elevated_index])
        guarded_expected = float(guarded_model["expected"].iloc[elevated_index])

        # Without the per-series admission guard, the adaptive center is
        # allowed to learn a persistent shift. The production Sessions
        # profile retains its 2-sigma admission guard and therefore keeps a
        # large sustained jump visibly above the seasonal expectation.
        self.assertGreater(ungated_level, 0.50)
        self.assertLess(abs(guarded_level), 0.10)
        self.assertGreater(ungated_expected, actual * 0.90)
        self.assertLess(guarded_expected, actual * 0.70)
        self.assertTrue(bool(guarded_model["seasonal_reference_break"].iloc[elevated_index]))
        effective = metadata["diagnostics"]["effective_level_parameters"]
        self.assertEqual(effective["admission_sigma_limit"], 2.0)
        self.assertEqual(effective["admission_sigma_floor_log"], 0.07)


    def test_incremental_sessions_guard_matches_full_rebuild_after_regime_shift(self):
        complete = _observations(days=30)
        values = complete["value"].to_numpy(dtype=np.float64).copy()
        values[:24 * 30] *= 2.0
        shifted_start = len(values) - 18 * 30
        recovery_start = len(values) - 22
        values[shifted_start:recovery_start] *= 2.0
        complete["value"] = values

        config = _config()
        config["level_profiles"] = {
            "SHAD_RUBIKA_SESSIONS": {
                "level_window_hours": 1,
                "level_exclusion_hours": 0.25,
                "minimum_level_samples": 20,
                "level_admission_sigma_limit": 2.0,
                "level_admission_sigma_floor_log": 0.07,
                "level_winsorization_passes": 1,
                "level_winsor_radius_floor_log": 0.07,
            }
        }
        split = len(complete) - 6
        initial = complete.iloc[:split].reset_index(drop=True)
        appended = complete.iloc[split:].reset_index(drop=True)

        checkpoint, _ = build_formula_v3_walk_forward(initial, config=config)
        incremental = append_formula_v4_points(
            checkpoint,
            appended,
            config=config,
            series_id="SHAD_RUBIKA_SESSIONS",
        )
        full, _ = build_formula_v3_walk_forward(complete, config=config)
        expected = full.iloc[split:].reset_index(drop=True)
        actual = incremental.reset_index(drop=True)

        for field in (
            "clean_residual",
            "level_candidate",
            "level",
            "level_applied",
            "last_level_update_timestamp_ms",
            "level_staleness_ms",
            "expected",
            "expected_log1p",
            "forecast_error",
        ):
            with self.subTest(field=field):
                np.testing.assert_allclose(
                    pd.to_numeric(actual[field], errors="coerce").to_numpy(dtype=float),
                    pd.to_numeric(expected[field], errors="coerce").to_numpy(dtype=float),
                    rtol=1e-8,
                    atol=1e-8,
                    equal_nan=True,
                )
        self.assertEqual(actual["status"].astype(str).tolist(), expected["status"].astype(str).tolist())


    def test_sessions_single_winsor_pass_and_traffic_two_pass_default(self):
        sessions_frame = _observations(days=30)
        sessions_config = _config()
        sessions_config["level_profiles"] = {
            "SHAD_RUBIKA_SESSIONS": {
                "level_window_hours": 1,
                "level_exclusion_hours": 0.25,
                "minimum_level_samples": 20,
                "level_admission_sigma_limit": 2.0,
                "level_admission_sigma_floor_log": 0.07,
                "level_winsorization_passes": 1,
                "level_winsor_radius_floor_log": 0.07,
            }
        }
        sessions_model, sessions_meta = build_formula_v3_walk_forward(
            sessions_frame, config=sessions_config
        )
        sessions_params = sessions_meta["diagnostics"]["effective_level_parameters"]
        self.assertEqual(sessions_params["window_hours"], 1.0)
        self.assertEqual(sessions_params["exclusion_hours"], 0.25)
        self.assertEqual(sessions_params["minimum_samples"], 20)
        self.assertEqual(sessions_params["winsorization_passes"], 1)
        self.assertEqual(sessions_params["winsor_radius_floor_log"], 0.07)
        self.assertTrue(sessions_model["preliminary_level"].isna().all())
        np.testing.assert_allclose(
            sessions_model["clean_residual"].to_numpy(dtype=float),
            sessions_model["first_winsorized"].to_numpy(dtype=float),
            rtol=0.0,
            atol=0.0,
            equal_nan=True,
        )

        traffic_frame = sessions_frame.copy()
        traffic_frame["series_id"] = "SHAD_RUBIKA_TRAFFIC"
        traffic_model, traffic_meta = build_formula_v3_walk_forward(
            traffic_frame, config=_config()
        )
        traffic_params = traffic_meta["diagnostics"]["effective_level_parameters"]
        self.assertEqual(traffic_params["winsorization_passes"], 2)
        self.assertEqual(traffic_params["winsor_radius_floor_log"], 0.01)
        self.assertTrue(traffic_model["preliminary_level"].notna().any())

    def test_valid_unactivated_baseline_is_attached_as_preview_not_core_activation(self):
        series_id = "SHAD_RUBIKA_SESSIONS"

        class CandidateStore:
            _formula_v4_candidate_pointers = {
                "SHAD_RUBIKA_SESSIONS": {
                    "baseline_id": "candidate-001",
                    "panel_folder": "shad_sessions",
                    "artifact": "data/baseline/shad_sessions/versions/candidate-001/baseline.parquet",
                }
            }

            def active_pointer_for_series(self, requested_series_id):
                self.assert_series(requested_series_id)
                return None

            def manifest_for_series(self, requested_series_id):
                self.assert_series(requested_series_id)
                return {"_min_samples_ready": 100}

            def lookup(self, requested_series_id, weekday_index, slot_index):
                self.assert_series(requested_series_id)
                if not (0 <= int(weekday_index) <= 6 and 0 <= int(slot_index) < 720):
                    raise AssertionError(
                        f"invalid Baseline key: weekday={weekday_index}, slot={slot_index}"
                    )
                return {
                    "status": "READY",
                    "median": 1_200.0,
                    "count": 150,
                    "robust_sigma": 100.0,
                }

            @staticmethod
            def assert_series(requested_series_id):
                if requested_series_id != "SHAD_RUBIKA_SESSIONS":
                    raise AssertionError(requested_series_id)

        source = pd.DataFrame({
            "baseline_slot_timestamp_ms": [60_000, 180_000],
        })
        prepared, metadata = _attach_active_core_baseline(
            source, series_id, CandidateStore()
        )
        self.assertEqual(metadata["status"], "candidate_not_activated")
        self.assertTrue(metadata["core_activation_required"])
        self.assertEqual(metadata["baseline_id"], "candidate-001")
        self.assertEqual(metadata["matched_ready_slots"], 2)
        self.assertTrue(prepared["active_baseline_ready"].all())
        self.assertTrue(
            prepared["active_baseline_source"].eq("validated_candidate_baseline").all()
        )
        np.testing.assert_allclose(
            prepared["active_baseline_log1p"].to_numpy(dtype=float),
            np.log1p(1_200.0),
            rtol=0.0,
            atol=1e-12,
        )

    def test_checkpoint_is_durable_and_invalidated_by_source_or_config_revision(self):
        model, _metadata = build_formula_v3_walk_forward(
            _observations(days=14), config=_config()
        )
        frame = model.copy()
        last_timestamp = int(frame["timestamp_ms"].iloc[-1])
        diagnostics = {
            "calculation_mode": "full_rebuild",
            "latest_input_timestamp_ms": last_timestamp,
        }
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / "formula_v4_checkpoint.sqlite"
            _write_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-1", frame, diagnostics,
            )
            restored = _read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-1",
            )
            self.assertIsNotNone(restored)
            restored_frame, restored_diagnostics = restored
            pd.testing.assert_frame_equal(
                restored_frame, frame, check_dtype=False
            )
            self.assertEqual(
                restored_diagnostics["calculation_mode"], "full_rebuild"
            )
            self.assertIsNone(_read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "changed-config",
                "collector-revision-1",
            ))
            self.assertIsNone(_read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-2",
            ))

    def test_corrupt_or_incomplete_checkpoint_fails_closed(self):
        model, _metadata = build_formula_v3_walk_forward(
            _observations(days=14), config=_config()
        )
        last_timestamp = int(model["timestamp_ms"].iloc[-1])
        diagnostics = {"latest_input_timestamp_ms": last_timestamp}
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / "formula_v4_checkpoint.sqlite"
            _write_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-1", model, diagnostics,
            )
            records = json.loads(model.to_json(
                orient="records", double_precision=15, force_ascii=False
            ))
            records[-2]["timestamp_ms"] = records[-1]["timestamp_ms"]
            corrupted = zlib.compress(
                json.dumps(records, allow_nan=False).encode("utf-8")
            )
            with sqlite3.connect(str(cache)) as connection:
                connection.execute(
                    "UPDATE formula_v4_live_checkpoint SET history_zlib = ? WHERE series_id = ?",
                    (corrupted, "SHAD_RUBIKA_SESSIONS"),
                )
            self.assertIsNone(_read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature"
            ))

    def test_checkpoint_writer_rejects_missing_continuation_state(self):
        incomplete = pd.DataFrame({
            "timestamp_ms": [60_000],
            "value_raw": [100.0],
            "value_log1p": [np.log1p(100.0)],
        })
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / "formula_v4_checkpoint.sqlite"
            with self.assertRaisesRegex(ValueError, "incomplete Formula V4 checkpoint"):
                _write_checkpoint(
                    cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                    "collector-revision-1", incomplete, {},
                )

    def test_checkpoint_accepts_pure_append_and_rejects_edits_deletions_and_late_rows(self):
        complete = _observations(days=2)
        checkpoint_rows = complete.iloc[:-2].copy()
        checkpoint = pd.DataFrame({
            "timestamp_ms": checkpoint_rows["baseline_slot_timestamp_ms"].to_numpy(),
            "value_raw": checkpoint_rows["value"].to_numpy(),
        })
        ok, new_rows, count = _checkpoint_prefix_is_unchanged(
            checkpoint, complete
        )
        self.assertTrue(ok)
        self.assertEqual(count, 2)
        self.assertEqual(len(new_rows), 2)

        edited = complete.copy()
        edited.loc[10, "value"] += 2.0
        ok, _, _ = _checkpoint_prefix_is_unchanged(checkpoint, edited)
        self.assertFalse(ok)

        deleted = complete.drop(index=10).reset_index(drop=True)
        ok, _, _ = _checkpoint_prefix_is_unchanged(checkpoint, deleted)
        self.assertFalse(ok)

        late_checkpoint = checkpoint.drop(index=11).reset_index(drop=True)
        ok, _, _ = _checkpoint_prefix_is_unchanged(late_checkpoint, complete)
        self.assertFalse(ok)

    def test_checkpoint_accepts_normal_sliding_history_retention(self):
        complete = _observations(days=2)
        checkpoint_source = complete.iloc[:-2].copy()
        checkpoint = pd.DataFrame({
            "timestamp_ms": checkpoint_source["baseline_slot_timestamp_ms"].to_numpy(),
            "value_raw": checkpoint_source["value"].to_numpy(),
        })
        # Old rows which precede the new causal context are no longer required.
        sliding = complete.iloc[3:].reset_index(drop=True)
        ok, new_rows, count = _checkpoint_prefix_is_unchanged(
            checkpoint, sliding
        )
        self.assertTrue(ok)
        self.assertEqual(count, 2)
        self.assertEqual(len(new_rows), 2)

    def test_revision_without_new_canonical_rows_reuses_checkpoint(self):
        complete = _observations(days=2)
        checkpoint = pd.DataFrame({
            "timestamp_ms": complete["baseline_slot_timestamp_ms"].to_numpy(),
            "value_raw": complete["value"].to_numpy(),
        })
        ok, new_rows, count = _checkpoint_prefix_is_unchanged(
            checkpoint, complete
        )
        self.assertTrue(ok)
        self.assertTrue(new_rows.empty)
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
