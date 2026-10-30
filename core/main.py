"""Core package entry used by some launchers (run_core / __main__)."""

from __future__ import annotations

import sys
from typing import Sequence

from .config import ConfigurationError
from .runner import main as runner_main


def main(argv: Sequence[str] | None = None) -> int:
    """Delegate to runner.main; map config errors to a clean non-zero exit."""
    try:
        if argv is not None:
            # runner.main currently reads sys.argv; keep compatible surface
            old = sys.argv
            try:
                sys.argv = [old[0], *list(argv)]
                runner_main()
            finally:
                sys.argv = old
        else:
            runner_main()
        return 0
    except ConfigurationError as exc:
        print(f"[FATAL] Configuration error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
