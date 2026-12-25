"""Causal weekly profiles, robust level tracking, signed error bands and excursions."""
from __future__ import annotations

import math
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd

from collector_v4.grid import GRID_MS, DAY_MS

DAY = DAY_MS // GRID_MS
WEEK = DAY * 7
try:
    TEHRAN = ZoneInfo("Asia/Tehran")
except ZoneInfoNotFoundError:
    TEHRAN = timezone(timedelta(hours=3, minutes=30))


def validate(cfg, graph):
    profile = cfg["series"][graph["series_id"]]
    for key, low, high in (
        ("reference_weeks", 3, 16), ("minimum_weeks", 2, cfg["reference_weeks"]),
        ("history_days", 28, 240), ("calibration_days", 3, 42),
        ("minimum_calibration_slots", 60, cfg["calibration_days"] * DAY),
        ("long_event_minutes", 10, 480), ("forecast_minutes", 2, 240),
    ):
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError(f"Invalid baseline setting: {key}")
    if cfg["history_days"] < 7 * cfg["reference_weeks"] + cfg["calibration_days"] + 2:
        raise ValueError("history_days must cover reference, calibration and level windows")
    if cfg["forecast_minutes"] % 2 or not 0.8 <= cfg["outer_coverage"] <= 0.99:
        raise ValueError("Check forecast_minutes and outer_coverage")
    if not (0 < profile["minimum_log_width"] <= 0.1 and
            type(profile["short_window_slots"]) is int and 5 <= profile["short_window_slots"] <= 31):
        raise ValueError("Invalid series parameters")
    if not 0.02 <= cfg.get("seasonal_mad_cap", .16) <= .16 or not 1 <= cfg.get("forecast_inflation_cap", 3) <= 3:
        raise ValueError("Invalid uncertainty limits")
    return profile


def _median(matrix):
    # No all-NaN warnings during initial warmup or a genuine outage.
    good = np.isfinite(matrix).any(axis=1)
    out = np.full(len(matrix), np.nan)
    if good.any():
        out[good] = np.nanmedian(matrix[good], axis=1)
    return out


def _seasonal(x, ts, cfg):
    """Each week gets one vote. Never smooth across a Tehran date boundary."""
    local = pd.to_datetime(ts, unit="ms", utc=True).tz_convert(TEHRAN)
    minute = np.asarray(local.hour * 60 + local.minute, dtype=int)
    left, right = np.roll(x, 1), np.roll(x, -1)
    left[(minute < 2)] = right[(minute >= 1438)] = np.nan
    left[0] = right[-1] = np.nan
    smooth = _median(np.column_stack((left, x, right)))
    # A missing centre is not an extra week of evidence. A sharp repeated
    # start at exactly 06:01 must not be averaged with the preceding period.
    votes = np.where(np.isfinite(x), .67 * x + .33 * smooth, np.nan)
    samples = np.full((len(x), cfg["reference_weeks"]), np.nan)
    for w in range(1, samples.shape[1] + 1):
        samples[w * WEEK:, w - 1] = votes[:-w * WEEK]
    count = np.isfinite(samples).sum(axis=1)
    typical = _median(samples)
    mad = 1.4826 * _median(np.abs(samples - typical[:, None]))
    # Promote a changed weekly schedule after three coherent recurrences.
    recent = samples[:, :3]
    center = _median(recent)
    coherent = np.ptp(recent, axis=1) <= .085
    weight = np.where(coherent, np.where(np.abs(center - typical) > .06, 1., .75), .20)
    base = np.where(np.isfinite(recent).all(axis=1),
                    typical + weight * (center - typical), typical)
    base[count < cfg["minimum_weeks"]] = np.nan
    # Moderate scale variation stops a handful of special weeks from making
    # their time of day permanently insensitive.
    scale = np.sqrt(1 + np.square(np.clip(mad, 0, cfg.get("seasonal_mad_cap", .16)) / .085))
    return base, scale, count, minute


