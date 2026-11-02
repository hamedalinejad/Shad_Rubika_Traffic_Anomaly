"""
Load production configuration from config/*.json.

Baseline settings come only from config/baseline.json.
Legacy detection.json retired; Core uses config/core.json canonical rules.
"""

from __future__ import annotations

import json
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
    return _load_json(_BASELINE_PATH)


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
    _bl.get("value_policy", {}).get("round_to_integer", True)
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
