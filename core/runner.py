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
        f"retry={stats.get('retrying_points', 0)} "
        f"quarantine={stats.get('quarantined_points', 0)} "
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

    with w.exclusive_service_lock():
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



def cmd_failures(args: list[str] | None = None) -> None:
    """List durable Core processing retries and quarantined bus rows."""
    from core.stores import AlertStore

    args = list(args or [])
    limit = 100
    status = None
    index = 0
    while index < len(args):
        if args[index] == "--limit" and index + 1 < len(args):
            limit = int(args[index + 1])
            index += 2
        elif args[index] == "--status" and index + 1 < len(args):
            status = args[index + 1].upper()
            if status not in {"RETRYING", "RECOVERED", "QUARANTINED"}:
                raise SystemExit("Status must be RETRYING, RECOVERED or QUARANTINED")
            index += 2
        else:
            raise SystemExit(f"Unknown failures option: {args[index]}")
    cfg = load_core_config()
    stores = cfg.get("stores") or {}
    db_path = resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite"))
    rows = AlertStore(db_path).processing_failures(limit=limit, status=status)
    print(f"CORE PROCESSING FAILURES · {len(rows)} record(s)")
    if not rows:
        print("  No retry or quarantine records found.")
        return
    for row in rows:
        print(
            f"  [{row.get('status')}] table={row.get('bus_table')} id={row.get('bus_id')} "
            f"series={row.get('series_id')} attempts={row.get('attempts')} "
            f"last={row.get('last_seen_utc')}"
        )
        print(f"      {str(row.get('last_error') or '')[:300]}")


def cmd_profiles(args: list[str] | None = None) -> None:
    print("profiles CLI disabled (C1.4.3 — parallel engines removed from runtime)")
    return
    # noqa: unreachable legacy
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



def cmd_feedback(args: list[str] | None = None) -> None:
    """Record operator feedback on an alert.

    Usage:
      python run_core.py feedback <series_id> <true_positive|false_positive|expected|unknown> [note...]
      python run_core.py feedback --list [--series SID]
      python run_core.py feedback --stats
    """
    from core.config import load_core_config
    from core.feedback import VALID_LABELS, feedback_cfg, open_feedback_store

    args = list(args or [])
    cfg = load_core_config()
    fc = feedback_cfg(cfg)
    if not fc.get("enabled", True):
        print("Feedback is disabled in config/core.json → feedback.enabled")
        return
    store = open_feedback_store(cfg)

    if not args or args[0] in ("--help", "-h", "help"):
        print("Usage:")
        print("  python run_core.py feedback <series_id> <label> [note...]")
        print("  python run_core.py feedback --list [--series SID] [--limit N]")
        print("  python run_core.py feedback --stats")
        print(f"  labels: {', '.join(VALID_LABELS)}")
        return

    if args[0] == "--stats":
        st = store.stats()
        print("FEEDBACK STATS")
        print(f"  total={st.get('total')}  precision(tp/(tp+fp))={st.get('precision_tp_fp')}")
        print(f"  by_label={st.get('by_label')}")
        for row in (st.get("top_series") or [])[:15]:
            print(f"  - {row.get('series_id')}  {row.get('label')}  n={row.get('n')}")
        return

    if args[0] == "--list":
        series = None
        limit = 30
        i = 1
        while i < len(args):
            if args[i] == "--series" and i + 1 < len(args):
                series = args[i + 1]
                i += 2
                continue
            if args[i] == "--limit" and i + 1 < len(args):
                limit = int(args[i + 1])
                i += 2
                continue
            i += 1
        rows = store.list_recent(limit, series_id=series)
        print(f"FEEDBACK LIST · {len(rows)}")
        for r in rows:
            print(
                f"  [{r.get('label'):14}] {r.get('series_id')}  "
                f"{r.get('direction') or '-'}  {r.get('created_at_utc')}  "
                f"{(r.get('note') or '')[:60]}"
            )
        return

    # record mode
    if len(args) < 2:
        print("Need: feedback <series_id> <label> [note]")
        raise SystemExit(2)
    series_id = args[0]
    label = args[1].lower()
    note = " ".join(args[2:]).strip() or None
    if label not in VALID_LABELS:
        print(f"Invalid label {label!r}. Use one of: {', '.join(VALID_LABELS)}")
        raise SystemExit(2)
    if label == "false_positive" and fc.get("require_note_for_fp") and not note:
        print("false_positive requires a note (set feedback.require_note_for_fp=false to skip).")
        raise SystemExit(2)

    # Enrich from open alerts if present
    alert_id = None
    fingerprint = None
    direction = None
    severity = None
    title = None
    detail = None
    try:
        w = CoreWorker(cfg)
        opens = w.alerts.open_alerts(200)
        match = next((r for r in opens if str(r.get("series_id")) == series_id), None)
        if match:
            alert_id = match.get("id")
            fingerprint = match.get("fingerprint") or f"{series_id}:{match.get('direction')}"
            direction = match.get("direction")
            severity = match.get("severity")
            title = match.get("title")
            detail = match.get("detail_json") or match.get("detail")
    except Exception:
        pass

    fid = store.record(
        series_id=series_id,
        label=label,
        direction=direction,
        severity=severity,
        alert_id=int(alert_id) if alert_id is not None else None,
        fingerprint=fingerprint,
        note=note,
        source="cli",
        alert_title=title,
        alert_detail=detail,
    )
    print(f"FEEDBACK RECORDED id={fid}  series={series_id}  label={label}")
    if note:
        print(f"  note: {note}")


