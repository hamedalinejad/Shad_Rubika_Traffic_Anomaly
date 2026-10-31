"""Shared configuration contract for baseline sample readiness.

Both the historical Baseline Builder and the production Core loader use this
function so a READY label cannot mean different things on either side.
"""

from __future__ import annotations

import math
from typing import Any

DEFAULT_MIN_SAMPLES_READY = 7


def minimum_ready_samples_from_config(config: dict[str, Any]) -> int:
    """Read and validate config/baseline.json's min_samples_ready field."""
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
