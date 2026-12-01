"""Shared cadence-neutral aggregation primitives for Formula V4 Builder and Replay."""
from __future__ import annotations

import statistics


def median_per_key(values_by_key):
    """Collapse all observations for each key to one finite numeric median."""
    result = {}
    for key, values in values_by_key.items():
        finite = []
        for value in values:
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if number == number and abs(number) != float("inf"):
                finite.append(number)
        if finite:
            result[key] = float(statistics.median(finite))
    return result
