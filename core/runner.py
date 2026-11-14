"""CLI for the canonical Core evaluator and operational processing ledger."""

from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime, timezone
from typing import Any

from core.config import load_core_config, resolve_path
from core.worker import CoreWorker
from core.logging_util import get_logger

log = get_logger("core.runner")


def _term_width() -> int:
    try:
        return max(80, shutil.get_terminal_size(fallback=(100, 24)).columns)
    except Exception:
        return 100


def _utc_clock() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _write_status_line(text: str) -> None:
    width = _term_width()
    line = text.replace("\n", " ").replace("\r", " ")
    if len(line) >= width:
        line = line[: max(0, width - 5)] + "..."
    else:
        line = line.ljust(width - 1)
    try:
        sys.stdout.write("\r" + line)
        sys.stdout.flush()
    except (OSError, UnicodeError):
        pass


def _end_status_line() -> None:
    try:
        sys.stdout.write("\n")
        sys.stdout.flush()
    except (OSError, UnicodeError):
        pass


def _print_stats_line(stats: dict, *, prefix: str = "") -> str:
    bus = stats.get("bus") or {}
    return (
        f"{prefix}"
        f"fetched={stats.get('fetched', 0)} "
        f"proc={stats.get('processed', 0)} "
        f"matches={stats.get('rule_matches', 0)} "
        f"pend={bus.get('pending', 0)} "
        f"series={stats.get('monitored_series', 0)} "
        f"retry={stats.get('retrying_points', 0)} "
        f"quarantine={stats.get('quarantined_points', 0)} "
        f"err={stats.get('errors', 0)}"
    )


def cmd_status() -> None:
    cfg = load_core_config()
    worker = CoreWorker(cfg)
    tables = worker._tables()
    aggregate = {"total": 0, "pending": 0, "processed": 0}
    for table in tables:
        table_stats = worker.bus.stats(table)
        for key in aggregate:
            aggregate[key] += int(table_stats.get(key, 0))

    try:
        evaluation_count = worker.evaluations.count()
        evaluation_status = f"{evaluation_count:,}"
    except Exception as exc:
        evaluation_status = f"unavailable ({type(exc).__name__})"

    rules = cfg.get("_canonical_rules") or []
    enabled_rules = sum(1 for rule in rules if rule.get("enabled", True))
    print("=" * 76)
    print("CORE · CANONICAL RULE EVALUATOR")
    print(f"  Config version       : {cfg.get('version')}")
    print(f"  Registry tables      : {len(tables)}")
    print(f"  Monitored series     : {len(worker._catalog)}")
    print(f"  Bus total/pending    : {aggregate['total']:,} / {aggregate['pending']:,}")
    print(f"  Bus processed        : {aggregate['processed']:,}")
    print(f"  Enabled Rule entries : {enabled_rules}")
    print(f"  Stored Evaluations   : {evaluation_status}")
    print("=" * 76)


def _load_baseline_soft(w: CoreWorker) -> None:
    try:
        w.baseline.load()
        diagnostics = w.baseline.runtime_status()
        log.info(
            "Baseline startup status loaded=%s series=%s slots=%s errors=%s; LIVE rules remain independent",
            bool(diagnostics.get("indexed_series_count")),
            diagnostics.get("indexed_series_count", 0),
            diagnostics.get("indexed_slots_total", 0),
            diagnostics.get("load_errors", 0),
        )
        print("  Baseline reference loaded; LIVE rules remain independent.")
    except Exception as exc:
        log.exception("Baseline startup load failed; LIVE rules will continue")
        print(f"  WARN: Baseline unavailable ({type(exc).__name__}: {exc})")
        print("  LIVE rules continue; BASELINE rule evaluations will be SKIPPED when no valid slot exists.")


def cmd_once() -> None:
    worker = CoreWorker()
    print("CORE RUN ONCE")
    _load_baseline_soft(worker)
    stats = worker.run_once()
    print("  " + _print_stats_line(stats))
    print(
        f"  canonical_matches={int(stats.get('rule_matches') or 0)} "
        f"evaluations={worker.evaluations.count()}"
    )


