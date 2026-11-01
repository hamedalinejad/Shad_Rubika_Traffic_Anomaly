# Collector engineering notes

## Scope and execution model

The live collector is implemented in the collector/ package and configured by config/collector.json. Each enabled series entry is an independent unit of work: it resolves its endpoint, query JSON, destination SQLite table, timestamp/value field aliases, and freshness policy before network work begins.

A collection cycle uses a bounded ThreadPoolExecutor rather than making Grafana requests serially. Current production defaults:

| Setting | Value | Meaning |
| --- | ---: | --- |
| parallel.max_workers | 8 | Maximum panel workers in one cycle |
| parallel.max_per_endpoint | 4 | Default simultaneous requests to one Grafana endpoint |
| parallel.queue_timeout_seconds | 60 s | Maximum wait for an endpoint concurrency slot |
| defaults.timeout_seconds | 30 s | HTTP request timeout |
| poll.retry_count | 2 | Total attempts per series, including the first |
| poll.interval_seconds | 120 s | Scheduled cycle interval |
| schedule.collect_delay_seconds | 22 s | Delay after the two-minute source grid |
| schedule.expected_lag_seconds | 300 s | Expected source publication lag |
| schedule.retry_lag_tolerance_seconds | 60 s | Extra lag tolerance before a freshness retry |

The confirmed source grid is :01:00, :03:00, :05:00, and so on (Iran time), one sample every 120 seconds. Grafana shows each sample about 300 seconds late, so the poll fires on the even-minute availability boundary plus `collect_delay_seconds`. The sample timestamp is never shifted to compensate for that lag or for fetch delay. See `docs-new/` for the authoritative contract.

## Per-panel state machine

A panel is validated before it is scheduled. During collection it can pass through:

- PREPARING / QUEUED: local config, query and destination validation.
- WAIT SLOT: waiting for the endpoint concurrency permit; no HTTP request is in flight yet.
- QUERYING: a Grafana request is in flight.
- RETRYING: a transient request error, duplicate point, or over-lagged point is being retried.
- NEW: a new (series, timestamp) row was committed.
- DUPLICATE / STALE/DUP: the source responded, but the point key already exists; stale data is reported separately.
- CIRCUIT OPEN: request intentionally skipped because endpoint protection is open or a half-open probe is already in flight.
- QUEUE TIMEOUT, INVALID QUERY, FAILED: terminal failure states.

The Rich view shows aggregate progress and a live per-series table. A final table lists every configured series, including panels that failed preflight or were skipped after a Grafana outage. Rendering errors are isolated from collection errors.

## Endpoint resilience

The circuit breaker is shared by canonical endpoint URL, not by individual panel. Network failures, timeouts, HTTP 5xx, authentication failures and rate limiting are classified separately. Authentication errors open the circuit immediately; 429 opens a short cooldown; repeated network/timeout/5xx failures open it after the configured threshold. A single bad panel's ordinary query 4xx does not automatically trip the whole endpoint.

Requests are bounded by a per-endpoint semaphore. Retry sleeps happen after releasing that semaphore so a sleeping retry does not hold a Grafana request slot. The circuit breaker uses generation-bound permits: results from requests that started before the outage cannot close a newer open circuit or impersonate the half-open recovery probe. Panels deliberately skipped during an open circuit emit endpoint_circuit_skipped events, while transport errors are not duplicated as if every skipped panel made its own request.

## Data correctness and idempotency

- The extractor scans all usable frame/time-value pairs and chooses the greatest timestamp, rather than trusting array order.
- Non-finite timestamps/values and values outside SQLite's signed 64-bit integer range are rejected as unusable samples.
- Timestamp normalization uses the configured observed grid phase.
- The points bus has a unique constraint on (series_id, timestamp_ms). Concurrent duplicate inserts cannot create duplicate rows.
- A duplicate with a different value is reported as a conflict; the first stored value is retained rather than silently rewriting a point that another component may already have consumed.
- A freshness retry does not make the cycle fail if a valid point was already stored. The per-panel display reports the timestamp/value of the actual inserted point, not a later duplicate response.
- Event-store failures are logged but must not turn a successful points-bus write into a lost collection result.

## Operations and diagnosis

Run a single bounded collection cycle:

    python run_collector.py once

Run the scheduled continuous collector:

    python run_collector.py loop

Inspect endpoint authentication/connectivity:

    python run_collector.py ping

Inspect latest points and operational events:

    python run_collector.py recent
    python run_collector.py events

Use the project's CLI help/menu if a command alias differs in a local checkout. Keep the long-running loop in its own terminal so the live progress display and heartbeat remain visible.

The process heartbeat at data/runtime/collector_heartbeat.json is atomic runtime telemetry, not a source of traffic values. It reports process liveness separately from whether the latest cycle succeeded. The heartbeat file is generated runtime data and should not be committed.

## Verification

The test suite covers bounded parallelism, per-endpoint concurrency limits, panel-level exception isolation, Grafana circuit opening and recovery, duplicate-safe SQLite writes, conflicting values, concurrent event writes, freshness retry thresholds, timestamp phase, malformed non-finite samples, and atomic heartbeat JSON. Tests do not prove the live Grafana server's real-world capacity or authentication configuration; validate those against the actual NOC endpoint before increasing concurrency.

Recommended safe rollout:
1. Run the full Python test suite.
2. Run one once cycle and confirm each configured panel reaches a meaningful terminal state.
3. Run loop during a normal collection window and observe request duration, lag, duplicates and endpoint circuit events.
4. Test outage behavior in a non-production environment before deliberately interrupting the production Grafana service.
5. Increase max_workers or max_per_endpoint gradually only after checking Grafana datasource capacity and rate limits.
