"""Restart-safe, causal Formula V4 live Shadow evaluator.

The evaluator reads Collector V4 as its immutable observation source and may
use a validated active Core Baseline as its seasonal center. It never changes
Core pointers or Collector data. Formula outputs are persisted in a separate
SQLite cache; a cache miss rebuilds the causal model from source history.
"""
from __future__ import annotations

import csv
import hashlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
import math
import re
import sqlite3
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from contextlib import ExitStack, contextmanager, nullcontext
from typing import Any

from collector_v4.storage import GraphStore

from collector_v4.baseline_source import (
    load_v4_registry,
    read_graph_points,
    read_graph_raw_points_for_analysis,
    read_graph_revision_token,
    read_graph_storage_summary,
    formula_v4_model_config_sha256,
)

import numpy as np
import pandas as pd

from src.baseline_v3_model import ALGORITHM_REVISION, build_formula_v3_walk_forward
from src.formula_v4_incremental import append_formula_v4_points

_GRID_MS = 120_000
_GRID_PHASE_MS = 60_000
_DAY_MS = 86_400_000
_WEEK_MS = 7 * _DAY_MS
_HISTORY_MS = 91 * _DAY_MS
_CACHE_TAIL_ROWS = 6_000
_CACHE_MODEL_REVISION = 29
_FORMULA_ALGORITHM_VERSION = 4
_FORMULA_ALGORITHM_REVISION = ALGORITHM_REVISION
_FORMULA_ARTIFACT_SCHEMA_VERSION = 3
_CHECKPOINT_SCHEMA_VERSION = 6
_CHECKPOINT_RETENTION_MS = 100 * _DAY_MS
_INCREMENTAL_APPEND_BATCH_SIZE = 120
_CHECKPOINT_REQUIRED_COLUMNS = frozenset({
    "timestamp_ms", "value_raw", "value_log1p", "residual", "sigma",
    "has_reference", "first_winsorized", "clean_residual",
    "detrended_residual", "level_candidate", "level",
    "last_level_update_timestamp_ms", "forecast_error",
    "calibration_inlier", "calibrated", "outside_95",
    "anomaly_status", "anomaly_direction", "anomaly_streak",
    "warning_start_ms", "critical_score_streak", "data_quality_status",
    "flatline_start_ms", "flatline_transitions", "level_rate_limited",
    "active_baseline_ready",
    "seasonal_reference_freeze_active",
    "seasonal_reference_freeze_release_count",
    "short_volatility_scale", "band_volatility_reference_scale",
    "band_volatility_multiplier",
})
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SERIES_LOCKS_GUARD = threading.Lock()
_SERIES_LOCKS: dict[str, Any] = {}
_ARTIFACT_CACHE_LOCK = threading.RLock()
_ARTIFACT_CACHE: dict[str, tuple[int, int, str, list[dict[str, Any]]]] = {}
_CORE_BASELINE_STORE_LOCK = threading.RLock()
_CORE_BASELINE_STORES: dict[str, tuple[Any, tuple, tuple]] = {}
_CACHE_CONNECTION_INIT_LOCK = threading.RLock()
_CACHE_INITIALIZED_PATHS: set[str] = set()


def _series_build_lock(series_id: str):
    """Return a stable in-process lock for one independent telemetry series."""
    key = str(series_id or "").strip() or "__unknown__"
    with _SERIES_LOCKS_GUARD:
        lock = _SERIES_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SERIES_LOCKS[key] = lock
        return lock
def _unactivated_baseline_version_signature(
    baseline_root: Path,
    panel_map: dict[str, str],
) -> tuple:
    """Cheaply detect candidate-version additions/changes without hashing Parquet."""
    signature: list[tuple] = []
    for series_id, folder in sorted(panel_map.items()):
        panel_root = baseline_root / folder
        pointer_file = panel_root / "active.json"
        if pointer_file.is_file():
            # A present pointer, even if malformed, must not silently fall back
            # to an unactivated version.
            signature.append((series_id, "active_pointer_present"))
            continue
        versions_root = panel_root / "versions"
        try:
            version_dirs = sorted(
                (item for item in versions_root.iterdir() if item.is_dir()),
                key=lambda item: item.name,
            )
            root_stat = versions_root.stat()
            signature.append((
                series_id, int(root_stat.st_mtime_ns), int(root_stat.st_size)
            ))
        except OSError:
            signature.append((series_id, "no_versions"))
            continue
        for version_dir in version_dirs:
            values: list[Any] = [series_id, version_dir.name]
            for filename in ("manifest.json", "baseline.parquet"):
                try:
                    stat = (version_dir / filename).stat()
                    values.extend((int(stat.st_mtime_ns), int(stat.st_size)))
                except OSError:
                    values.extend((0, 0))
            signature.append(tuple(values))
    return tuple(signature)


def _load_unactivated_baseline_candidates(
    store: Any,
    baseline_root: Path,
    panel_map: dict[str, str],
) -> dict[str, dict[str, Any]]:
    """Load the newest fully validated version only for series with no pointer.

    This is a read-only Formula V4 preview fallback. It never writes active.json
    and never changes the Baseline selected by Core for production decisions.
    """
    from core.baseline_store import _manifest_min_samples_ready
    from core.baseline_versions import active_path, artifact_path, validate_version

    candidates: dict[str, dict[str, Any]] = {}
    store._formula_v4_candidate_pointers = {}
    for series_id, folder in sorted(panel_map.items()):
        if store.active_pointer_for_series(series_id):
            continue
        pointer_file = active_path(baseline_root, folder)
        if pointer_file.is_file():
            # A corrupt or mismatched active pointer is a fail-closed state.
            continue
        versions_root = baseline_root / folder / "versions"
        try:
            version_dirs = [
                item for item in versions_root.iterdir() if item.is_dir()
            ]
        except OSError:
            continue

        def candidate_order(version_dir: Path) -> tuple[str, int, str]:
            try:
                manifest = _read_json(version_dir / "manifest.json")
                created = str(manifest.get("created_at_utc") or "")
            except Exception:
                created = ""
            try:
                modified = int(version_dir.stat().st_mtime_ns)
            except OSError:
                modified = 0
            return created, modified, version_dir.name

        version_dirs.sort(key=candidate_order, reverse=True)
        for version_dir in version_dirs:
            baseline_id = version_dir.name
            report = validate_version(
                baseline_root,
                folder,
                baseline_id,
                expected_series_id=series_id,
            )
            if not report.get("ok"):
                continue
            manifest = report.get("manifest")
            if not isinstance(manifest, dict):
                continue
            try:
                minimum_samples = _manifest_min_samples_ready(manifest)
            except ValueError:
                continue
            try:
                path = artifact_path(baseline_root, folder, baseline_id)
                loaded = store._ingest_file(
                    path,
                    series_id_override=series_id,
                    kind="parquet",
                    min_samples_ready=minimum_samples,
                    baseline_id=baseline_id,
                )
            except Exception:
                loaded = False
            if not loaded:
                continue

            stored_manifest = dict(manifest)
            stored_manifest["_min_samples_ready"] = minimum_samples
            store._manifest_by_series[series_id] = stored_manifest
            pointer = {
                "panel_folder": folder,
                "baseline_id": baseline_id,
                "legacy": False,
                "artifact": str(path),
                "candidate_not_activated": True,
            }
            store._formula_v4_candidate_pointers[series_id] = pointer
            candidates[series_id] = {
                "baseline_id": baseline_id,
                "panel_folder": folder,
                "minimum_samples_ready": minimum_samples,
                "artifact": str(path),
            }
            break
    return candidates


def _active_core_baseline_store(
    project_root: Path,
    registry: dict[str, dict[str, Any]],
    requested_series_ids: list[str],
) -> tuple[Any | None, tuple, dict[str, Any]]:
    """Load active Core Baselines and validated, non-activated preview candidates."""
    try:
        core_config = _read_json(project_root / "config" / "core.json")
        baseline_config = core_config.get("baseline") or {}
        raw_root = str(baseline_config.get("root") or "data/baseline").strip()
        baseline_root = Path(raw_root)
        if not baseline_root.is_absolute():
            baseline_root = project_root / baseline_root
        baseline_root = baseline_root.resolve()

        panel_map = {
            series_id: str(registry[series_id].get("baseline_folder") or "").strip()
            for series_id in requested_series_ids
            if series_id in registry
            and str(registry[series_id].get("baseline_folder") or "").strip()
        }
        if not panel_map:
            return None, (), {
                "status": "unmapped",
                "reason": "No requested Collector series has a Core baseline_folder mapping.",
                "root": str(baseline_root),
                "mapped_series": 0,
            }

        from core.baseline_store import BaselineStore

        store_key = json.dumps(
            {"root": str(baseline_root), "panel_map": panel_map},
            sort_keys=True,
            separators=(",", ":"),
        )
        with _CORE_BASELINE_STORE_LOCK:
            cached = _CORE_BASELINE_STORES.get(store_key)
            candidate_signature = _unactivated_baseline_version_signature(
                baseline_root, panel_map
            )
            rebuild = cached is None
            if cached is not None:
                cached_store, cached_active_signature, cached_candidate_signature = cached
                current_active_signature = cached_store.active_signature()
                rebuild = (
                    current_active_signature != cached_active_signature
                    or candidate_signature != cached_candidate_signature
                )
            if rebuild:
                store = BaselineStore(
                    root=str(baseline_root),
                    auto_discover=False,
                    panel_map=panel_map,
                )
                store.load()
                candidate_series = _load_unactivated_baseline_candidates(
                    store, baseline_root, panel_map
                )
                active_signature = store.active_signature()
                candidate_signature = _unactivated_baseline_version_signature(
                    baseline_root, panel_map
                )
                _CORE_BASELINE_STORES[store_key] = (
                    store, active_signature, candidate_signature
                )
            else:
                store = cached_store
                candidate_series = {
                    series_id: {
                        "baseline_id": pointer.get("baseline_id"),
                        "panel_folder": pointer.get("panel_folder"),
                        "artifact": pointer.get("artifact"),
                    }
                    for series_id, pointer in (
                        getattr(store, "_formula_v4_candidate_pointers", {}) or {}
                    ).items()
                }
                active_signature = cached_active_signature

        active_series = [
            series_id for series_id in panel_map
            if store.active_pointer_for_series(series_id)
        ]
        candidate_ids = sorted(candidate_series)
        effective_signature = (active_signature, candidate_signature)
        status = (
            "active" if active_series else
            "candidate_not_activated" if candidate_ids else
            "not_activated"
        )
        return store, effective_signature, {
            "status": status,
            "reason": None if active_series or candidate_ids else (
                "No validated active pointer or valid unactivated Baseline version exists."
            ),
            "root": str(baseline_root),
            "mapped_series": len(panel_map),
            "active_series": active_series,
            "validated_candidate_series": candidate_ids,
            "candidate_baselines": candidate_series,
        }
    except Exception as exc:
        return None, (), {
            "status": "unavailable",
            "reason": f"{type(exc).__name__}: {exc}",
            "mapped_series": 0,
        }


