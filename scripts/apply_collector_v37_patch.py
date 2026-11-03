#!/usr/bin/env python3
"""Apply live-collector v3.7 registry fixes to config/collector.json (local)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
path = ROOT / "config" / "collector.json"


def main() -> int:
    if not path.is_file():
        print(f"missing {path}", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8")
    if text.strip() == "FILE_TOO_LARGE_USE_SHELL":
        print(
            "config/collector.json is the broken placeholder. Restore first:\n"
            "  git checkout 93475e49cab4db356f748a21f0c2d151a99faa57 -- config/collector.json\n"
            "then re-run this script.",
            file=sys.stderr,
        )
        return 2
    cfg = json.loads(text)

    for s in cfg.get("series") or []:
        if not isinstance(s, dict):
            continue
        sid = s.get("series_id")
        if sid == "SHAD_RUBIKA_TRAFFIC_IN":
            s["value_field_names"] = [
                "Shad-Trraffic_IN",
                "Shad-Traffic_IN",
                "Shad-Trraffic",
                "Shad-Traffic",
                "value",
                "Value",
            ]
        elif sid == "SHAD_RUBIKA_TRAFFIC_OUT":
            s["value_field_names"] = [
                "Shad-Traffic_OUT",
                "Shad-Trraffic_OUT",
                "Shad-Traffic",
                "Shad-Trraffic",
                "value",
                "Value",
            ]

    parallel = cfg.setdefault("parallel", {})
    parallel["max_workers"] = 12
    parallel["max_per_endpoint"] = 6
    parallel["queue_timeout_seconds"] = 55
    parallel["note"] = (
        "Bounded pool sized for ~30 series on one Grafana. "
        "max_per_endpoint=6 keeps cycle under the 2-minute grid while allowing "
        "freshness retries without mass BUDGET SKIP."
    )

    intake = cfg.setdefault("intake", {})
    intake["cycle_budget_seconds"] = 115
    intake["prefer_priority_order"] = True
    intake["note"] = (
        "Series collected by priority. cycle_budget_seconds must stay under the "
        "120s grid so the next aligned collect is not delayed."
    )

    schedule = cfg.setdefault("schedule", {})
    schedule["slot_seconds"] = 120
    schedule["phase_minute_mod"] = 0
    schedule["collect_delay_seconds"] = 25
    schedule["expected_lag_seconds"] = 300
    schedule["retry_lag_tolerance_seconds"] = 90
    schedule["stale_slack_seconds"] = 120
    schedule["stale_error_slack_seconds"] = 300
    schedule["note"] = (
        "CONTRACT (Iran wall clock, no TZ conversion): "
        "Sample labels on odd minutes :01 :03 :05. "
        "At 00:10 collect expects 00:05 (~5 min structural lag). "
        "Polls fire on even-minute boundaries + collect_delay_seconds (25s). "
        "Publication usually 15-30s after fire; worst case ~2 minutes."
    )

    poll = cfg.setdefault("poll", {})
    poll["freshness_retry_count"] = 4
    poll["freshness_retry_delay_seconds"] = 15

    sched = {
        "phase_minute_mod": 0,
        "collect_delay_seconds": 25,
        "expected_lag_seconds": 300,
        "retry_lag_tolerance_seconds": 90,
    }
    for s in cfg.get("series") or []:
        if isinstance(s, dict) and s.get("enabled") is not False:
            s["schedule"] = dict(sched)

    cfg["version"] = "3.7"
    cfg["description"] = (
        "Production collector registry v3.7: SHAD IN/OUT field aliases fixed; "
        "parallel intake sized for 30 series; Iran odd-minute + 5-minute lag contract."
    )

    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"updated {path} -> version {cfg['version']}")
    print(
        f"parallel workers={parallel['max_workers']} "
        f"per_endpoint={parallel['max_per_endpoint']} "
        f"budget={intake['cycle_budget_seconds']}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
