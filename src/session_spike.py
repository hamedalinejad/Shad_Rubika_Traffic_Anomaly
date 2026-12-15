"""Short-term impulse detection for Shad/Rubika Sessions.

This is deliberately independent of Formula V3's historical Base, Sigma,
Expected, calibrated bands and baseline Z-Score. It measures an abrupt change
between adjacent two-minute observations against the recent, strictly-past
distribution of one-step log changes.
"""
from __future__ import annotations

from collections import deque
from typing import Any

import numpy as np

GRID_INTERVAL_MS = 120_000

DEFAULT_LOOKBACK_STEPS = 7
DEFAULT_MIN_HISTORY_STEPS = 5
DEFAULT_SCALE_FLOOR_LOG1P = 0.015
DEFAULT_MIN_DEVIATION_LOG1P = 0.05
DEFAULT_THRESHOLD = 3.0
DEFAULT_RECOVERY_HORIZON_STEPS = 3
DEFAULT_RECOVERY_AMPLITUDE_RATIO = 2.0


def compute_session_spike_signal(
    timestamps_ms: Any,
    values: Any,
    *,
    lookback_steps: int = DEFAULT_LOOKBACK_STEPS,
    minimum_history_steps: int = DEFAULT_MIN_HISTORY_STEPS,
    scale_floor_log1p: float = DEFAULT_SCALE_FLOOR_LOG1P,
    minimum_deviation_log1p: float = DEFAULT_MIN_DEVIATION_LOG1P,
    threshold: float = DEFAULT_THRESHOLD,
    recovery_horizon_steps: int = DEFAULT_RECOVERY_HORIZON_STEPS,
    recovery_amplitude_ratio: float = DEFAULT_RECOVERY_AMPLITUDE_RATIO,
) -> dict[str, np.ndarray]:
    """Return causal local-impulse diagnostics aligned to input observations.

    A point is marked as an effective anomaly only when:
      * the current observation is exactly one 2-minute grid step after the
        previous observation;
      * at least ``minimum_history_steps`` prior consecutive step changes are
        available;
      * the current change is in the direction being classified (up/down);
      * its deviation from the prior rolling median step is at least the
        configured log-change floor; and
      * the robust local score reaches +/- ``threshold``.

    A raw opposite-direction event within ``recovery_horizon_steps`` of the
    preceding event is suppressed as a normal recovery when its absolute
    log-change is below ``recovery_amplitude_ratio`` times the preceding
    impulse. Raw score/direction are retained for audit. At or above 2x, the
    reversal remains an effective anomaly. The rule is symmetric for up/down.

    No current or future observation is used to estimate the local reference.
    Gaps reset both the short-term history and pending recovery state.
    """
    ts = np.asarray(timestamps_ms, dtype=np.int64)
    raw = np.asarray(values, dtype=np.float64)
    if ts.ndim != 1 or raw.ndim != 1 or ts.size != raw.size:
        raise ValueError("timestamps_ms and values must be one-dimensional arrays of equal length")
    if lookback_steps < 1:
        raise ValueError("lookback_steps must be positive")
    if not 1 <= minimum_history_steps <= lookback_steps:
        raise ValueError("minimum_history_steps must be between 1 and lookback_steps")
    if not np.isfinite(scale_floor_log1p) or scale_floor_log1p <= 0:
        raise ValueError("scale_floor_log1p must be finite and positive")
    if not np.isfinite(minimum_deviation_log1p) or minimum_deviation_log1p < 0:
        raise ValueError("minimum_deviation_log1p must be finite and non-negative")
    if not np.isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold must be finite and positive")
    if not isinstance(recovery_horizon_steps, int) or recovery_horizon_steps < 1:
        raise ValueError("recovery_horizon_steps must be a positive integer")
    if not np.isfinite(recovery_amplitude_ratio) or recovery_amplitude_ratio <= 1:
        raise ValueError("recovery_amplitude_ratio must be finite and greater than 1")
    if ts.size and (np.any(np.diff(ts) <= 0) or np.any(raw <= -1) or not np.isfinite(raw).all()):
        raise ValueError("timestamps must increase strictly and values must be finite and greater than -1")

    n = int(ts.size)
    score = np.full(n, np.nan, dtype=np.float64)
    detected_raw = np.zeros(n, dtype=bool)
    detected = np.zeros(n, dtype=bool)
    raw_direction = np.full(n, "", dtype=object)
    direction = np.full(n, "", dtype=object)
    recovery = np.zeros(n, dtype=bool)
    recovery_ratio = np.full(n, np.nan, dtype=np.float64)
    step_log = np.full(n, np.nan, dtype=np.float64)
    reference_step = np.full(n, np.nan, dtype=np.float64)
    deviation = np.full(n, np.nan, dtype=np.float64)
    local_scale = np.full(n, np.nan, dtype=np.float64)

    if n < 2:
        return {
            "spike_score": score,
            "spike_detected_raw": detected_raw,
            "spike_detected": detected,
            "spike_raw_direction": raw_direction,
            "spike_direction": direction,
            "spike_recovery": recovery,
            "spike_recovery_ratio": recovery_ratio,
            "spike_step_log1p": step_log,
            "spike_reference_step_log1p": reference_step,
            "spike_deviation_log1p": deviation,
            "spike_scale_log1p": local_scale,
        }

    log_values = np.log1p(raw)
    prior_steps: deque[float] = deque(maxlen=lookback_steps)
    pending_event: tuple[int, str, float] | None = None

    for index in range(1, n):
        if int(ts[index]) - int(ts[index - 1]) != GRID_INTERVAL_MS:
            prior_steps.clear()
            pending_event = None
            continue

        if pending_event is not None and index - pending_event[0] > recovery_horizon_steps:
            pending_event = None

        current_step = float(log_values[index] - log_values[index - 1])
        step_log[index] = current_step

        is_up = False
        is_down = False
        if len(prior_steps) >= minimum_history_steps:
            history = np.fromiter(prior_steps, dtype=np.float64, count=len(prior_steps))
            median_step = float(np.median(history))
            mad = float(np.median(np.abs(history - median_step)))
            scale = max(1.4826 * mad, scale_floor_log1p)
            delta = current_step - median_step
            impulse_score = delta / scale

            reference_step[index] = median_step
            deviation[index] = delta
            local_scale[index] = scale
            score[index] = impulse_score

            is_up = current_step > 0 and delta >= minimum_deviation_log1p and impulse_score >= threshold
            is_down = current_step < 0 and delta <= -minimum_deviation_log1p and impulse_score <= -threshold

        raw_event_direction = "UP" if is_up else "DOWN" if is_down else ""
        if raw_event_direction:
            detected_raw[index] = True
            raw_direction[index] = raw_event_direction
            is_normal_recovery = False

            if pending_event is not None:
                pending_index, pending_direction, pending_step_abs = pending_event
                within_horizon = index - pending_index <= recovery_horizon_steps
                opposite_direction = raw_event_direction != pending_direction
                if within_horizon and opposite_direction and pending_step_abs > 0:
                    ratio = abs(current_step) / pending_step_abs
                    recovery_ratio[index] = ratio
                    # A reversal below 2x the preceding impulse is a recovery,
                    # not a second anomaly. At exactly 2x it remains anomalous.
                    is_normal_recovery = ratio < recovery_amplitude_ratio

            if is_normal_recovery:
                recovery[index] = True
                # Preserve the original event while the return is unfolding.
                # This lets multiple opposite-direction samples within the
                # six-minute recovery window remain part of the same recovery.
                # The pending event expires naturally or is replaced by a new
                # effective anomaly in the opposite direction.
            else:
                detected[index] = True
                direction[index] = raw_event_direction
                pending_event = (index, raw_event_direction, abs(current_step))

        # Add the current change only after scoring it, preserving strict
        # past-only behavior for every observation.
        prior_steps.append(current_step)

    return {
        "spike_score": score,
        "spike_detected_raw": detected_raw,
        "spike_detected": detected,
        "spike_raw_direction": raw_direction,
        "spike_direction": direction,
        "spike_recovery": recovery,
        "spike_recovery_ratio": recovery_ratio,
        "spike_step_log1p": step_log,
        "spike_reference_step_log1p": reference_step,
        "spike_deviation_log1p": deviation,
        "spike_scale_log1p": local_scale,
    }
