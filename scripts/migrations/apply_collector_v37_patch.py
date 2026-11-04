#!/usr/bin/env python3
"""Archived one-time migration: apply the safe, idempotent v3.7 collector registry patch.

The registry is restored from the known-good v3.6 commit before this script
is run. This patch preserves all series, query files, bus tables, disabled
panels, and existing concurrency limits; it only updates the intended SHAD
field aliases and the documented collection schedule/freshness contract.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "config" / "collector.json"

SHAD_ALIASES = {
    "SHAD_RUBIKA_TRAFFIC_IN": [
        "Shad-Trraffic_IN",
        "Shad-Traffic_IN",
        "Shad-Trraffic",
        "Shad-Traffic",
        "value",
        "Value",
    ],
    "SHAD_RUBIKA_TRAFFIC_OUT": [
        "Shad-Traffic_OUT",
        "Shad-Trraffic_OUT",
        "Shad-Traffic",
        "Shad-Trraffic",
        "value",
        "Value",
    ],
}
SCHEDULE_FIELDS = {
    "phase_minute_mod": 0,
    "collect_delay_seconds": 25,
    "expected_lag_seconds": 300,
    "retry_lag_tolerance_seconds": 90,
}


def fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def main() -> int:
    if not PATH.is_file():
        return fail(f"Missing registry: {PATH}")

    try:
        raw = PATH.read_text(encoding="utf-8")
        if raw.strip() == "FILE_TOO_LARGE_USE_SHELL":
            return fail(
                "collector.json is the broken placeholder. Restore the known-good "
                "registry first with:\n"
                "  git show 93475e49cab4db356f748a21f0c2d151a99faa57:"
                "config/collector.json > config\\collector.json"
            )
        cfg = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return fail(f"Cannot read valid collector JSON: {exc}")

    if not isinstance(cfg, dict) or not isinstance(cfg.get("series"), list):
        return fail("Invalid registry structure: expected an object with a series array")

    by_id = {}
    for index, item in enumerate(cfg["series"]):
        if not isinstance(item, dict):
            return fail(f"series[{index}] must be an object")
        sid = str(item.get("series_id") or "").strip()
        if not sid:
            return fail(f"series[{index}].series_id is missing")
        if sid in by_id:
            return fail(f"Duplicate series_id: {sid}")
        by_id[sid] = item

    missing = sorted(set(SHAD_ALIASES) - set(by_id))
    if missing:
        return fail("Required SHAD traffic series are missing: " + ", ".join(missing))

    enabled_count = sum(item.get("enabled") is True for item in cfg["series"])
    if enabled_count != 30 or len(cfg["series"]) != 42:
        return fail(
            "Unexpected registry inventory; expected 42 series (30 enabled), "
            f"found {len(cfg['series'])} total / {enabled_count} enabled. "
            "Refusing to rewrite an unfamiliar registry."
        )

    for sid, aliases in SHAD_ALIASES.items():
        by_id[sid]["value_field_names"] = list(aliases)

    # Merge only the schedule keys owned by this patch. Preserve any future
    # per-series settings and apply the same contract to disabled entries so
    # later activation does not silently restore stale timing values.
    for item in cfg["series"]:
        schedule = item.get("schedule")
        if not isinstance(schedule, dict):
            schedule = {}
        schedule.update(SCHEDULE_FIELDS)
        item["schedule"] = schedule

    schedule = cfg.setdefault("schedule", {})
    if not isinstance(schedule, dict):
        return fail("schedule must be an object")
    schedule.update({
        "slot_seconds": 120,
        **SCHEDULE_FIELDS,
        "stale_slack_seconds": schedule.get("stale_slack_seconds", 120),
        "stale_error_slack_seconds": schedule.get("stale_error_slack_seconds", 300),
        "note": (
            "Iran wall-clock contract: samples are labelled on odd minutes "
            "(:01,:03,:05...). Poll at even-minute boundary +25s. Expected "
            "source lag is about 300s; retry tolerance is 90s. Stale "
            "warning/error thresholds remain separate."
        ),
    })

    poll = cfg.setdefault("poll", {})
    if not isinstance(poll, dict):
        return fail("poll must be an object")
    poll["freshness_retry_count"] = 4
    poll["freshness_retry_delay_seconds"] = 15

    # Deliberately preserve parallel.max_workers, max_per_endpoint and the
    # existing cycle budget. Raising Grafana concurrency without measurements
    # can overload the shared endpoint and is not a safe config-only fix.
    parallel = cfg.get("parallel")
    intake = cfg.get("intake")
    if not isinstance(parallel, dict) or not isinstance(intake, dict):
        return fail("parallel and intake objects are required; refusing to invent defaults")

    cfg["version"] = "3.7"
    cfg["description"] = (
        "Production collector registry v3.7: SHAD IN/OUT aliases corrected; "
        "30 enabled series; conservative bounded concurrency; Iran odd-minute "
        "sampling with about 5-minute structural lag."
    )

    rendered = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    # Validate the exact bytes before replacing the original file.
    validated = json.loads(rendered)
    if len(validated["series"]) != 42:
        return fail("Post-patch validation failed: series count changed")

    temp_path = None
    try:
        with NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n",
            dir=str(PATH.parent), prefix=".collector.", suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, PATH)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    print(
        "updated config/collector.json -> v3.7 "
        f"(series={len(cfg['series'])}, enabled={enabled_count}, "
        f"workers={parallel['max_workers']}, "
        f"per_endpoint={parallel['max_per_endpoint']}, "
        f"cycle_budget={intake.get('cycle_budget_seconds')}s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
