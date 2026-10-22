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
        f"retry={stats.get('retrying_points', 0)} "
        f"q={stats.get('quarantined_points', 0)} "
        f"proc_s={stats.get('processing_seconds', 0):.2f} "
        f"pts_s={stats.get('throughput_points_per_second', 0):.1f} "
        f"batch={stats.get('batch_capacity_utilization', 0):.0%} "
        f"err={stats.get('errors', 0)}"
    )


def _render_alerts_panel(rows: list[dict], *, title: str | None = None) -> None:
    rows = _sort_alerts(rows)
    n = len(rows)
    crit = sum(1 for r in rows if str(r.get("severity") or "").lower() == "critical")
    warn = sum(1 for r in rows if str(r.get("severity") or "").lower() == "warning")
    header = title or f"OPEN ALERTS  ·  total={n}  critical={crit}  warning={warn}"

    if _RICH is not None:
        table = Table(
            title=header,
            box=box.SIMPLE_HEAVY,
            show_header=True,
            header_style="bold",
            expand=True,
            pad_edge=False,
        )
        table.add_column("SEV", style="bold", width=9)
        table.add_column("DIR", width=11)
        table.add_column("SERIES", ratio=2, overflow="fold")
        table.add_column("TITLE / EVIDENCE", ratio=4, overflow="fold")
        table.add_column("LAST SEEN", width=20)

        if not rows:
            table.add_row("—", "—", "—", "No open alerts.", "—")
        for row in rows:
            detail = _alert_detail(row)
            sev = str(row.get("severity") or "unknown").upper()
            direction = str(row.get("direction") or "—")
            series = str(row.get("series_id") or "—")
            title_txt = str(row.get("title") or series)
            evidence: list[str] = []
            if detail.get("percent_change") is not None:
                try:
                    evidence.append(f"{float(detail['percent_change']):+.1f}%")
                except (TypeError, ValueError):
                    pass
            if detail.get("previous_value") is not None or detail.get("value") is not None:
                evidence.append(f"{detail.get('previous_value', '—')} → {detail.get('value', '—')}")
            if detail.get("missed_slots") is not None:
                evidence.append(f"missed={detail.get('missed_slots')}")
            if detail.get("effective_age_seconds") is not None:
                evidence.append(f"age={detail.get('effective_age_seconds')}s")
            if detail.get("streak") is not None:
                evidence.append(f"streak={detail.get('streak')}")
            body = title_txt if not evidence else f"{title_txt}\n" + " · ".join(evidence)
            sev_style = "bold red" if sev == "CRITICAL" else ("bold yellow" if sev == "WARNING" else "white")
            table.add_row(
                Text(sev, style=sev_style),
                direction,
                series,
                body,
                str(row.get("last_seen_utc") or "—"),
            )
        _RICH.print(table)
        return

    bar = "=" * min(92, _term_width())
    print(bar)
    print(header)
    print(bar)
    if not rows:
        print("  (none)")
        print(bar)
        return
    for row in rows:
        detail = _alert_detail(row)
        sev = str(row.get("severity") or "unknown").upper()
        direction = str(row.get("direction") or "—")
        series = str(row.get("series_id") or "—")
        title_txt = str(row.get("title") or series)
        print(f"  [{sev:8}]  {direction:11}  {series}")
        print(f"            {title_txt}")
        evidence = []
        if detail.get("percent_change") is not None:
            try:
                evidence.append(f"change={float(detail['percent_change']):+.1f}%")
            except (TypeError, ValueError):
                pass
        if detail.get("previous_value") is not None or detail.get("value") is not None:
            evidence.append(f"value {detail.get('previous_value', '—')} → {detail.get('value', '—')}")
        if detail.get("missed_slots") is not None:
            evidence.append(f"missed_slots={detail.get('missed_slots')}")
        if detail.get("effective_age_seconds") is not None:
            evidence.append(f"effective_age={detail.get('effective_age_seconds')}s")
        if detail.get("streak") is not None:
            evidence.append(f"streak={detail.get('streak')}")
        if evidence:
            print("            " + " · ".join(evidence))
        print(f"            first={row.get('first_seen_utc')}  last={row.get('last_seen_utc')}")
        print("  " + "-" * 70)
    print(bar)


