# Core architecture (product)

Path: Bus → worker → features → canonical rules (`live.value_threshold`, `live.change_pct_from_previous`, `baseline.median_deviation`) → EvaluationStore.

Dashboard reads evaluations / baselines / series / monitor-status only.
