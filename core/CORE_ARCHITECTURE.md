# Core architecture (v1.2)

Core is **independent** of Collector UI. It only reads the points bus and writes detections/alerts/reports.

## Runtime flow

```
run_core.py loop
  └─ CoreWorker.run_once()
       ├─ build_series_catalog()          # collector.json + core.json
       ├─ BusConsumer.fetch_pending()     # multi-table SQLite bus
       ├─ OpsMonitor.on_point()           # primary: SPIKE / MISSING / …
       ├─ process_point() [optional]      # baseline L1/L2/L3 if series enabled
       ├─ OpsMonitor.evaluate_silence()   # gap detection with lag budget
       └─ write_core_cycle_report()       # CSV ledger + SQLite history
```

## Extension points

| Extension | How |
|-----------|-----|
| New baseline detector | `core/detectors/my.py` + `register_detector("id", detect)` in registry |
| New series | enable in `config/collector.json` (auto-discover) or `config/core.json` |
| Thresholds | `config/core.json` → `ops_monitor` / `defaults.detectors` |
| Future processors | implement `PointProcessor` under `core/processors/` and wire in worker |

## Key modules

- `catalog.py` — monitored series map (excludes WAF_POLICY)
- `ops_monitor.py` — point-change + missing-data state machine
- `pipeline.py` — baseline multi-detector + policy
- `stores.py` — detections / alerts / alert_history / ops_series_state
- `baseline_store.py` — O(1) indexed lookup
- `reports.py` — durable CSV ledger + snapshots
- `runner.py` — CLI (single-line status + alert panel)

## Guarantees

- Ops monitor runs even if baseline file is missing
- Corrupt ops state does not block startup
- One series failure does not abort the cycle


## Phase roadmap (monitoring maturity)

| Phase | Status | Module |
|------|--------|--------|
| 0 Taxonomy | done | `core/taxonomy.py`, `constants.py` |
| 1 Profiles + suggested thresholds | done | `core/profiles/`, `run_core.py profiles` |
| 2 Hard rules (zero/clip) | done | `core/rules/hard.py` |
| 3 Drift EWMA/CUSUM | done | `core/rules/drift.py`, `config.drift` |
| 4 Multi-window critical | done | `core/rules/multi_window.py`, `config.multi_window` |
| 5 Consensus / priority | done | `core/rules/priority.py` |
| 6 Alert feedback | done | `core/feedback.py`, CLI `feedback` |
| 7 Ops hardening (replay/health) | done | `core/replay.py`, `core/health.py` |
| 7b Regression snapshot/regress | done | `core/regression.py`, CLI `snapshot`/`regress` |
| 9 Apply profile suggestions | done (explicit CLI) | `core/profiles/apply.py`, CLI `apply-profiles` |

Config keys: `series_profiles`, `hard_rules`, `drift`, `multi_window`, `shadow_mode`, `feedback`, `alert_taxonomy`.


| 10 Web feedback API + UI | done | `/api/core/feedback`, dashboard TP/FP/Exp |
| 11 Shadow decision store | done | `core/shadow.py`, used by `regress` |

| 12 Feedback-driven threshold tune | done | `core/feedback_tune.py`, CLI `tune-feedback` |

## Configuration validation and dashboard writes

The Core config is validated at two boundaries: when the worker loads or hot-reloads
`config/core.json`, and when the dashboard saves a merged configuration document.
Known sections must retain their object/list/scalar shapes; numeric thresholds must be
finite, and bounded controls such as EWMA alpha must remain in range. Unknown keys
remain permitted for forward compatibility. A rejected dashboard save must happen
before backup creation or replacement, so the previous valid configuration stays
untouched.

## Action routing contract

Detector actions use the canonical action names `open`, `open_or_touch`, `touch`,
and `resolve`. Ops actions pass through multi-window severity filtering before the
atomic alert-store operation; HARD and DRIFT actions use the same alert-store action
dispatcher, with rule-aware fingerprints keeping independent rule families separate.
Webhook delivery occurs only after the corresponding alert transaction commits. The dispatcher rejects unknown or missing action names instead of silently skipping them; this causes the worker to retry/quarantine the source point rather than mark a lost alert as processed.


## Core dashboard override persistence

Per-series overrides are stored at `ops_monitor.series_overrides`. The dashboard must
hydrate its editor from that nested field and save it back only there. A legacy
top-level `series_overrides` response may be read for compatibility, but must not be
written as a second source of truth. The config POST route rejects non-object JSON
bodies rather than silently converting them into an empty configuration update.

## Baseline row integrity and retry boundaries

Baseline statistics are normalized before indexing. Null optional metrics remain null
so detectors can skip only the methods that need them; non-finite values, negative
dispersion/count values, fractional counts, and inconsistent ordered statistics are
excluded at row level and counted as `invalid_values` in source metadata.

The worker distinguishes optional detector computation failures from failures that
make an alert decision or persistence incomplete. HARD/DRIFT/OPS action-dispatch
failures reach the per-point retry ledger. Stateful OPS, DRIFT, multi-window and
baseline streak checkpoints are restored before retry, so the same timestamp can be
reprocessed without double-counting or losing an alert. Baseline multi-window gate
failures fail closed instead of opening an unconfirmed alert.

## Bus replay and collector metadata edge cases

Recent-point replay is bounded by the requested limit (including a zero limit), distributes
per-table quotas so the requested window is not unnecessarily under-filled, and resolves
equal timestamps deterministically by the highest row ID. Collector metadata is treated as
untrusted configuration: malformed bus blocks are ignored, table identifiers are restricted
to the bus-safe identifier format, explicit zero lag and priority values are preserved, and
string boolean values are normalized rather than treated as truthy by accident.

## Feedback tuning and retention safeguards

Feedback tuning skips series whose effective point-change detector is disabled and refuses
to apply a stale plan if the detector was disabled after planning. Empty idempotency keys
are treated as absent rather than as one shared unique key. Retention periods of zero mean
that the corresponding store is not pruned; maintenance scheduling itself requires a
positive interval.