def cmd_replay(args: list[str] | None = None) -> None:
    """Dry-run replay of recent bus points."""
    from core.replay import replay_recent, save_replay_report

    args = list(args or [])
    series_id = None
    limit = 200
    i = 0
    while i < len(args):
        if args[i] in ("--series", "-s") and i + 1 < len(args):
            series_id = args[i + 1]
            i += 2
            continue
        if args[i] in ("--limit", "-n") and i + 1 < len(args):
            limit = int(args[i + 1])
            i += 2
            continue
        i += 1

    report = replay_recent(series_id=series_id, limit=limit)
    path = save_replay_report(report)
    print("REPLAY (dry-run)")
    print(f"  points={report.get('points_scanned')}  series={len(report.get('by_series') or {})}")
    print(f"  report={path}")
    for sid, meta in list((report.get("by_series") or {}).items())[:20]:
        print(
            f"  - {sid}: points={meta.get('points')}  "
            f"ops_actions={meta.get('ops_open_actions')}  "
            f"baseline={meta.get('baseline_labels')}"
        )
    samples = report.get("ops_action_samples") or []
    if samples:
        print(f"  ops samples ({len(samples)}):")
        for s in samples[:10]:
            print(f"    [{s.get('severity')}] {s.get('series_id')} {s.get('direction')} — {s.get('title')}")


def cmd_health() -> None:
    from core.health import build_health_report

    report = build_health_report()
    print("CORE HEALTH")
    print(f"  open_alerts={report.get('open_alerts')}  critical={report.get('open_critical')}")
    print(f"  flags={report.get('flags')}")
    fb = report.get("feedback") or {}
    if isinstance(fb, dict) and "total" in fb:
        print(f"  feedback_total={fb.get('total')}  by_label={fb.get('by_label')}  precision={fb.get('precision_tp_fp')}")
    ft = report.get("feedback_tune") or {}
    if isinstance(ft, dict):
        print(f"  feedback_tune_ready changes={ft.get('change_count')} skipped={ft.get('skip_count')}")
    bus = report.get("bus") or {}
    print(f"  bus_exists={bus.get('exists')}  size={bus.get('size_bytes')}")
    for name, st in (report.get("stores") or {}).items():
        print(f"  store[{name}] exists={st.get('exists')} rows={st.get('row_counts')}")




def cmd_snapshot(args: list[str] | None = None) -> None:
    """Save a gold regression snapshot from current dry-run replay."""
    from core.regression import take_snapshot

    args = list(args or [])
    tag = None
    limit = None
    series_id = None
    i = 0
    while i < len(args):
        if args[i] in ("--tag", "-t") and i + 1 < len(args):
            tag = args[i + 1]; i += 2; continue
        if args[i] in ("--limit", "-n") and i + 1 < len(args):
            limit = int(args[i + 1]); i += 2; continue
        if args[i] in ("--series", "-s") and i + 1 < len(args):
            series_id = args[i + 1]; i += 2; continue
        i += 1
    payload = take_snapshot(tag=tag, limit=limit, series_id=series_id)
    rep = payload.get("replay") or {}
    print("REGRESSION SNAPSHOT")
    print(f"  tag={payload.get('tag')}  path={payload.get('_path')}")
    print(f"  points={rep.get('points_scanned')}  series={len(rep.get('by_series') or {})}")


