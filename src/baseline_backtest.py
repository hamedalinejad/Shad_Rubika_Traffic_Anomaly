"""Backtest / quality validation for a saved Formula V4 walk-forward artifact.

Reads a Baseline Builder artifact CSV (``baseline_v3_walk_forward_*.csv``) and
reports calibration quality per (series, weekday_index, 30-minute clock bin),
including an explicit Friday-vs-Saturday comparison so operators can verify
that ``جمعه ۰۹:۳۰`` is calibrated against ``جمعه هفته قبل`` and not against
``شنبه ۰۹:۳۰``.

Outputs a JSON report under ``data/reports/baseline_backtest/`` with:
  * per-group coverage @ 50/80/95, mean width, MAE, s95 stats, outside counts
  * weekday-level summary (how well each weekday is calibrated)
  * a Friday-vs-weekday and Saturday-vs-weekday gap table

Run:
    python src/baseline_backtest.py --artifact data/reports/.../baseline_v3_walk_forward_....csv
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Allow running as a script from the project root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # Project-local Tehran tz.
    from core.features import IRAN
except Exception:  # pragma: no cover
    IRAN = timezone(timedelta(hours=3, minutes=30))

BANDS = (50, 80, 95)
DAY_NAMES_FA = {0: "شنبه", 1: "یکشنبه", 2: "دوشنبه", 3: "سه‌شنبه", 4: "چهارشنبه", 5: "پنجشنبه", 6: "جمعه"}


def _project_weekday_index(ts_ms: int) -> int:
    """Map a Tehran local timestamp to the project weekday index (Sat=0..Fri=6)."""
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
    py = dt.weekday()  # Mon=0..Sun=6
    # project: Sat=0, Sun=1, Mon=2 ... Fri=6
    return {5: 0, 6: 1, 0: 2, 1: 3, 2: 4, 3: 5, 4: 6}[py]


def _half_hour_bin(ts_ms: int) -> int:
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
    return (dt.hour * 60 + dt.minute) // 30


def _load_rows(artifact_path: Path) -> list[dict]:
    rows: list[dict] = []
    with artifact_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                row["_ts"] = int(row["timestamp_ms"])
                row["_value"] = float(row.get("value_raw") or row.get("value") or "nan")
                row["_expected"] = float(row["expected"])
                for band in BANDS:
                    row[f"_lo{band}"] = float(row[f"lower_{band}"])
                    row[f"_hi{band}"] = float(row[f"upper_{band}"])
                row["_s95"] = float(row.get("s95") or "nan")
                row["_status"] = row.get("status", "")
                row["_wd"] = _project_weekday_index(row["_ts"])
                row["_hh"] = _half_hour_bin(row["_ts"])
                rows.append(row)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
    return rows


def _group_stats(rows: list[dict], key_fn) -> list[dict]:
    groups: dict[tuple, dict] = defaultdict(
        lambda: {
            "n": 0, "in50": 0, "in80": 0, "in95": 0,
            "width50": 0.0, "width80": 0.0, "width95": 0.0,
            "mae": 0.0, "abs_err_sum": 0.0, "value_sum": 0.0,
            "s95_sum": 0.0, "s95_count": 0, "s95_max": 0.0,
            "outside95": 0,
        }
    )
    for r in rows:
        if r["_status"] != "READY":
            continue
        if not all(math.isfinite(x) for x in (r["_value"], r["_expected"])):
            continue
        key = key_fn(r)
        g = groups[key]
        g["n"] += 1
        err = abs(r["_value"] - r["_expected"])
        g["abs_err_sum"] += err
        g["mae"] = g["abs_err_sum"] / g["n"]
        g["value_sum"] += r["_value"]
        for band in BANDS:
            lo, hi = r[f"_lo{band}"], r[f"_hi{band}"]
            if math.isfinite(lo) and math.isfinite(hi) and 0 <= lo <= hi:
                width = hi - lo
                if band == 50:
                    g["width50"] += width
                elif band == 80:
                    g["width80"] += width
                else:
                    g["width95"] += width
                if lo <= r["_value"] <= hi:
                    if band == 50:
                        g["in50"] += 1
                    elif band == 80:
                        g["in80"] += 1
                    else:
                        g["in95"] += 1
                else:
                    g["outside95"] += 1
        if math.isfinite(r["_s95"]):
            g["s95_sum"] += r["_s95"]
            g["s95_count"] += 1
            g["s95_max"] = max(g["s95_max"], abs(r["_s95"]))

    out: list[dict] = []
    for key, g in groups.items():
        n = g["n"]
        if n == 0:
            continue
        out.append({
            "n": n,
            "coverage50": round(g["in50"] / n, 4),
            "coverage80": round(g["in80"] / n, 4),
            "coverage95": round(g["in95"] / n, 4),
            "mean_width50": round(g["width50"] / n, 4),
            "mean_width80": round(g["width80"] / n, 4),
            "mean_width95": round(g["width95"] / n, 4),
            "mae": round(g["mae"], 4),
            "wape": round(g["abs_err_sum"] / g["value_sum"], 4) if g["value_sum"] else None,
            "outside95_count": g["outside95"],
            "outside95_rate": round(g["outside95"] / n, 4),
            "s95_mean": round(g["s95_sum"] / g["s95_count"], 4) if g["s95_count"] else None,
            "s95_max": round(g["s95_max"], 4) if g["s95_count"] else None,
        })
    return out


def evaluate(artifact_path: Path) -> dict:
    rows = _load_rows(artifact_path)
    if not rows:
        raise ValueError(f"No readable rows in artifact: {artifact_path}")

    series_ids = {str(r.get("series_id") or "") for r in rows if r.get("series_id")}
    series_id = next(iter(series_ids)) if len(series_ids) == 1 else "mixed"

    # Per (weekday, half-hour bin) group.
    by_wd_hh = _group_stats(rows, lambda r: (r["_wd"], r["_hh"]))

    # Per weekday summary (aggregate across half-hour bins).
    by_weekday: dict[int, dict] = defaultdict(
        lambda: {"n": 0, "abs_err_sum": 0.0, "value_sum": 0.0,
                 "in95": 0, "outside95": 0,
                 "w50_sum": 0.0, "w95_sum": 0.0, "w50_n": 0, "w95_n": 0}
    )
    for r in rows:
        if r["_status"] != "READY":
            continue
        if not all(math.isfinite(x) for x in (r["_value"], r["_expected"])):
            continue
        g = by_weekday[r["_wd"]]
        g["n"] += 1
        g["abs_err_sum"] += abs(r["_value"] - r["_expected"])
        g["value_sum"] += r["_value"]
        for band in BANDS:
            lo, hi = r[f"_lo{band}"], r[f"_hi{band}"]
            if math.isfinite(lo) and math.isfinite(hi) and 0 <= lo <= hi:
                if band == 50:
                    g["w50_sum"] += hi - lo
                    g["w50_n"] += 1
                elif band == 95:
                    g["w95_sum"] += hi - lo
                    g["w95_n"] += 1
                if lo <= r["_value"] <= hi and band == 95:
                    g["in95"] += 1
            elif band == 95:
                g["outside95"] += 1

    weekday_summary = []
    for wd in range(7):
        g = by_weekday.get(wd)
        if not g or g["n"] == 0:
            continue
        weekday_summary.append({
            "weekday_index": wd,
            "weekday": DAY_NAMES_FA[wd],
            "n": g["n"],
            "coverage95": round(g["in95"] / g["n"], 4),
            "outside95_rate": round(g["outside95"] / g["n"], 4),
            "mae": round(g["abs_err_sum"] / g["n"], 4),
            "wape": round(g["abs_err_sum"] / g["value_sum"], 4) if g["value_sum"] else None,
            "mean_width95": round(g["w95_sum"] / g["w95_n"], 4) if g["w95_n"] else None,
            "mean_width50": round(g["w50_sum"] / g["w50_n"], 4) if g["w50_n"] else None,
        })

    # Global summary.
    ready = [r for r in rows if r["_status"] == "READY"
             and all(math.isfinite(x) for x in (r["_value"], r["_expected"]))]
    global_stats = {}
    if ready:
        n = len(ready)
        global_stats = {
            "n": n,
            "mae": round(sum(abs(r["_value"] - r["_expected"]) for r in ready) / n, 4),
            "wape": round(sum(abs(r["_value"] - r["_expected"]) for r in ready) / sum(r["_value"] for r in ready), 4) if sum(r["_value"] for r in ready) else None,
        }
        for band in BANDS:
            inside = sum(
                1 for r in ready
                if math.isfinite(r[f"_lo{band}"]) and math.isfinite(r[f"_hi{band}"])
                and 0 <= r[f"_lo{band}"] <= r[f"_hi{band}"]
                and r[f"_lo{band}"] <= r["_value"] <= r[f"_hi{band}"]
            )
            widths = [r[f"_hi{band}"] - r[f"_lo{band}"] for r in ready
                      if math.isfinite(r[f"_lo{band}"]) and math.isfinite(r[f"_hi{band}"])]
            global_stats[f"coverage{band}"] = round(inside / n, 4)
            global_stats[f"mean_width{band}"] = round(sum(widths) / len(widths), 4) if widths else None

    # Explicit Friday vs Saturday vs typical weekday comparison.
    friday = next((w for w in weekday_summary if w["weekday_index"] == 6), None)
    saturday = next((w for w in weekday_summary if w["weekday_index"] == 0), None)
    other_weekdays = [w for w in weekday_summary if w["weekday_index"] not in (0, 6)]

    def _avg(field):
        vals = [w[field] for w in other_weekdays if w.get(field) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    comparison = {
        "friday": friday,
        "saturday": saturday,
        "typical_weekday_avg": {
            "mae": _avg("mae"),
            "coverage95": _avg("coverage95"),
            "outside95_rate": _avg("outside95_rate"),
            "mean_width95": _avg("mean_width95"),
        },
        "friday_vs_typical": {},
        "saturday_vs_typical": {},
    }
    for label, wk in (("friday_vs_typical", friday), ("saturday_vs_typical", saturday)):
        if wk:
            comparison[label] = {
                "mae_delta": round(wk["mae"] - comparison["typical_weekday_avg"]["mae"], 4) if wk.get("mae") is not None and comparison["typical_weekday_avg"]["mae"] is not None else None,
                "coverage95_delta": round(wk["coverage95"] - comparison["typical_weekday_avg"]["coverage95"], 4) if wk.get("coverage95") is not None and comparison["typical_weekday_avg"]["coverage95"] is not None else None,
                "outside95_rate_delta": round(wk["outside95_rate"] - comparison["typical_weekday_avg"]["outside95_rate"], 4) if wk.get("outside95_rate") is not None and comparison["typical_weekday_avg"]["outside95_rate"] is not None else None,
            }

    report = {
        "artifact": str(artifact_path),
        "series_id": series_id,
        "rows_total": len(rows),
        "rows_ready": len(ready),
        "global": global_stats,
        "weekday_summary": weekday_summary,
        "weekday_vs_halfhour_groups": by_wd_hh,
        "friday_vs_saturday": comparison,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    return report


def save_report(report: dict, out_dir: Path | None = None) -> Path:
    out_dir = out_dir or (ROOT / "data" / "reports" / "baseline_backtest")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    latest = out_dir / "baseline_backtest_latest.json"
    versioned = out_dir / f"baseline_backtest_{stamp}.json"
    body = dict(report)
    for target in (latest, versioned):
        target.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return latest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", required=True, help="Path to Formula V4 artifact CSV.")
    parser.add_argument("--out-dir", default=None, help="Output report directory.")
    args = parser.parse_args(argv)

    artifact_path = Path(args.artifact)
    if not artifact_path.is_file():
        print(f"Artifact not found: {artifact_path}", file=sys.stderr)
        return 2

    report = evaluate(artifact_path)
    report_path = save_report(report, Path(args.out_dir) if args.out_dir else None)
    print(json.dumps({
        "series_id": report["series_id"],
        "rows_total": report["rows_total"],
        "rows_ready": report["rows_ready"],
        "global_mae": report["global"].get("mae"),
        "global_coverage95": report["global"].get("coverage95"),
        "report": str(report_path),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