def _levels(residual, window, minimum_width):
    r = pd.Series(residual)
    # Both levels are predictions made before observing t. A long median
    # follows real drift, but a two-hour event cannot dominate a full window.
    slow = r.shift(16).rolling(360, min_periods=120).median().fillna(0).to_numpy()
    noise = r.diff().abs().shift(1).rolling(DAY, min_periods=45).median()
    jump = np.clip(6 * noise.fillna(minimum_width).to_numpy(), max(.03, 2 * minimum_width), .30)
    # Freeze the short correction at its last clean level on abrupt moves.
    # The frozen state ends on observed recovery, a gap, or prolonged change.
    safe = residual.copy()
    prior = r.shift(1).rolling(window, min_periods=4).median().to_numpy()
    frozen = None
    cooldown = 0
    for i, value in enumerate(residual):
        if not math.isfinite(value):
            frozen = None
            continue
        if frozen is not None:
            if i - begin >= 90 or abs(value - frozen) <= jump[i] * .55:
                # Do not compare the returning value with the anomaly itself.
                frozen = None
                cooldown = i + window
        elif i >= cooldown and math.isfinite(prior[i]) and abs(value - prior[i]) > jump[i]:
            if abs(value - slow[i]) > jump[i] * .55:
                frozen, begin = prior[i], i
        if frozen is not None:
            safe[i] = frozen
    fast = pd.Series(safe).shift(1).rolling(window, min_periods=window // 2 + 1).median().to_numpy()
    # Smooth modest deviations, limit the correction for persistent shocks.
    correction = np.clip(np.nan_to_num(fast - slow), -.20, .20)
    return slow, .88 * correction


def adaptive_candidate(x, center, floor, *, diagnostics=False):
    """Past-only challenger; never used to change the published bands."""
    actual = pd.Series(x)
    lag = actual.shift(1)
    reference = pd.Series(center)
    noise = actual.diff().abs().shift(1).rolling(DAY, min_periods=45).median()
    threshold = (6 * noise).clip(lower=max(.03, 2 * floor), upper=.30)
    shock = (actual.diff().abs() > threshold) & ((actual - reference).abs() > threshold * .55)
    # Freeze until six consecutive observations return near the pre-shock level.
    # Missing observations never count as recovery. Guard at t uses only t-1.
    guarded = np.zeros(len(actual), dtype=bool)
    anchor = None
    tolerance = 0.0
    recovered = 0
    for i in range(len(actual)):
        guarded[i] = anchor is not None
        value = actual.iat[i]
        if anchor is not None:
            recovered = recovered + 1 if np.isfinite(value) and abs(value-anchor) <= tolerance else 0
            if recovered >= 6:
                anchor = None
                recovered = 0
        elif i and bool(shock.iat[i]) and np.isfinite(lag.iat[i]):
            anchor = lag.iat[i]
            tolerance = float(threshold.iat[i]) * .55
            recovered = 0
    # Learn from paired, already observed errors; independently for each series.
    candidates = np.array([0., .25, .5, .75, 1.])
    predictions = [reference + a * (lag-reference) if a else reference for a in candidates]
    # Use exactly the same eligible targets for every weight.
    clean = ~guarded & ~shock.to_numpy() & lag.notna().to_numpy() & reference.notna().to_numpy()
    errors = pd.DataFrame({i: (actual - p).abs().where(clean) for i, p in enumerate(predictions)}).shift(1)
    long_loss = errors.rolling(DAY, min_periods=90).mean()
    recent = errors.rolling(90, min_periods=45).mean().fillna(long_loss)
    losses = (.5 * long_loss + .5 * recent).to_numpy()
    ready = np.isfinite(losses).all(axis=1)
    choice = np.argmin(np.where(np.isfinite(losses), losses, np.inf), axis=1)
    weight = np.where(ready & ~guarded & lag.notna().to_numpy(), candidates[choice], 0.)
    prediction = center + weight * np.nan_to_num(lag.to_numpy()-center)
    return (prediction, weight, guarded) if diagnostics else (prediction, weight)


def _bands(error, scale, minute, cfg, floor):
    """Blend recent signed quantiles with the same local two-hour time block."""
    z = pd.Series(error / scale)
    window = cfg["calibration_days"] * DAY
    # Thresholds for admission are past-only. Coverage counts actual accepted
    # scores, never interpolated data or an indefinitely forward-filled count.
    robust = z.abs().shift(1).rolling(3 * DAY, min_periods=90).quantile(.70)
    limit = (robust.fillna(.04) * 5).clip(lower=max(.055, floor * 4), upper=1.2)
    training = z.where(z.abs() <= limit)
    pooled = training.shift(1).rolling(window, min_periods=cfg["minimum_calibration_slots"])
    count = training.notna().astype(int).shift(1).rolling(window, min_periods=1).sum().fillna(0)
    tail = (1 - cfg["outer_coverage"]) / 2
    widths = []
    for q, sign, minimum in ((.25, -1, floor * .4), (.75, 1, floor * .4),
                             (tail, -1, floor), (1 - tail, 1, floor)):
        full = sign * pooled.quantile(q).to_numpy(copy=True)
        if minimum == floor:
            # Time windows are in physical slots even when samples are absent.
            # Each bucket has 60 slots/day. Use the past only, including at t.
            for block in range(12):
                where = np.flatnonzero((minute // 120) == block)
                local = training.iloc[where].shift(1).rolling(
                    60 * cfg["calibration_days"], min_periods=180)
                local_width = sign * local.quantile(q).to_numpy()
                ref = full[where]
                bounded = np.clip(local_width, .55 * ref, 1.8 * ref)
                full[where] = np.where(np.isfinite(bounded), .48 * ref + .52 * bounded, ref)
        widths.append(np.maximum(minimum, full * scale))
    widths[2] = np.maximum(widths[2], widths[0])
    widths[3] = np.maximum(widths[3], widths[1])
    return widths, count.to_numpy(dtype=int)


def evaluate(ts, values, cfg, graph):
    """Dense grid, with NaN for missing data. Forecast rows follow the last observation."""
    profile = validate(cfg, graph)
    if len(ts) != len(values) or not len(ts) or np.any(np.diff(ts) != GRID_MS) or np.any(ts % GRID_MS != 60_000):
        raise ValueError("Expected a continuous odd-minute grid")
    if np.isinf(values).any() or np.any(values < 0):
        raise ValueError("Invalid raw measurement")
    x = np.log1p(values)
    base, scale, weeks, minute = _seasonal(x, ts, cfg)
    floor = profile["minimum_log_width"]
    slow, short = _levels(x - base, profile["short_window_slots"], floor)
    # During a gap the model can still display a seasonal reference. A new
    # observation must never determine its own prediction or band width.
    center = np.maximum(0, base + slow + short)
    widths, count = _bands(x - center, scale, minute, cfg, floor)
    obs = np.flatnonzero(np.isfinite(x))
    origin = int(obs[-1]) + 1 if obs.size else len(ts)
    if origin < len(ts):
        h = np.arange(len(ts) - origin)
        decay = np.exp(-h / 12.)
        center[origin:] = np.maximum(0, base[origin:] + slow[origin] + decay * short[origin])
        # Estimate additional horizon uncertainty from historical forecast
        # errors at 10-minute intervals, using only data through the origin.
        start = max(0, origin - cfg["calibration_days"] * DAY)
        target = x[start:origin] - base[start:origin]
        factors, leads = [], []
        for k in range(0, len(h) + 5, 5):
            if start < k:
                continue
            past = slow[start-k:origin-k] + math.exp(-k/12.) * short[start-k:origin-k]
            errors = np.abs(target - past)
            errors = errors[np.isfinite(errors)]
            if len(errors) >= 180:
                factors.append(max(floor, np.quantile(errors, .90)))
                leads.append(k)
        inflation = 1.
        if len(factors) > 1:
            inflation = np.interp(h, leads, np.maximum.accumulate(np.clip(np.array(factors) / factors[0], 1, cfg.get("forecast_inflation_cap", 3))))
        for width in widths:
            width[origin:] *= inflation
    with np.errstate(over="ignore", invalid="ignore"):
        yhat = np.expm1(center)
        low, high = np.expm1(np.maximum(0, center - widths[2])), np.expm1(center + widths[3])
        inner_low = np.expm1(np.maximum(0, center - widths[0]))
        inner_high = np.expm1(center + widths[1])
    ready = np.isfinite(low) & np.isfinite(high) & np.isfinite(yhat)
    state = np.full(len(ts), "gap", dtype=object)
    state[origin:] = "forecast"
    measured = np.isfinite(values)
    valid = measured & ready
    state[measured] = "warmup"
    state[valid] = "inside"
    state[valid & (values > high)] = "above"
    state[valid & (values < low)] = "below"
    last_week = np.full(len(ts), np.nan)
    last_week[WEEK:] = values[:-WEEK]
    return dict(expected=yhat, low=low, high=high, innerLow=inner_low, innerHigh=inner_high,
                weeks=weeks, calibration=count, status=state, previous=last_week)


def episodes(ts, values, result, long_minutes):
    """Close only on an observed inside point. Opposite-side jumps are separate."""
    active = None
    found = []
    prev = None
    for i, state in enumerate(result["status"]):
        if state == "forecast":
            break
        if active and state != active["side"]:
            active["endType"] = ("returned" if state == "inside" else
                                 "opposite" if state in {"above", "below"} else "unknown")
            if state == "inside":
                active["returned"] = int(ts[i])
            active = None
        if state in {"above", "below"}:
            if active is None:
                active = dict(start=int(ts[i]), side=state, returned=None, endType="open",
                              entered=prev == "inside", slots=0, peakDelta=-1.)
                found.append(active)
            boundary = result["high" if state == "above" else "low"][i]
            delta = abs(float(values[i] - boundary))
            active["last"] = int(ts[i])
            active["slots"] += 1
            active["long"] = active["slots"] * 2 >= long_minutes
            if delta > active["peakDelta"]:
                active.update(peakDelta=delta, peak=int(ts[i]), peakValue=float(values[i]))
        prev = state
    return found
