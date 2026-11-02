# Post-Migration Full Audit

**Scope:** align runtime with `docs-new/PURPOSE.md` + `task-all.md` (102/102 DONE).

## Compile / import

| Check | Result |
|-------|--------|
| py_compile main, run_*, core critical modules | OK |
| load_core_config → 3 canonical rules | OK |
| Worker / pipeline / EvaluationStore import | OK |
| phase_d_api rule config | OK |
| Registry series enabled | **28** (matches PURPOSE current domain) |
| SHAD_RUBIKA_TRAFFIC / SESSIONS present | OK |

## Bugs found and fixed in this audit

1. **cmd_health missing** after runner CLI trim → restored `cmd_health` using `build_health_report`.
2. **core/rules/__init__.py** still lazy-imported deleted hard/drift/multi_window → now exports canonical only.
3. **core/health.py** still called feedback/feedback_tune → marked retired, no import.
4. **core/worker.py** maintenance path imported deleted module → short-circuit retired.
5. **core/stores.py** notify import → guarded / retired.

## Architecture alignment with 7 goals

| Goal | Status | Notes |
|------|--------|-------|
| 1 Live Grafana ingest | OK | collector + bus |
| 2 Raw history immutable | OK | collector bus tables; historical parquet separate |
| 3 Baseline manual/auto | OK | main.py options 6/11; versioned baseline |
| 4 LIVE rules | OK | value_threshold, change_pct_from_previous |
| 5 BASELINE rules | OK | median_deviation + active baseline |
| 6 Evaluation unit | OK | EvaluationStore + pipeline evaluate_all_canonical |
| 7 Dashboard no independent detect | OK | 5-page UI; formal APIs only |

## Residual risks (non-blocking / cleanup)

1. **DetectionStore still written** alongside EvaluationStore — dual path; PURPOSE prefers Evaluation as SoT. Future: stop writing detections or treat as legacy.
2. **core/config.py** still contains validators/defaults for retired engines (ops_monitor, feedback, l2/l3/l4) — dead code, not loaded keys.
3. **tests/** still import deleted modules — inventory-only per PURPOSE; not executed in product path.
4. **config/detection.json** and **src/config.py** legacy detection thresholds — unused by Core canonical path.
5. **core/processors** docstring mentions forecast/EWMA — documentation only, not active.
6. **config/core.json** may still contain descriptive notes for retired shadow/experimental fields — review optional.
7. **Frontend polish** — PhaseDPages is functional console UI; not a visual redesign.
8. **Empty .github/** directory may remain after workflow deletion.

## Operator runbook (aligned README)

```bat
bin\python\python.exe run_collector.py loop
bin\python\python.exe run_core.py loop
bin\python\python.exe run_dashboard.py --host 0.0.0.0 --port 8765
```

Historical/Baseline: `python main.py`

## Verdict

Migration is **functionally complete** for the seven product goals. Critical post-delete import breaks were repaired. Residual items are dead code / dual-write hygiene, not blockers for NOC local use.
