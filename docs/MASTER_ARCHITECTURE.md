> **Local NOC:** Single-host deployment. Ignore multi-tenant, external SSO, and enterprise ticketing sections if present; they are design context only.

# Master Architecture — SHAD + RUBIKA Traffic Anomaly Platform

**Status:** Target architecture and phased implementation contract  
**Runtime constraint:** Windows server, no internet access, no Node.js runtime required on the server  
**Primary implementation language:** Python for collection, processing, detection, alerting and API; React + TypeScript for the browser UI

## 1. Executive decision

The Python core must own data ingestion, normalization, quality checks, baseline lookup, anomaly detection, alert lifecycle, ticket lifecycle and audit history. React is a presentation and operator-control client. It must never become the authoritative detection engine.

The deployment model remains:

1. Build the React application on a development/build machine that has Node.js and dependencies.
2. Transfer the generated `web-dashboard/dist` directory to the Windows server.
3. Run the standard-library Python `web-dashboard/server.py` on the server.
4. Serve static assets and local API routes from the same origin. The current default bind is `127.0.0.1:8765`.
5. The server-side API reads the existing SQLite stores. It does not require internet access or Node.js.

This separation allows the UI to be rebuilt independently, keeps business logic testable in Python, and supports future data sources, dashboards, reports, alerts, configuration modules and ticketing without turning `App.tsx` into a monolith.

## 2. Current-state audit (verified implementation)

The live Core and dashboard are no longer at the early read-only prototype stage. The repository currently includes:

- A Core worker that consumes pending rows from the Collector bus, routes multiple source tables fairly, validates finite measurements, retries failures and quarantines rows after a bounded number of attempts.
- Operational monitoring for point changes, missing data and flatlines, with per-series overrides and expected-source-lag handling.
- A multi-source baseline index with explicit panel mapping, folder discovery, legacy CSV/Parquet support and hot reload. Baseline key integrity and source precedence are enforced by the loader; detector-level statistical validation remains essential.
- L1–L4 baseline detection, independent HARD zero/clip rules, EWMA/CUSUM drift rules and a multi-window severity gate.
- Durable detections, rule-aware alert fingerprints, alert transition history, persisted operational/detector state and atomic alert-plus-state writes.
- Webhook delivery after the SQLite transaction commits. Delivery is best-effort and must never roll back or block the durable alert transition.
- Feedback capture/tuning, replay/regression/shadow tooling, maintenance scheduling, cycle reports and Core CLI operations.
- A Python dashboard API and React operator UI for Core configuration, alerts, history, feedback, reports and monitoring.

Important implementation boundaries and remaining production checks:

1. The Core worker is the single active writer/consumer for its state databases. Do not run competing worker instances against the same stores.
2. The bus uses at-least-once processing. Every stateful detector must guard duplicate/out-of-order timestamps, and all state checkpoints must be committed before a bus row is acknowledged.
3. Alert action names are a shared contract: `open`, `open_or_touch` and `touch` create/update an alert; `resolve` closes only the matching rule-aware fingerprint. Keep the worker adapter, store and detector action vocabulary aligned and covered by regression tests.
4. Alert persistence is authoritative. Webhook/network failures are logged/best-effort and must not invalidate a committed alert; a durable outbox with retry is a future reliability improvement.
5. Baseline grouping must remain aligned with the historical builder: `series_id + weekday_index + slot_index`, Tehran weekday/slot semantics and the configured sample cadence. Invalid keys, duplicate keys and source precedence must not silently change the selected reference row.
6. The multi-window gate is intended to represent recent source slots, not merely the number of alert actions. Any future extension must record both breach and non-breach observations exactly once per source timestamp; do not count repeated worker polls as new samples.
7. Authentication and network-exposure hardening are deployment concerns and are intentionally outside the current Core correctness scope. Do not weaken existing API protections while working on the processing engine.
8. Live Grafana behavior, production webhook delivery, Windows service restart, offline artifact deployment and database backup/restore still require environment-specific validation.

## 3. Architecture principles

- **Python owns decisions.** UI code only formats and submits validated operator intent.
- **Contracts before features.** Data points, detections, alerts, tickets, configuration and API responses have explicit versioned schemas.
- **Idempotency by default.** Replaying a point or request must not create duplicate detections, alerts or tickets.
- **Separate observations from decisions.** Raw measurements, data-quality events, detections, alerts and tickets are distinct records.
- **No silent data loss.** Failed processing remains retryable and visible; queue items are not marked complete before durable results are committed.
- **Explainable detections.** Every detection stores its input timestamp, baseline version, detector/version, thresholds, measured statistics and reason codes.
- **Safe adaptive behavior.** A model may propose a baseline or threshold update, but production configuration changes require validation and an auditable approval policy.
- **Offline-first operations.** Runtime dependencies, frontend assets, documentation and deployment scripts must be available without internet on the target server.
- **Modular monolith first.** Keep deployable services simple while using clean Python module boundaries. Split processes/services only when load, fault isolation or ownership justifies it.
- **Backward-compatible evolution.** New API fields and database tables are additive where possible; schema migrations are explicit and tested.

