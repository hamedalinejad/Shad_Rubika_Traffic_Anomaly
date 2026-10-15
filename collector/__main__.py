"""python -m collector"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.runner import (
    cmd_init,
    cmd_status,
    cmd_smoke,
    cmd_run_once_stub,
    main_menu,
)


def main() -> None:
    args = sys.argv[1:]
    if not args:
        main_menu()
        return
    cmd = args[0].lower()
    if cmd in ("init",):
        cmd_init()
    elif cmd in ("status",):
        cmd_status()
    elif cmd in ("smoke",):
        cmd_smoke()
    elif cmd in ("run", "once"):
        cmd_run_once_stub()
    elif cmd in ("menu",):
        main_menu()
    else:
        print("Usage: python -m collector [init|status|smoke|run|menu]")
        sys.exit(1)


if __name__ == "__main__":
    main()
