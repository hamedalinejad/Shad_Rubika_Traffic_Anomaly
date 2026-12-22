# 1.2.7 — conservative upgrade
- Shadow adaptation stays frozen after a detected jump until six consecutive valid observations return near the pre-jump anchor. No automatic 60-minute release. Persistent legitimate level shifts may keep the challenger frozen; production bands are unchanged.
- Exhausted retryable historical chunks become eligible again after 24 hours. Existing coverage-gap backoff and per-cycle limits remain. Blocked configuration/authentication errors still require correction and manual requeue.
- Builder artifact version bumped to invalidate old cached artifacts.
- Tests: 110 passed, 14 subtests passed; 8 failed due to missing parquet engine (pyarrow/fastparquet). No live Grafana or Windows test performed.
- Not implemented: independent shadow bands, production recalibration, cache identity redesign, full stale repair, Core repair. No legacy panel changes.
- Back up data and configuration before deployment; preserve existing databases and credentials. Stop running processes before replacing source files. Roll back source if necessary, preserving collected data.
