"""Rebuild the two V4 baseline files from local Hot/Cold SQLite data only."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from collector_v4.collector import load_registry
from src.builder_v4 import Pipeline, now_ms


def main():
    success = True
    now = now_ms()
    for graph in load_registry()["graphs"]:
        pipe = Pipeline(graph)
        try:
            pipe.refresh(force=True, now=now)
            if not pipe.current:
                print(graph["graph_id"], "No eligible points. Run Collector V4 first.")
                success = False
                continue
            info = pipe.current["info"]
            print(f"{info['id']} | {info['rows']} observations | {info['weeks']} previous weeks | "
                  f"{info['state']} | 7-day scores {info['score']} | {pipe.path}")
        except Exception as exc:
            success = False
            print(graph["graph_id"], type(exc).__name__, str(exc), file=sys.stderr)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
