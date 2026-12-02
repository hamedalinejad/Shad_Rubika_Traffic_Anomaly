"""Experimental, isolated Formula V4 forecast and detector diagnostics.

These outputs are review-only. They never feed the production Core/Alarm path,
never update model state, and are explicitly marked uncalibrated until an
independent event-budget/holdout validation has been completed.
"""
from __future__ import annotations

import math
import random
from collections import deque


def _finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _weighted_median(values):
    pairs = [
        (float(value), float(weight))
        for value, weight in values
        if _finite(value) is not None and _finite(weight) is not None and float(weight) > 0
    ]
    if not pairs:
        return None
    pairs.sort(key=lambda item: item[0])
    total = sum(weight for _value, weight in pairs)
    threshold = total / 2.0
    cumulative = 0.0
    for value, weight in pairs:
        cumulative += weight
        if cumulative >= threshold:
            return value
    return pairs[-1][0]


def _rolling_slope(samples, *, grid_ms):
    if len(samples) < 3:
        return None
    origin = samples[0][0]
    xs = [(timestamp - origin) / grid_ms for timestamp, _value in samples]
    ys = [value for _timestamp, value in samples]
    x_mean = sum(xs) / len(xs)
    y_mean = sum(ys) / len(ys)
    denominator = sum((value - x_mean) ** 2 for value in xs)
    if denominator <= 0:
        return None
    return sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys)) / denominator


def annotate_experimental_layers(points, *, grid_ms=120_000):
    """Add causal D1-D5 review markers and persistence/reversion forecasts.

    Every detector reads only the current and prior point. Thresholds are
    deliberately review defaults, not operational alert limits. Forecasts are
    emitted as future-dated candidates and are not scored against future data
    in this function.
    """
    history = deque(maxlen=15)
    z_history = deque(maxlen=5)
    cusum_pos = 0.0
    cusum_neg = 0.0
    previous_timestamp = None
    output = []

    for source in points:
        point = dict(source)
        timestamp = int(point.get("source_timestamp_ms", point.get("timestamp_ms", 0)) or 0)
        actual = _finite(point.get("actual_raw"))
        expected = _finite(point.get("near_expected"))
        z_near = _finite(point.get("near_z"))
        z_middle = _finite(point.get("middle_z"))
        z_reference = _finite(point.get("reference_z"))
        valid = actual is not None and expected is not None and timestamp > 0
        if (not valid) or (
            previous_timestamp is not None and timestamp - previous_timestamp > 3 * grid_ms
        ):
            history.clear()
            z_history.clear()
            cusum_pos = 0.0
            cusum_neg = 0.0
        previous_timestamp = timestamp if timestamp > 0 else previous_timestamp

        detectors = []
        # Persistence and CUSUM are defined over consecutive calibrated
        # observations. A valid raw point without a usable Z-score breaks that
        # sequence; never bridge a calibration gap and manufacture an event.
        if valid and z_near is None:
            z_history.clear()
            cusum_pos = 0.0
            cusum_neg = 0.0
        if valid and z_near is not None:
            effect = abs(actual - expected) / max(abs(expected), 1e-9)
            if abs(z_near) >= 3.0 and effect >= 0.01:
                detectors.append({"id": "D1", "severity": "warning", "reason": "NEAR_Z3_AND_1PCT_EFFECT"})
            z_history.append(z_near)
            if len(z_history) >= 3:
                last_three = list(z_history)[-3:]
                if all(abs(value) >= 2.0 for value in last_three) and sum(1 if value > 0 else -1 for value in last_three) in (-3, 3):
                    detectors.append({"id": "D2", "severity": "warning", "reason": "THREE_CONSECUTIVE_SAME_DIRECTION_Z2"})
            cusum_pos = max(0.0, cusum_pos + z_near - 0.5)
            cusum_neg = min(0.0, cusum_neg + z_near + 0.5)
            if cusum_pos >= 5.0:
                detectors.append({"id": "D3", "severity": "critical", "reason": "POSITIVE_CUSUM_5"})
                cusum_pos = 0.0
            elif cusum_neg <= -5.0:
                detectors.append({"id": "D3", "severity": "critical", "reason": "NEGATIVE_CUSUM_5"})
                cusum_neg = 0.0
            if z_middle is not None and z_reference is not None:
                if (
                    abs(z_near) >= 2.0 and abs(z_middle) >= 2.0 and abs(z_reference) >= 2.0
                    and z_near * z_middle > 0 and z_near * z_reference > 0
                ):
                    detectors.append({"id": "D4", "severity": "warning", "reason": "THREE_SCALE_SAME_DIRECTION_CONSENSUS"})
            residual = actual - expected
            history.append((timestamp, residual))
            recent = [sample for sample in history if timestamp - sample[0] <= 10 * 60 * 1000][-5:]
            slope = _rolling_slope(recent, grid_ms=grid_ms)
            sigma = _finite(point.get("near_sigma"))
            enough_slope_window = len(recent) >= 3 and recent[-1][0] - recent[0][0] >= 4 * grid_ms
            if slope is not None and sigma is not None and sigma > 0 and enough_slope_window:
                if abs(slope) * 4.0 >= 0.5 * sigma:
                    detectors.append({"id": "D5", "severity": "experimental", "reason": "RAMP_SLOPE_REVIEW"})

        point["detectors"] = detectors
        point["detector_status"] = "EXPERIMENTAL_UNCALIBRATED"
        point["detector_event"] = bool(detectors)
        point["detector_reason_codes"] = [item["reason"] for item in detectors]

        # Short-lead candidates compete with simple persistence. The
        # reversion estimate is intentionally conservative and review-only.
        if valid:
            residual = actual - expected
            for lead in (1, 3, 5):
                lead_seconds = lead * grid_ms / 1000.0
                reversion = expected + residual * math.exp(-lead_seconds / (30.0 * 60.0))
                point[f"forecast_persistence_{lead}"] = actual
                point[f"forecast_reversion_{lead}"] = reversion
                point[f"forecast_timestamp_{lead}"] = timestamp + lead * grid_ms
        else:
            for lead in (1, 3, 5):
                point[f"forecast_persistence_{lead}"] = None
                point[f"forecast_reversion_{lead}"] = None
                point[f"forecast_timestamp_{lead}"] = None
        point["forecast_status"] = "CANDIDATE_NOT_VALIDATED"
        output.append(point)
    _attach_event_groups(output, grid_ms=grid_ms)
    return output