## 4. Target component model

### 4.1 Source adapters

Each source adapter implements a common contract:

- `validate_config(config)`
- `health_check()`
- `fetch_window(start, end, cursor=None)`
- `normalize(raw_record) -> Observation`
- `source_metadata()`

Initial adapter: Grafana data-source query. Future adapters may include Prometheus, direct Zabbix API, file/CSV import, other internal APIs or additional Grafana instances.

A source/panel registry must store stable identifiers rather than relying only on display names:

- endpoint ID and base URL
- dashboard UID and URL
- panel ID and panel URL
- series ID, metric name, units and expected cadence
- query definition or query-file reference
- timestamp field, value field and timezone/phase settings
- enabled state, timeout, retry policy and freshness policy
- secret references (never secret values)

Never put passwords, API tokens or credentials into a dashboard URL, React bundle, query log or committed config file.

### 4.2 Collector

Collector responsibilities are deliberately limited to obtaining trustworthy observations:

1. Load and validate configuration.
2. Schedule queries using the configured per-series cadence and phase.
3. Query the source with bounded timeout and retry policy.
4. Extract the newest valid timestamp/value pair deterministically.
5. Normalize timestamp units and configured phase without inventing data.
6. validate value type, timestamp range, source identity and expected cadence.
7. Write the observation idempotently to the points store.
8. Emit operational events for source failures, stale data, malformed payloads, duplicates and recovery.
9. Expose status through a stable internal contract.

Collector must not own anomaly classification, alert acknowledgement, ticket lifecycle or UI state. Keep collection failures distinct from a traffic anomaly.

Retry rules must be bounded and documented. Do not blindly retry a structurally delayed source on a tight loop. Count duplicate streaks once per scheduled collection cycle, not once per HTTP attempt. Deduplicate repeated stale warnings for the same series/timestamp/severity and emit recovery when the condition clears.

### 4.3 Points store and work queue

The current SQLite points database can remain the first deployment's store, but it needs a well-defined consumer protocol.

Recommended minimum fields:

- identity: `id`, `series_id`, `timestamp_ms`
- measurement: `value`, `unit`, `source`
- provenance: `collected_at_utc`, `source`
- processing: `processing_status`, `attempt_count`, `last_error`, `processed_at_utc`
- operational timestamps: `created_at_utc`, optional lease/claim expiry

Unique key: `(series_id, timestamp_ms)` unless a source's semantics require an explicit revision or label set.

A Core worker should claim a bounded batch, process it, persist detection results and update queue state in a single transaction when possible. If the process crashes before commit, the point must remain retryable. If external side effects (notifications/tickets) are involved, use an outbox pattern so a committed alert cannot lose its notification.

SQLite WAL is appropriate for a single-host, modest-volume deployment. Avoid concurrent schema changes, long write transactions and unbounded retention. Do not delete WAL/SHM files while processes are using the database. Add indexes and a backup/restore procedure before production expansion.

### 4.4 Python Core / processing pipeline

The Core consumes normalized observations independently of the Collector schedule:

1. **Validate:** reject invalid timestamps, non-finite values, unsupported units and schema versions.
2. **Enrich:** attach source, series, unit, expected interval, local-time features and quality flags.
3. **Deduplicate:** use the canonical series/timestamp key.
4. **Quality gate:** classify missing, late, duplicate, out-of-order and suspiciously flat data separately from traffic anomalies.
5. **Baseline lookup:** select the correct baseline version and comparable time slot.
6. **Detector execution:** run one or more detector plugins.
7. **Ensemble / policy:** combine signals, confidence, severity and neighborhood evidence according to versioned rules.
8. **Persist result:** store the input reference, detector version, baseline version, features, scores and explanation.
9. **Evaluate alert rules:** open, update, suppress or resolve managed alerts.
10. **Publish events:** write audit/event records and enqueue external notifications via an outbox.

Use explicit interfaces, for example `Detector.detect(observation, baseline, context) -> DetectionResult`. Detectors should be pure or close to pure functions so they can be unit-tested and replayed on historical data.

### 4.5 Detection strategy

Start with deterministic statistical methods; do not make the first production release depend on an opaque ML model.

