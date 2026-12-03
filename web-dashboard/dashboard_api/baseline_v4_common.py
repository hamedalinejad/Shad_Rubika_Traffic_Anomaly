"""Shared cadence-neutral aggregation primitives for Formula V4 Builder and Replay."""
from __future__ import annotations

import statistics
from decimal import Decimal, InvalidOperation


def decimal_offset_number(value, origin="0") -> float:
    """Subtract an exact decimal origin before converting to binary64."""
    try:
        value_decimal = Decimal(str(value).strip())
        origin_decimal = Decimal(str(origin).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Telemetry value or numeric origin is not a valid decimal.") from exc
    if not value_decimal.is_finite() or not origin_decimal.is_finite():
        raise ValueError("Telemetry value and numeric origin must be finite decimals.")
    result = float(value_decimal - origin_decimal)
    if result != result or abs(result) == float("inf"):
        raise ValueError("Centered telemetry value exceeds finite float range.")
    return result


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