def _attach_event_groups(points, *, grid_ms):
    """Group contiguous detector markers; gaps longer than 3 grid steps split events."""
    event_id = 0
    previous_ts = None
    previous_active = False
    for point in points:
        timestamp = int(point.get("source_timestamp_ms", point.get("timestamp_ms", 0)) or 0)
        active = bool(point.get("detector_event"))
        if active and (not previous_active or previous_ts is None or timestamp - previous_ts > 3 * grid_ms):
            event_id += 1
        point["detector_event_id"] = event_id if active else None
        previous_active = active
        previous_ts = timestamp


def inject_scenario(points, *, kind, magnitude_pct, duration, start_index, seed=1):
    """Return a deterministic derived copy; the source list and records are untouched."""
    if kind not in {"step", "ramp", "spike", "oscillation", "recovery"}:
        raise ValueError("Unsupported injection kind.")
    if not isinstance(duration, int) or duration < 1:
        raise ValueError("duration must be a positive integer.")
    if not isinstance(start_index, int) or start_index < 0 or start_index >= len(points):
        raise ValueError("start_index is outside the source series.")
    magnitude = float(magnitude_pct) / 100.0
    if not math.isfinite(magnitude):
        raise ValueError("magnitude_pct must be finite.")
    rng = random.Random(seed)
    result = [dict(point) for point in points]
    end = min(len(result), start_index + duration)
    anchor = _finite(result[start_index].get("actual_raw"))
    if anchor is None:
        raise ValueError("Injection anchor has no finite actual_raw value.")
    for index in range(start_index, end):
        progress = (index - start_index + 1) / max(1, duration)
        if kind == "step":
            factor = 1.0 + magnitude
        elif kind == "ramp":
            factor = 1.0 + magnitude * progress
        elif kind == "spike":
            factor = 1.0 + magnitude
        elif kind == "oscillation":
            factor = 1.0 + magnitude * math.sin(2.0 * math.pi * (index - start_index + 1) / max(2, duration))
        else:
            factor = 1.0 + magnitude * (1.0 - progress)
        value = _finite(result[index].get("actual_raw"))
        if value is not None:
            injected_value = value * factor
            result[index]["actual_raw"] = injected_value
            expected = _finite(result[index].get("near_expected"))
            bias = _finite(result[index].get("near_bias"))
            sigma = _finite(result[index].get("near_sigma"))
            if expected is not None and sigma is not None and sigma > 0:
                result[index]["near_z"] = (
                    injected_value - expected - (bias or 0.0)
                ) / sigma
            result[index]["injection"] = {
                "kind": kind, "magnitude_pct": float(magnitude_pct),
                "duration": duration, "seed": int(seed),
                "start_index": start_index,
            }
    # Seed is consumed intentionally so the deterministic contract remains
    # extensible for future noise injections without changing the API.
    rng.random()
    return result


