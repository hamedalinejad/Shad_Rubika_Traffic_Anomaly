"""CLI for Core worker — single-line live status + clear alert panels."""

from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime, timezone
from typing import Any

from core.config import load_core_config, resolve_path
from core.worker import CoreWorker

try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.text import Text
    from rich import box

    _RICH = Console(highlight=False, soft_wrap=False)
except Exception:  # pragma: no cover
    _RICH = None


def _term_width() -> int:
    try:
        return max(80, shutil.get_terminal_size(fallback=(100, 24)).columns)
    except Exception:
        return 100


def _utc_clock() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _alert_detail(row: dict) -> dict:
    try:
        value = row.get("detail_json") or "{}"
        if isinstance(value, dict):
            return value
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _severity_rank(sev: str) -> int:
    s = (sev or "").lower()
    if s == "critical":
        return 0
    if s == "warning":
        return 1
    return 2


def _sort_alerts(rows: list[dict]) -> list[dict]:
    try:
        from core.rules.priority import sort_open_alerts
        return sort_open_alerts(rows)
    except Exception:
        return sorted(
            rows,
            key=lambda r: (
                _severity_rank(str(r.get("severity") or "")),
                str(r.get("direction") or ""),
                str(r.get("series_id") or ""),
            ),
        )


def _fingerprint_open(rows: list[dict]) -> tuple:
    items = []
    for r in rows:
        items.append(
            (
                str(r.get("fingerprint") or r.get("series_id")),
                str(r.get("direction") or ""),
                str(r.get("severity") or ""),
                str(r.get("title") or ""),
            )
        )
    return tuple(sorted(items))


def _write_status_line(text: str) -> None:
    width = _term_width()
    line = text.replace("\n", " ").replace("\r", " ")
    if len(line) >= width:
        line = line[: max(0, width - 2)] + "…"
    else:
        line = line.ljust(width - 1)
    sys.stdout.write("\r" + line)
    sys.stdout.flush()


def _end_status_line() -> None:
    sys.stdout.write("\n")
    sys.stdout.flush()


def _print_stats_line(stats: dict, *, prefix: str = "") -> str:
    bus = stats.get("bus") or {}
    return (
        f"{prefix}"
        f"fetched={stats.get('fetched', 0)} "
        f"proc={stats.get('processed', 0)} "
        f"ops={stats.get('ops_actions', 0)} "
        f"pend={bus.get('pending', 0)} "
        f"open={stats.get('open_alerts', 0)} "
        f"crit={stats.get('open_critical', 0)} "
        f"warn={stats.get('open_warning', 0)} "
        f"series={stats.get('monitored_series', 0)} "
        f"err={stats.get('errors', 0)}"
    )


def _render_alerts_panel(rows: list[dict], *, title: str | None = None) -> None:
    """Render OPEN alerts with full why/threshold evidence (latest snapshot)."""
    rows = _sort_alerts(rows)
    n = len(rows)
    crit = sum(1 for r in rows if str(r.get("severity") or "").lower() == "critical")
    warn = sum(1 for r in rows if str(r.get("severity") or "").lower() == "warning")
    header = title or f"OPEN ALERTS  ·  total={n}  critical={crit}  warning={warn}"

    def _detail(row: dict) -> dict:
        raw = row.get("detail") or row.get("detail_json") or {}
        if isinstance(raw, str):
            try:
                import json
                raw = json.loads(raw)
            except Exception:
                raw = {}
        return raw if isinstance(raw, dict) else {}

    def _evidence(row: dict) -> list[str]:
        d = _detail(row)
        lines: list[str] = []
        expl = d.get("explanation") or row.get("title")
        if expl:
            lines.append(str(expl)[:220])
        bits = []
        for key, label in (
            ("percent_change", "Δ%"),
            ("percent_vs_median", "Δ%med"),
            ("threshold_applied_pct", "thr"),
            ("threshold_high_pct", "thr+"),
            ("threshold_low_pct", "thr-"),
            ("over_threshold_pp", "over"),
            ("median", "median"),
            ("missed_slots", "missed"),
            ("streak", "hits"),
            ("agree", "methods"),
        ):
            if d.get(key) is None:
                continue
            val = d.get(key)
            if isinstance(val, float):
                if "pct" in key or key.startswith("Δ") or key == "over_threshold_pp" or "percent" in key:
                    bits.append(f"{label}={val:+.1f}" if val >= 0 or "thr" in label else f"{label}={val:.1f}")
                else:
                    bits.append(f"{label}={val:,.0f}")
            else:
                bits.append(f"{label}={val}")
        if bits:
            lines.append("  " + " · ".join(bits[:8]))
        return lines

    if _RICH is not None:
        table = Table(
            title=header,
            show_header=True,
            header_style="bold cyan",
            border_style="bright_black",
            title_style="bold white on dark_blue",
            expand=True,
            pad_edge=False,
        )
        table.add_column("SEV", style="bold", width=8)
        table.add_column("DIR", width=11)
        table.add_column("SERIES", style="cyan", max_width=28, overflow="ellipsis")
        table.add_column("WHY / THRESHOLD", overflow="fold")
        table.add_column("LAST", width=20)
        for row in rows:
            sev = str(row.get("severity") or "none").lower()
            sev_style = "bold red" if sev == "critical" else ("bold yellow" if sev == "warning" else "dim")
            series = str(row.get("series_id") or "")
            direction = str(row.get("direction") or "")
            why = "\n".join(_evidence(row)) or str(row.get("title") or "")
            last = str(row.get("last_seen_utc") or "")
            table.add_row(
                f"[{sev_style}]{sev.upper()}[/]",
                direction,
                series,
                why,
                last,
            )
        _RICH.print(table)
        return

    bar = "═" * 78
    print()
    print(bar)
    print(f"  {header}")
    print(bar)
    if not rows:
        print("  (none)")
        print(bar)
        return
    for row in rows:
        sev = str(row.get("severity") or "none").upper()
        direction = str(row.get("direction") or "")
        series = str(row.get("series_id") or "")
        print(f"  ▸ [{sev:8}]  {direction:11}  {series}")
        for line in _evidence(row):
            print(f"      {line}")
        print(f"      first={row.get('first_seen_utc')}  last={row.get('last_seen_utc')}")
        print("  " + ("─" * 74))
    print(bar)


