#!/usr/bin/env python3
"""Merge Rubika regional + Keyhan series into config/collector.json."""
from __future__ import annotations
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT / "config" / "collector.json"
ADDITIONS = ROOT / "config" / "series_rubika_keyhan_additions.json"

def main() -> None:
    col = json.loads(COLLECTOR.read_text(encoding="utf-8"))
    if str(col.get("version", "")).startswith("4.1-BROKEN") or col.get("series") == []:
        raise SystemExit(
            "collector.json is empty/broken. First restore from git:\n"
            "  git checkout 1aedb4f70ca7480378bfb897c880c55f7c64e41f -- config/collector.json\n"
            "Then re-run this script."
        )
    add = json.loads(ADDITIONS.read_text(encoding="utf-8"))
    by_id = {s["series_id"]: s for s in col.get("series", [])}
    for sid in add.get("enable_series", []):
        if sid in by_id:
            by_id[sid]["enabled"] = True
            print("enabled", sid)
    for s in add.get("add_series", []):
        sid = s["series_id"]
        if sid in by_id:
            print("skip existing", sid)
            continue
        col["series"].append(s)
        by_id[sid] = s
        print("added", sid)
    col["version"] = "4.1"
    desc = col.get("description") or ""
    if "Keyhan Users" not in desc:
        col["description"] = desc + " | +Rubika regional sites + Keyhan Users (2026-11-08)"
    COLLECTOR.write_text(json.dumps(col, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"done: {len(col['series'])} series, version={col['version']}")

if __name__ == "__main__":
    main()
