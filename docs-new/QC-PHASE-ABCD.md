# QC — PHASE A/B/C/D (pre D1.2 batch)

## Compile
- core worker/pipeline/stores/rules/config: OK
- canonical rules loaded: 3
- ops_monitor removed from core.json: OK
- baseline.auto_discover: false: OK

## PHASE A/B
- Registry, RawPoint, versioned baseline, active.json: DONE earlier

## PHASE C
- Canonical rules + EvaluationStore + system_status: DONE
- Parallel engines stubbed in worker: OK (no hard/drift import)

## PHASE D0
- /api/series, /api/points, evaluations, baselines, rules-config: implemented

## Residual risks
- Frontend pages are functional API consoles; visual polish continues in later D tasks
- Legacy CoreConfigPage retained as "legacy"
- evaluations table empty until Core loop writes