def cmd_loop() -> None:
    """Run the canonical Core evaluator continuously."""
    import os
    process_started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log.info("Core loop process starting pid=%s started_at_utc=%s", os.getpid(), process_started)
    worker = CoreWorker()
    log.info("Core runtime initialized pid=%s series=%s tables=%s poll_seconds=%s batch_size=%s", os.getpid(), len(worker._catalog), len(worker._tables()), worker.poll_seconds, worker.batch_size)
    print()
    print("=" * 76)
    print("CORE LOOP · CANONICAL RULE EVALUATOR")
    print(
        f"  poll={worker.poll_seconds:g}s  batch={worker.batch_size}  "
        f"series={len(worker._catalog)}"
    )
    print("  Ctrl+C to stop safely.")
    print("=" * 76)
    _load_baseline_soft(worker)

    with worker.exclusive_service_lock():
        cycle = 0
        try:
            while True:
                started = time.monotonic()
                cycle += 1
                try:
                    stats = worker.run_once()
                except Exception as exc:
                    _end_status_line()
                    log.exception("Core cycle failed: %s", exc)
                    elapsed = time.monotonic() - started
                    time.sleep(max(0.5, worker.poll_seconds - elapsed))
                    continue

                errors = int(stats.get("errors") or 0)
                matches = int(stats.get("rule_matches") or 0)
                reload_status = str(stats.get("config_reload_status") or "applied")
                if errors:
                    flag = "ERROR"
                elif reload_status == "restart_required":
                    flag = "RESTART"
                elif reload_status in {"invalid", "registry_unavailable"}:
                    flag = "CONFIG"
                else:
                    flag = "MATCH" if matches else "OK"
                reload_mark = (
                    " CFG-RELOADED" if stats.get("config_reloaded")
                    else " RESTART-REQUIRED" if reload_status == "restart_required"
                    else " CONFIG-INVALID" if reload_status in {"invalid", "registry_unavailable"}
                    else ""
                )
                status = (
                    f"CORE {flag}  {_utc_clock()}  cycle={cycle}  "
                    f"fetched={stats.get('fetched', 0)}  "
                    f"processed={stats.get('processed', 0)}  "
                    f"matches={matches}  errors={errors}{reload_mark}"
                )
                _write_status_line(status)
                elapsed = time.monotonic() - started
                log.info("Core cycle completed cycle=%d status=%s fetched=%s processed=%s matches=%s errors=%s retrying=%s quarantined=%s duration_seconds=%.3f", cycle, flag, stats.get("fetched", 0), stats.get("processed", 0), matches, errors, stats.get("retrying_points", 0), stats.get("quarantined_points", 0), elapsed)
                time.sleep(max(0.5, worker.poll_seconds - elapsed))
        except KeyboardInterrupt:
            _end_status_line()
            log.warning("Core loop received KeyboardInterrupt; stopping cleanly after cycle=%d", cycle)
            print("Core loop stopped.")
        finally:
            log.info("Core loop leaving processing loop final_cycle=%d", cycle)


def cmd_failures(args: list[str] | None = None) -> None:
    """List durable Core processing retries and quarantined bus rows."""
    from core.stores import CoreStateStore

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
    rows = CoreStateStore(db_path).processing_failures(limit=limit, status=status)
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



def cmd_health() -> None:
    """Compact health snapshot for NOC operators."""
    try:
        from core.health import build_health_report
        report = build_health_report(load_core_config())
    except Exception:
        # Fallback if helper name differs
        try:
            from core import health as health_mod
            fn = getattr(health_mod, "build_health_report", None) or getattr(health_mod, "health_report", None)
            report = fn(load_core_config()) if fn else {"error": "no health helper"}
        except Exception as exc:
            report = {"error": f"{type(exc).__name__}: {exc}"}
    import json
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))


def main(argv: list[str] | None = None) -> None:

    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].lower() if argv else "status"
    actions = {
        "status": cmd_status,
        "once": cmd_once,
        "loop": cmd_loop,
        "failures": lambda: cmd_failures(argv[1:]),
        "health": cmd_health,
    }
    retired = {
        "alerts", "history", "feedback", "replay", "snapshot", "regress", "profiles", "profile",
        "series-profiles", "apply-profiles", "apply_profiles", "tune-feedback",
        "tune_feedback", "feedback-tune", "webhook-test", "webhook_test", "maintenance",
    }
    if cmd in retired:
        print(f"Command '{cmd}' was removed from product scope (E2.2). Use status|once|loop|failures|health.")
        raise SystemExit(2)
    action = actions.get(cmd)
    if action is None:
        print("Usage: run_core.py [status|once|loop|failures|health]")
        raise SystemExit(2)
    action()


if __name__ == "__main__":
    main()
