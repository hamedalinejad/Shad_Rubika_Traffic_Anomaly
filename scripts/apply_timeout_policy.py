#!/usr/bin/env python3
"""Apply fail-fast timeout / retry policy to config/collector.json."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT / "config" / "collector.json"


def main() -> None:
    data = json.loads(COLLECTOR.read_text(encoding="utf-8"))
    data["poll"] = {
        "interval_seconds": int((data.get("poll") or {}).get("interval_seconds") or 120),
        "retry_count": 3,
        "retry_delay_seconds": 3,
        "max_consecutive_failures_warn": 3,
        "max_attempts": 3,
        "note": (
            "max_attempts = hard ceiling per panel per cycle (default 3). "
            "retry_count / freshness_retry_count cannot exceed max_attempts. "
            "Keep HTTP timeout low so hung queries fail fast."
        ),
        "freshness_retry_count": 3,
        "freshness_retry_delay_seconds": 5,
    }
    defaults = data.setdefault("defaults", {})
    defaults["timeout_seconds"] = 15
    for _name, endpoint in (data.get("endpoints") or {}).items():
        if isinstance(endpoint, dict):
            endpoint["timeout_seconds"] = 15
    COLLECTOR.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("updated", COLLECTOR)
    print("poll.max_attempts=", data["poll"]["max_attempts"])
    print("defaults.timeout_seconds=", defaults["timeout_seconds"])


if __name__ == "__main__":
    main()