class CausalReferenceVariants:
    """Experimental Reference-8h and EWMA references fed with completed 2m medians.

    Both variants use a one-hour maturity delay. Reference-8h uses the
    [t-9h,t-1h] window; EWMA uses a four-hour time constant. Neither writes to
    the base Reference state.
    """
    def __init__(self, *, half_life_ms=4 * 60 * 60 * 1000, tau_ms=4 * 60 * 60 * 1000):
        self.pending = deque()
        self.mature = deque()
        self.half_life_ms = int(half_life_ms)
        self.tau_ms = int(tau_ms)
        self.ewma = None
        self.ewma_timestamp_ms = None

    def clear(self):
        self.pending.clear()
        self.mature.clear()
        self.ewma = None
        self.ewma_timestamp_ms = None

    def add_bucket(self, timestamp_ms, residual):
        value = _finite(residual)
        if value is not None:
            self.pending.append((int(timestamp_ms), value))

    def expected(self, timestamp_ms):
        timestamp_ms = int(timestamp_ms)
        maturity_cutoff = timestamp_ms - 60 * 60 * 1000
        while self.pending and self.pending[0][0] <= maturity_cutoff:
            item = self.pending.popleft()
            self.mature.append(item)
            sample_ts, sample_value = item
            if self.ewma is None:
                self.ewma = sample_value
                self.ewma_timestamp_ms = sample_ts
            elif sample_ts > int(self.ewma_timestamp_ms):
                # Historical seed rows can be supplied out of timestamp order.
                # Never move the EWMA clock backwards or let an older sample
                # make a current reference appear stale.
                elapsed = sample_ts - int(self.ewma_timestamp_ms)
                alpha = 1.0 - math.exp(-elapsed / max(1, self.tau_ms))
                self.ewma += alpha * (sample_value - self.ewma)
                self.ewma_timestamp_ms = sample_ts

        oldest = timestamp_ms - 9 * 60 * 60 * 1000
        while self.mature and self.mature[0][0] < oldest:
            self.mature.popleft()
        reference_values = []
        for sample_ts, sample_value in self.mature:
            age = timestamp_ms - sample_ts
            if 60 * 60 * 1000 <= age <= 9 * 60 * 60 * 1000:
                weight = math.exp(-max(0, age - 60 * 60 * 1000) / max(1, self.half_life_ms))
                reference_values.append((sample_value, weight))
        reference8 = _weighted_median(reference_values) if len(reference_values) >= 8 else None
        ewma_is_fresh = (
            self.ewma is not None
            and self.ewma_timestamp_ms is not None
            and timestamp_ms - (self.ewma_timestamp_ms + 60 * 60 * 1000) <= 3 * 120_000
        )
        return {
            "reference8": reference8,
            "reference_ewma": self.ewma if ewma_is_fresh else None,
            "reference8_sample_count": len(reference_values),
            "reference_ewma_sample_count": len(self.mature),
            "reference_ewma_fresh": bool(ewma_is_fresh),
        }


def run_injection_lab(points, scenarios, *, grid_ms=120_000):
    """Run reproducible derived-series injections and return detection metrics.

    Scenarios are dictionaries with kind, magnitude_pct, duration,
    start_index and optional seed. Results are descriptive only; production
    acceptance still requires multiple slots/days and independent holdout.
    """
    baseline = annotate_experimental_layers(points, grid_ms=grid_ms)
    baseline_event_indexes = {
        index for index, point in enumerate(baseline) if point.get("detector_event")
    }
    results = []
    for scenario in scenarios:
        kind = scenario["kind"]
        magnitude = scenario["magnitude_pct"]
        duration = int(scenario["duration"])
        start_index = int(scenario["start_index"])
        seed = int(scenario.get("seed", 1))
        injected = inject_scenario(
            points, kind=kind, magnitude_pct=magnitude, duration=duration,
            start_index=start_index, seed=seed,
        )
        detected_points = annotate_experimental_layers(injected, grid_ms=grid_ms)
        end_index = min(len(points), start_index + duration)
        search_end = min(len(points), end_index + 5)
        new_markers = [
            index for index in range(start_index, search_end)
            if detected_points[index].get("detector_event")
            and index not in baseline_event_indexes
        ]
        first_timestamp = int(points[0].get("timestamp_ms", 0)) if points else 0
        start_timestamp = int(points[start_index].get("timestamp_ms", 0))
        pre_days = max(0.0, (start_timestamp - first_timestamp) / 86_400_000.0)
        false_event_ids = {
            point.get("detector_event_id")
            for index, point in enumerate(baseline[:start_index])
            if point.get("detector_event") and point.get("detector_event_id") is not None
        }
        detected = bool(new_markers)
        results.append({
            "kind": kind,
            "magnitude_pct": float(magnitude),
            "duration": duration,
            "start_index": start_index,
            "seed": seed,
            "detected": detected,
            "detection_delay_samples": new_markers[0] - start_index if detected else None,
            "false_events_before_injection": len(false_event_ids),
            "false_events_per_day_before_injection": (
                len(false_event_ids) / pre_days if pre_days > 0 else None
            ),
            "detector_reasons": (
                detected_points[new_markers[0]].get("detector_reason_codes", [])
                if detected else []
            ),
            "status": "EXPERIMENTAL_UNCALIBRATED",
        })
    total = len(results)
    return {
        "status": "EXPERIMENTAL_UNCALIBRATED",
        "scenario_count": total,
        "detection_count": sum(1 for item in results if item["detected"]),
        "detection_rate": (
            sum(1 for item in results if item["detected"]) / total if total else None
        ),
        "cases": results,
        "note": "Single-window injection diagnostics only; repeat across slots and independent holdout before accepting recall or false-event budgets.",
    }