def cmd_regress(args: list[str] | None = None) -> None:
    """Compare current dry-run replay against a gold snapshot."""
    from core.regression import compare_to_snapshot

    args = list(args or [])
    tag = None
    limit = None
    series_id = None
    i = 0
    while i < len(args):
        if args[i] in ("--tag", "-t") and i + 1 < len(args):
            tag = args[i + 1]; i += 2; continue
        if args[i] in ("--limit", "-n") and i + 1 < len(args):
            limit = int(args[i + 1]); i += 2; continue
        if args[i] in ("--series", "-s") and i + 1 < len(args):
            series_id = args[i + 1]; i += 2; continue
        i += 1
    try:
        result = compare_to_snapshot(tag=tag, limit=limit, series_id=series_id)
    except FileNotFoundError as exc:
        print(f"ERR  {exc}")
        raise SystemExit(2)
    status = "PASS" if result.get("pass") else "FAIL"
    print(f"REGRESSION {status}")
    print(f"  tag={result.get('tag')}  report={result.get('_path')}")
    print(
        f"  ops_actions gold={result.get('gold_ops_actions')}  "
        f"current={result.get('current_ops_actions')}  "
        f"delta={result.get('delta_ops_actions'):+d}"
    )
    print(f"  baseline gold={result.get('gold_baseline_labels')}")
    print(f"  baseline curr={result.get('current_baseline_labels')}")
    deltas = result.get("series_ops_delta") or []
    if deltas:
        print(f"  series with ops delta ({len(deltas)}):")
        for d in deltas[:15]:
            print(
                f"    {d['series_id']}: {d['gold_ops']} → {d['current_ops']} "
                f"({d['delta']:+d})"
            )
    emergent = result.get("emergent_ops_samples") or []
    if emergent:
        print(f"  emergent ops samples ({len(emergent)}):")
        for s in emergent[:8]:
            print(f"    [{s.get('severity')}] {s.get('series_id')} {s.get('direction')}")
    if result.get("fail_reasons"):
        for r in result["fail_reasons"]:
            print(f"  FAIL: {r}")
        raise SystemExit(1)


def cmd_apply_profiles(args: list[str] | None = None) -> None:
    print("apply-profiles CLI disabled (C1.4.3)")
    return
    # noqa: unreachable legacy
    """Dry-run or write suggested profile thresholds into core.json.

    Default is dry-run. Use --write to persist (creates backup).
    """
    from core.profiles.apply import apply_suggestions

    args = list(args or [])
    dry_run = True
    series_ids: list[str] = []
    only_profiles: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--write":
            dry_run = False; i += 1; continue
        if args[i] == "--dry-run":
            dry_run = True; i += 1; continue
        if args[i] in ("--series", "-s") and i + 1 < len(args):
            series_ids.append(args[i + 1]); i += 2; continue
        if args[i] == "--profile" and i + 1 < len(args):
            only_profiles.append(args[i + 1]); i += 2; continue
        i += 1

    plan = apply_suggestions(
        series_ids=series_ids or None,
        only_profiles=only_profiles or None,
        dry_run=dry_run,
    )
    mode = "DRY-RUN" if plan.get("dry_run") else "WRITTEN"
    print(f"APPLY PROFILES [{mode}]")
    print(f"  changes={plan.get('change_count')}  skipped={plan.get('skip_count')}")
    if plan.get("backup_path"):
        print(f"  backup={plan.get('backup_path')}")
        print(f"  config={plan.get('config_path')}")
    for ch in (plan.get("changes") or [])[:25]:
        print(f"  - {ch['series_id']} [{ch['profile']}]")
        for k, d in list((ch.get("diff") or {}).items())[:8]:
            print(f"      {k}: {d.get('from')} → {d.get('to')}")
    if (plan.get("change_count") or 0) > 25:
        print(f"  ... {plan['change_count'] - 25} more")
    if dry_run:
        print("  (no files written — re-run with --write to apply)")
    else:
        print("  Core hot-reload will pick up thresholds on next cycle if loop is running.")




