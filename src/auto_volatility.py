"""Causal local scale bounds, learned from prior same-clock observations."""
import numpy as np


def adaptive_multiplier(scale, reference, low, high, floor, legacy_cap=None):
    scale, reference, low, high = np.broadcast_arrays(scale, reference, low, high)
    valid = np.isfinite(scale) & np.isfinite(reference)
    ref = np.maximum(reference, floor)
    ratio = np.maximum(scale, floor) / ref
    if legacy_cap is None:
        # Historical central 90% of local scales; conservative internal safety limits.
        lower = np.clip(np.maximum(low, floor) / ref, .7, 1.)
        upper = np.clip(np.maximum(high, floor) / ref, 1., 3.)
        valid &= np.isfinite(lower) & np.isfinite(upper)
    else:
        lower, upper = .7, legacy_cap
    return np.where(valid, np.clip(ratio, lower, upper), 1.)