def cmd_status() -> None:
    cfg = load_core_config()
    w = CoreWorker(cfg)
    tables = w._tables()
    aggregate = {"total": 0, "pending": 0, "processed": 0}
    for table in tables:
        stats = w.bus.stats(table)
        for key in aggregate:
            aggregate[key] += int(stats.get(key, 0))
    open_rows = w.alerts.open_alerts(5000)
    critical = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "critical")
    warning = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "warning")
    ops_cfg = cfg.get("ops_monitor") or {}
    change = ops_cfg.get("point_change") or {}
    missing = ops_cfg.get("missing_data") or {}

    if _RICH is not None:
        _RICH.print(Panel.fit(
            f"[bold]CORE · ALL-SERIES OPERATIONS MONITOR[/bold]\n"
            f"config v{cfg.get('version')} · tables={len(tables)} · monitored={len(w._catalog)}\n"
            f"bus total={aggregate['total']:,} pending={aggregate['pending']:,} processed={aggregate['processed']:,}\n"
            f"ops={'ON' if ops_cfg.get('enabled', True) else 'OFF'} · "
            f"point-change +{change.get('high_pct', 20)}%/{change.get('low_pct', -20)}% · "
            f"missing warn={missing.get('warn_after_missed_slots', 1)} crit={missing.get('critical_after_missed_slots', 2)}\n"
            f"[bold red]critical={critical}[/]  [bold yellow]warning={warning}[/]  open={len(open_rows)}",
            border_style="cyan",
        ))
    else:
        print("╔" + "═" * 74 + "╗")
        print("║  CORE · ALL-SERIES OPERATIONS + BASELINE".ljust(75) + "║")
        print("╚" + "═" * 74 + "╝")
        print(f"  Config              : v{cfg.get('version')}")
        print(f"  Collector tables    : {len(tables)}")
        print(f"  Bus total/pending   : {aggregate['total']:,} / {aggregate['pending']:,}")
        print(f"  Bus processed       : {aggregate['processed']:,}")
        print(f"  Monitored series    : {len(w._catalog)}")
        print(f"  Operations monitor  : {'ON' if ops_cfg.get('enabled', True) else 'OFF'}")
        print(f"  Open alerts         : {len(open_rows)}  (critical={critical} warning={warning})")
        print("=" * 76)

    if open_rows:
        _render_alerts_panel(open_rows)


def _load_baseline_soft(w: CoreWorker) -> None:
    if not (w.cfg.get("baseline_detect") or {}).get("enabled", True):
        print("  Baseline detectors disabled; operational monitor remains enabled.")
        return
    try:
        w.baseline.load()
        print("  Optional baseline loaded.")
    except Exception as exc:
        print(f"  WARN: optional baseline unavailable ({type(exc).__name__}: {exc})")
        print("  Primary all-series operational monitor will continue.")


def cmd_once() -> None:
    w = CoreWorker()
    print("CORE RUN ONCE")
    _load_baseline_soft(w)
    stats = w.run_once()
    print("  " + _print_stats_line(stats))
    open_rows = w.alerts.open_alerts(100)
    if open_rows:
        _render_alerts_panel(open_rows)


