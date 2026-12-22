# 1.0.10 — shadow calibration and visual excursions

Production Formula V4 and alert thresholds are unchanged. `adaptive_shadow.py` is an offline candidate, using prior READY replay errors in matching Tehran weekday/two-hour buckets, a 91-day window, minimum 120 observations and four weekly buckets, and a six-minute eligibility lag. It emits shadow columns only; no automatic promotion. Empirical quantiles are not a guarantee of coverage. Compare on identical READY rows with production interval scores before promotion. No real data was supplied.

Run `python adaptive_shadow.py replay.csv shadow.csv`. Input columns: series_id, timestamp_ms, status, value_raw (or value), expected, lower_95, upper_95. Input must already be a causal replay. The candidate does not independently reconstruct original availability timestamps.

Dashboard adds observed coverage and recent directional episodes from matched live READY points; gaps are unknown, not recovery. It reports the loaded window, not all history. Frozen view has no live summary. The React source and active distributed JS were patched directly; no fresh npm build or browser test. Existing launch instructions remain valid.

Tests: focused shadow unit tests, Python compilation, JS syntax. No full regression or live Grafana validation. Existing config/secrets.json excluded from distribution; restore your own local credentials securely if required.