def cmd_tune_feedback(args: list[str] | None = None) -> None:
    """Suggest / apply ops threshold changes from FP feedback rates."""
    from core.feedback_tune import apply_tune_plan, build_tune_plan, save_tune_report

    args = list(args or [])
    dry_run = True
    if "--write" in args:
        dry_run = False
    if "--dry-run" in args:
        dry_run = True

    plan = build_tune_plan()
    plan = apply_tune_plan(plan, dry_run=dry_run)
    path = save_tune_report(plan)
    mode = "DRY-RUN" if plan.get("dry_run", True) else "WRITTEN"
    print(f"FEEDBACK TUNE [{mode}]")
    print(f"  changes={plan.get('change_count')}  skipped={plan.get('skip_count')}  report={path}")
    if plan.get("backup_path"):
        print(f"  backup={plan.get('backup_path')}")
    for ch in (plan.get("changes") or [])[:30]:
        print(
            f"  - {ch['series_id']} [{ch['action']}] "
            f"fp_rate={ch['fp_rate']} samples={ch['samples']} "
            f"high {ch['from']['high_pct']}→{ch['to']['high_pct']} "
            f"low {ch['from']['low_pct']}→{ch['to']['low_pct']} "
            f"crit {ch['from']['critical_pct']}→{ch['to']['critical_pct']}"
        )
    if not (plan.get("changes") or []):
        print("  (no series met tune thresholds — need more labeled feedback)")
    if dry_run:
        print("  Re-run with --write to persist into config/core.json")




def cmd_webhook_test() -> None:
    from core.config import load_core_config
    from core.notify import test_webhook
    cfg = load_core_config()
    res = test_webhook(cfg)
    print("WEBHOOK TEST", "OK" if res.get("ok") else "FAIL")
    for k, v in res.items():
        print(f"  {k}={v}")




def cmd_maintenance(args: list[str] | None = None) -> None:
    from core.maintenance import run_maintenance
    args = list(args or [])
    dry_run = "--write" not in args
    result = run_maintenance(dry_run=dry_run)
    print("MAINTENANCE", "DRY-RUN" if dry_run else "WRITE")
    for act in result.get("actions") or []:
        print(
            f"  {act.get('table')}: deleted={act.get('deleted')} "
            f"path={act.get('path')} cutoff={act.get('cutoff_utc')}"
        )
    if dry_run:
        print("  Re-run with --write to apply deletions")



def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].lower() if argv else "status"
    actions = {
        "status": cmd_status,
        "once": cmd_once,
        "loop": cmd_loop,
        "alerts": cmd_alerts,
        "history": cmd_history,
        "failures": lambda: cmd_failures(argv[1:]),
        "profiles": cmd_profiles,
        "profile": cmd_profiles,
        "series-profiles": cmd_profiles,
        "feedback": lambda: cmd_feedback(argv[1:]),
        "replay": lambda: cmd_replay(argv[1:]),
        "health": cmd_health,
        "snapshot": lambda: cmd_snapshot(argv[1:]),
        "regress": lambda: cmd_regress(argv[1:]),
        "apply-profiles": lambda: cmd_apply_profiles(argv[1:]),
        "apply_profiles": lambda: cmd_apply_profiles(argv[1:]),
        "tune-feedback": lambda: cmd_tune_feedback(argv[1:]),
        "tune_feedback": lambda: cmd_tune_feedback(argv[1:]),
        "feedback-tune": lambda: cmd_tune_feedback(argv[1:]),
        "webhook-test": cmd_webhook_test,
        "webhook_test": cmd_webhook_test,
        "maintenance": lambda: cmd_maintenance(argv[1:]),
    }
    action = actions.get(cmd)
    if action is None:
        print(
            "Usage: python run_core.py "
            "[status|once|loop|alerts|history|failures|profiles|feedback|replay|health|"
            "snapshot|regress|apply-profiles|tune-feedback]"
        )
        raise SystemExit(2)
    action()


if __name__ == "__main__":
    main()
