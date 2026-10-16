# Collector Static Audit

**Review date:** 2026-10-16  
**Scope:** Collector package, query configuration, and launcher scripts.  
**Constraints:** This is a static code review. The Grafana endpoint and production data were not exercised. Findings below are intentionally not changed by the UI-only commit, because collection logic and calculations were explicitly out of scope.

## Summary

The UI changes in this branch are presentation-only: full event messages and structured details are shown, point rows expose all fields returned by the existing read method, Rich markup is no longer applied to arbitrary dynamic values, and collection progress is visible. The collection/query/scheduling issues below remain for a separate approved logic-fix pass.

## Findings and recommended fixes

### C-01 — Latest point is not guaranteed by the active SQL query (high, data correctness)

**Locations:** config/queries/shad_traffic_query.json, collector/extract.py.

The active query selects clock*1000 and the traffic value without an ORDER BY. extract_last_point() walks each returned array from the final element backwards and returns the first valid pair. SQL result order is not guaranteed without an explicit sort, so the chosen point is not guaranteed to be the newest timestamp.

**Recommended fix:** Sort the query by clock DESC and limit to one row, or explicitly select the maximum timestamp in the extractor. Add a fixture containing deliberately shuffled rows and assert that the newest timestamp is selected. This change was not made in the UI-only pass.

### C-02 — Configurable slot length is not honored by the scheduler (medium; latent configuration bug)

**Location:** collector/schedule.py.

SeriesSchedule.from_cfg() accepts slot_seconds, but seconds_until_next_collect() searches for matching minute modulo 2 and advances by one minute. The scheduler is therefore effectively tied to a two-minute grid even if configuration advertises another slot length.

**Recommended fix:** Either reject slot lengths other than 120 seconds during configuration validation, or compute the next due time from the configured slot length. Add tests for the supported slot length and explicit rejection of unsupported values. The checked-in configuration currently uses 120 seconds, so this is latent unless the value changes.

### C-03 — An empty enabled-series list can look like a healthy loop (medium)

**Location:** collector/runner.py.

cmd_once() prints an error and returns normally when no series are enabled. cmd_loop() treats a normal return as success and resets its consecutive-failure counter. With an empty or entirely disabled series list, the loop can continue indefinitely while showing an error each cycle but never accumulating a failure streak.

**Recommended fix:** Make the no-enabled-series condition a configuration failure that propagates a non-zero result to the loop. Validate the series list before starting the daemon loop. Not changed here because it affects control flow rather than UI.

### C-04 — Partial series failures do not count as failed cycles (medium; multi-series risk)

**Location:** collector/runner.py.

cmd_once() sets any_ok = True when any series completes without raising, and only raises SystemExit(1) if none succeed. In a multi-series configuration, one healthy series can mask another series that fails every cycle; cmd_loop() then resets the consecutive-failure counter even though some data is not being collected.

**Recommended fix:** Track success/failure for each configured series and expose a cycle result that distinguishes full success, partial success, and total failure. Alert on sustained per-series failures. This was not changed because it affects collection outcome semantics.

### C-05 — Status output can report a different schedule offset from the running scheduler (medium; operator visibility)

**Locations:** collector/runner.py, config/collector.json.

The status view displays poll.interval_seconds and poll.slot_offset_seconds, while the loop scheduler uses schedule.slot_seconds and schedule.collect_delay_seconds. The current configuration reports a 45-second poll offset but schedules against a 15-second collect delay. The status view can therefore mislead an operator about when collection runs.

**Recommended fix:** Display the effective SeriesSchedule values used by the loop, and either deprecate unused poll fields or clearly label their separate meaning. This commit only improves visual presentation; it does not change the schedule logic or displayed configuration semantics.

### C-06 — Static configuration/authentication failures are retried like transient query failures (medium)

**Locations:** collector/runner.py, collector/grafana_client.py.

cmd_once() retries GrafanaClientError without distinguishing configuration errors from transient network/timeout errors. Missing credentials, an empty endpoint URL, or a missing query file can therefore be retried repeatedly even though waiting will not fix them. Errors from client construction/query-file loading also do not go through the same event-classification path as errors raised by the HTTP query.

**Recommended fix:** Retry only transient network, timeout, and selected server errors; fail fast on kind="config" and report a specific configuration/auth event. Add tests for credential and missing-query-file errors. Not changed here because it changes retry/error handling.