Recommended detector portfolio:

- **Level 0 — data quality:** missing samples, stale timestamps, duplicate streaks, invalid/flat data and source failures.
- **Level 1 — relative change:** percent deviation from the comparable baseline median, with a defined zero-baseline policy.
- **Level 2 — robust score:** `abs(value - median) / (1.4826 * MAD)`, with explicit fallback when MAD is zero or too small.
- **Level 3 — quantile bounds:** outside a validated P10–P90 or stricter P5–P95 range; select bounds after historical backtesting.
- **Level 4 — IQR bounds:** compare against Q1/Q3 with a configurable multiplier.
- **Level 5 — temporal context:** neighboring time slots, consecutive violations, rate of change, duration and known weekly/seasonal patterns.
- **Level 6 — ensemble policy:** combine evidence into a severity and explanation, avoiding multiple alerts for one underlying condition.
- **Future ML — optional plugin:** change-point detection, seasonal models or supervised models only after labeled evaluation and drift monitoring.

Every detector returns a stable result shape: `detector_id`, `detector_version`, `status`, `score`, `severity_candidate`, `reason_codes`, `evidence_json` and `baseline_version`.

Baseline design must be explicit and tested. The preferred starting key is `series_id + weekday_index + slot_index`; add seasonal dimensions only if out-of-sample tests show that they improve detection without leaving too many slots with insufficient samples. Store sample count and baseline readiness. Never treat an insufficient baseline as normal.

For zero or near-zero MAD, do not silently return a zero anomaly score for every value. Use a documented fallback such as IQR/quantile bounds, a minimum scale based on measurement resolution, or an insufficient/constant-baseline classification. The policy must be tested with flat series, zeros, spikes, missing points and large integer values.

### 4.6 Managed alerts and ticketing

Keep four entities separate:

- **Observation:** what the source measured.
- **Detection:** what a detector concluded for one observation/window.
- **Alert:** a condition that remains active over time.
- **Ticket:** an external or internal work item assigned to a person/team.

An alert fingerprint should be deterministic, for example `rule_id + series_id + normalized labels`. The state machine should support:

`pending -> firing -> acknowledged -> resolved`

Optional transitions/states: `suppressed`, `silenced`, `reopened`. Record every transition in an append-only audit table.

Required alert fields: fingerprint, rule, source/series, severity, first_seen, last_seen, count, state, acknowledgement actor/time, resolution time/reason, current evidence, baseline/detector version, notification status and linked ticket ID.

Deduplicate on fingerprint. Apply cooldown, grouping, maintenance windows and escalation rules before notifying. A recovery event must resolve the existing alert rather than create a new unrelated one. Ticket integrations should be adapters with idempotency keys and retryable delivery.

### 4.7 API and local server

Current endpoints:

- `GET /api/health`
- `GET /api/events?limit=N`
- `GET /api/points?limit=N`

Keep these routes compatible while introducing `/api/v1` for new resources. The current standard-library server is adequate for read-only local views. As write operations, filters, pagination and alert workflows grow, either extend the stdlib server with strict request schemas or adopt a Python framework (for example FastAPI) and package its dependencies for offline installation. This decision is independent of Node.js: the API remains Python.

Target read endpoints:

- `GET /api/v1/health`
- `GET /api/v1/series`
- `GET /api/v1/series/{id}/points?from=&to=&step=`
- `GET /api/v1/events`
- `GET /api/v1/detections`
- `GET /api/v1/alerts`
- `GET /api/v1/alerts/{id}`
- `GET /api/v1/reports`
- `GET /api/v1/sources`
- `GET /api/v1/dashboards`
- `GET /api/v1/config/schema`
- `GET /api/v1/config` (redacted secrets only)

Future write endpoints (acknowledge/resolve alert, edit a validated config, run a report or create a ticket) require explicit authentication/authorization, CSRF protection if cookie sessions are used, request validation, audit records, idempotency and confirmation for disruptive actions. Do not expose a generic endpoint that writes arbitrary files, executes shell commands or submits arbitrary Grafana queries.

All APIs return JSON errors for `/api/*`, bounded page sizes, consistent UTC timestamps and a versioned schema. Static assets and API must remain same-origin to avoid unnecessary CORS complexity.

### 4.8 React dashboard

Use React + TypeScript as a modular client. Node.js and npm are build-time tools only; the production Windows server serves static files from `dist`.

Recommended front-end structure:

