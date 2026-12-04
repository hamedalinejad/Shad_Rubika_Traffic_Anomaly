# Shad / Rubika short-horizon dashboard forecast

## Scope

The forecast is a dashboard presentation feature for the Shad / Rubika live charts. It reads graph metadata from `/api/forecast/registry` and recent raw observations from `/api/forecast/live`. The latter reads only the bounded recent tail from the two configured Shad/Rubika Traffic and Sessions Hot/Cold raw graph stores; it does not load a Baseline artifact or run causal replay.

It does **not** call or depend on:
- historical Baseline artifacts or Baseline curves;
- Formula V4 baseline construction or causal replay (the V4 registry is used only to identify the two raw graph stores);
- Core detection, evaluations, or alarm decisions.

No forecast values are written to the Collector Bus or used as actual measurements.

## Forecast method

For each eligible live time series:

1. Validate finite values and positive source timestamps; sort chronologically and remove duplicate timestamps.
2. Require at least 8 valid samples and use at most the latest 20.
3. Infer the sampling cadence from the median of observed timestamp differences. Cadences outside 20 seconds to 15 minutes are not forecast.
4. Suppress the forecast when the newest source sample is stale by more than the greater of 6 cadences or 10 minutes.
5. Estimate the short-term slope with the median of pairwise slopes (Theil–Sen style), using elapsed time expressed in observed-cadence units. Cap extreme slope estimates against recent typical point-to-point movement.
6. Project five future points with a damped trend. The x-axis timestamps advance using the observed cadence, not a hard-coded two-minute interval.
7. Display an indicative uncertainty envelope derived from robust recent residual spread and typical point-to-point movement.

The forecast is recalculated from the refreshed raw live samples on each dashboard refresh. The purple dashed segment starts at the latest actual point and extends five steps into the future.

## Interpretation and limitations

The envelope is a robust descriptive uncertainty range, not a statistically calibrated confidence interval. The short-horizon trend is intentionally damped to reduce runaway extrapolation after abrupt spikes. The model is designed for visual operational context, not as an alarm source or a substitute for an independently validated forecasting model.

A series with insufficient, invalid, irregular, or stale samples shows no forecast rather than fabricating a future line.

## Validation status

The dashboard implementation and data-path isolation are in place. Forecast accuracy has **not** yet been established against matured future observations in a walk-forward evaluation. Operational acceptance should therefore include collecting actual outcomes for each forecast horizon and measuring MAE / sMAPE by metric and operating regime before using the forecast for any automated decision.