### C-07 — HTTP diagnostic text is truncated before reaching the UI (low/medium; diagnostic loss)

**Location:** collector/grafana_client.py.

HTTP error response details are sliced to 500 characters before being placed in GrafanaClientError. A presentation layer cannot display the omitted part because it has already been discarded upstream.

**Recommended fix:** Preserve the full response body in a diagnostic log or structured detail field, with a separately limited console preview if needed. This remains unchanged under the UI-only constraint.

### C-08 — Runtime dependency does not declare Rich (low; deployment/usability)

**Location:** requirements.txt.

The UI already treats Rich as optional and falls back to plain text, but the requirements file does not install Rich. Environments installed only from the declared requirements silently miss the enhanced UI.

**Recommended fix:** Declare a compatible Rich version and retain the plain-text fallback for restricted/offline hosts. This branch adds a pinned Rich dependency while keeping the fallback.

### C-09 — No collector-specific automated tests were found (quality gap)

**Location:** repository tree.

No automated test suite dedicated to collector extraction, schedule behavior, retry classification, SQLite publishing, or UI rendering was found during this inspection.

**Recommended fix:** Add deterministic unit tests with mocked Grafana responses and temporary SQLite databases, especially for C-01 through C-06. Production Grafana calls should remain an integration test rather than a unit-test dependency.

### C-10 — Per-series scheduling overrides do not schedule series independently (medium; latent multi-series issue)

**Location:** collector/runner.py.

cmd_loop() creates its loop schedule from the first enabled series only, then cmd_once() collects every enabled series on each tick. Per-series schedule overrides are used when calculating that series' stale-data thresholds, but do not result in independent collection timing. If enabled series are configured for different phases or delays, those timing differences are not honored.

**Recommended fix:** Either validate that all enabled series use the same cadence and phase, or build a scheduler that dispatches each series according to its effective schedule. Add tests with two series configured on different phases. The current configuration has one enabled series, so this is a latent multi-series issue.

### C-11 — SQLite integrity failures can be reported as duplicates (low/medium; persistence diagnostics)

**Location:** collector/bus.py.

PointBus.publish() converts every sqlite3.IntegrityError into a False return value. The caller interprets False as a duplicate. The table's unique key makes genuine duplicate timestamps expected, but any other integrity failure (for example, a NOT NULL failure after schema drift or a future caller supplying an invalid field) would also be hidden as a duplicate rather than a persistence error.

**Recommended fix:** Confirm that the error is specifically the expected unique-key conflict; re-raise or log other integrity violations. Add a test that distinguishes duplicate-key conflicts from invalid-row errors. Not changed here because it alters persistence behavior.

### C-12 — Negative recent/event limits can request every stored row (low; CLI safety/performance)

**Locations:** collector/__main__.py, collector/runner.py, collector/bus.py, collector/events.py.

The CLI converts the optional recent/events argument directly to an integer and passes it to SQLite as LIMIT. SQLite treats LIMIT -1 as unlimited, so a negative argument can unexpectedly print the complete database instead of a small recent sample.

**Recommended fix:** Validate arguments as positive integers and set a documented maximum. Keep the default counts unchanged. Not changed here because it changes command argument handling.

### C-13 — TLS certificate verification is disabled in the checked-in endpoint defaults (medium; security when HTTPS is used)

**Location:** config/collector.json.

The defaults and active endpoint configuration set verify_tls to false. The currently configured Grafana URL uses plain HTTP, so TLS verification is not involved in the current connection. If the endpoint is changed to HTTPS without changing this setting, certificates will not be verified.

**Recommended fix:** Enable certificate verification for HTTPS endpoints by default and allow disabling it only as an explicit, documented exception for a trusted internal environment. Not changed in this UI-only pass.

## Presentation defects addressed in this branch

1. The Rich events table previously cut messages to 70 characters. The new table shows the full message and full serialized event details.
2. Dynamic data was interpolated into Rich markup strings, which could interpret bracketed data as formatting. Dynamic cells now use literal text renderables.
3. The point table previously showed only a subset of the fields already returned by the existing read method. It now also shows source and UTC collection/creation timestamps.
4. Collection progress now tracks the existing list of enabled series without changing its items, order, retry behavior, or collection calculations.
5. Rich is declared in requirements; the optional plain-text fallback remains available when Rich is not installed.
