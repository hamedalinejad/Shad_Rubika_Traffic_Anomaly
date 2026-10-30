# Core architecture (operational)

> **Local NOC / single host.** Day-to-day: [docs/NOC_RUNBOOK.md](../docs/NOC_RUNBOOK.md), behavior: [docs/CORE.md](../docs/CORE.md).

## Pipeline

1. Bus (`data/bus`) — points from Collector
2. Worker batch — per series isolation
3. Ops monitor — point_change, missing, flatline
4. Optional baseline L1–L4 + hard/drift/multi-window
5. Alert store — open / touch / resolve + optional webhook after commit
6. Feedback / tune / maintenance — operator tools

## Action names

`open` | `open_or_touch` | `touch` | `resolve` — all routed; unknown actions raise.

## Config

`config/core.json` — hot-reloaded. Per-series overrides under `ops_monitor.series_overrides` and `series`.
