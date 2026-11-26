"""
Load production configuration from config/*.json.

Baseline settings come only from config/baseline.json.
Legacy detection.json retired; Core uses config/core.json canonical rules.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from src.utils import CONFIG_DIR, SERIES_ID as DEFAULT_SERIES_ID
from core.baseline_contract import minimum_ready_samples_from_config

_BASELINE_PATH = CONFIG_DIR / "baseline.json"
_DETECTION_PATH = None  # config/detection.json retired from product path


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Config not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_baseline_config() -> dict[str, Any]:
    config = _load_json(_BASELINE_PATH)
    if not isinstance(config, dict):
        raise ValueError("baseline.json must contain a JSON object")
    window = config.get("window")
    if not isinstance(window, dict):
        raise ValueError("baseline.window must be an object")
    min_days = window.get("min_days", 7)
    default_days = window.get("default_days", 60)
    if isinstance(min_days, bool) or not isinstance(min_days, int) or min_days < 1:
        raise ValueError("baseline.window.min_days must be a positive integer")
    if default_days is not None and (
        isinstance(default_days, bool)
        or not isinstance(default_days, int)
        or default_days < min_days
    ):
        raise ValueError("baseline.window.default_days must be null or an integer >= min_days")
    if not isinstance(window.get("allow_full_history", True), bool):
        raise ValueError("baseline.window.allow_full_history must be a boolean")
    minimum_coverage = window.get("minimum_coverage_ratio", 0.95)
    if (
        isinstance(minimum_coverage, bool)
        or not isinstance(minimum_coverage, (int, float))
        or not math.isfinite(float(minimum_coverage))
        or not 0 < float(minimum_coverage) <= 1
    ):
        raise ValueError("baseline.window.minimum_coverage_ratio must be a number in (0, 1].")
    group_key = config.get("group_key", ["series_id", "weekday_index", "slot_index"])
    if group_key != ["series_id", "weekday_index", "slot_index"]:
        raise ValueError("baseline.group_key must be [series_id, weekday_index, slot_index]")
    value_policy = config.get("value_policy", {})
    if not isinstance(value_policy, dict):
        raise ValueError("baseline.value_policy must be an object")
    if "round_to_integer" in value_policy and not isinstance(value_policy["round_to_integer"], bool):
        raise ValueError("baseline.value_policy.round_to_integer must be a boolean")
    percentile_method = value_policy.get("percentile_method", "linear")
    if not isinstance(percentile_method, str) or percentile_method not in {"linear", "lower", "higher", "midpoint", "nearest", "weighted_empirical"}:
        raise ValueError("baseline.value_policy.percentile_method is not supported")
    output = config.get("output", {})
    if not isinstance(output, dict):
        raise ValueError("baseline.output must be an object")
    for key in ("parquet", "csv", "report"):
        if key in output and (not isinstance(output[key], str) or not output[key].strip()):
            raise ValueError(f"baseline.output.{key} must be a non-empty path")
    minimum_ready_samples_from_config(config)
    return config


_bl = load_baseline_config()

# --- Baseline (from config/baseline.json only) ---
SERIES_ID: str = str(_bl.get("series_id") or DEFAULT_SERIES_ID)
DEFAULT_WINDOW_DAYS: int | None = _bl.get("window", {}).get("default_days", 60)
MIN_WINDOW_DAYS: int = int(_bl.get("window", {}).get("min_days", 7))
ALLOW_FULL_HISTORY: bool = bool(_bl.get("window", {}).get("allow_full_history", True))
MIN_SAMPLES_READY: int = minimum_ready_samples_from_config(_bl)
GROUP_COLS: list[str] = list(_bl.get("group_key") or [
    "series_id", "weekday_index", "slot_index"
])
BASELINE_COLUMNS: list[str] = list(
    _bl.get("columns", {}).get("order")
    or [
        "series_id", "weekday_index", "slot_index",
        "count", "median", "mad", "mean", "std",
        "p10", "p25", "p75", "p90", "iqr", "min", "max", "status",
    ]
)
BASELINE_OUTPUT = _bl.get("output") or {}
ROUND_STATS_TO_INT: bool = bool(
    _bl.get("value_policy", {}).get("round_to_integer", False)
)
PERCENTILE_METHOD: str = str(
    _bl.get("value_policy", {}).get("percentile_method", "linear")
)

# Legacy local thresholds kept only for historical baseline tools (not Core path).
THRESH_HIGH_PCT: float = 15.0
THRESH_LOW_PCT: float = -20.0
THRESH_ROBUST_Z: float = 2.5
MAD_SCALE: float = 1.4826
NEIGHBOR_RADIUS: int = 3
MIN_NEIGHBOR_FLAGS: int = 1
