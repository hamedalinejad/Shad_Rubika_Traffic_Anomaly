"""Shared Baseline Manifest / readiness contract (PHASE B)."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

DEFAULT_MIN_SAMPLES_READY = 3
BASELINE_SCHEMA_VERSION = 2
SUPPORTED_BASELINE_SCHEMA_VERSIONS = frozenset({1, 2})
GRID_CONTRACT_VERSION = "2min_phase_iran_v1"


def minimum_ready_samples_from_config(config: dict[str, Any]) -> int:
    if not isinstance(config, dict):
        raise ValueError("baseline configuration must be a JSON object")
    raw = config.get("min_samples_ready", DEFAULT_MIN_SAMPLES_READY)
    if (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or not math.isfinite(float(raw))
        or not float(raw).is_integer()
        or int(raw) < 1
    ):
        raise ValueError("baseline.min_samples_ready must be a positive integer")
    return int(raw)


def build_manifest_identity(
    *,
    baseline_id: str,
    series_id: str,
    builder_version: str = "baseline_builder_v1",
    query_identity: str = "",
    query_hash: str = "",
    window_start: str | None = None,
    window_end: str | None = None,
    timezone_name: str = "Asia/Tehran",
    min_samples_ready: int = DEFAULT_MIN_SAMPLES_READY,
    pipeline_mode: str = "manual",
) -> dict[str, Any]:
    return {
        "baseline_id": str(baseline_id),
        "series_id": str(series_id),
        "builder_version": str(builder_version),
        "schema_version": int(BASELINE_SCHEMA_VERSION),
        "grid_contract_version": GRID_CONTRACT_VERSION,
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "query_identity": str(query_identity or ""),
        "query_hash": str(query_hash or ""),
        "input_range": {"window_start": window_start, "window_end": window_end},
        "timezone": timezone_name,
        "min_samples_ready": int(min_samples_ready),
        "pipeline_mode": str(pipeline_mode),
    }


def build_manifest_quality(
    *,
    ready_slots: int,
    total_slots: int,
    rows_in_window: int,
    rows_excluded_interpolated: int = 0,
    rows_excluded_conflict: int = 0,
    artifact_parquet: str = "",
    artifact_sha256: str = "",
) -> dict[str, Any]:
    return {
        "ready_slots": int(ready_slots),
        "total_slots": int(total_slots),
        "ready_ratio": (float(ready_slots) / float(total_slots)) if total_slots else 0.0,
        "rows_in_window": int(rows_in_window),
        "rows_excluded_interpolated": int(rows_excluded_interpolated),
        "rows_excluded_conflict": int(rows_excluded_conflict),
        "artifact": {"parquet": str(artifact_parquet or ""), "sha256": str(artifact_sha256 or "")},
    }