- `src/app/`: shell, navigation, module registry and shared layout
- `src/api/`: typed API client, timeout/abort handling and error normalization
- `src/features/overview/`: KPI cards and traffic trends
- `src/features/events/`: search, filters, detail drawer and event timeline
- `src/features/alerts/`: alert queue, acknowledgement and resolution UI
- `src/features/reports/`: report parameters, history, export/download
- `src/features/sources/`: endpoints, Grafana dashboards and panel catalog
- `src/features/settings/`: validated configuration forms and diff/rollback
- `src/components/`: reusable tables, badges, charts, empty/loading/error states
- `src/types/`: API contracts

Pages must use typed API responses rather than hardcoded mock data. Polling should prevent overlapping requests, retain last good data on partial failures and show freshness separately from reachability. The UI must distinguish “API reachable”, “database readable”, “Collector healthy”, “data fresh” and “Core processing” — these are not equivalent states.

Build on the development machine, run TypeScript build and lint checks, then copy only the intended static artifacts plus the Python server script to the offline server. Do not commit runtime secrets, production SQLite files or generated local data.

### 4.9 Grafana dashboard and panel registry

Grafana URLs are metadata, not the data model. Store each endpoint, dashboard UID and panel ID as stable identifiers. Provide links to open the original Grafana panel, but collect/query data through the backend adapter with a configured query definition. The React client should not receive Grafana credentials.

Future panel registry features: enabled state, source/series mapping, unit, expected cadence, query file, preview, last successful query, last data timestamp, freshness threshold and configuration validation. Editing a query must be versioned and tested before activation.

### 4.10 Configuration management

Separate configuration into domains:

- source endpoints and series
- collection cadence, time phase, timeouts and retry policy
- data-quality policy
- baseline build policy
- detection thresholds and detector enablement
- alert rules, grouping, silence/maintenance and escalation
- notification/ticket destinations
- dashboard/panel registry
- storage, retention and backup
- API/server security

Each config has a schema version and validation. Validate the complete proposed config before activation. Write atomically (temporary file + fsync where supported + replace), keep timestamped backups, record a redacted diff and provide rollback. Reject unknown critical fields where they could silently change behavior. Secrets remain in environment variables or a separately protected secrets file and are redacted from API responses and logs.

## 5. Storage and schema evolution

Keep existing stores separate initially:

- points/bus: `data/bus/points.sqlite`
- Collector operational events: `data/events/collector_events.sqlite`

Introduce explicit schema migrations and schema version metadata before adding detection and alert tables. Recommended logical tables:

- `observations` or the existing points bus
- `processing_attempts`
- `detection_results`
- `alert_rules`
- `alerts`
- `alert_transitions`
- `notification_outbox`
- `tickets`
- `source_registry`
- `dashboard_registry`
- `config_versions`
- `audit_log`
- `report_runs`

Do not migrate everything in one high-risk step. Add tables first, dual-read/write only where necessary, validate counts and then retire old fields through a documented migration. Back up databases before migration and test restore on a separate copy.

## 6. Reliability, security and operations

- Use explicit connection/read/write timeouts and bounded retries with backoff.
- Never mark a point processed before its detection result and required outbox records are committed.
- Record error class, series/source ID and retry count without leaking credentials.
- Health must expose distinct checks for API, events DB, points DB, Collector heartbeat, Core heartbeat, oldest pending point, last successful sample and last successful detection.
- Use retention for points/events/audit with configurable policy and dry-run reporting.
- Provide SQLite backup, integrity check and restore procedures.
- Bind to loopback by default. If access from other hosts is required, add an approved reverse proxy/firewall path and authentication before changing the bind address.
- UI configuration writes are privileged operations. Never trust client-side validation alone.
- Pin frontend dependencies with the lockfile and produce a reproducible build artifact.
- Keep a deployment manifest with source commit, build timestamp, dependency versions and artifact checksum.
- Use Windows Task Scheduler or a Windows service wrapper for automatic start/restart; run Collector, Core and dashboard as separately supervised processes where appropriate.

## 7. Acceptance definition for production readiness

The system is not “production ready” just because the chart renders. At minimum:

1. Collector retries, duplicate detection, timestamp phase and stale thresholds have unit/regression tests.
2. A live point is consumed exactly once logically, even if the worker restarts.
3. Detection results are reproducible from stored point + baseline + config version.
4. Alert deduplication, acknowledgement, resolution and recovery are tested.
5. API errors are JSON and the UI can handle partial endpoint failures without blanking good data.
6. The frontend builds without internet at runtime and uses no remote assets.
7. Configuration edits are validated, versioned, auditable and reversible.
8. Database backup/restore and Windows restart behavior have been exercised.
9. Secrets are not committed, rendered to the browser or written to logs.
10. Operational dashboards expose freshness and processing backlog, not just process reachability.

See [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) for the task-by-task delivery sequence and acceptance criteria.
