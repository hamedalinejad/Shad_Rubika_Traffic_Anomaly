#!/usr/bin/env python3
"""Rebuild config/collector.json from config/collector_parts/part_*.txt"""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[1]
PART_DIR = ROOT / "config" / "collector_parts"
OUT = ROOT / "config" / "collector.json"

def main():
    parts = sorted(PART_DIR.glob("part_*.txt"))
    if not parts:
        raise SystemExit(f"No parts in {PART_DIR}")
    data = "".join(p.read_text(encoding="utf-8") for p in parts)
    obj = json.loads(data)  # validate
    OUT.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} with {len(obj.get('series', []))} series (version={obj.get('version')})")

if __name__ == "__main__":
    main()
