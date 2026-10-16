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
        n = int(args[1]) if len(args) > 1 else 15
        cmd_recent(n)
    elif cmd == "events":
        n = int(args[1]) if len(args) > 1 else 30
        cmd_events(n)
    elif cmd == "menu":
        main_menu()
    else:
        print("Usage: python run_collector.py [init|status|ping|once|loop|recent|events|menu]")
        sys.exit(1)


if __name__ == "__main__":
    main()