def _attach_active_core_baseline(
    frame: pd.DataFrame,
    series_id: str,
    store: Any | None,
    *,
    use_core_baseline: bool = True,
    allow_unactivated_candidate: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Attach an active Core Baseline in log1p units by Tehran slot.

    Unactivated candidates are preview-only. Shad/Rubika Formula V4 must use
    the same six-week causal reference as its Baseline Studio artifact and
    must not silently replace it with an unrelated Core preview candidate.
    """
    prepared = frame.copy()
    row_count = len(prepared)
    prepared["active_baseline_log1p"] = np.full(row_count, np.nan, dtype=np.float64)
    prepared["active_baseline_sigma_log"] = np.full(row_count, np.nan, dtype=np.float64)
    prepared["active_baseline_count"] = np.full(row_count, np.nan, dtype=np.float64)
    prepared["active_baseline_ready"] = np.zeros(row_count, dtype=bool)
    prepared["active_baseline_source"] = np.full(row_count, "", dtype=object)

    if not use_core_baseline:
        return prepared, {
            "status": "not_used",
            "reason": (
                "Shad/Rubika Formula V4 uses its own six-week causal seasonal reference, "
                "matching the Baseline Studio Formula V4 build; Core Baseline pointers "
                "are intentionally not mixed into these two live series."
            ),
            "baseline_id": None,
            "matched_ready_slots": 0,
            "model_input_rows": row_count,
        }

    active_pointer = store.active_pointer_for_series(series_id) if store is not None else None
    candidate_pointer = (
        (getattr(store, "_formula_v4_candidate_pointers", {}) or {}).get(series_id)
        if store is not None and allow_unactivated_candidate else None
    )
    pointer = active_pointer or candidate_pointer
    manifest = store.manifest_for_series(series_id) if store is not None else None
    is_candidate = bool(candidate_pointer and not active_pointer)
    baseline_source = (
        "validated_candidate_baseline" if is_candidate else "active_core_baseline"
    )
    if store is None or not pointer:
        return prepared, {
            "status": "not_activated" if store is not None else "unavailable",
            "reason": (
                "No active Core Baseline is selected for this live Formula V4 series."
                if store is not None else "Core Baseline store could not be loaded."
            ),
            "baseline_id": None,
            "matched_ready_slots": 0,
            "model_input_rows": row_count,
        }

    from core.features import features_from_nearest_grid_timestamp_ms

    ready_slots = 0
    timestamps = pd.to_numeric(
        prepared["baseline_slot_timestamp_ms"], errors="coerce"
    ).to_numpy(dtype=np.float64)
    base_values = np.full(row_count, np.nan, dtype=np.float64)
    sigma_values = np.full(row_count, np.nan, dtype=np.float64)
    counts = np.full(row_count, np.nan, dtype=np.float64)
    ready_flags = np.zeros(row_count, dtype=bool)

    for index, raw_timestamp in enumerate(timestamps):
        if not np.isfinite(raw_timestamp) or raw_timestamp <= 0:
            continue
        try:
            features = features_from_nearest_grid_timestamp_ms(int(raw_timestamp))
            baseline_row = store.lookup(
                series_id,
                int(features["weekday_index"]),
                int(features["slot_index"]),
            )
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if not isinstance(baseline_row, dict):
            continue
        if str(baseline_row.get("status") or "").strip().upper() != "READY":
            continue

        median = _finite(baseline_row.get("median"))
        sample_count = _finite(baseline_row.get("count"))
        if median is None or median < 0 or sample_count is None or sample_count < 1:
            continue

        spread = _finite(baseline_row.get("robust_sigma"))
        if spread is None:
            spread = _finite(baseline_row.get("sigma"))
        if spread is None:
            mad = _finite(baseline_row.get("mad"))
            spread = 1.4826 * mad if mad is not None else 0.0
        spread = max(0.0, float(spread))

        base_values[index] = math.log1p(median)
        sigma_values[index] = max(
            0.0,
            math.log1p(median + spread) - math.log1p(median),
        )
        counts[index] = sample_count
        ready_flags[index] = True
        ready_slots += 1

    prepared["active_baseline_log1p"] = base_values
    prepared["active_baseline_sigma_log"] = sigma_values
    prepared["active_baseline_count"] = counts
    prepared["active_baseline_ready"] = ready_flags
    prepared.loc[ready_flags, "active_baseline_source"] = baseline_source
    source_status = (
        "candidate_not_activated" if is_candidate else "active"
    )
    return prepared, {
        "status": source_status if ready_slots else (
            "candidate_without_ready_slots" if is_candidate else "active_without_ready_slots"
        ),
        "reason": None if ready_slots else (
            "The Baseline artifact is valid, but no model input timestamp matched a READY baseline slot."
        ),
        "baseline_id": pointer.get("baseline_id"),
        "panel_folder": pointer.get("panel_folder"),
        "source": baseline_source,
        "core_activation_required": is_candidate,
        "minimum_samples_ready": (
            manifest.get("_min_samples_ready", manifest.get("min_samples_ready"))
            if isinstance(manifest, dict) else None
        ),
        "matched_ready_slots": ready_slots,
        "model_input_rows": row_count,
        "coverage_ratio": round(ready_slots / row_count, 6) if row_count else 0.0,
    }


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _slot(timestamp_ms: int) -> int:
    offset = (int(timestamp_ms) - _GRID_PHASE_MS) % _GRID_MS
    signed = offset if offset <= _GRID_MS // 2 else offset - _GRID_MS
    return int(timestamp_ms) - signed


def _shadow_readiness_status(ready_points: int, matched_points: int, requested_points: int) -> str:
    """Distinguish a fully READY window from partial READY coverage."""
    if requested_points <= 0 or matched_points <= 0:
        return "shadow_no_overlap"
    if ready_points <= 0:
        return "shadow_warmup"
    if ready_points >= requested_points and matched_points >= requested_points:
        return "shadow_ready"
    return "shadow_partial_ready"


def _apply_feed_freshness(
    points: list[dict[str, Any]],
    diagnostics: dict[str, Any],
    project_root: Path,
    series_id: str,
    latest_timestamp_ms: int | None,
) -> None:
    """Apply Collector's configured source-age contract to the current response.

    Feed freshness is a data-quality signal, not a value anomaly. A stale feed
    lowers confidence and remains explicit; it does not rewrite Actual/Expected
    or manufacture missing samples.
    """
    if latest_timestamp_ms is None or latest_timestamp_ms <= 0:
        diagnostics["source_feed_status"] = "UNKNOWN"
        diagnostics["source_feed_age_seconds"] = None
        diagnostics["source_feed_limit_seconds"] = None
        return
    try:
        collector_config = _read_json(project_root / "config" / "collector.json")
        source_config = next(
            (
                item for item in collector_config.get("series", [])
                if isinstance(item, dict) and str(item.get("series_id") or "") == series_id
            ),
            None,
        )
        schedule = (source_config or {}).get("schedule") or {}
        expected_lag = _finite(schedule.get("expected_lag_seconds"))
        retry_tolerance = _finite(schedule.get("retry_lag_tolerance_seconds"))
        if expected_lag is None:
            raise ValueError("expected_lag_seconds is not configured for this series")
        limit_seconds = expected_lag + max(0.0, retry_tolerance or 0.0)
    except (OSError, ValueError, json.JSONDecodeError):
        diagnostics["source_feed_status"] = "UNKNOWN"
        diagnostics["source_feed_age_seconds"] = round(
            max(0.0, (time.time() * 1000 - latest_timestamp_ms) / 1000), 1
        )
        diagnostics["source_feed_limit_seconds"] = None
        return

    age_seconds = max(0.0, (time.time() * 1000 - latest_timestamp_ms) / 1000)
    stale = age_seconds > limit_seconds
    diagnostics["source_feed_status"] = "STALE" if stale else "FRESH"
    diagnostics["source_feed_age_seconds"] = round(age_seconds, 1)
    diagnostics["source_feed_limit_seconds"] = round(limit_seconds, 1)
    latest_requested = max(
        (int(point.get("timestamp_ms") or 0) for point in points),
        default=0,
    )
    request_age_seconds = max(0.0, (time.time() * 1000 - latest_requested) / 1000) if latest_requested else None
    recent_view_limit = max(15 * 60.0, limit_seconds * 2.0)
    current_edge_view = request_age_seconds is not None and request_age_seconds <= recent_view_limit
    diagnostics["requested_view_feed_scope"] = (
        "CURRENT_EDGE" if current_edge_view else "HISTORICAL_WINDOW"
    )
    if stale and current_edge_view:
        # Do not contaminate historical points with a current feed outage.
        for point in points:
            if int(point.get("timestamp_ms") or 0) != latest_requested:
                continue
            point["data_quality_status"] = "STALE_FEED"
            point["confidence"] = "LOW"
            score = _finite(point.get("confidence_score"))
            point["confidence_score"] = min(score, 0.40) if score is not None else 0.0



def _safe_point(row: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    string_keys = {
        "status", "anomaly_status", "anomaly_direction",
        "calibration_source", "confidence", "data_quality_status",
        "seasonal_base_source",
    }
    boolean_keys = {
        "level_winsorized", "level_rate_limited", "seasonal_reference_break",
        "active_baseline_ready", "level_is_fresh", "forecast_error_valid",
        "calibration_inlier", "has_reference", "has_level", "calibrated",
        "outside_95", "alert_outside_95", "anomaly_evidence",
        "seasonal_reference_freeze_active",
    }
    integer_keys = {
        "timestamp_ms", "reference_count", "reference_week_count",
        "active_baseline_sample_count", "level_sample_count",
        "last_level_update_timestamp_ms", "level_staleness_ms",
        "calibration_sample_count",
        "calibration_primary_count", "calibration_secondary_count",
        "calibration_coverage_sample_count_14d",
        "excursion_count", "excursion_duration_ms", "warning_start_ms",
        "timestamp_gap_ms", "flatline_duration_ms",
        "active_baseline_count", "flatline_start_ms", "flatline_transitions",
        "critical_score_streak", "seasonal_reference_freeze_release_count",
        "calibration_evaluated_14d", "calibration_hits_14d", "anomaly_streak",
    }
    point_keys = (
        "timestamp_ms", "expected", "lower_50", "upper_50", "lower_80",
        "upper_80", "lower_95", "upper_95", "s95", "base", "level",
        "level_applied", "seasonal_base_source", "active_baseline_sample_count",
        "sigma", "reference_sigma", "adaptation_scale", "level_absolute_cap_log", "residual",
        "clean_residual", "expected_log1p", "value_log1p", "forecast_error",
        "short_volatility_scale", "band_volatility_reference_scale",
        "band_volatility_multiplier", "seasonal_reference_score",
        "calibration_q025", "calibration_q10",
        "calibration_q25", "calibration_q75", "calibration_q90",
        "calibration_q975", "calibration_effective_n",
        "reference_count", "reference_week_count", "level_sample_count",
        "last_level_update_timestamp_ms", "level_staleness_ms",
        "calibration_sample_count", "calibration_primary_count",
        "calibration_secondary_count", "excursion_count",
        "excursion_duration_ms", "warning_start_ms", "confidence_score",
        "data_quality_score", "calibration_quality_score",
        "calibration_coverage95_14d", "calibration_coverage_sample_count_14d",
        "band_efficiency_score", "model_stability_score",
        "level_rate_limited_fraction_24h",
        "benchmark_last_week", "status", "anomaly_status",
        "anomaly_direction", "calibration_source", "confidence",
        "data_quality_status", "timestamp_gap_ms", "flatline_duration_ms",
        "level_winsorized", "level_rate_limited", "seasonal_reference_break",
        "active_baseline_log1p", "active_baseline_sigma_log", "active_baseline_count",
        "active_baseline_ready", "local_trend", "detrended_residual",
        "prior_level", "first_winsorized", "preliminary_level", "level_candidate",
        "level_is_fresh", "forecast_error_valid", "calibration_inlier",
        "has_reference", "has_level", "calibrated", "outside_95",
        "alert_outside_95", "anomaly_evidence",
        "seasonal_reference_freeze_active", "seasonal_reference_freeze_release_count",
        "calibration_evaluated_14d", "calibration_hits_14d",
        "flatline_start_ms", "flatline_transitions", "critical_score_streak",
        "anomaly_streak",
    )
    for key in point_keys:
        value = row.get(key)
        if key in string_keys:
            result[key] = str(value or "")
        elif key in boolean_keys:
            result[key] = bool(value) if value is not None and not pd.isna(value) else False
        elif value is None or not math.isfinite(float(value)):
            result[key] = None
        elif key in integer_keys:
            result[key] = int(value)
        else:
            result[key] = float(value)
    return result

@contextmanager
def _cache_connection(path: Path):
    """Yield a short-lived Formula V4 cache connection and always close it.

    sqlite3.Connection's context manager commits/rolls back transactions but
    does not close the underlying file handle. This wrapper owns the complete
    connection lifetime. Schema/WAL initialization is serialized because the
    Sessions and Traffic workers may initialize the shared cache concurrently.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=60.0)
    cache_key = str(path.resolve()).casefold()
    try:
        conn.execute("PRAGMA busy_timeout=60000")
        conn.execute("PRAGMA synchronous=FULL")
        with _CACHE_CONNECTION_INIT_LOCK:
            if cache_key not in _CACHE_INITIALIZED_PATHS:
                journal_mode = conn.execute("PRAGMA journal_mode").fetchone()
                if not journal_mode or str(journal_mode[0]).casefold() != "wal":
                    conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS formula_v3_live_cache (
                        series_id TEXT PRIMARY KEY,
                        fingerprint TEXT NOT NULL,
                        points_json TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL,
                        diagnostics_json TEXT NOT NULL DEFAULT '{}'
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS formula_v4_live_checkpoint (
                        series_id TEXT PRIMARY KEY,
                        schema_version INTEGER NOT NULL,
                        model_revision INTEGER NOT NULL,
                        config_signature TEXT NOT NULL,
                        source_revision TEXT NOT NULL,
                        last_timestamp_ms INTEGER NOT NULL,
                        history_zlib BLOB NOT NULL,
                        diagnostics_json TEXT NOT NULL DEFAULT '{}',
                        updated_at_utc TEXT NOT NULL
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS formula_v4_live_checkpoint_delta (
                        series_id TEXT NOT NULL,
                        timestamp_ms INTEGER NOT NULL,
                        row_json TEXT NOT NULL,
                        PRIMARY KEY(series_id, timestamp_ms)
                    ) WITHOUT ROWID
                """)
                # Restart-safe migration for cache databases created by earlier builds.
                columns = {
                    str(row[1])
                    for row in conn.execute("PRAGMA table_info(formula_v3_live_cache)")
                }
                if "diagnostics_json" not in columns:
                    conn.execute(
                        "ALTER TABLE formula_v3_live_cache "
                        "ADD COLUMN diagnostics_json TEXT NOT NULL DEFAULT '{}'"
                    )
                conn.commit()
                _CACHE_INITIALIZED_PATHS.add(cache_key)
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _revision_token_from_audit(graph: dict[str, Any], audit: dict[str, Any]) -> str | None:
    revisions = audit.get("db_revisions")
    if not isinstance(revisions, dict) or not revisions or any(
        value is None for value in revisions.values()
    ):
        return None
    identity = {
        "graph_id": graph.get("graph_id"),
        "series_id": graph.get("series_id"),
        "revisions": revisions,
    }
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()




def _checkpoint_frame_is_valid(
    frame: pd.DataFrame,
    *,
    series_id: str,
    last_timestamp_ms: int,
) -> bool:
    """Fail closed unless a durable checkpoint contains complete causal state."""
    if frame is None or frame.empty:
        return False
    if not _CHECKPOINT_REQUIRED_COLUMNS.issubset(frame.columns):
        return False

    try:
        timestamps = pd.to_numeric(
            frame["timestamp_ms"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        raw_values = pd.to_numeric(
            frame["value_raw"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        log_values = pd.to_numeric(
            frame["value_log1p"], errors="coerce"
        ).to_numpy(dtype=np.float64)
    except (TypeError, ValueError, OverflowError):
        return False

    if (
        timestamps.size == 0
        or np.any(~np.isfinite(timestamps))
        or np.any(timestamps != np.floor(timestamps))
        or np.any((timestamps.astype(np.int64) % _GRID_MS) != _GRID_PHASE_MS)
        or np.any(np.diff(timestamps) <= 0)
        or int(timestamps[-1]) != int(last_timestamp_ms)
        or np.any(~np.isfinite(raw_values))
        or np.any(raw_values < 0)
        or np.any(~np.isfinite(log_values))
    ):
        return False

    with np.errstate(invalid="ignore", divide="ignore"):
        expected_log_values = np.log1p(raw_values)
    if not np.allclose(
        log_values, expected_log_values, rtol=1e-10, atol=1e-10
    ):
        return False

    if "series_id" in frame.columns:
        ids = {
            str(value).strip()
            for value in frame["series_id"].dropna().unique()
            if str(value).strip()
        }
        if ids and ids != {str(series_id)}:
            return False
    return True


def _encode_checkpoint_frame(frame: pd.DataFrame) -> bytes:
    """Encode a model frame without pickle using typed NumPy arrays + zlib."""
    arrays: dict[str, np.ndarray] = {}
    columns: list[dict[str, str]] = []
    for index, name in enumerate(frame.columns):
        series = frame[name]
        if pd.api.types.is_bool_dtype(series.dtype):
            values = series.to_numpy(dtype=np.bool_, na_value=False)
            arrays[f"c{index}"] = values
            columns.append({"name": str(name), "kind": "bool"})
        elif pd.api.types.is_integer_dtype(series.dtype) and not series.isna().any():
            arrays[f"c{index}"] = series.to_numpy(dtype=np.int64)
            columns.append({"name": str(name), "kind": "int64"})
        elif pd.api.types.is_numeric_dtype(series.dtype):
            arrays[f"c{index}"] = series.to_numpy(
                dtype=np.float64, na_value=np.nan
            )
            columns.append({"name": str(name), "kind": "float64"})
        else:
            values = series.to_numpy(dtype=object)
            missing = np.asarray(pd.isna(values), dtype=np.bool_)
            strings = [
                "" if is_missing else str(value)
                for value, is_missing in zip(values, missing)
            ]
            width = max(1, max((len(value) for value in strings), default=1))
            arrays[f"c{index}"] = np.asarray(strings, dtype=f"<U{width}")
            arrays[f"m{index}"] = missing
            columns.append({"name": str(name), "kind": "str"})

    metadata = json.dumps(
        {"columns": columns}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    arrays["meta"] = np.frombuffer(metadata, dtype=np.uint8)
    buffer = io.BytesIO()
    # np.savez stores typed .npy arrays without pickle. A single outer zlib
    # layer keeps the file compact while avoiding JSON object reconstruction.
    np.savez(buffer, **arrays)
    return zlib.compress(buffer.getvalue(), level=1)


def _decode_checkpoint_frame(payload: bytes) -> pd.DataFrame:
    """Decode the safe typed-array checkpoint format (pickle is never enabled)."""
    decoded = zlib.decompress(payload)
    with np.load(io.BytesIO(decoded), allow_pickle=False) as archive:
        metadata = json.loads(bytes(archive["meta"]).decode("utf-8"))
        columns = metadata.get("columns") if isinstance(metadata, dict) else None
        if not isinstance(columns, list):
            raise ValueError("Invalid checkpoint column metadata")
        data: dict[str, np.ndarray] = {}
        for index, column in enumerate(columns):
            name = str(column["name"])
            kind = str(column["kind"])
            values = archive[f"c{index}"]
            if kind == "str":
                values = values.astype(object)
                missing = archive[f"m{index}"].astype(bool)
                values[missing] = None
            elif kind not in {"bool", "int64", "float64"}:
                raise ValueError(f"Unsupported checkpoint column kind: {kind}")
            data[name] = values
        return pd.DataFrame(data)


def _read_checkpoint(
    cache_path: Path,
    series_id: str,
    config_signature: str,
    source_revision: str | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    if not cache_path.is_file():
        return None
    with _cache_connection(cache_path) as conn:
        row = conn.execute(
            """
            SELECT schema_version, model_revision, config_signature,
                   source_revision, last_timestamp_ms, history_zlib,
                   diagnostics_json
            FROM formula_v4_live_checkpoint
            WHERE series_id = ?
            """,
            (series_id,),
        ).fetchone()
        delta_rows = conn.execute(
            """SELECT row_json FROM formula_v4_live_checkpoint_delta
               WHERE series_id=? ORDER BY timestamp_ms""",
            (series_id,),
        ).fetchall()
    if not row:
        return None
    schema_version, model_revision, stored_config, stored_revision, last_ms, compressed, diagnostics_raw = row
    try:
        if (
            int(schema_version) != _CHECKPOINT_SCHEMA_VERSION
            or int(model_revision) != _CACHE_MODEL_REVISION
            or str(stored_config) != config_signature
        ):
            return None
        if (
            source_revision is not None
            and str(stored_revision) != str(source_revision)
        ):
            return None
        # Prefer Parquet when an Arrow engine is installed. On minimal Windows
        # deployments, use a tagged typed-NumPy fallback. It is safe (no pickle),
        # preserves numeric precision, and avoids slow JSON object reconstruction.
        compressed_bytes = bytes(compressed)
        npz_magic = b"TV4NZ1\x00"
        json_magic = b"TV4JZ1\x00"
        if compressed_bytes.startswith(npz_magic):
            frame = _decode_checkpoint_frame(
                compressed_bytes[len(npz_magic):]
            )
        elif compressed_bytes.startswith(json_magic):
            payload = zlib.decompress(compressed_bytes[len(json_magic):])
            records = json.loads(payload.decode("utf-8"))
            if not isinstance(records, list):
                return None
            frame = pd.DataFrame.from_records(records)
        else:
            frame = pd.read_parquet(io.BytesIO(compressed_bytes))
        if delta_rows:
            delta_records = [json.loads(item[0]) for item in delta_rows]
            delta_frame = pd.DataFrame.from_records(delta_records)
            base_last_timestamp = int(
                pd.to_numeric(frame["timestamp_ms"], errors="coerce").iloc[-1]
            ) if not frame.empty else 0
            delta_frame = delta_frame.loc[
                pd.to_numeric(delta_frame["timestamp_ms"], errors="coerce")
                > base_last_timestamp
            ]
            if not delta_frame.empty:
                frame = pd.concat([frame, delta_frame], ignore_index=True)
        expected_last_timestamp = int(last_ms)
        frame = frame.loc[
            pd.to_numeric(frame["timestamp_ms"], errors="coerce")
            >= expected_last_timestamp - _CHECKPOINT_RETENTION_MS
        ].reset_index(drop=True)
        diagnostics = json.loads(diagnostics_raw or "{}")
    except Exception:
        # A corrupt or legacy-encoded checkpoint is a cache miss, never a
        # reason to compromise the authoritative Collector V4 rebuild path.
        return None
    if (
        not isinstance(diagnostics, dict)
        or not _checkpoint_frame_is_valid(
            frame, series_id=series_id, last_timestamp_ms=expected_last_timestamp
        )
    ):
        return None
    diagnostic_timestamp = _finite(diagnostics.get("latest_input_timestamp_ms"))
    if (
        diagnostic_timestamp is not None
        and int(diagnostic_timestamp) != expected_last_timestamp
    ):
        return None
    return frame, diagnostics


def _write_checkpoint(
    cache_path: Path,
    series_id: str,
    config_signature: str,
    source_revision: str,
    frame: pd.DataFrame,
    diagnostics: dict[str, Any],
    *,
    append_only: bool = False,
) -> None:
    if frame is None or frame.empty:
        return
    if not _CHECKPOINT_REQUIRED_COLUMNS.issubset(frame.columns):
        raise ValueError(
            "Refusing to persist an incomplete Formula V4 checkpoint; "
            "missing state columns: "
            + ", ".join(sorted(_CHECKPOINT_REQUIRED_COLUMNS - set(frame.columns)))
        )

    newest = int(pd.to_numeric(frame["timestamp_ms"], errors="coerce").iloc[-1])
    retained = frame.loc[
        pd.to_numeric(frame["timestamp_ms"], errors="coerce")
        >= newest - _CHECKPOINT_RETENTION_MS
    ].reset_index(drop=True)
    if not _checkpoint_frame_is_valid(
        retained, series_id=series_id, last_timestamp_ms=newest
    ):
        raise ValueError("Refusing to persist an invalid Formula V4 checkpoint.")

    # Persist the exact signatures next to the state they identify. Baseline
    # preparation can verify that the durable Checkpoint and display cache
    # belong to the current algorithm, config, and source revision.
    diagnostics["checkpoint_config_signature"] = config_signature
    diagnostics["checkpoint_source_revision"] = source_revision
    diagnostics["checkpoint_model_revision"] = _CACHE_MODEL_REVISION
    diagnostics["checkpoint_schema_version"] = _CHECKPOINT_SCHEMA_VERSION
    diagnostics_payload = json.dumps(
        diagnostics, ensure_ascii=False, separators=(",", ":"), default=str
    )
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    def checkpoint_bytes(value: pd.DataFrame) -> bytes:
        buffer = io.BytesIO()
        try:
            value.to_parquet(buffer, index=False, compression="zstd")
            return buffer.getvalue()
        except (ImportError, ModuleNotFoundError):
            return b"TV4NZ1\x00" + _encode_checkpoint_frame(value)

    with _cache_connection(cache_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """SELECT schema_version,model_revision,config_signature,
                      last_timestamp_ms,history_zlib
               FROM formula_v4_live_checkpoint WHERE series_id=?""",
            (series_id,),
        ).fetchone()
        can_append = bool(
            append_only
            and existing is not None
            and int(existing[0]) == _CHECKPOINT_SCHEMA_VERSION
            and int(existing[1]) == _CACHE_MODEL_REVISION
            and str(existing[2]) == config_signature
            and newest >= int(existing[3])
        )

        if can_append:
            previous_last = int(existing[3])
            new_rows = retained.loc[
                pd.to_numeric(retained["timestamp_ms"], errors="coerce") > previous_last
            ].reset_index(drop=True)
            if not new_rows.empty:
                new_last = int(pd.to_numeric(new_rows["timestamp_ms"], errors="coerce").iloc[-1])
                if not _checkpoint_frame_is_valid(
                    new_rows, series_id=series_id, last_timestamp_ms=new_last
                ):
                    raise ValueError("Refusing to append invalid Formula V4 checkpoint rows.")
                records = json.loads(
                    new_rows.to_json(
                        orient="records",
                        double_precision=15,
                        force_ascii=False,
                    )
                )
                conn.executemany(
                    """INSERT OR REPLACE INTO formula_v4_live_checkpoint_delta(
                           series_id,timestamp_ms,row_json
                       ) VALUES(?,?,?)""",
                    [
                        (
                            series_id,
                            int(record["timestamp_ms"]),
                            json.dumps(
                                record,
                                ensure_ascii=False,
                                separators=(",", ":"),
                                allow_nan=False,
                            ),
                        )
                        for record in records
                    ],
                )

            delta_count = int(conn.execute(
                "SELECT COUNT(*) FROM formula_v4_live_checkpoint_delta WHERE series_id=?",
                (series_id,),
            ).fetchone()[0] or 0)
            # Compact only after a meaningful batch has accumulated; normal
            # two-minute appends persist just their new rows.
            if delta_count >= 500:
                base_blob = checkpoint_bytes(retained)
                conn.execute(
                    "DELETE FROM formula_v4_live_checkpoint_delta WHERE series_id=?",
                    (series_id,),
                )
            else:
                base_blob = existing[4]
        else:
            # A full walk-forward or non-append source mutation replaces the
            # base checkpoint and discards every delta from the old revision.
            base_blob = checkpoint_bytes(retained)
            conn.execute(
                "DELETE FROM formula_v4_live_checkpoint_delta WHERE series_id=?",
                (series_id,),
            )

        conn.execute(
            """
            INSERT INTO formula_v4_live_checkpoint(
                series_id, schema_version, model_revision, config_signature,
                source_revision, last_timestamp_ms, history_zlib,
                diagnostics_json, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(series_id) DO UPDATE SET
                schema_version=excluded.schema_version,
                model_revision=excluded.model_revision,
                config_signature=excluded.config_signature,
                source_revision=excluded.source_revision,
                last_timestamp_ms=excluded.last_timestamp_ms,
                history_zlib=excluded.history_zlib,
                diagnostics_json=excluded.diagnostics_json,
                updated_at_utc=excluded.updated_at_utc
            """,
            (
                series_id,
                _CHECKPOINT_SCHEMA_VERSION,
                _CACHE_MODEL_REVISION,
                config_signature,
                source_revision,
                newest,
                base_blob,
                diagnostics_payload,
                now,
            ),
        )

def _checkpoint_prefix_is_unchanged(
    checkpoint: pd.DataFrame,
    current_frame: pd.DataFrame,
) -> tuple[bool, pd.DataFrame, int]:
    """Verify append-only source history and return genuinely new input rows.

    A changed or deleted old canonical observation rejects incremental reuse.
    """
    if checkpoint.empty or current_frame.empty:
        return False, pd.DataFrame(), 0
    old = checkpoint[["timestamp_ms", "value_raw"]].copy()
    old["timestamp_ms"] = pd.to_numeric(old["timestamp_ms"], errors="coerce").astype("Int64")
    old["value_raw"] = pd.to_numeric(old["value_raw"], errors="coerce")
    current = current_frame[["baseline_slot_timestamp_ms", "value"]].copy()
    current.columns = ["timestamp_ms", "value_raw"]
    current["timestamp_ms"] = pd.to_numeric(current["timestamp_ms"], errors="coerce").astype("Int64")
    current["value_raw"] = pd.to_numeric(current["value_raw"], errors="coerce")
    old = old.dropna(subset=["timestamp_ms", "value_raw"])
    current = current.dropna(subset=["timestamp_ms", "value_raw"])
    if old.empty or current.empty:
        return False, pd.DataFrame(), 0

    current_first = int(current["timestamp_ms"].iloc[0])
    current_last = int(current["timestamp_ms"].iloc[-1])
    old_first = int(old["timestamp_ms"].iloc[0])
    old_last = int(old["timestamp_ms"].iloc[-1])
    # Only a forward append can advance this checkpoint. Historical reads or
    # a source window that no longer covers the checkpoint tail are rebuilt.
    if current_first > old_last or current_last < old_last:
        return False, pd.DataFrame(), 0

    # The checkpoint deliberately retains a wider 100-day state window, while
    # the configured model context is 91 days. Ignore current rows that
    # precede the checkpoint retention edge; they are not model state inputs.
    comparable_current = current.loc[
        (current["timestamp_ms"] >= old_first)
        & (current["timestamp_ms"] <= old_last)
    ]
    current_map = {
        int(ts): float(value)
        for ts, value in zip(comparable_current["timestamp_ms"], comparable_current["value_raw"])
    }
    old_map = {
        int(ts): float(value)
        for ts, value in zip(old["timestamp_ms"], old["value_raw"])
        if current_first <= int(ts) <= current_last
    }
    for timestamp, old_value in old_map.items():
        new_value = current_map.get(timestamp)
        if new_value is None or not math.isclose(
            old_value, new_value, rel_tol=1e-12, abs_tol=1e-12
        ):
            return False, pd.DataFrame(), 0

    old_timestamps = set(old_map)
    late_rows = [
        int(ts) for ts in comparable_current["timestamp_ms"]
        if int(ts) <= old_last and int(ts) not in old_timestamps
    ]
    if late_rows:
        return False, pd.DataFrame(), 0

    new_rows = current_frame.loc[
        pd.to_numeric(current_frame["baseline_slot_timestamp_ms"], errors="coerce") > old_last
    ].copy()
    # A Collector revision can change because an excluded/stale/conflict row
    # was inserted or repaired without changing the canonical model input.
    # Once every retained canonical checkpoint row is proven identical and no
    # late rows exist, an empty append is still a valid checkpoint reuse.
    if new_rows.empty:
        return True, pd.DataFrame(), 0
    return True, new_rows.reset_index(drop=True), len(new_rows)


def _load_baseline_artifact_checkpoint(
    candidate: dict[str, Any] | None,
    *,
    series_id: str,
    formula_config_sha256: str,
    project_root: Path,
    current_frame: pd.DataFrame,
) -> tuple[tuple[pd.DataFrame, dict[str, Any]], pd.DataFrame, int] | None:
    """Load a verified Baseline Studio artifact as a live checkpoint seed.

    This avoids calculating the same 91-day Formula V4 history twice. The
    artifact is accepted only when its immutable Collector V4 provenance,
    algorithm/config signatures, file hash, model schema and overlapping raw
    observations all match. Any uncertainty returns None and preserves the
    authoritative full-rebuild path.
    """
    if not isinstance(candidate, dict):
        return None

    root = Path(project_root).resolve()
    try:
        artifact_value = str(candidate.get("artifact_path") or "").strip()
        manifest_value = str(candidate.get("manifest_path") or "").strip()
        if not artifact_value or not manifest_value:
            return None
        artifact_path = Path(artifact_value).expanduser()
        manifest_path = Path(manifest_value).expanduser()
        artifact_path = (
            artifact_path.resolve() if artifact_path.is_absolute()
            else (root / artifact_path).resolve()
        )
        manifest_path = (
            manifest_path.resolve() if manifest_path.is_absolute()
            else (root / manifest_path).resolve()
        )
        artifact_path.relative_to(root)
        manifest_path.relative_to(root)
        if not artifact_path.is_file() or not manifest_path.is_file():
            return None

        manifest = _read_json(manifest_path)
        if (
            str(manifest.get("artifact_type") or "") != "formula_v3_candidate"
            or str(manifest.get("series_id") or "") != str(series_id)
            or str(manifest.get("formula_config_sha256") or "") != formula_config_sha256
            or str(manifest.get("algorithm_revision") or "") != _FORMULA_ALGORITHM_REVISION
            or int(manifest.get("artifact_schema_version") or -1) != _FORMULA_ARTIFACT_SCHEMA_VERSION
        ):
            return None

        provenance = manifest.get("source_provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        source_audit = provenance.get("source_audit")
        source_audit = source_audit if isinstance(source_audit, dict) else {}
        source_data_version_id = str(manifest.get("source_data_version_id") or "")
        if (
            provenance.get("source_type") != "collector_v4_sqlite_snapshot"
            or not source_data_version_id
            or str(source_audit.get("data_version_id") or "") != source_data_version_id
        ):
            return None

        coverage = float(manifest.get("source_window_coverage_ratio"))
        minimum_source_coverage = float(
            manifest.get("minimum_source_coverage_ratio", 0.98)
        )
        source_start = int(manifest.get("source_window_start_ms"))
        source_end = int(manifest.get("source_window_end_ms"))
        if (
            not math.isfinite(coverage)
            or not math.isfinite(minimum_source_coverage)
            or not 0.0 < minimum_source_coverage <= 1.0
            or coverage < minimum_source_coverage
            or source_end <= source_start
            or source_end - source_start < 91 * _DAY_MS
        ):
            return None

        expected_artifact_file = str(manifest.get("artifact_file") or "").replace("\\", "/")
        actual_relative = artifact_path.relative_to(root).as_posix()
        if expected_artifact_file != actual_relative:
            return None
        expected_hash = str(manifest.get("artifact_sha256") or "").strip().casefold()
        if not expected_hash:
            return None
        digest = hashlib.sha256()
        with artifact_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().casefold() != expected_hash:
            return None

        artifact_frame = pd.read_csv(artifact_path)
        if not _CHECKPOINT_REQUIRED_COLUMNS.issubset(artifact_frame.columns):
            return None
        if "series_id" not in artifact_frame.columns:
            return None
        artifact_series = {
            str(value).strip()
            for value in artifact_frame["series_id"].dropna().unique()
            if str(value).strip()
        }
        if artifact_series != {str(series_id)}:
            return None

        for column in ("timestamp_ms", "value_raw", "value_log1p"):
            artifact_frame[column] = pd.to_numeric(
                artifact_frame[column], errors="coerce"
            )
        artifact_frame = artifact_frame.dropna(
            subset=["timestamp_ms", "value_raw", "value_log1p"]
        ).copy()
        if artifact_frame.empty:
            return None
        artifact_frame["timestamp_ms"] = artifact_frame["timestamp_ms"].astype("int64")
        artifact_frame = artifact_frame.sort_values(
            "timestamp_ms"
        ).reset_index(drop=True)
        if not _checkpoint_frame_is_valid(
            artifact_frame,
            series_id=series_id,
            last_timestamp_ms=int(artifact_frame["timestamp_ms"].iloc[-1]),
        ):
            return None

        compatible, appended_input, appended_count = _checkpoint_prefix_is_unchanged(
            artifact_frame, current_frame
        )
        if not compatible:
            return None

        model_meta = manifest.get("formula_v3")
        model_meta = model_meta if isinstance(model_meta, dict) else {}
        diagnostics = model_meta.get("diagnostics")
        diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
        raw_value_by_slot = {
            int(timestamp): float(value)
            for timestamp, value in zip(
                pd.to_numeric(artifact_frame["timestamp_ms"], errors="coerce"),
                pd.to_numeric(artifact_frame["value_raw"], errors="coerce"),
            )
            if pd.notna(timestamp) and pd.notna(value)
            and math.isfinite(float(timestamp)) and math.isfinite(float(value))
        }
        artifact_frame["benchmark_last_week"] = [
            raw_value_by_slot.get(int(timestamp) - _WEEK_MS)
            for timestamp in artifact_frame["timestamp_ms"]
        ]
        diagnostics.update({
            "series_id": series_id,
            "latest_input_timestamp_ms": int(artifact_frame["timestamp_ms"].iloc[-1]),
            "formula_config_sha256": formula_config_sha256,
            "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
            "algorithm_version": _FORMULA_ALGORITHM_VERSION,
            "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
            "source_data_version_id": source_data_version_id,
            "baseline_artifact_seed": True,
            "baseline_artifact_file": actual_relative,
            "baseline_artifact_sha256": expected_hash,
            "baseline_artifact_source_data_version_id": source_data_version_id,
            "collector_v4_source_audit": source_audit,
        })
        return (
            (artifact_frame, diagnostics),
            appended_input,
            int(appended_count),
        )
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, pd.errors.ParserError):
        # Candidate artifacts are an optimization only. Corruption or any
        # provenance ambiguity must fall back to the Collector V4 full replay.
        return None


def _append_formula_v4_in_batches(
    checkpoint: pd.DataFrame,
    appended_input: pd.DataFrame,
    *,
    config: dict[str, Any],
    series_id: str,
    batch_size: int = _INCREMENTAL_APPEND_BATCH_SIZE,
) -> pd.DataFrame:
    """Advance a checkpoint in bounded append batches without a full replay."""
    if appended_input is None or appended_input.empty:
        return pd.DataFrame()
    batch_size = max(1, int(batch_size))
    working = checkpoint.copy()
    appended_parts: list[pd.DataFrame] = []
    ordered = appended_input.sort_values("baseline_slot_timestamp_ms").reset_index(drop=True)
    for offset in range(0, len(ordered), batch_size):
        batch = ordered.iloc[offset:offset + batch_size]
        result = append_formula_v4_points(
            working,
            batch,
            config=config,
            series_id=series_id,
        )
        if result is None or result.empty:
            continue
        appended_parts.append(result)
        working = pd.concat([working, result], ignore_index=True)
    return (
        pd.concat(appended_parts, ignore_index=True)
        if appended_parts else pd.DataFrame()
    )


def _checkpoint_points(
    checkpoint: pd.DataFrame,
    requested: list[int],
) -> list[dict[str, Any]] | None:
    if checkpoint is None or checkpoint.empty:
        return None
    indexed = {
        int(row["timestamp_ms"]): row
        for row in checkpoint.to_dict(orient="records")
    }
    points: list[dict[str, Any]] = []
    for timestamp in requested:
        slot = _slot(timestamp)
        row = indexed.get(slot)
        if row is None:
            return None
        point = _safe_point(row)
        point["timestamp_ms"] = int(timestamp)
        point["baseline_slot_timestamp_ms"] = slot
        points.append(point)
    return points


def _checkpoint_cache_tail(checkpoint: pd.DataFrame) -> list[dict[str, Any]]:
    if checkpoint is None or checkpoint.empty:
        return []
    points = []
    for row in checkpoint.tail(_CACHE_TAIL_ROWS).to_dict(orient="records"):
        point = _safe_point(row)
        point["timestamp_ms"] = int(row["timestamp_ms"])
        point["baseline_slot_timestamp_ms"] = int(row["timestamp_ms"])
        points.append(point)
    return points


def _bus_rows(
    conn: sqlite3.Connection,
    table: str,
    series_id: str,
    lower_ms: int,
    upper_ms: int,
) -> tuple[list[dict[str, Any]], str]:
    columns = {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')}
    if "series_id" not in columns:
        raise ValueError(f"Bus table {table} has no series_id column")
    if "source_timestamp_ms" in columns and "timestamp_ms" in columns:
        ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)"
    elif "source_timestamp_ms" in columns:
        ts_expr = "source_timestamp_ms"
    elif "timestamp_ms" in columns:
        ts_expr = "timestamp_ms"
    else:
        raise ValueError(f"Bus table {table} has no supported timestamp column")
    value_expr = "value_raw" if "value_raw" in columns else "value"
    if value_expr not in columns:
        raise ValueError(f"Bus table {table} has no value column")
    id_expr = "id" if "id" in columns else "rowid"
    grid_expr = "grid_status" if "grid_status" in columns else "'unknown'"
    query = f'''
        SELECT {id_expr} AS row_id, {ts_expr} AS source_ts,
               "{value_expr}" AS raw_value, {grid_expr} AS grid_status
        FROM "{table}"
        WHERE series_id = ? AND {ts_expr} >= ? AND {ts_expr} <= ?
        ORDER BY {ts_expr} ASC, {id_expr} ASC
    '''
    rows = conn.execute(query, (series_id, lower_ms, upper_ms)).fetchall()
    max_id = max((int(row["row_id"]) for row in rows if row["row_id"] is not None), default=0)
    count = len(rows)
    max_ts = max((int(row["source_ts"]) for row in rows if row["source_ts"] is not None), default=0)
    # Include row contents, not just row counts and max IDs: a corrected or
    # deleted historical value must invalidate derived Expected curves too.
    content_digest = hashlib.sha256()
    for row in rows:
        content_digest.update(
            repr((row["row_id"], row["source_ts"], row["raw_value"], row["grid_status"]))
            .encode("utf-8", errors="backslashreplace")
        )
        content_digest.update(b"\\n")
    fingerprint = f"{max_id}:{count}:{max_ts}:{lower_ms}:{upper_ms}:{content_digest.hexdigest()}"
    return [dict(row) for row in rows], fingerprint


def _historical_artifact_rows(
    project_root: Path,
    series_id: str,
    before_ms: int,
) -> tuple[list[dict[str, Any]], str, str | None]:
    """Load validated raw observations from the newest completed Formula V4 artifact.

    The artifact's value_raw column is the historical context; its Expected
    values are never shifted or reused as predictions for current timestamps.
    """
    # Baseline Studio run manifests live under data/reports/baseline_builder,
    # but the immutable per-Series CSV artifacts are written beside them under
    # data/reports/<baseline_folder>/. Keep the catalogue root and the allowed
    # artifact root separate; treating the catalogue folder as the artifact
    # root rejects every real Studio CSV produced by BaselineWorker.
    reports_root = (project_root / "data" / "reports").resolve()
    run_catalog_root = (reports_root / "baseline_builder").resolve()
    if not run_catalog_root.is_dir():
        return [], "no_saved_artifact_catalog", None
    candidates: list[Path] = []
    try:
        for day_dir in run_catalog_root.iterdir():
            if not day_dir.is_dir() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day_dir.name):
                continue
            for run_dir in day_dir.iterdir():
                if run_dir.is_dir() and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_dir.name):
                    candidates.append(run_dir)
    except OSError:
        return [], "artifact_catalog_unavailable", None
    candidates.sort(key=lambda item: (item.parent.name, item.name), reverse=True)

    for run_dir in candidates:
        try:
            manifest = _read_json(run_dir / "manifest.json")
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if str(manifest.get("status") or "").upper() not in {"COMPLETED", "COMPLETED_WITH_ERRORS", "STOPPED"}:
            continue
        for panel in manifest.get("panels") or []:
            if (
                not isinstance(panel, dict)
                or str(panel.get("status") or "").upper() != "COMPLETED"
                or str(panel.get("series_id") or "").strip() != series_id
            ):
                continue
            artifact_value = str(panel.get("baseline_file") or "").strip()
            if not artifact_value:
                continue
            # BaselineWorker persists relative paths using the host OS
            # separator (backslashes on the Windows server). Normalise them so
            # the same reports can be inspected/tested cross-platform.
            artifact = Path(artifact_value.replace("\\", "/")).expanduser()
            if not artifact.is_absolute():
                artifact = project_root / artifact
            try:
                artifact = artifact.resolve()
                # Allow Series artifacts anywhere under data/reports, while
                # continuing to reject paths outside the immutable reports tree.
                artifact.relative_to(reports_root)
                stat = artifact.stat()
                if not artifact.is_file() or stat.st_size <= 0:
                    continue
            except (OSError, ValueError):
                continue
            expected_hash = str(panel.get("baseline_artifact_sha256") or "").strip().casefold()
            cache_key = str(artifact)
            with _ARTIFACT_CACHE_LOCK:
                cached = _ARTIFACT_CACHE.get(cache_key)
            if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                artifact_hash, cached_rows = cached[2], cached[3]
            else:
                digest = hashlib.sha256()
                with artifact.open("rb") as binary:
                    for chunk in iter(lambda: binary.read(1024 * 1024), b""):
                        digest.update(chunk)
                artifact_hash = digest.hexdigest()
                if expected_hash and artifact_hash.casefold() != expected_hash:
                    continue
                rows: list[dict[str, Any]] = []
                with artifact.open("r", encoding="utf-8-sig", newline="") as handle:
                    reader = csv.DictReader(handle)
                    if not reader.fieldnames or not {"timestamp_ms", "value_raw"}.issubset(set(reader.fieldnames)):
                        continue
                    for row in reader:
                        try:
                            timestamp = int(float(row.get("timestamp_ms") or ""))
                            value = float(row.get("value_raw") or "")
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if timestamp <= 0 or not math.isfinite(value) or value < 0:
                            continue
                        # Keep the complete immutable artifact in the cache. Apply
                        # the requested-time cutoff after loading so a later live
                        # refresh can still use the full saved history and anchor.
                        rows.append({
                            "source_ts": timestamp,
                            "raw_value": value,
                            "grid_status": "unknown",
                            "artifact_status": str(row.get("status") or "").strip().upper(),
                            "level": _finite(row.get("level")),
                            "q025": _finite(row.get("calibration_q025")),
                            "q10": _finite(row.get("calibration_q10")),
                            "q25": _finite(row.get("calibration_q25")),
                            "q75": _finite(row.get("calibration_q75")),
                            "q90": _finite(row.get("calibration_q90")),
                            "q975": _finite(row.get("calibration_q975")),
                            "calibration_effective_n": _finite(row.get("calibration_effective_n")),
                            "calibration_source": str(row.get("calibration_source") or "unknown"),
                            "level_sample_count": _finite(row.get("level_sample_count")),
                            "calibration_sample_count": _finite(row.get("calibration_sample_count")),
                        })
                cached_rows = rows
                with _ARTIFACT_CACHE_LOCK:
                    _ARTIFACT_CACHE[cache_key] = (stat.st_mtime_ns, stat.st_size, artifact_hash, cached_rows)
            if expected_hash and artifact_hash.casefold() != expected_hash:
                continue
            eligible = [row for row in cached_rows if int(row["source_ts"]) < before_ms]
            if eligible:
                return eligible, f"saved_formula_v4_artifact:{artifact_hash}", str(artifact.relative_to(project_root))
            return [], f"saved_formula_v4_artifact_empty:{artifact_hash}", str(artifact.relative_to(project_root))
    return [], "no_matching_saved_artifact", None


def _normalise_observations(rows: list[dict[str, Any]]) -> pd.DataFrame:
    # Formula v3 needs one observation per canonical 2-minute slot. Match the
    # historical preparation contract: after excluding interpolated/conflict
    # rows, retain the latest valid source observation mapped to each slot.
    # The raw Collector V4 rows remain untouched; this is a derived model input only.
    latest_by_slot: dict[int, tuple[int, int, float]] = {}
    for row in rows:
        status = str(row.get("grid_status") or "unknown").strip().casefold()
        # Historical values remain valid even when they arrived late. `stale`
        # is a live-feed freshness label, not a measurement-quality rejection.
        # Exclude only ambiguous, synthetic, future, or invalid source rows.
        if status in {"interpolated", "conflict", "future_timestamp", "invalid"}:
            continue
        try:
            raw_timestamp = row["source_ts"]
            timestamp = int(raw_timestamp)
            if isinstance(raw_timestamp, bool) or float(raw_timestamp) != timestamp:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if timestamp <= 0 or timestamp > int(time.time() * 1000) + 120_000:
            continue
        value = _finite(row.get("raw_value"))
        if value is None or value < 0:
            continue
        slot = _slot(timestamp)
        if slot % _GRID_MS != _GRID_PHASE_MS:
            continue
        previous = latest_by_slot.get(slot)
        # V4 source rows are ordered by source timestamp; later rows win within a canonical slot, so the
        # later iteration also wins when timestamps are identical.
        if previous is None or timestamp >= previous[0]:
            latest_by_slot[slot] = (timestamp, 0, value)

    observations = sorted(
        (slot, selected[2]) for slot, selected in latest_by_slot.items()
    )
    return pd.DataFrame(
        {
            "series_id": [""] * len(observations),
            "baseline_slot_timestamp_ms": [item[0] for item in observations],
            "value": [item[1] for item in observations],
        }
    )


def _latest_ready_artifact_anchor(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Get the latest fully calibrated Formula V4 snapshot from a saved artifact."""
    latest: dict[str, Any] | None = None
    quantile_keys = ("q025", "q10", "q25", "q75", "q90", "q975")
    for row in rows:
        if str(row.get("artifact_status") or "").upper() != "READY":
            continue
        try:
            timestamp = int(row.get("source_ts") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        level = _finite(row.get("level"))
        quantiles = {
            key: _finite(
                row.get(key) if row.get(key) is not None
                else row.get(f"calibration_{key}")
            )
            for key in quantile_keys
        }
        if timestamp <= 0 or level is None or any(value is None for value in quantiles.values()):
            continue
        if not (
            quantiles["q025"] <= quantiles["q10"] <= quantiles["q25"]
            <= quantiles["q75"] <= quantiles["q90"] <= quantiles["q975"]
        ):
            continue
        if latest is None or timestamp > int(latest["timestamp_ms"]):
            latest = {
                "timestamp_ms": timestamp,
                "level": level,
                **quantiles,
                "calibration_effective_n": _finite(row.get("calibration_effective_n")),
                "level_sample_count": _finite(row.get("level_sample_count")),
                "calibration_sample_count": _finite(row.get("calibration_sample_count")),
                "calibration_source": str(row.get("calibration_source") or "unknown"),
            }
    return latest


def _build_frozen_reference_points(
    timestamps: list[int],
    artifact_rows: list[dict[str, Any]],
    live_rows: list[dict[str, Any]],
    formula_cfg: dict[str, Any],
    anchor: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Project a frozen Formula V4 anchor onto live timestamps for visual comparison.

    The six-week Base is recalculated from immutable artifact observations;
    Level and signed empirical error quantiles are frozen at the last READY row.
    This is deliberately test-only and is never operational READY or Core input.
    """
    anchor = anchor or _latest_ready_artifact_anchor(artifact_rows)
    if anchor is None:
        return [], {
            "mode": "frozen_historical_v4_test_only",
            "status": "unavailable",
            "reason": "No saved READY Formula V4 artifact with signed error quantiles is available.",
            "not_operational_ready": True,
        }

    historical = _normalise_observations(artifact_rows)
    if historical.empty:
        return [], {
            "mode": "frozen_historical_v4_test_only",
            "status": "unavailable",
            "reason": "The saved Formula V4 artifact has no usable raw observations for weekly references.",
            "anchor_timestamp_ms": anchor["timestamp_ms"],
            "not_operational_ready": True,
        }

    history_by_slot: dict[int, float] = {}
    for raw_timestamp, raw_value in zip(
        pd.to_numeric(historical["baseline_slot_timestamp_ms"], errors="coerce"),
        pd.to_numeric(historical["value"], errors="coerce"),
    ):
        if pd.notna(raw_timestamp) and pd.notna(raw_value):
            timestamp = int(raw_timestamp)
            value = float(raw_value)
            if math.isfinite(value) and value >= 0:
                history_by_slot[timestamp] = value

    live_by_timestamp: dict[int, float] = {}
    for row in live_rows:
        grid_status = str(row.get("grid_status") or "unknown").strip().casefold()
        if grid_status in {"interpolated", "conflict"}:
            continue
        try:
            timestamp = int(row.get("source_ts") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        value = _finite(row.get("raw_value"))
        if timestamp > 0 and value is not None and value >= 0:
            live_by_timestamp[timestamp] = value

    anchor_level = float(anchor["level"])
    q025, q10, q25 = (float(anchor[key]) for key in ("q025", "q10", "q25"))
    q75, q90, q975 = (float(anchor[key]) for key in ("q75", "q90", "q975"))
    points: list[dict[str, Any]] = []
    reference_counts: list[int] = []

    def raw_scale(value: float) -> float | None:
        try:
            converted = math.expm1(value)
        except (OverflowError, ValueError):
            return None
        return converted if math.isfinite(converted) else None

    for timestamp in sorted(set(int(value) for value in timestamps if int(value) > 0)):
        slot = _slot(timestamp)
        references: list[float] = []
        for week in range(1, 7):
            week_target = slot - week * _WEEK_MS
            for offset in range(-3, 4):
                reference_slot = week_target + offset * _GRID_MS
                if reference_slot < slot and reference_slot in history_by_slot:
                    references.append(math.log1p(history_by_slot[reference_slot]))

        reference_count = len(references)
        reference_counts.append(reference_count)
        actual = live_by_timestamp.get(timestamp)
        base = reference_sigma = expected_log1p = expected = None
        lower_50 = upper_50 = lower_80 = upper_80 = None
        lower_95 = upper_95 = s95 = residual = None
        status = "FROZEN_REFERENCE_INSUFFICIENT"

        if references:
            base_value = float(np.median(np.asarray(references, dtype=np.float64)))
            mad = float(np.median(np.abs(np.asarray(references, dtype=np.float64) - base_value)))
            reference_sigma_value = 1.4826 * mad
            expected_log_value = max(0.0, base_value + anchor_level)
            expected_value = raw_scale(expected_log_value)
            lower_50_value = raw_scale(max(0.0, expected_log_value + q25))
            upper_50_value = raw_scale(expected_log_value + q75)
            lower_80_value = raw_scale(max(0.0, expected_log_value + q10))
            upper_80_value = raw_scale(expected_log_value + q90)
            lower_95_value = raw_scale(max(0.0, expected_log_value + q025))
            upper_95_value = raw_scale(expected_log_value + q975)
            if all(value is not None for value in (
                expected_value, lower_50_value, upper_50_value,
                lower_80_value, upper_80_value, lower_95_value, upper_95_value,
            )):
                base = base_value
                reference_sigma = reference_sigma_value
                expected_log1p = expected_log_value
                expected = expected_value
                lower_50, upper_50 = lower_50_value, upper_50_value
                lower_80, upper_80 = lower_80_value, upper_80_value
                lower_95, upper_95 = lower_95_value, upper_95_value
                if actual is not None:
                    actual_log1p = math.log1p(actual)
                    error = actual_log1p - expected_log_value
                    side_width = q975 if error >= 0 else abs(q025)
                    s95 = error / side_width if abs(side_width) > 1e-9 else None
                    residual = actual_log1p - base_value
                    status = "FROZEN_TEST"
                else:
                    status = "FROZEN_LIVE_VALUE_MISSING"

        points.append({
            "timestamp_ms": timestamp,
            "baseline_slot_timestamp_ms": slot,
            "actual": actual,
            "expected": expected,
            "expected_log1p": expected_log1p,
            "lower_50": lower_50,
            "upper_50": upper_50,
            "lower_80": lower_80,
            "upper_80": upper_80,
            "lower_95": lower_95,
            "upper_95": upper_95,
            "s95": s95,
            "base": base,
            "level": anchor_level,
            "sigma": reference_sigma,
            "reference_sigma": reference_sigma,
            "residual": residual,
            "reference_count": reference_count,
            "level_sample_count": anchor.get("level_sample_count"),
            "calibration_sample_count": anchor.get("calibration_sample_count"),
            "calibration_effective_n": anchor.get("calibration_effective_n"),
            "calibration_source": anchor.get("calibration_source"),
            "calibration_q025": q025,
            "calibration_q10": q10,
            "calibration_q25": q25,
            "calibration_q75": q75,
            "calibration_q90": q90,
            "calibration_q975": q975,
            "anchor_timestamp_ms": int(anchor["timestamp_ms"]),
            "benchmark_last_week": history_by_slot.get(slot - _WEEK_MS),
            "confidence": "LOW",
            "anomaly_status": "NONE",
            "anomaly_direction": "NONE",
            "status": status,
        })

    valid_points = [point for point in points if point["status"] == "FROZEN_TEST"]
    reference_points = [
        point for point in points
        if point["status"] in {"FROZEN_TEST", "FROZEN_LIVE_VALUE_MISSING"}
    ]
    meta = {
        "mode": "frozen_historical_v4_test_only",
        "status": "available" if valid_points else (
            "live_value_missing" if reference_points else "insufficient_reference"
        ),
        "reason": None if valid_points else (
            "Saved V4 references were found, but no exact matching usable live source observations were available."
            if reference_points else "No requested live timestamp has a usable saved weekly reference."
        ),
        "not_operational_ready": True,
        "live_matched_points": len(valid_points),
        "reference_only_points": len(reference_points) - len(valid_points),
        "anchor_timestamp_ms": int(anchor["timestamp_ms"]),
        "anchor_level_log1p": anchor_level,
        "anchor_calibration_quantiles": {
            "q025": q025, "q10": q10, "q25": q25,
            "q75": q75, "q90": q90, "q975": q975,
        },
        "anchor_calibration_effective_n": anchor.get("calibration_effective_n"),
        "anchor_level_sample_count": anchor.get("level_sample_count"),
        "anchor_calibration_sample_count": anchor.get("calibration_sample_count"),
        "reference_max_samples": 42,
        "available_points": len(valid_points),
        "requested_points": len(points),
        "reference_count_min": min(reference_counts) if reference_counts else 0,
        "reference_count_max": max(reference_counts) if reference_counts else 0,
        "reference_count_median": float(np.median(reference_counts)) if reference_counts else 0.0,
    }
    return points, meta

def _read_cached(
    cache_path: Path,
    series_id: str,
    fingerprint: str,
    requested: list[int],
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    if not cache_path.is_file():
        return None
    # Opening through _cache_connection also migrates older cache schemas.
    with _cache_connection(cache_path) as conn:
        row = conn.execute(
            "SELECT fingerprint, points_json, diagnostics_json FROM formula_v3_live_cache WHERE series_id = ?",
            (series_id,),
        ).fetchone()
    if not row or row[0] != fingerprint:
        return None
    try:
        cached = json.loads(row[1])
        diagnostics = json.loads(row[2] or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(cached, list) or not isinstance(diagnostics, dict):
        return None
    # A live-tail checkpoint may defer old empirical-band materialization
    # while retaining every causal calibration error. Do not serve it for a
    # request reaching before its calibrated output boundary.
    quantile_output_start = _finite(
        diagnostics.get("calibration_quantiles_computed_from_timestamp_ms")
    )
    if quantile_output_start is not None and requested:
        earliest_requested_slot = min(_slot(timestamp) for timestamp in requested)
        coverage_lookback_ms = max(
            0,
            int(_finite(diagnostics.get("calibration_quantile_coverage_lookback_ms")) or 0),
        )
        if earliest_requested_slot - coverage_lookback_ms < int(quantile_output_start):
            return None
    by_timestamp = {int(point["timestamp_ms"]): point for point in cached}
    slots = [_slot(timestamp) for timestamp in requested]
    if not all(slot in by_timestamp for slot in slots):
        return None
    result: list[dict[str, Any]] = []
    for timestamp, slot in zip(requested, slots):
        point = dict(by_timestamp[slot])
        point["baseline_slot_timestamp_ms"] = slot
        point["timestamp_ms"] = timestamp
        result.append(point)
    return result, diagnostics

def _write_cached(
    cache_path: Path,
    series_id: str,
    fingerprint: str,
    points: list[dict[str, Any]],
    diagnostics: dict[str, Any] | None = None,
) -> None:
    payload = json.dumps(points[-_CACHE_TAIL_ROWS:], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    cache_diagnostics = diagnostics if diagnostics is not None else {}
    cache_diagnostics["live_cache_fingerprint"] = fingerprint
    diagnostics_payload = json.dumps(
        cache_diagnostics, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    with _cache_connection(cache_path) as conn:
        conn.execute(
            """
            INSERT INTO formula_v3_live_cache(
                series_id, fingerprint, points_json, updated_at_utc, diagnostics_json
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(series_id) DO UPDATE SET
                fingerprint=excluded.fingerprint,
                points_json=excluded.points_json,
                updated_at_utc=excluded.updated_at_utc,
                diagnostics_json=excluded.diagnostics_json
            """
            ,
            (series_id, fingerprint, payload, now, diagnostics_payload),
        )

def _try_fast_append_live_revision(
    *,
    item: dict[str, Any],
    series_id: str,
    timestamps: list[int],
    project_root: Path,
    cache_path: Path,
    config_signature: str,
    formula_config_sha256: str,
    formula_cfg: dict[str, Any],
    revision_token: str,
    lower_ms: int,
    upper_ms: int,
    core_baseline_store: Any | None,
    checkpoint_result: tuple[pd.DataFrame, dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Advance a checkpoint from a verified append-only Collector revision.

    The fast path is deliberately strict. It is used only when raw-point
    revision deltas exactly equal new raw row counts, all new rows are after
    the checkpoint's next canonical slot, and no conflict/Hot-Cold mismatch is
    present. Any ambiguity returns None and uses the existing full snapshot
    validation/replay path.
    """
    if checkpoint_result is None:
        return None
    checkpoint_frame, previous_diagnostics = checkpoint_result
    if checkpoint_frame is None or checkpoint_frame.empty:
        return None

    previous_summary = previous_diagnostics.get("source_storage_summary")
    if not isinstance(previous_summary, dict):
        return None
    try:
        current_summary = read_graph_storage_summary(item, project_root=project_root)
    except Exception:
        return None
    if not isinstance(current_summary, dict):
        return None

    try:
        previous_revisions = previous_summary["db_revisions"]
        current_revisions = current_summary["db_revisions"]
        if set(previous_revisions) != set(current_revisions):
            return None
        revision_delta = sum(
            int(current_revisions[key]) - int(previous_revisions[key])
            for key in current_revisions
        )
        point_delta = (
            int(current_summary["total_raw_points"])
            - int(previous_summary["total_raw_points"])
        )
        previous_first = previous_summary.get("first_timestamp_ms")
        current_first = current_summary.get("first_timestamp_ms")
        previous_last = previous_summary.get("last_timestamp_ms")
        current_last = current_summary.get("last_timestamp_ms")
        if (
            point_delta <= 0
            or revision_delta != point_delta
            or previous_first != current_first
            or previous_last is None
            or current_last is None
            or int(current_last) <= int(previous_last)
            or int(current_last) > int(upper_ms) + _GRID_MS
        ):
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None

    checkpoint_last = int(pd.to_numeric(
        checkpoint_frame["timestamp_ms"], errors="coerce"
    ).iloc[-1])
    tail_lower_ms = checkpoint_last + (_GRID_MS // 2)
    tail_upper_ms = max(
        int(upper_ms),
        int(current_last),
    )
    try:
        tail_rows, tail_audit = read_graph_points(
            item,
            project_root=project_root,
            lower_ms=tail_lower_ms,
            upper_ms=tail_upper_ms,
        )
    except Exception:
        return None

    if (
        int(tail_audit.get("rows_in_union") or 0) != point_delta
        or int(tail_audit.get("duplicate_hot_cold_rows") or 0) != 0
        or int(tail_audit.get("cross_store_value_mismatches") or 0) != 0
        or int(tail_audit.get("conflict_timestamps") or 0) != 0
        or tail_audit.get("db_revisions") != current_revisions
        or _revision_token_from_audit(item, tail_audit) != revision_token
    ):
        return None

    tail_model_rows = [
        {
            "row_id": index,
            "source_ts": row["timestamp_ms"],
            "raw_value": row["value"],
            "grid_status": row.get("source_quality") or "unknown",
        }
        for index, row in enumerate(tail_rows)
    ]
    tail_frame = _normalise_observations(tail_model_rows)
    appended_model = pd.DataFrame()
    active_baseline_meta = previous_diagnostics.get("active_core_baseline") or {}
    if not tail_frame.empty:
        tail_frame["series_id"] = series_id
        tail_frame = tail_frame.sort_values(
            "baseline_slot_timestamp_ms"
        ).reset_index(drop=True)
        is_shad_rubika_formula = series_id in {
            "SHAD_RUBIKA_TRAFFIC",
            "SHAD_RUBIKA_SESSIONS",
        }
        appended_input, active_baseline_meta = _attach_active_core_baseline(
            tail_frame,
            series_id,
            core_baseline_store,
            use_core_baseline=not is_shad_rubika_formula,
        )
        try:
            appended_model = _append_formula_v4_in_batches(
                checkpoint_frame,
                appended_input,
                config=formula_cfg,
                series_id=series_id,
            )
        except Exception:
            return None
        if len(appended_model) != len(appended_input):
            return None

    if appended_model.empty:
        model = checkpoint_frame.copy()
    else:
        raw_value_by_slot = {
            int(timestamp): float(value)
            for timestamp, value in zip(
                pd.to_numeric(checkpoint_frame["timestamp_ms"], errors="coerce"),
                pd.to_numeric(checkpoint_frame["value_raw"], errors="coerce"),
            )
            if pd.notna(timestamp) and pd.notna(value)
        }
        for timestamp, value in zip(
            pd.to_numeric(appended_input["baseline_slot_timestamp_ms"], errors="coerce"),
            pd.to_numeric(appended_input["value"], errors="coerce"),
        ):
            if pd.notna(timestamp) and pd.notna(value):
                raw_value_by_slot[int(timestamp)] = float(value)
        appended_model["benchmark_last_week"] = [
            raw_value_by_slot.get(int(timestamp) - _WEEK_MS)
            for timestamp in appended_model["timestamp_ms"]
        ]
        model = pd.concat(
            [checkpoint_frame, appended_model], ignore_index=True
        ).sort_values("timestamp_ms").drop_duplicates(
            "timestamp_ms", keep="last"
        ).reset_index(drop=True)

    latest_model_timestamp = int(pd.to_numeric(
        model["timestamp_ms"], errors="coerce"
    ).iloc[-1])
    model = model.loc[
        pd.to_numeric(model["timestamp_ms"], errors="coerce")
        >= latest_model_timestamp - _CHECKPOINT_RETENTION_MS
    ].reset_index(drop=True)
    points = _checkpoint_points(model, timestamps)
    if points is None:
        return None

    source_audit = dict(
        previous_diagnostics.get("collector_v4_source_audit") or {}
    )
    source_audit.update({
        "db_revisions": current_revisions,
        "data_version_id": None,
        "raw_storage_summary": current_summary,
        "incremental_tail_audit": tail_audit,
        "rows_added_since_checkpoint": point_delta,
        "source_timestamp_max_ms": current_last,
    })
    diagnostics = dict(previous_diagnostics)
    diagnostics.update({
        "collector_v4_source_audit": source_audit,
        "source_storage_summary": current_summary,
        "source_data_version_id": None,
        "collector_v4_revision_token": revision_token,
        "source_revision_fast_append": True,
        "source_revision_delta": revision_delta,
        "source_point_count_delta": point_delta,
        "calculation_mode": "incremental_append_fast_path",
        "cache_hit": False,
        "cache_preflight_hit": False,
        "checkpoint_hit": True,
        "checkpoint_seed_source": previous_diagnostics.get("checkpoint_seed_source"),
        "active_core_baseline": active_baseline_meta,
        "incremental_raw_rows": point_delta,
        "incremental_recomputed_points": int(len(appended_model)),
        "checkpoint_reused_points": int(len(checkpoint_frame)),
        "historical_context_rows": int(len(model)),
        "collector_v4_rows": int(len(model)),
        "latest_input_timestamp_ms": latest_model_timestamp,
        "history_context_start_ms": int(lower_ms),
        "history_context_end_ms": int(upper_ms),
        "formula_config_sha256": formula_config_sha256,
        "algorithm_version": _FORMULA_ALGORITHM_VERSION,
        "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
        "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
    })
    _apply_feed_freshness(
        points,
        diagnostics,
        project_root,
        series_id,
        latest_model_timestamp,
    )

    fingerprint = (
        f"collector_v4_revision:{revision_token}:"
        f"model-v4-r{_CACHE_MODEL_REVISION}:{config_signature}"
    )
    _write_checkpoint(
        cache_path,
        series_id,
        config_signature,
        revision_token,
        model,
        diagnostics,
        append_only=True,
    )
    _write_cached(
        cache_path,
        series_id,
        fingerprint,
        _checkpoint_cache_tail(model),
        diagnostics,
    )

    ready_count = sum(
        1 for point in points
        if isinstance(point, dict) and str(point.get("status") or "").upper() == "READY"
    )
    requested_count = len(timestamps)
    matched_count = len(points)
    readiness_status = _shadow_readiness_status(
        ready_count, matched_count, requested_count
    )
    return {
        "status": readiness_status,
        "reason": (
            None if readiness_status == "shadow_ready"
            else f"Live Formula V4 is partially READY: {ready_count:,}/{requested_count:,} requested points are READY."
            if readiness_status == "shadow_partial_ready"
            else "Live Formula V4 has no READY samples in the requested timestamps."
        ),
        "source": "collector_v4_incremental_checkpoint",
        "historical_context_source": f"collector_v4_revision:{revision_token}",
        "historical_context_artifact": None,
        "historical_context_rows": int(len(model)),
        "collector_v4_source_audit": source_audit,
        "collector_v4_rows": int(len(model)),
        "frozen_reference_points": [],
        "frozen_reference_meta": {
            "mode": "frozen_historical_v4_test_only",
            "status": "unavailable",
            "reason": "Frozen historical references are not stored in the operational checkpoint.",
            "not_operational_ready": True,
        },
        "formula_v3": {
            "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
            "algorithm_version": 4,
            "diagnostics": {
                **diagnostics,
                "ready_points": ready_count,
                "matched_points": matched_count,
                "requested_points": requested_count,
                "matched_coverage_ratio": round(matched_count / requested_count, 6) if requested_count else 0.0,
                "ready_coverage_ratio": round(ready_count / requested_count, 6) if requested_count else 0.0,
                "ready_coverage_of_matched_ratio": round(ready_count / matched_count, 6) if matched_count else 0.0,
            },
        },
        "matched_rows": matched_count,
        "points": points,
    }


def _formula_v4_live_process_lock(
    project_root: Path,
    registry: dict[str, dict[str, Any]],
    series_id: str,
):
    """Lock one graph's derived Formula V4 state across processes.

    Sessions and Traffic have independent raw stores and independent checkpoint
    rows. A project-wide Sessions lock serialized both 100-day model builds and
    made Traffic wait for Sessions even when the server had spare CPU. Locking
    the matching graph preserves single-writer safety without cross-series
    serialization.
    """
    anchor = registry.get(series_id) or next(iter(registry.values()), None)
    if not isinstance(anchor, dict):
        return nullcontext()
    store = GraphStore(
        anchor,
        root=Path(project_root).resolve() / "data" / "graphs",
        initialize=False,
    )
    return store._named_file_lock(".formula-live.lock", wait_seconds=300.0)


def _build_live_formula_v3_shadow_impl(
    requested: dict[str, list[int]],
    project_root: Path,
    *,
    candidate_artifacts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Calculate live Formula v3 points for every requested Series.

    Live reads the configured 91-day causal context: six weeks of seasonal
    references, fallback/primary calibration history, and adaptive-Level lookback.
    The Baseline Studio request may separately span 90
    days; the two history horizons are reported independently. No
    interpolation, zero-fill, or future observations are introduced. The
    derived cache remains separate from Collector V4 and survives restarts.
    A verified Baseline Studio artifact may seed the Checkpoint; the current
    Collector prefix is compared row-by-row before any incremental continuation.
    """
    # The paired Shad/Rubika request contains two independent graph histories.
    # Run them concurrently so a 91-day Sessions model build cannot hold Traffic
    # behind it (or vice versa). Each child call uses its own graph lock and
    # writes only its own Series ID in the shared SQLite cache.
    paired_ids = {"SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"}
    if len(requested) == 2 and set(requested) == paired_ids:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="formula-v4-series") as executor:
            futures = {
                series_id: executor.submit(
                    build_live_formula_v3_shadow,
                    {series_id: list(timestamps)},
                    project_root,
                    candidate_artifacts=candidate_artifacts,
                )
                for series_id, timestamps in requested.items()
            }
            parallel_results: dict[str, dict[str, Any]] = {}
            for series_id, future in futures.items():
                try:
                    child = future.result()
                    parallel_results[series_id] = child.get(series_id) or {
                        "status": "live_shadow_error",
                        "source": "collector_v4_sqlite_error",
                        "reason": "Parallel Formula V4 worker returned no result for this Series.",
                        "points": [],
                    }
                except Exception as exc:
                    parallel_results[series_id] = {
                        "status": "live_shadow_error",
                        "source": "collector_v4_sqlite_error",
                        "reason": f"{type(exc).__name__}: {exc}",
                        "points": [],
                    }
            return parallel_results

    baseline_cfg = _read_json(project_root / "config" / "baseline.json")
    registry = load_v4_registry(project_root)
    formula_cfg = ((baseline_cfg.get("algorithm") or {}).get("formula_v3") or {})
    if not isinstance(formula_cfg, dict) or formula_cfg.get("enabled") is not True:
        return {
            sid: {"status": "live_disabled", "reason": "Formula v3 is disabled in baseline.json.", "points": []}
            for sid in requested
        }
    formula_config_sha256 = formula_v4_model_config_sha256(formula_cfg)
    core_baseline_store, core_baseline_signature, core_baseline_store_meta = (
        _active_core_baseline_store(
            project_root,
            registry,
            sorted(str(series_id) for series_id in requested),
        )
    )
    cache_path = project_root / "data" / "baseline" / "formula_v3_live_cache.sqlite"
    results: dict[str, dict[str, Any]] = {}
    lock_wait_started = time.perf_counter()
    # Lock each graph independently. A project-wide in-process lock here would
    # serialize the paired Sessions/Traffic workers even though they have
    # separate raw SQLite stores and separate checkpoint rows.
    with ExitStack() as lock_stack:
        for series_id in sorted(str(value) for value in requested):
            lock_stack.enter_context(_series_build_lock(series_id))
            lock_stack.enter_context(
                _formula_v4_live_process_lock(project_root, registry, series_id)
            )
        paired_live_lock_wait_seconds = time.perf_counter() - lock_wait_started
        for series_id, raw_timestamps in requested.items():
            item = registry.get(series_id)
            if not item:
                results[series_id] = {"status": "series_unregistered", "reason": "Series is absent from Collector Registry.", "points": []}
                continue
            if item.get("enabled") is False:
                results[series_id] = {"status": "series_disabled", "reason": "Series is disabled in Collector V4 Registry.", "points": []}
                continue
            timestamps = sorted({int(value) for value in raw_timestamps if int(value) > 0})
            if not timestamps:
                results[series_id] = {"status": "no_requested_timestamps", "reason": None, "points": []}
                continue
            # Include only the canonical slot containing the latest requested
            # source point, not the next slot; no future slot can leak in.
            upper_ms = max(_slot(timestamp) for timestamp in timestamps) + _GRID_MS // 2
            # Use the configured 91-day causal context. This is the exact
            # minimum because the 42-day seasonal-reference warm-up plus
            # 14-day fallback calibration, 28-day selection and 7-day holdout
            # are sufficient; the 56-day primary calibration tier is preferred
            # but can operate on its available causal history.
            lower_ms = upper_ms - _HISTORY_MS
            is_shad_rubika_formula = series_id in {
                "SHAD_RUBIKA_TRAFFIC",
                "SHAD_RUBIKA_SESSIONS",
            }
            series_core_baseline_signature = (
                None if is_shad_rubika_formula else core_baseline_signature
            )
            frozen_points: list[dict[str, Any]] = []
            frozen_meta: dict[str, Any] = {
                "mode": "frozen_historical_v4_test_only",
                "status": "unavailable",
                "reason": "Frozen reference calculation did not complete.",
                "not_operational_ready": True,
            }
            try:
                config_signature_payload = {
                    "formula_config": formula_cfg,
                    "active_core_baseline_signature": series_core_baseline_signature,
                }
                config_signature = hashlib.sha256(
                    json.dumps(
                        config_signature_payload,
                        sort_keys=True,
                        separators=(",", ":"),
                        default=str,
                    ).encode("utf-8")
                ).hexdigest()
                revision_token = read_graph_revision_token(item, project_root=project_root)
                revision_fingerprint = None
                preflight_checkpoint_result = None
                if revision_token is not None:
                    # A valid raw revision token identifies the complete Hot/Cold
                    # snapshot for this graph. Request bounds are not part of cache
                    # identity: dashboard windows slide, while the derived tail remains
                    # valid for any requested slots it actually contains. _read_cached
                    # still rejects requests outside that retained tail.
                    revision_fingerprint = (
                        f"collector_v4_revision:{revision_token}:"
                        f"model-v4-r{_CACHE_MODEL_REVISION}:{config_signature}"
                    )
                    # Most dashboard refreshes happen between Collector cycles.
                    # If neither raw store changed, serve the derived tail without
                    # scanning the 91-day causal context or rebuilding its digest.
                    cached_result = _read_cached(
                        cache_path, series_id, revision_fingerprint, timestamps
                    )
                    if cached_result is not None:
                        # A display cache is never sufficient on its own. The
                        # durable checkpoint must exist, match this exact raw
                        # revision/config/model, and contain every requested slot.
                        # Otherwise bypass the cache and recover from the saved
                        # Baseline artifact seed instead of leaving a false
                        # CHECKPOINT_SIGNATURE_MISMATCH behind.
                        preflight_checkpoint_result = _read_checkpoint(
                            cache_path, series_id, config_signature, revision_token
                        )
                        checkpoint_points = (
                            _checkpoint_points(preflight_checkpoint_result[0], timestamps)
                            if preflight_checkpoint_result is not None else None
                        )
                        if checkpoint_points is not None:
                            cached, cached_diagnostics = cached_result
                            cached_diagnostics = dict(cached_diagnostics)
                            cached_diagnostics.update({
                                "cache_hit": True,
                                "cache_preflight_hit": True,
                                "cache_source": "collector_v4_raw_revision",
                                "history_context_start_ms": lower_ms,
                                "history_context_end_ms": upper_ms,
                                "formula_config_sha256": formula_config_sha256,
                                "algorithm_version": _FORMULA_ALGORITHM_VERSION,
                                "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
                                "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
                                "source_data_version_id": (
                                    (cached_diagnostics.get("collector_v4_source_audit") or {}).get("data_version_id")
                                ),
                            })
                            _apply_feed_freshness(
                                cached, cached_diagnostics, project_root, series_id,
                                _finite(cached_diagnostics.get("latest_input_timestamp_ms")),
                            )
                            source_audit = cached_diagnostics.get("collector_v4_source_audit") or {}
                            ready_count = sum(
                                1 for point in cached
                                if str(point.get("status") or "").upper() == "READY"
                            )
                            requested_count = len(timestamps)
                            matched_count = len(cached)
                            readiness_status = _shadow_readiness_status(
                                ready_count, matched_count, requested_count
                            )
                            frozen_meta = {
                                "mode": "frozen_historical_v3_test_only",
                                "status": "unavailable",
                                "reason": "Frozen historical reference is not part of the live revision cache.",
                                "not_operational_ready": True,
                            }
                            results[series_id] = {
                                "status": readiness_status,
                                "reason": (
                                    None if readiness_status == "shadow_ready"
                                    else f"Live Formula V4 is partially READY: {ready_count:,}/{requested_count:,} requested points are READY."
                                    if readiness_status == "shadow_partial_ready"
                                    else "Live Formula V4 has no READY samples in the requested timestamps."
                                ),
                                "source": "collector_v4_revision_cache",
                                "historical_context_source": f"collector_v4_revision:{revision_token}",
                                "historical_context_artifact": None,
                                "historical_context_rows": int(cached_diagnostics.get("historical_context_rows") or 0),
                                "collector_v4_source_audit": source_audit,
                                "collector_v4_rows": int(cached_diagnostics.get("collector_v4_rows") or 0),
                                "frozen_reference_points": [],
                                "frozen_reference_meta": frozen_meta,
                                "formula_v3": {
                                    "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
                                    "algorithm_version": 4,
                                    "diagnostics": {
                                        **cached_diagnostics,
                                        "ready_points": ready_count,
                                        "matched_points": matched_count,
                                        "requested_points": requested_count,
                                        "matched_coverage_ratio": round(matched_count / requested_count, 6) if requested_count else 0.0,
                                        "ready_coverage_ratio": round(ready_count / requested_count, 6) if requested_count else 0.0,
                                        "ready_coverage_of_matched_ratio": round(ready_count / matched_count, 6) if matched_count else 0.0,
                                    },
                                },
                                "matched_rows": requested_count,
                                "points": cached,
                            }
                            continue
                if revision_token is not None:
                    checkpoint_result = preflight_checkpoint_result or _read_checkpoint(
                        cache_path, series_id, config_signature, revision_token
                    )
                    if checkpoint_result is not None:
                        checkpoint_frame, checkpoint_diagnostics = checkpoint_result
                        checkpoint_quantile_start = _finite(
                            checkpoint_diagnostics.get(
                                "calibration_quantiles_computed_from_timestamp_ms"
                            )
                        )
                        earliest_requested_slot = min(_slot(timestamp) for timestamp in timestamps)
                        coverage_lookback_ms = max(
                            0,
                            int(_finite(checkpoint_diagnostics.get(
                                "calibration_quantile_coverage_lookback_ms"
                            )) or 0),
                        )
                        checkpoint_points = (
                            None
                            if checkpoint_quantile_start is not None
                            and earliest_requested_slot - coverage_lookback_ms < int(checkpoint_quantile_start)
                            else _checkpoint_points(checkpoint_frame, timestamps)
                        )
                        if checkpoint_points is not None:
                            diagnostics = dict(checkpoint_diagnostics)
                            diagnostics.update({
                                "cache_hit": True,
                                "cache_preflight_hit": True,
                                "checkpoint_hit": True,
                                "calculation_mode": "persistent_checkpoint_reuse",
                                "history_context_start_ms": lower_ms,
                                "history_context_end_ms": upper_ms,
                                "formula_config_sha256": formula_config_sha256,
                                "algorithm_version": _FORMULA_ALGORITHM_VERSION,
                                "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
                                "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
                                "source_data_version_id": (
                                    (diagnostics.get("collector_v4_source_audit") or {}).get("data_version_id")
                                ),
                            })
                            _apply_feed_freshness(
                                checkpoint_points, diagnostics, project_root,
                                series_id,
                                _finite(diagnostics.get("latest_input_timestamp_ms")),
                            )
                            ready_count = sum(
                                1 for point in checkpoint_points
                                if str(point.get("status") or "").upper() == "READY"
                            )
                            matched_count = len(checkpoint_points)
                            requested_count = len(timestamps)
                            readiness_status = _shadow_readiness_status(
                                ready_count, matched_count, requested_count
                            )
                            results[series_id] = {
                                "status": readiness_status,
                                "reason": (
                                    None if readiness_status == "shadow_ready"
                                    else f"Live Formula V4 is partially READY: {ready_count:,}/{requested_count:,} requested points are READY."
                                    if readiness_status == "shadow_partial_ready"
                                    else "Live Formula V4 has no READY samples in the requested timestamps."
                                ),
                                "source": "collector_v4_incremental_checkpoint",
                                "historical_context_source": diagnostics.get("historical_context_source"),
                                "historical_context_artifact": None,
                                "historical_context_rows": int(diagnostics.get("historical_context_rows") or 0),
                                "collector_v4_source_audit": diagnostics.get("collector_v4_source_audit") or {},
                                "collector_v4_rows": int(diagnostics.get("collector_v4_rows") or 0),
                                "frozen_reference_points": [],
                                "frozen_reference_meta": {
                                    "mode": "frozen_historical_v4_test_only",
                                    "status": "unavailable",
                                    "reason": "Frozen historical references are not stored in the operational checkpoint.",
                                    "not_operational_ready": True,
                                },
                                "formula_v3": {
                                    "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
                                    "algorithm_version": 4,
                                    "diagnostics": {
                                        **diagnostics,
                                        "ready_points": ready_count,
                                        "matched_points": matched_count,
                                        "requested_points": requested_count,
                                        "matched_coverage_ratio": round(matched_count / requested_count, 6) if requested_count else 0.0,
                                        "ready_coverage_ratio": round(ready_count / requested_count, 6) if requested_count else 0.0,
                                        "ready_coverage_of_matched_ratio": round(ready_count / matched_count, 6) if matched_count else 0.0,
                                    },
                                },
                                "matched_rows": matched_count,
                                "points": checkpoint_points,
                            }
                            continue
                # If only new raw rows were appended, advance the durable
                # checkpoint from the small tail instead of rereading and
                # comparing the complete 91-day model context on every Collector cycle.
                if revision_token is not None:
                    stale_checkpoint = _read_checkpoint(
                        cache_path, series_id, config_signature
                    )
                    if stale_checkpoint is not None:
                        stale_frame, stale_diagnostics = stale_checkpoint
                        stale_quantile_start = _finite(
                            stale_diagnostics.get(
                                "calibration_quantiles_computed_from_timestamp_ms"
                            )
                        )
                        earliest_requested_slot = min(
                            _slot(timestamp) for timestamp in timestamps
                        )
                        stale_lookback_ms = max(
                            0,
                            int(_finite(stale_diagnostics.get(
                                "calibration_quantile_coverage_lookback_ms"
                            )) or 0),
                        )
                        quantile_window_covered = (
                            stale_quantile_start is None
                            or earliest_requested_slot - stale_lookback_ms
                            >= int(stale_quantile_start)
                        )
                        if quantile_window_covered:
                            fast_item = _try_fast_append_live_revision(
                                item=item,
                                series_id=series_id,
                                timestamps=timestamps,
                                project_root=project_root,
                                cache_path=cache_path,
                                config_signature=config_signature,
                                formula_config_sha256=formula_config_sha256,
                                formula_cfg=formula_cfg,
                                revision_token=revision_token,
                                lower_ms=lower_ms,
                                upper_ms=upper_ms,
                                core_baseline_store=core_baseline_store,
                                checkpoint_result=stale_checkpoint,
                            )
                            if fast_item is not None:
                                results[series_id] = fast_item
                                continue

                source_rows, source_audit = read_graph_points(
                    item, project_root=project_root, lower_ms=lower_ms, upper_ms=upper_ms
                )
                try:
                    source_storage_summary = read_graph_storage_summary(
                        item, project_root=project_root
                    )
                except Exception:
                    source_storage_summary = None
                if (
                    not isinstance(source_storage_summary, dict)
                    or source_storage_summary.get("db_revisions") != source_audit.get("db_revisions")
                ):
                    source_storage_summary = None
                else:
                    source_audit["raw_storage_summary"] = source_storage_summary
                snapshot_revision_token = _revision_token_from_audit(item, source_audit)
                revision_token = snapshot_revision_token
                revision_fingerprint = None
                if revision_token is not None:
                    revision_fingerprint = (
                        f"collector_v4_revision:{revision_token}:"
                        f"model-v4-r{_CACHE_MODEL_REVISION}:{config_signature}"
                    )
                v4_rows = [
                    {
                        "row_id": index,
                        "source_ts": row["timestamp_ms"],
                        "raw_value": row["value"],
                        "grid_status": row.get("source_quality") or "unknown",
                    }
                    for index, row in enumerate(source_rows)
                ]
                bus_fingerprint = (
                    f"collector_v4:{source_audit['data_version_id']}:"
                    f"{source_audit['rows_sha256']}"
                )
                # All historical context comes from the same authoritative
                # Hot/Cold SQLite source. Saved legacy artifacts are not mixed in.
                artifact_rows: list[dict[str, Any]] = []
                artifact_fingerprint = bus_fingerprint
                artifact_path = None
                frozen_anchor = None
                frozen_points, frozen_meta = _build_frozen_reference_points(
                    timestamps, artifact_rows, v4_rows, formula_cfg, frozen_anchor
                )
                frozen_meta.update({
                    "historical_context_rows": len(v4_rows),
                    "collector_v4_rows": len(v4_rows),
                    "historical_context_source": artifact_fingerprint,
                    "historical_context_artifact": artifact_path,
                })
                # Formula V4 uses only the authoritative Collector V4 Hot/Cold observations.
                rows = v4_rows
                fingerprint = f"{bus_fingerprint}:source:collector_v4_sqlite"
                fingerprint = revision_fingerprint or (
                    f"{fingerprint}:model-v4-r{_CACHE_MODEL_REVISION}:{config_signature}"
                )
                cached_result = _read_cached(cache_path, series_id, fingerprint, timestamps)
                if cached_result is not None:
                    cached, cached_diagnostics = cached_result
                    minimum_calibration_samples = int(
                        formula_cfg.get("calibration_min_global_samples", 500)
                    )
                    cached_diagnostics = dict(cached_diagnostics)
                    cached_diagnostics.update({
                        "cache_hit": True,
                        "history_context_days": int(round(_HISTORY_MS / _DAY_MS)),
                        "history_context_start_ms": lower_ms,
                        "history_context_end_ms": upper_ms,
                        "historical_context_rows": len(v4_rows),
                        "collector_v4_rows": len(v4_rows),
                        "history_source": "collector_v4_hot_cold_sqlite",
                        "collector_v4_source_audit": source_audit,
                        "source_storage_summary": source_storage_summary,
                        "formula_config_sha256": formula_config_sha256,
                        "algorithm_version": _FORMULA_ALGORITHM_VERSION,
                        "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
                        "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
                        "source_data_version_id": source_audit.get("data_version_id"),
                    })
                    cached_diagnostics.setdefault("minimum_global_calibration_samples", minimum_calibration_samples)
                    _apply_feed_freshness(
                        cached, cached_diagnostics, project_root, series_id,
                        _finite(cached_diagnostics.get("latest_input_timestamp_ms"))
                        or max((int(row.get("source_ts") or 0) for row in v4_rows), default=0),
                    )
                    cached_ready_count = sum(
                        1 for point in cached
                        if isinstance(point, dict) and str(point.get("status") or "").upper() == "READY"
                    )
                    cached_requested_count = len(timestamps)
                    cached_matched_count = len(cached)
                    cached_readiness_status = _shadow_readiness_status(
                        cached_ready_count, cached_matched_count, cached_requested_count
                    )
                    cached_diagnostics.update({
                        "ready_points": cached_ready_count,
                        "matched_points": cached_matched_count,
                        "requested_points": cached_requested_count,
                        "matched_coverage_ratio": round(cached_matched_count / cached_requested_count, 6) if cached_requested_count else 0.0,
                        "ready_coverage_ratio": round(cached_ready_count / cached_requested_count, 6) if cached_requested_count else 0.0,
                        "ready_coverage_of_matched_ratio": round(cached_ready_count / cached_matched_count, 6) if cached_matched_count else 0.0,
                    })
                    results[series_id] = {
                        "status": cached_readiness_status,
                        "reason": (
                            None if cached_readiness_status == "shadow_ready"
                            else f"Live Formula v3 is partially READY: {cached_ready_count:,}/{cached_requested_count:,} requested points are READY."
                            if cached_readiness_status == "shadow_partial_ready"
                            else "Live Formula v3 has no READY samples in the requested timestamps."
                        ),
                        "source": "collector_v4_sqlite",
                        "historical_context_source": artifact_fingerprint,
                        "historical_context_artifact": artifact_path,
                        "historical_context_rows": len(v4_rows),
                        "collector_v4_source_audit": source_audit,
                        "collector_v4_rows": len(v4_rows),
                        "frozen_reference_points": frozen_points,
                        "frozen_reference_meta": frozen_meta,
                        "formula_v3": {
                            "algorithm": "causal_weekly_mad_adaptive_level_quantile_v3",
                            "algorithm_version": 3,
                            "diagnostics": cached_diagnostics,
                        },
                        "matched_rows": len(cached),
                        "points": cached,
                    }
                    continue
                frame = _normalise_observations(rows)
                if frame.empty:
                    results[series_id] = {
                        "status": "no_usable_observations",
                        "reason": "No model-eligible observations exist in Collector V4 Hot/Cold SQLite for the requested causal window.",
                        "frozen_reference_points": frozen_points,
                        "frozen_reference_meta": frozen_meta,
                        "points": [],
                    }
                    continue
                frame["series_id"] = series_id
                frame = frame.sort_values("baseline_slot_timestamp_ms").reset_index(drop=True)

                # Reuse the last complete model state when the Collector change
                # is append-only. Any correction, deletion, late arrival or
                # changed Baseline/config signature deliberately falls back to
                # a full causal replay.
                checkpoint_result = _read_checkpoint(
                    cache_path, series_id, config_signature
                )
                artifact_seeded = False
                artifact_candidate = (
                    candidate_artifacts.get(series_id)
                    if isinstance(candidate_artifacts, dict) else None
                )
                if checkpoint_result is None and isinstance(artifact_candidate, dict):
                    artifact_seed = _load_baseline_artifact_checkpoint(
                        artifact_candidate,
                        series_id=series_id,
                        formula_config_sha256=formula_config_sha256,
                        project_root=project_root,
                        current_frame=frame,
                    )
                    if artifact_seed is not None:
                        checkpoint_result = artifact_seed[0]
                        artifact_seeded = True
                if checkpoint_result is not None:
                    checkpoint_quantile_start = _finite(
                        checkpoint_result[1].get(
                            "calibration_quantiles_computed_from_timestamp_ms"
                        )
                    )
                    earliest_requested_slot = min(_slot(timestamp) for timestamp in timestamps)
                    coverage_lookback_ms = max(
                        0,
                        int(_finite(checkpoint_result[1].get(
                            "calibration_quantile_coverage_lookback_ms"
                        )) or 0),
                    )
                    if (
                        checkpoint_quantile_start is not None
                        and earliest_requested_slot - coverage_lookback_ms < int(checkpoint_quantile_start)
                    ):
                        # The checkpoint still contains valid causal state, but
                        # it does not contain calibrated display bands for this
                        # wider view. Rebuild once with the earlier output edge.
                        checkpoint_result = None
                checkpoint_frame = (
                    checkpoint_result[0] if checkpoint_result is not None else None
                )
                append_compatible = False
                appended_input = pd.DataFrame()
                appended_count = 0
                if checkpoint_frame is not None:
                    append_compatible, appended_input, appended_count = (
                        _checkpoint_prefix_is_unchanged(checkpoint_frame, frame)
                    )
                if append_compatible:
                    previous_diagnostics = dict(checkpoint_result[1])
                    if appended_count:
                        appended_input, active_baseline_meta = _attach_active_core_baseline(
                            appended_input,
                            series_id,
                            core_baseline_store,
                            use_core_baseline=not is_shad_rubika_formula,
                            allow_unactivated_candidate=not is_shad_rubika_formula,
                        )
                        appended_input["series_id"] = series_id
                        appended_model = _append_formula_v4_in_batches(
                            checkpoint_frame,
                            appended_input,
                            config=formula_cfg,
                            series_id=series_id,
                        )
                        raw_value_by_slot = {
                            int(timestamp): float(value)
                            for timestamp, value in zip(
                                pd.to_numeric(checkpoint_frame["timestamp_ms"], errors="coerce"),
                                pd.to_numeric(checkpoint_frame["value_raw"], errors="coerce"),
                            )
                            if pd.notna(timestamp) and pd.notna(value)
                        }
                        raw_value_by_slot.update({
                            int(timestamp): float(value)
                            for timestamp, value in zip(
                                pd.to_numeric(appended_input["baseline_slot_timestamp_ms"], errors="coerce"),
                                pd.to_numeric(appended_input["value"], errors="coerce"),
                            )
                            if pd.notna(timestamp) and pd.notna(value)
                        })
                        appended_model["benchmark_last_week"] = [
                            raw_value_by_slot.get(int(timestamp) - _WEEK_MS)
                            for timestamp in appended_model["timestamp_ms"]
                        ]
                        model = pd.concat(
                            [checkpoint_frame, appended_model],
                            ignore_index=True,
                        )
                        calculation_mode = (
                            "baseline_artifact_seed_append"
                            if artifact_seeded else "incremental_append"
                        )
                    else:
                        active_baseline_meta = previous_diagnostics.get("active_core_baseline") or {}
                        model = checkpoint_frame.copy()
                        calculation_mode = (
                            "baseline_artifact_seed_reuse"
                            if artifact_seeded else "checkpoint_reuse_after_source_revision"
                        )
                    model = model.sort_values("timestamp_ms").reset_index(drop=True)
                    latest_model_timestamp = int(model["timestamp_ms"].iloc[-1])
                    model = model.loc[
                        pd.to_numeric(model["timestamp_ms"], errors="coerce")
                        >= latest_model_timestamp - _CHECKPOINT_RETENTION_MS
                    ].reset_index(drop=True)
                    diagnostics = dict(previous_diagnostics)
                    diagnostics.update({
                        "cache_hit": False,
                        "cache_preflight_hit": False,
                        "checkpoint_hit": True,
                        "calculation_mode": calculation_mode,
                        "incremental_recomputed_points": int(appended_count),
                        "checkpoint_reused_points": int(len(checkpoint_frame)),
                        "checkpoint_seed_source": (
                            "baseline_studio_artifact" if artifact_seeded
                            else previous_diagnostics.get("checkpoint_seed_source")
                        ),
                        "baseline_artifact_seeded": bool(artifact_seeded),
                        "latest_input_timestamp_ms": latest_model_timestamp,
                        "history_context_days": int(round(_HISTORY_MS / _DAY_MS)),
                        "history_context_start_ms": lower_ms,
                        "history_context_end_ms": upper_ms,
                        "historical_context_rows": len(v4_rows),
                        "collector_v4_rows": len(v4_rows),
                        "model_input_rows": len(frame),
                        "history_source": "collector_v4_hot_cold_sqlite",
                        "historical_context_source": artifact_fingerprint,
                        "historical_context_artifact": artifact_path,
                        "collector_v4_source_audit": source_audit,
                        "source_storage_summary": source_storage_summary,
                        "source_data_version_id": source_audit.get("data_version_id"),
                        "formula_config_sha256": formula_config_sha256,
                        "algorithm_version": _FORMULA_ALGORITHM_VERSION,
                        "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
                        "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
                        "collector_v4_revision_token": revision_token,
                        "active_core_baseline": active_baseline_meta,
                        "active_core_baseline_store": core_baseline_store_meta,
                    })
                    diagnostics["source_revision_rebuild"] = False
                    points = _checkpoint_points(model, timestamps)
                    if points is not None:
                        ready_count = sum(
                            1 for point in points
                            if str(point.get("status") or "").upper() == "READY"
                        )
                        requested_count = len(timestamps)
                        matched_count = len(points)
                        diagnostics.update({
                            "ready_points": ready_count,
                            "matched_points": matched_count,
                            "requested_points": requested_count,
                            "matched_coverage_ratio": round(matched_count / requested_count, 6) if requested_count else 0.0,
                            "ready_coverage_ratio": round(ready_count / requested_count, 6) if requested_count else 0.0,
                            "ready_coverage_of_matched_ratio": round(ready_count / matched_count, 6) if matched_count else 0.0,
                        })
                        _apply_feed_freshness(
                            points, diagnostics, project_root, series_id,
                            int(diagnostics.get("latest_input_timestamp_ms") or 0),
                        )
                        checkpoint_revision = revision_token or bus_fingerprint
                        _write_checkpoint(
                            cache_path, series_id, config_signature,
                            checkpoint_revision, model, diagnostics,
                            append_only=True,
                        )
                        _write_cached(
                            cache_path, series_id, fingerprint,
                            _checkpoint_cache_tail(model), diagnostics,
                        )
                        readiness_status = _shadow_readiness_status(
                            ready_count, matched_count, requested_count
                        )
                        results[series_id] = {
                            "status": readiness_status,
                            "reason": (
                                None if readiness_status == "shadow_ready"
                                else f"Live Formula V4 is partially READY: {ready_count:,}/{requested_count:,} requested points are READY."
                                if readiness_status == "shadow_partial_ready"
                                else "Live Formula V4 has no READY samples in the requested timestamps."
                            ),
                            "source": "collector_v4_incremental_checkpoint",
                            "historical_context_source": artifact_fingerprint,
                            "historical_context_artifact": artifact_path,
                            "historical_context_rows": len(v4_rows),
                            "collector_v4_rows": len(v4_rows),
                            "collector_v4_source_audit": source_audit,
                            "frozen_reference_points": frozen_points,
                            "frozen_reference_meta": frozen_meta,
                            "matched_rows": matched_count,
                            "formula_v3": {
                                "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
                                "algorithm_version": 4,
                                "diagnostics": diagnostics,
                            },
                            "points": points,
                        }
                        continue

                # First run, cache/schema migration or any non-append source
                # mutation: recompute from the authoritative full causal history.
                frame, active_baseline_meta = _attach_active_core_baseline(
                    frame,
                    series_id,
                    core_baseline_store,
                    use_core_baseline=not is_shad_rubika_formula,
                    allow_unactivated_candidate=not is_shad_rubika_formula,
                )
                # The current live view needs complete empirical bands for its
                # visible points and the preceding fallback-calibration window.
                # Older quantile outputs do not advance Base/Level or future
                # calibration errors, so defer their expensive sorting. Offline
                # Baseline Studio builds omit this optimization and remain full.
                latest_requested_ms = max(timestamps)
                calibration_output_start_ms = None
                if latest_requested_ms >= int(time.time() * 1000) - 60 * 60 * 1000:
                    fallback_days = max(
                        1.0,
                        float(formula_cfg.get("calibration_fallback_days", 14)),
                    )
                    calibration_output_start_ms = (
                        min(_slot(timestamp) for timestamp in timestamps)
                        - int(fallback_days * _DAY_MS)
                        - _GRID_MS
                    )
                model, metadata = build_formula_v3_walk_forward(
                    frame,
                    config=formula_cfg,
                    calibration_output_start_ms=calibration_output_start_ms,
                )
                diagnostics = dict(metadata.get("diagnostics") or {})
                diagnostics["active_core_baseline"] = active_baseline_meta
                diagnostics["active_core_baseline_store"] = core_baseline_store_meta
                diagnostics.update({
                    "series_id": metadata.get("series_id") or series_id,
                    "algorithm_revision": metadata.get("algorithm_revision"),
                    "algorithm_version": metadata.get("algorithm_version"),
                    "artifact_schema_version": metadata.get("artifact_schema_version"),
                    "series_override_applied": metadata.get("series_override_applied") is True,
                    "effective_level_parameters": metadata.get("effective_level_parameters") or diagnostics.get("effective_level_parameters") or {},
                })
                diagnostics.update({
                    "cache_hit": False,
                    "checkpoint_hit": False,
                    "calculation_mode": "full_rebuild",
                    "checkpoint_rebuild_reason": (
                        "no_compatible_checkpoint" if checkpoint_result is None
                        else "source_history_changed_or_non_append"
                    ),
                    "incremental_append_batch_size": _INCREMENTAL_APPEND_BATCH_SIZE,
                    "history_context_days": int(round(_HISTORY_MS / _DAY_MS)),
                    "history_context_start_ms": lower_ms,
                    "history_context_end_ms": upper_ms,
                    "historical_context_rows": len(v4_rows),
                    "collector_v4_rows": len(v4_rows),
                    "model_input_rows": len(frame),
                    "history_source": "collector_v4_hot_cold_sqlite",
                    "collector_v4_source_audit": source_audit,
                    "cache_source": "collector_v4_raw_revision" if revision_token is not None else "collector_v4_content_digest",
                    "collector_v4_revision_token": revision_token,
                    "source_data_version_id": source_audit.get("data_version_id"),
                    "formula_config_sha256": formula_config_sha256,
                    "algorithm_version": _FORMULA_ALGORITHM_VERSION,
                    "algorithm_revision": _FORMULA_ALGORITHM_REVISION,
                    "artifact_schema_version": _FORMULA_ARTIFACT_SCHEMA_VERSION,
                })
                # Same-slot previous-week value is a causal seasonal-naive
                # benchmark. It is included only when that exact past slot exists.
                raw_value_by_slot = {
                    int(timestamp): float(value)
                    for timestamp, value in zip(
                        pd.to_numeric(frame["baseline_slot_timestamp_ms"], errors="coerce"),
                        pd.to_numeric(frame["value"], errors="coerce"),
                    )
                    if pd.notna(timestamp) and pd.notna(value)
                    and math.isfinite(float(timestamp)) and math.isfinite(float(value))
                }
                model["benchmark_last_week"] = [
                    raw_value_by_slot.get(int(slot_timestamp) - _WEEK_MS)
                    for slot_timestamp in model["timestamp_ms"]
                ]
                # The full model frame is required for the durable checkpoint,
                # but the HTTP response needs only the requested visible slots.
                # Converting every historical row with iterrows() created tens of
                # thousands of pandas Series objects on every first build even
                # when the dashboard requested only 180 points. Select the small
                # display tail first, then convert only those rows to dictionaries.
                requested_slots = {_slot(timestamp) for timestamp in timestamps}
                visible_model = model.loc[
                    model["timestamp_ms"].isin(requested_slots)
                ]
                by_timestamp: dict[int, dict[str, Any]] = {}
                for row in visible_model.to_dict(orient="records"):
                    slot_timestamp = int(row["timestamp_ms"])
                    point = _safe_point(row)
                    point["benchmark_last_week"] = row.get("benchmark_last_week")
                    by_timestamp[slot_timestamp] = point
                # The UI's timestamps are the source timestamps. Match them to
                # their canonical two-minute slot, preserving exact source time
                # in the response so the live line can be joined without drift.
                points: list[dict[str, Any]] = []
                for timestamp in timestamps:
                    slot = _slot(timestamp)
                    point = by_timestamp.get(slot)
                    if point is None:
                        continue
                    point = dict(point)
                    point["timestamp_ms"] = timestamp
                    point["baseline_slot_timestamp_ms"] = slot
                    points.append(point)
                ready_count = sum(
                    1 for point in points
                    if str(point.get("status") or "").upper() == "READY"
                )
                requested_count = len(timestamps)
                matched_count = len(points)
                diagnostics.update({
                    "ready_points": ready_count,
                    "matched_points": matched_count,
                    "requested_points": requested_count,
                    "matched_coverage_ratio": round(matched_count / requested_count, 6) if requested_count else 0.0,
                    "ready_coverage_ratio": round(ready_count / requested_count, 6) if requested_count else 0.0,
                    "ready_coverage_of_matched_ratio": round(ready_count / matched_count, 6) if matched_count else 0.0,
                })
                _apply_feed_freshness(
                    points, diagnostics, project_root, series_id,
                    int(diagnostics.get("latest_input_timestamp_ms") or 0),
                )
                if points:
                    # The checkpoint includes the causal intermediate state
                    # required to advance the next point after a process restart.
                    # It is independent of the display cache tail.
                    checkpoint_revision = revision_token or bus_fingerprint
                    _write_checkpoint(
                        cache_path, series_id, config_signature,
                        checkpoint_revision, model, diagnostics,
                    )
                    _write_cached(
                        cache_path, series_id, fingerprint,
                        _checkpoint_cache_tail(model), diagnostics,
                    )
                readiness_status = _shadow_readiness_status(
                    ready_count, matched_count, requested_count
                )
                results[series_id] = {
                    "status": readiness_status,
                    "reason": (
                        None if readiness_status == "shadow_ready"
                        else f"Live Formula v3 is partially READY: {ready_count:,}/{requested_count:,} requested points are READY."
                        if readiness_status == "shadow_partial_ready"
                        else "Matched live timestamps exist, but Formula V4 has no READY samples yet."
                        if matched_count else "No requested live timestamps have a valid canonical slot."
                    ),
                    "source": "collector_v4_sqlite_recomputed",
                    "historical_context_source": artifact_fingerprint,
                    "historical_context_artifact": artifact_path,
                    "historical_context_rows": len(v4_rows),
                    "collector_v4_rows": len(v4_rows),
                    "collector_v4_source_audit": source_audit,
                    "frozen_reference_points": frozen_points,
                    "frozen_reference_meta": frozen_meta,
                    "matched_rows": len(points),
                    "formula_v3": {
                        "diagnostics": diagnostics,
                        "algorithm": metadata.get("algorithm"),
                        "algorithm_version": metadata.get("algorithm_version"),
                    },
                    "points": points,
                }
            except Exception as exc:
                results[series_id] = {
                    "status": "live_shadow_error",
                    "source": "collector_v4_sqlite_error",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "frozen_reference_points": frozen_points,
                    "frozen_reference_meta": frozen_meta,
                    "points": [],
                }
    for result in results.values():
        if isinstance(result, dict):
            result["paired_live_build_lock"] = "acquired"
            result["paired_live_build_lock_wait_seconds"] = round(
                paired_live_lock_wait_seconds, 3
            )
        formula_result = result.get("formula_v3") if isinstance(result, dict) else None
        diagnostics = formula_result.get("diagnostics") if isinstance(formula_result, dict) else None
        if isinstance(diagnostics, dict):
            diagnostics["paired_live_build_lock"] = "acquired"
            diagnostics["paired_live_build_lock_wait_seconds"] = round(
                paired_live_lock_wait_seconds, 3
            )
    return results

def build_live_formula_v3_shadow(
    requested: dict[str, list[int]],
    project_root: Path,
    *,
    candidate_artifacts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Formula V4 entrypoint with fail-open, research-grade telemetry."""
    started_monotonic = time.perf_counter()
    try:
        results = _build_live_formula_v3_shadow_impl(
            requested,
            project_root,
            candidate_artifacts=candidate_artifacts,
        )
    except Exception as build_exc:
        try:
            from core.model_analysis_telemetry import get_model_analysis_telemetry
            get_model_analysis_telemetry(project_root).record_event(
                "model_build_exception",
                requested_series=sorted(str(key) for key in requested),
                exception_type=type(build_exc).__name__,
                exception=str(build_exc)[:1500],
            )
        except Exception:
            pass
        raise
    execution_seconds = time.perf_counter() - started_monotonic
    paired_ids = {"SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"}

    # The two single-series workers already write their own model/source records.
    # The parent records paired alignment and cross-series dependence only.
    if len(requested) == 2 and set(requested) == paired_ids:
        try:
            from core.model_analysis_telemetry import get_model_analysis_telemetry
            telemetry = get_model_analysis_telemetry(project_root)
            pair_summary = {}
            latest_by_series = {}
            for sid, result in results.items():
                points = result.get("points") if isinstance(result, dict) else []
                points = points if isinstance(points, list) else []
                latest = max(
                    (point for point in points if isinstance(point, dict)),
                    key=lambda point: int(point.get("timestamp_ms") or 0),
                    default={},
                )
                latest_by_series[sid] = int(latest.get("timestamp_ms") or 0)
                diagnostics = (
                    result.get("formula_v3", {}).get("diagnostics")
                    if isinstance(result, dict) and isinstance(result.get("formula_v3"), dict)
                    else {}
                )
                pair_summary[sid] = {
                    "status": result.get("status") if isinstance(result, dict) else "missing",
                    "source": result.get("source") if isinstance(result, dict) else None,
                    "latest_point_timestamp_ms": latest_by_series[sid],
                    "ready_points": diagnostics.get("ready_points") if isinstance(diagnostics, dict) else None,
                    "matched_points": diagnostics.get("matched_points") if isinstance(diagnostics, dict) else None,
                    "source_data_version_id": diagnostics.get("source_data_version_id") if isinstance(diagnostics, dict) else None,
                }
            valid_latest = [value for value in latest_by_series.values() if value > 0]
            telemetry.record_event(
                "paired_model_build",
                series=pair_summary,
                latest_timestamp_skew_ms=(max(valid_latest) - min(valid_latest)) if len(valid_latest) == 2 else None,
                execution_seconds=round(execution_seconds, 3),
                requested_timestamp_counts={sid: len(values) for sid, values in requested.items()},
            )
            if telemetry.should_capture_cross_series_profile():
                registry = load_v4_registry(project_root)
                diagnostics_ends = []
                for result in results.values():
                    diag = result.get("formula_v3", {}).get("diagnostics") if isinstance(result, dict) else {}
                    if isinstance(diag, dict) and diag.get("history_context_end_ms"):
                        diagnostics_ends.append(int(diag["history_context_end_ms"]))
                upper_ms = max(diagnostics_ends) if diagnostics_ends else int(time.time() * 1000)
                lower_ms = upper_ms - 7 * _DAY_MS
                rows_by_series = {}
                audits = {}
                for sid in sorted(paired_ids):
                    graph = registry.get(sid)
                    if not isinstance(graph, dict):
                        continue
                    rows, audit = read_graph_points(
                        graph, project_root=Path(project_root),
                        lower_ms=lower_ms, upper_ms=upper_ms,
                    )
                    rows_by_series[sid] = rows
                    audits[sid] = {
                        "data_version_id": audit.get("data_version_id"),
                        "rows_sha256": audit.get("rows_sha256"),
                        "rows_included": audit.get("rows_included"),
                        "slot_coverage_ratio": audit.get("slot_coverage_ratio"),
                    }
                telemetry.record_cross_series_profile(rows_by_series)
                telemetry.record_event(
                    "paired_source_audit",
                    window_start_ms=lower_ms,
                    window_end_ms=upper_ms,
                    source_audits=audits,
                )
        except Exception as telemetry_exc:
            try:
                from core.model_analysis_telemetry import get_model_analysis_telemetry
                get_model_analysis_telemetry(project_root).record_event(
                    "paired_telemetry_capture_error",
                    error_type=type(telemetry_exc).__name__,
                    error=str(telemetry_exc)[:1000],
                )
            except Exception:
                pass
        return results

    try:
        from core.model_analysis_telemetry import get_model_analysis_telemetry

        telemetry = get_model_analysis_telemetry(project_root)
        baseline_cfg = _read_json(Path(project_root) / "config" / "baseline.json")
        formula_cfg = ((baseline_cfg.get("algorithm") or {}).get("formula_v3") or {})
        formula_sha = formula_v4_model_config_sha256(formula_cfg) if isinstance(formula_cfg, dict) else None
        if isinstance(formula_cfg, dict) and formula_sha:
            for series_id in results:
                telemetry.record_config(str(series_id), formula_cfg, formula_sha)

        registry = None
        for series_id, result in results.items():
            if not isinstance(result, dict):
                continue
            sid = str(series_id)
            diagnostics = (
                result.get("formula_v3", {}).get("diagnostics")
                if isinstance(result.get("formula_v3"), dict) else {}
            )
            diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
            requested_values = [
                int(value) for value in (requested.get(series_id) or [])
                if int(value) > 0
            ]
            source_rows: list[dict[str, Any]] = []
            source_audit: dict[str, Any] = {}
            raw_rows: list[dict[str, Any]] = []
            raw_audit: dict[str, Any] = {}
            source_observations: dict[int, dict[str, Any]] = {}

            try:
                if result.get("status") not in {"live_shadow_error", "error", "failed"} and requested_values:
                    if registry is None:
                        registry = load_v4_registry(project_root)
                    graph = registry.get(sid)
                    if isinstance(graph, dict):
                        upper_ms = int(
                            diagnostics.get("history_context_end_ms")
                            or (max(_slot(value) for value in requested_values) + _GRID_MS // 2)
                        )
                        lower_ms = int(
                            diagnostics.get("history_context_start_ms")
                            or (upper_ms - _HISTORY_MS)
                        )
                        needs_history = telemetry.needs_history_snapshot(sid)
                        needs_raw_history = telemetry.needs_raw_history_snapshot(sid)
                        needs_full_profile = telemetry.needs_full_research_profile(sid)
                        full_audit_due = telemetry.should_capture_full_source_audit(sid)

                        if needs_history or needs_raw_history or needs_full_profile or full_audit_due:
                            source_rows, source_audit = read_graph_points(
                                graph, project_root=Path(project_root),
                                lower_ms=lower_ms, upper_ms=upper_ms,
                            )
                            if needs_history:
                                telemetry.record_history_snapshot(
                                    sid, source_rows, source_audit,
                                    lower_ms=lower_ms, upper_ms=upper_ms,
                                    formula_config_sha256=formula_sha,
                                )
                            if needs_full_profile and not needs_history:
                                telemetry.record_full_research_profile(
                                    sid, source_rows, source_audit,
                                    lower_ms=lower_ms, upper_ms=upper_ms,
                                )
                            if full_audit_due and not needs_history:
                                telemetry.record_full_source_audit(
                                    sid, source_rows, source_audit,
                                    lower_ms=lower_ms, upper_ms=upper_ms,
                                )

                            if needs_raw_history or full_audit_due:
                                raw_rows, raw_audit = read_graph_raw_points_for_analysis(
                                    graph, project_root=Path(project_root),
                                    lower_ms=lower_ms, upper_ms=upper_ms,
                                )
                                if needs_raw_history:
                                    telemetry.record_raw_history_snapshot(
                                        sid, raw_rows, raw_audit,
                                        lower_ms=lower_ms, upper_ms=upper_ms,
                                    )
                                elif full_audit_due:
                                    telemetry.record_raw_source_audit(
                                        sid, raw_rows, raw_audit,
                                        lower_ms=lower_ms, upper_ms=upper_ms,
                                    )
                        elif telemetry.should_capture_source_delta(sid):
                            delta_lower = max(lower_ms, upper_ms - 7 * _DAY_MS)
                            source_rows, source_audit = read_graph_points(
                                graph, project_root=Path(project_root),
                                lower_ms=delta_lower, upper_ms=upper_ms,
                            )
                            telemetry.record_source_delta(sid, source_rows, source_audit)
                            raw_rows, raw_audit = read_graph_raw_points_for_analysis(
                                graph, project_root=Path(project_root),
                                lower_ms=delta_lower, upper_ms=upper_ms,
                            )
                            telemetry.record_raw_source_delta(sid, raw_rows, raw_audit)
                            if telemetry.should_capture_recent_profile(sid):
                                telemetry.record_source_research_profile(
                                    sid, source_rows, source_audit
                                )
                        else:
                            # Keep exact observed values beside model points even
                            # between scheduled source-delta captures.
                            visible_lower = min(_slot(value) for value in requested_values) - _GRID_MS
                            visible_upper = max(_slot(value) for value in requested_values) + _GRID_MS
                            source_rows, source_audit = read_graph_points(
                                graph, project_root=Path(project_root),
                                lower_ms=visible_lower, upper_ms=visible_upper,
                            )

                        source_observations = {}
                        for row in source_rows:
                            if not isinstance(row, dict):
                                continue
                            source_ts = int(row.get("timestamp_ms") or 0)
                            slot_ts = int(row.get("baseline_slot_timestamp_ms") or _slot(source_ts))
                            if source_ts > 0:
                                source_observations[source_ts] = row
                            if slot_ts > 0:
                                source_observations[slot_ts] = row

            except Exception as source_capture_exc:
                telemetry.record_event(
                    "source_observation_capture_error",
                    series_id=sid,
                    error_type=type(source_capture_exc).__name__,
                    error=str(source_capture_exc)[:1200],
                )

            telemetry.record_model_result(
                sid, result,
                requested_timestamps=requested.get(series_id) or [],
                formula_config_sha256=formula_sha,
                execution_seconds=execution_seconds,
                source_observations=source_observations,
            )
    except Exception as telemetry_exc:
        # Keep the telemetry path fail-open; it must never change model outputs.
        try:
            from core.model_analysis_telemetry import get_model_analysis_telemetry
            get_model_analysis_telemetry(project_root).record_event(
                "telemetry_capture_error",
                error_type=type(telemetry_exc).__name__,
                error=str(telemetry_exc)[:1500],
            )
        except Exception:
            pass
    return results

