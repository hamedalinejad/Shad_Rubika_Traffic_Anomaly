# 1.0.9 — targeted hardening
- Reject invalid, duplicate and noncanonical incremental checkpoint timestamps; preserve sort recovery for unique slots.
- Batch timestamp range checks and explicit baseline-ready boolean parsing.
- Band report accepts value-only CSV with actual bounds.
- New read-only `python model_quality.py replay.csv`: per-series and Tehran weekday/hour coverage, width, interval score, MAE, WAPE and tail counts. No automatic tuning or claim of accuracy gain.
- Existing React bundle retained. Public and dist HTML load a small independent chart focus and interpretation helper. No React rebuild: npm dependencies unavailable in cache and installation did not complete. Browser visual testing and real Grafana testing not performed.
- Existing nearest-slot mapping already handles 0–60s positive offsets and preserves raw timestamps. No change to five-minute lag or model parameters.
- Focused tests only; full regression not completed.