def cmd_loop() -> None:
    """Live loop: one updating status line; alert panel only when OPEN set changes."""
    w = CoreWorker()
    print()
    print("╔" + "═" * 74 + "╗")
    print("║  CORE LOOP · ops + multi-panel baseline".ljust(75) + "║")
    print(
        f"║  poll={w.poll_seconds:g}s  batch={w.batch_size}  series={len(w._catalog)}".ljust(75)
        + "║"
    )
    print("║  status line = live · panel below = alert set CHANGED (not every cycle)".ljust(75) + "║")
    print("╚" + "═" * 74 + "╝")
    print("  Status line updates in-place. Alert list prints only when OPEN set changes.")
    print("  Ctrl+C to stop safely.")
    print("=" * 76)
    _load_baseline_soft(w)

    last_fp: tuple | None = None
    cycle = 0
    try:
        while True:
            started = time.monotonic()
            cycle += 1
            try:
                stats = w.run_once()
            except Exception as exc:
                _end_status_line()
                print(f"CORE CYCLE ERROR: {type(exc).__name__}: {exc}")
                elapsed = time.monotonic() - started
                time.sleep(max(0.5, w.poll_seconds - elapsed))
                continue

            open_rows = w.alerts.open_alerts(5000)
            open_n = int(stats.get("open_alerts", len(open_rows)))
            crit_n = int(stats.get("open_critical", sum(
                1 for r in open_rows if str(r.get("severity") or "").lower() == "critical"
            )))
            warn_n = int(stats.get("open_warning", sum(
                1 for r in open_rows if str(r.get("severity") or "").lower() == "warning"
            )))

            flag = "CRIT" if crit_n else ("WARN" if warn_n else "OK")
            reload_mark = "  ⟳CFG" if stats.get("config_reloaded") else ""
            status = (
                f"● {flag}  {_utc_clock()}  cyc={cycle}  "
                f"{_print_stats_line(stats)}  "
                f"open={open_n} crit={crit_n} warn={warn_n}{reload_mark}"
            )
            if stats.get("config_reloaded"):
                _end_status_line()
                print("  ⟳  core.json hot-reloaded — new thresholds active (no restart).")
            _write_status_line(status)

            fp = _fingerprint_open(open_rows)
            if fp != last_fp:
                _end_status_line()
                if open_rows:
                    print()
                    _render_alerts_panel(
                        open_rows,
                        title=(
                            f"OPEN ALERTS CHANGED  ·  total={open_n}  "
                            f"critical={crit_n}  warning={warn_n}"
                        ),
                    )
                else:
                    print()
                    print("  ✓  CLEAR — no open alerts (previous set resolved).")
                    print()
                last_fp = fp
                _write_status_line(status)

            elapsed = time.monotonic() - started
            time.sleep(max(0.5, w.poll_seconds - elapsed))
    except KeyboardInterrupt:
        _end_status_line()
        print("Core loop stopped.")


def cmd_alerts() -> None:
    w = CoreWorker()
    rows = w.alerts.open_alerts(200)
    _render_alerts_panel(rows, title=f"OPEN CORE ALERTS · {len(rows)}")


def cmd_history() -> None:
    w = CoreWorker()
    rows = w.alerts.alert_history(50)
    print("=" * 92)
    print(f"CORE ALERT TRANSITIONS · {len(rows)}")
    print("=" * 92)
    if not rows:
        print("  No alert transitions stored yet.")
        return
    for row in rows:
        print(
            f"[{row.get('event_type', 'EVENT'):11}] "
            f"[{str(row.get('severity') or 'none').upper():8}] "
            f"{row.get('title') or row.get('series_id')} | {row.get('created_at_utc')}"
        )
        detail = _alert_detail(row)
        if detail.get("percent_change") is not None:
            try:
                print(f"             change={float(detail['percent_change']):+.1f}%")
            except (TypeError, ValueError):
                pass
        elif detail.get("missed_slots") is not None:
            print(
                f"             missed_slots={detail.get('missed_slots')} "
                f"effective_age={detail.get('effective_age_seconds')}s"
            )



def cmd_profiles(args: list[str] | None = None) -> None:
    """Build series behaviour profiles + suggested thresholds (Phase 1)."""
    from core.profiles.engine import ProfileEngine

    cfg = load_core_config()
    engine = ProfileEngine(cfg)
    report = engine.build_all()
    path = engine.save_report(report)
    rows = report.get("series") or []
    counts: dict[str, int] = {}
    for r in rows:
        counts[str(r.get("profile") or "?")] = counts.get(str(r.get("profile") or "?"), 0) + 1
    print("SERIES PROFILES")
    print(f"  series={report.get('series_count')}  report={path}")
    print("  distribution:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print("  auto_apply_suggestions=", bool((cfg.get("series_profiles") or {}).get("auto_apply_suggestions")))
    print("  (Review report, then set overrides / apply thresholds in core.json or Core Config UI)")
    # compact table
    for r in rows[:40]:
        sid = r.get("series_id")
        prof = r.get("profile")
        cv = r.get("cv_mad")
        p95 = r.get("pct_change_p95")
        print(f"  - {sid}: {prof}  cv_mad={cv}  pct_p95={p95}")
    if len(rows) > 40:
        print(f"  ... {len(rows)-40} more in report file")


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].lower() if argv else "status"
    actions = {
        "status": cmd_status,
        "once": cmd_once,
        "loop": cmd_loop,
        "alerts": cmd_alerts,
        "history": cmd_history,
        "profiles": cmd_profiles,
        "profile": cmd_profiles,
        "series-profiles": cmd_profiles,
    }
    action = actions.get(cmd)
    if action is None:
        print("Usage: python run_core.py [status|once|loop|alerts|history|profiles]")
        raise SystemExit(2)
    action()


if __name__ == "__main__":
    main()
