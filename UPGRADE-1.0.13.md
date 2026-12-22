# Restart recovery and 12-hour operator window

- Restart gaps exceeding 12 hours are requested newest-first in overlapping approximately 12-hour chunks. Older chunks use the recovery semaphore. Existing `_fetch` persists all chunk requests before network submission, and retries incomplete ranges via the existing durable ledger.
- Initial-history recovery no longer discards the post-contract outage interval; independent incremental retry quota prevents starvation. Initial contract itself remains unchanged.
- Coverage audit includes delayed raw timestamps mapping to mature canonical slots, even when the raw timestamp is beyond the maturity cutoff.
- Shad/Rubika default window is now 12 hours ending at current time in React source, both retained JS bundles and API default. Existing source-revision refresh and checkpoint rebuild logic retained.
- No model parameter, alarm, or credentials change. No new dependencies. No live Grafana or browser test; bundles patched directly, not rebuilt. Source retention and source availability limit recoverability; unresolved ranges remain visible in existing ledger.
- Offline tests: 68 collector/restart tests and 6 live-tail/volatility/permission tests passed; both JS bundles passed node syntax check.
