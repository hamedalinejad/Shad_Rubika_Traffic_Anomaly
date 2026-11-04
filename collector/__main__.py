"""python -m collector | python run_collector.py [cmd]"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.runner import (
    cmd_init,
    cmd_status,
    cmd_ping,
    cmd_once,
    cmd_loop,
    cmd_recent,
    cmd_events,
    main_menu,
)


def _parse_positive_limit(args: list[str], command: str, default: int) -> int:
    if len(args) > 2:
        raise ValueError(f"{command} accepts at most one numeric limit")
    if len(args) == 1:
        return default
    try:
        value = int(args[1])
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{command} limit must be a positive integer, got {args[1]!r}") from exc
    if value < 1:
        raise ValueError(f"{command} limit must be greater than zero")
    return value


def main() -> None:
    args = sys.argv[1:]
    if not args:
        main_menu()
        return
    cmd = args[0].lower()
    if cmd == "init":
        cmd_init()
    elif cmd == "status":
        cmd_status()
    elif cmd == "ping":
        cmd_ping()
    elif cmd == "once":
        cmd_once()
    elif cmd == "loop":
        cmd_loop()
    elif cmd == "recent":
        try:
            limit = _parse_positive_limit(args, "recent", 15)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            sys.exit(2)
        cmd_recent(limit)
    elif cmd == "events":
        try:
            limit = _parse_positive_limit(args, "events", 30)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            sys.exit(2)
        cmd_events(limit)
    elif cmd == "menu":
        main_menu()
    else:
        print("Usage: python run_collector.py [init|status|ping|once|loop|recent|events|menu]")
        sys.exit(1)


if __name__ == "__main__":
    main()