def cmd_status() -> None:
    cfg = load_core_config()
    w = CoreWorker(cfg)
    tables = w._tables()
    aggregate = w.bus.stats_many(tables)
    alert_counts = w.alerts.alert_counts()
    # CLI output is intentionally bounded; exact counts come from SQL aggregation.
    open_rows = w.alerts.open_alerts(200)
    critical = alert_counts["critical"]
    warning = alert_counts["warning"]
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
            f"missing warn={missing.get('warn_after_missed_slots', 2)} crit={missing.get('critical_after_missed_slots', 3)}\n"
            f"[bold red]critical={critical}[/]  [bold yellow]warning={warning}[/]  open={alert_counts['open']} (showing up to {len(open_rows)})",
            border_style="cyan",
        ))
    else:
        print("=" * 76)
        print("CORE · ALL-SERIES OPERATIONS MONITOR")
        print("=" * 76)
        print(f"  Config              : v{cfg.get('version')}")
        print(f"  Collector tables    : {len(tables)}")
        print(f"  Bus total/pending   : {aggregate['total']:,} / {aggregate['pending']:,}")
        print(f"  Bus processed       : {aggregate['processed']:,}")
        print(f"  Monitored series    : {len(w._catalog)}")
        print(f"  Operations monitor  : {'ON' if ops_cfg.get('enabled', True) else 'OFF'}")
        print(f"  Open alerts         : {alert_counts['open']}  (critical={critical} warning={warning})")
        print(f"  Displayed alerts    : {len(open_rows)} (most recent, capped at 200)")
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
    print("=" * 76)
    print("CORE LOOP · ALL-SERIES MONITOR")
    print(f"  poll={w.poll_seconds:g}s · batch={w.batch_size} · monitored={len(w._catalog)}")
    print("  Status line updates in-place. Alert list prints only when OPEN set changes.")
    print("  Ctrl+C to stop safely.")
    print("=" * 76)
    _load_baseline_soft(w)

    last_fp: tuple | None = None
    cycle = 0
    try:
        with w.exclusive_service_lock():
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

                # Keep terminal-loop payload bounded even if the active alert set grows
                # into thousands. Counts remain exact from the worker's aggregate query.
                open_rows = w.alerts.open_alerts(200)
                open_n = int(stats.get("open_alerts", len(open_rows)))
                crit_n = int(stats.get("open_critical", sum(
                    1 for r in open_rows if str(r.get("severity") or "").lower() == "critical"
                )))
                warn_n = int(stats.get("open_warning", sum(
                    1 for r in open_rows if str(r.get("severity") or "").lower() == "warning"
                )))

                status = (
                    f"CORE {_utc_clock()}  cycle={cycle}  "
                    f"{_print_stats_line(stats)}  "
                    f"| open={open_n} crit={crit_n} warn={warn_n}"
                )
                _write_status_line(status)

                # Include total counts because rows outside the visible 200 may change
                # while the first page remains the same.
                fp = (open_n, crit_n, warn_n, tuple(_fingerprint_open(open_rows)))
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
                        print("  OK  No open alerts.")
                    last_fp = fp
                    _write_status_line(status)

                elapsed = time.monotonic() - started
                time.sleep(max(0.5, w.poll_seconds - elapsed))

    except KeyboardInterrupt:
        _end_status_line()
        print("Core loop stopped.")
    except RuntimeError as exc:
        _end_status_line()
        print(f"CORE LOCK ERROR: {type(exc).__name__}: {exc}")


def cmd_alerts() -> None:
    w = CoreWorker()
    rows = w.alerts.open_alerts(200)
    _render_alerts_panel(rows, title=f"OPEN CORE ALERTS · {len(rows)}")


def cmd_failures() -> None:
    """Show durable retry/quarantine records left by failed point processing."""
    w = CoreWorker()
    rows = w.alerts.processing_failures(100)
    print("=" * 92)
    print(f"CORE PROCESSING FAILURES · {len(rows)}")
    print("=" * 92)
    if not rows:
        print("  No processing failures recorded.")
        return
    for row in rows:
        print(
            f"[{row.get('status', 'UNKNOWN'):11}] "
            f"table={row.get('bus_table')} id={row.get('bus_id')} "
            f"series={row.get('series_id')} attempts={row.get('attempts')}"
        )
        print(f"  first={row.get('first_seen_utc')} last={row.get('last_seen_utc')}")
        print(f"  {row.get('last_error')}")
        print("  " + "-" * 70)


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


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].lower() if argv else "status"
    actions = {
        "status": cmd_status,
        "once": cmd_once,
        "loop": cmd_loop,
        "alerts": cmd_alerts,
        "history": cmd_history,
        "failures": cmd_failures,
    }
    action = actions.get(cmd)
    if action is None:
        print("Usage: python run_core.py [status|once|loop|alerts|history|failures]")
        raise SystemExit(2)
    action()


if __name__ == "__main__":
    main()
