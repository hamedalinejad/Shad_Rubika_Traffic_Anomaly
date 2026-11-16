#!/usr/bin/env python3
"""Patch collector/runner.py for max 3 attempts and no retry inflation."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "collector" / "runner.py"

OLD_LIMIT = '''def _freshness_attempt_limit(
    cycle_budget_seconds: float,
    retry_delay_seconds: float,
    configured_minimum: int,
) -> int:
    """Calculate enough attempts to use the cycle window without crossing its deadline."""
    delay = max(2.0, float(retry_delay_seconds))
    window_attempts = max(
        1,
        min(20, int(max(0.0, float(cycle_budget_seconds) - 1.0) // delay) + 1),
    )
    return max(1, int(configured_minimum), window_attempts)
'''

NEW_LIMIT = '''def _freshness_attempt_limit(
    cycle_budget_seconds: float,
    retry_delay_seconds: float,
    configured_minimum: int,
) -> int:
    """Bound attempts by config and remaining cycle window; never exceed the configured cap."""
    delay = max(2.0, float(retry_delay_seconds))
    configured = max(1, int(configured_minimum))
    window_attempts = max(
        1,
        min(20, int(max(0.0, float(cycle_budget_seconds) - 1.0) // delay) + 1),
    )
    # Cap at configured value so cycle budget cannot inflate retries (was causing 10+ waits on timeout).
    return max(1, min(configured, window_attempts))
'''

OLD_ERR = '''        error_retries = max(1, min(8, int(poll.get("retry_count") or 2))) if with_retry else 1
    except (TypeError, ValueError):
        error_retries = 2 if with_retry else 1
    try:
        freshness_retries = max(1, min(12, int(poll.get("freshness_retry_count") or 5))) if with_retry else 1
    except (TypeError, ValueError):
        freshness_retries = 5 if with_retry else 1
'''

NEW_ERR = '''        error_retries = max(1, min(3, int(poll.get("retry_count") or 3))) if with_retry else 1
    except (TypeError, ValueError):
        error_retries = 3 if with_retry else 1
    try:
        freshness_retries = max(1, min(3, int(poll.get("freshness_retry_count") or 3))) if with_retry else 1
    except (TypeError, ValueError):
        freshness_retries = 3 if with_retry else 1
'''

OLD_RETRIES = '''    freshness_attempt_limit = (
        _freshness_attempt_limit(cycle_budget, freshness_delay, freshness_retries)
        if with_retry else 1
    )
    # One shared attempt loop handles transport and freshness retries. The
    # monotonic deadline below remains the final authority for every panel.
    retries = (freshness_attempt_limit + error_retries) if with_retry else 1
'''

NEW_RETRIES = '''    freshness_attempt_limit = (
        _freshness_attempt_limit(cycle_budget, freshness_delay, freshness_retries)
        if with_retry else 1
    )
    # Hard ceiling on total per-panel attempts in one cycle (transport + freshness).
    # Default 3: fail fast on slow/timing-out Grafana queries instead of stacking waits.
    try:
        max_attempts = max(1, min(8, int(poll.get("max_attempts") or 3)))
    except (TypeError, ValueError):
        max_attempts = 3
    # One shared attempt loop handles transport and freshness retries. The
    # monotonic deadline below remains the final authority for every panel.
    stacked = (freshness_attempt_limit + error_retries) if with_retry else 1
    retries = min(max_attempts, stacked) if with_retry else 1
'''


def main() -> None:
    text = RUNNER.read_text(encoding="utf-8")
    for label, old, new in (
        ("freshness_limit", OLD_LIMIT, NEW_LIMIT),
        ("error_caps", OLD_ERR, NEW_ERR),
        ("max_attempts", OLD_RETRIES, NEW_RETRIES),
    ):
        if old not in text:
            if "max_attempts" in text and label == "max_attempts":
                print("already applied:", label)
                continue
            if "never exceed the configured cap" in text and label == "freshness_limit":
                print("already applied:", label)
                continue
            if "min(3, int(poll.get(\"retry_count\")" in text and label == "error_caps":
                print("already applied:", label)
                continue
            raise SystemExit(f"pattern not found: {label}")
        text = text.replace(old, new, 1)
        print("applied:", label)
    RUNNER.write_text(text, encoding="utf-8")
    print("wrote", RUNNER)


if __name__ == "__main__":
    main()
