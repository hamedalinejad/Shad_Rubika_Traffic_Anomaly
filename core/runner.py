"""CLI for the canonical Core evaluator and operational processing ledger."""

from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime, timezone
from threading import Event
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


def cmd_loop() -> int:
    """Run Core as a self-recovering service; stop only on an explicit operator signal."""
    import os
    import signal

    stop_event = Event()
    previous_handlers: dict[int, Any] = {}

    def request_stop(signum: int, _frame: Any) -> None:
        # Defer shutdown until the active batch reaches its durable ACK boundary.
        stop_event.set()
        try:
            signame = signal.Signals(signum).name
        except (ValueError, AttributeError):
            signame = str(signum)
        log.warning("Core shutdown requested by signal=%s; finishing the active batch before exit", signame)

    for signal_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        signum = getattr(signal, signal_name, None)
        if signum is None:
            continue
        try:
            previous_handlers[int(signum)] = signal.getsignal(signum)
            signal.signal(signum, request_stop)
        except (OSError, RuntimeError, ValueError):
            # Signal registration can be unavailable in embedded/non-main-thread use.
            previous_handlers.pop(int(signum), None)

    process_started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log.info("Core loop process starting pid=%s started_at_utc=%s", os.getpid(), process_started)
    print()
    print("=" * 76)
    print("CORE LOOP · CANONICAL RULE EVALUATOR · SELF-RECOVERING")
    print("  Ctrl+C to request a safe stop after the active batch.")
    print("=" * 76)

    worker: CoreWorker | None = None
    cycle = 0
    consecutive_failures = 0
    restart_count = 0

    def retry_delay(attempt: int) -> float:
        return float(min(30, 2 ** min(max(0, attempt - 1), 5)))

    try:
        while not stop_event.is_set():
            try:
                if worker is None:
                    log.warning(
                        "Core worker initialization starting restart_count=%s",
                        restart_count,
                    )
                    worker = CoreWorker()
                    restart_count += 1
                    log.info(
                        "Core runtime initialized pid=%s series=%s tables=%s poll_seconds=%s batch_size=%s",
                        os.getpid(), len(worker._catalog), len(worker._tables()),
                        worker.poll_seconds, worker.batch_size,
                    )
                    print(
                        f"  poll={worker.poll_seconds:g}s  batch={worker.batch_size}  "
                        f"series={len(worker._catalog)}"
                    )
                    _load_baseline_soft(worker)

                with worker.exclusive_service_lock():
                    while not stop_event.is_set():
                        started = time.monotonic()
                        cycle += 1
                        log.info(
                            "Core cycle started cycle=%d pid=%s batch_size=%s",
                            cycle, os.getpid(), worker.batch_size,
                        )
                        try:
                            stats = worker.run_once()
                        except KeyboardInterrupt:
                            # Fallback for hosts where signal handlers cannot be installed.
                            stop_event.set()
                            log.warning("Core received KeyboardInterrupt; stopping after cycle=%d", cycle)
                            break
                        except SystemExit as exc:
                            # A library calling sys.exit(0) must never silently terminate
                            # a production monitoring loop.
                            consecutive_failures += 1
                            log.error(
                                "Unexpected SystemExit intercepted inside Core cycle=%d code=%r; "
                                "service will recover instead of exiting",
                                cycle, exc.code,
                            )
                            _end_status_line()
                            if consecutive_failures >= 3:
                                worker = None
                                delay = retry_delay(consecutive_failures)
                                log.exception(
                                    "Core worker will be reconstructed after repeated SystemExit failures "
                                    "attempt=%d delay_seconds=%.1f",
                                    consecutive_failures, delay,
                                )
                                stop_event.wait(delay)
                                break
                            stop_event.wait(retry_delay(consecutive_failures))
                            continue
                        except BaseException as exc:
                            # Catch failures beyond Exception (but keep explicit operator
                            # interrupts above). The Bus row remains pending unless its
                            # durable evaluation/state and ACK path completed.
                            consecutive_failures += 1
                            elapsed = time.monotonic() - started
                            _end_status_line()
                            log.exception(
                                "Core cycle raised an unexpected throwable cycle=%d "
                                "type=%s consecutive_failures=%d duration_seconds=%.3f",
                                cycle, type(exc).__name__, consecutive_failures, elapsed,
                            )
                            delay = retry_delay(consecutive_failures)
                            if consecutive_failures >= 3:
                                worker = None
                                log.error(
                                    "Rebuilding Core worker after repeated cycle failures "
                                    "attempt=%d delay_seconds=%.1f",
                                    consecutive_failures, delay,
                                )
                                stop_event.wait(delay)
                                break
                            stop_event.wait(delay)
                            continue

                        consecutive_failures = 0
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
                        bus_stats = stats.get("bus") if isinstance(stats.get("bus"), dict) else {}
                        pending_raw = bus_stats.get("pending")
                        try:
                            pending = int(pending_raw)
                        except (TypeError, ValueError, OverflowError):
                            pending = -1
                        backlog = pending > 0 if pending >= 0 else bool(stats.get("batch_full"))
                        # Do not spin at 0.5s while the Bus is continuously backlogged.
                        # Drain with a bounded pause; use the configured poll interval only
                        # when the queue is empty.
                        if backlog:
                            delay = max(1.0, min(5.0, worker.poll_seconds / 10.0))
                        else:
                            delay = max(1.0, worker.poll_seconds - elapsed)
                        log.info(
                            "Core cycle completed cycle=%d status=%s fetched=%s processed=%s "
                            "pending=%s backlog=%s matches=%s errors=%s retrying=%s "
                            "quarantined=%s duration_seconds=%.3f throughput_points_per_second=%s "
                            "next_delay_seconds=%.1f",
                            cycle, flag, stats.get("fetched", 0), stats.get("processed", 0),
                            pending, backlog, matches, errors, stats.get("retrying_points", 0),
                            stats.get("quarantined_points", 0), elapsed,
                            stats.get("throughput_points_per_second", 0), delay,
                        )
                        stop_event.wait(delay)

            except KeyboardInterrupt:
                stop_event.set()
                log.warning("Core service received KeyboardInterrupt outside the cycle")
            except SystemExit as exc:
                if exc.code == 73:
                    # Exit 73 is reserved for a duplicate Core writer. Restarting here
                    # would create an endless competing-process loop.
                    log.critical("Core startup refused: another Core writer owns the service lock")
                    raise
                consecutive_failures += 1
                log.exception(
                    "Unexpected SystemExit during Core startup/service code=%r; retrying",
                    exc.code,
                )
                worker = None
                stop_event.wait(retry_delay(consecutive_failures))
            except BaseException as exc:
                if isinstance(exc, RuntimeError) and "Another Core process is already active" in str(exc):
                    log.critical("Core startup refused because another Core writer is already active: %s", exc)
                    raise SystemExit(73) from exc
                consecutive_failures += 1
                log.exception(
                    "Core service-level failure type=%s consecutive_failures=%d; rebuilding runtime",
                    type(exc).__name__, consecutive_failures,
                )
                worker = None
                stop_event.wait(retry_delay(consecutive_failures))

        _end_status_line()
        log.warning(
            "Core loop stopped cleanly pid=%s final_cycle=%d restart_count=%d",
            os.getpid(), cycle, restart_count,
        )
        print("Core loop stopped cleanly.")
        # Reserve 130 for an explicit operator stop. The Windows supervisor treats
        # an otherwise unexplained exit code 0 as an abnormal service termination.
        return 130
    finally:
        for signum, handler in previous_handlers.items():
            try:
                signal.signal(signum, handler)
            except (OSError, RuntimeError, ValueError):
                pass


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


def main(argv: list[str] | None = None) -> int:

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
    result = action()
    return int(result) if isinstance(result, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
