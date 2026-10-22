"""Operator-facing terminal UI, with Rich enhancements and a plain-text fallback."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterable, Iterator
from typing import Any, TypeVar

_RICH = False
try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeRemainingColumn,
        TimeElapsedColumn,
    )
    from rich.table import Table
    from rich.text import Text

    console = Console(highlight=False, soft_wrap=True)
    _RICH = True
except Exception:
    console = None
    _RICH = False


_T = TypeVar("_T")


def has_rich() -> bool:
    """Return whether Rich loaded successfully."""
    return _RICH


def _display(value: Any) -> str:
    """Convert a field to text without silently coercing or dropping its value."""
    return "<NULL>" if value is None else str(value)


def _display_number(value: Any) -> str:
    """Group integer values for readability while preserving other representations."""
    if value is None:
        return "<NULL>"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _text(value: Any, style: str | None = None) -> Any:
    """Create a literal Rich Text cell; dynamic data is never parsed as markup."""
    value_s = _display(value)
    if _RICH:
        return Text(value_s, style=style, overflow="fold")
    return value_s


def rule(title: str = "") -> None:
    if _RICH and console:
        console.rule(_text(title), style="bright_cyan")
    else:
        print(("=" * 16) + (f" {title} " if title else "") + ("=" * 16))


def header(title: str, subtitle: str = "") -> None:
    if _RICH and console:
        body = Text(title, style="bold bright_cyan", overflow="fold")
        if subtitle:
            body.append("\n")
            body.append(subtitle, style="dim")
        console.print(
            Panel(
                body,
                border_style="bright_cyan",
                padding=(1, 2),
                expand=True,
            )
        )
    else:
        print()
        print("=" * 72)
        print(f"  {title}")
        if subtitle:
            print(f"  {subtitle}")
        print("=" * 72)


def _status(label: str, msg: Any, style: str, fallback_label: str) -> None:
    message = _display(msg)
    if _RICH and console:
        line = Text()
        line.append(label, style=style)
        line.append("  ")
        line.append(message)
        console.print(line)
    else:
        print(f"[{fallback_label}] {message}")


def status_line(text: str) -> None:
    """Overwrite a single terminal line (no scroll spam between cycles)."""
    import shutil
    try:
        width = max(80, shutil.get_terminal_size(fallback=(100, 24)).columns)
    except Exception:
        width = 100
    line = str(text).replace("\n", " ").replace("\r", " ")
    if len(line) >= width:
        line = line[: max(0, width - 2)] + "…"
    else:
        line = line.ljust(width - 1)
    sys.stdout.write("\r" + line)
    sys.stdout.flush()


def end_status_line() -> None:
    sys.stdout.write("\n")
    sys.stdout.flush()


def ok(msg: str) -> None:
    _status("✓ OK", msg, "bold green", "OK")


def warn(msg: str) -> None:
    _status("⚠ WARN", msg, "bold yellow", "WARN")


def error(msg: str) -> None:
    _status("✗ ERROR", msg, "bold red", "ERR")


def info(msg: str) -> None:
    _status("● INFO", msg, "bold cyan", "INFO")


def dim(msg: str) -> None:
    if _RICH and console:
        console.print(_text(msg, style="dim"))
    else:
        print(msg)


def kv_table(title: str, rows: list[tuple[str, Any]]) -> None:
    if _RICH and console:
        table = Table(
            title=_text(title, "bold bright_cyan"),
            box=box.ROUNDED,
            show_header=False,
            padding=(0, 1),
            expand=True,
        )
        table.add_column("Key", style="dim", min_width=14, overflow="fold")
        table.add_column("Value", overflow="fold")
        for key, value in rows:
            table.add_row(_text(key), _text(value))
        console.print(table)
    else:
        print(f"  {title}")
        print("  " + "-" * 72)
        for key, value in rows:
            print(f"  {str(key):<24} {_display(value)}")
        print()


def points_table(rows: list[dict[str, Any]]) -> None:
    """Render every field supplied by PointBus.recent; do not truncate cell text."""
    if not rows:
        warn("No points yet.")
        return

    if _RICH and console:
        table = Table(
            title="Recent points",
            box=box.ROUNDED,
            padding=(0, 1),
            expand=True,
            show_lines=True,
        )
        for name, style, justify in [
            ("ID", "dim", "right"),
            ("State", "bold", "left"),
            ("Series", "cyan", "left"),
            ("Timestamp (ms)", "white", "right"),
            ("Value", "green", "right"),
            ("Source", "white", "left"),
            ("Collected at (UTC)", "dim", "left"),
            ("Created at (UTC)", "dim", "left"),
        ]:
            table.add_column(
                name,
                style=style,
                justify=justify,
                overflow="fold",
            )

        for row in rows:
            processed = bool(row.get("processed"))
            state = "PROCESSED" if processed else "PENDING"
            state_style = "bold green" if processed else "bold yellow"
            table.add_row(
                _text(row.get("id")),
                _text(state, state_style),
                _text(row.get("series_id")),
                _text(row.get("timestamp_ms")),
                _text(_display_number(row.get("value"))),
                _text(row.get("source")),
                _text(row.get("collected_at_utc")),
                _text(row.get("created_at_utc")),
            )
        console.print(table)
    else:
        print("  Recent points")
        print("  " + "-" * 120)
        for row in rows:
            processed = bool(row.get("processed"))
            state = "PROCESSED" if processed else "PENDING"
            print(
                f"  id={_display(row.get('id'))} | state={state} | "
                f"series_id={_display(row.get('series_id'))} | "
                f"timestamp_ms={_display(row.get('timestamp_ms'))} | "
                f"value={_display_number(row.get('value'))} | "
                f"source={_display(row.get('source'))} | "
                f"collected_at_utc={_display(row.get('collected_at_utc'))} | "
                f"created_at_utc={_display(row.get('created_at_utc'))}"
            )


def events_table(rows: list[dict[str, Any]]) -> None:
    """Render full event messages, timestamps, and structured details."""
    if not rows:
        info("No collector events yet.")
        return

    if _RICH and console:
        table = Table(
            title="Recent collector events",
            box=box.ROUNDED,
            padding=(0, 1),
            expand=True,
            show_lines=True,
        )
        table.add_column("ID", style="dim", justify="right", overflow="fold")
        table.add_column("Created at (UTC)", style="dim", overflow="fold")
        table.add_column("Level", overflow="fold")
        table.add_column("Type", style="cyan", overflow="fold")
        table.add_column("Series", overflow="fold")
        table.add_column("Message (complete)", overflow="fold")
        table.add_column("Details (JSON, complete)", overflow="fold")

        for row in rows:
            level = str(row.get("level") or "")
            level_style = {
                "error": "bold red",
                "warn": "bold yellow",
                "info": "cyan",
            }.get(level.lower(), "white")
            details = json.dumps(
                row.get("detail") or {},
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
            table.add_row(
                _text(row.get("id")),
                _text(row.get("created_at_utc")),
                _text(level, level_style),
                _text(row.get("event_type")),
                _text(row.get("series_id") if row.get("series_id") is not None else "-"),
                _text(row.get("message")),
                _text(details),
            )
        console.print(table)
    else:
        print("  Recent events")
        print("  " + "-" * 120)
        for row in rows:
            details = json.dumps(
                row.get("detail") or {},
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
            print(
                f"  id={_display(row.get('id'))} | "
                f"created_at_utc={_display(row.get('created_at_utc'))} | "
                f"level={_display(row.get('level'))} | "
                f"event_type={_display(row.get('event_type'))} | "
                f"series_id={_display(row.get('series_id'))} | "
                f"message={_display(row.get('message'))} | "
                f"detail={details}"
            )


def menu_panel(items: list[tuple[str, str]]) -> None:
    if _RICH and console:
        body = Text()
        for index, (key, description) in enumerate(items):
            if index:
                body.append("\n")
            body.append(f"{key:>2}  ", style="bold bright_cyan")
            body.append(str(description))
        console.print(
            Panel(
                body,
                title="COLLECTOR  |  CONTROL CENTER",
                subtitle="Grafana traffic ingestion",
                border_style="bright_cyan",
                padding=(1, 2),
                expand=True,
            )
        )
    else:
        print()
        print("=" * 48)
        print("  COLLECTOR")
        print("-" * 48)
        for key, description in items:
            print(f"  {key}. {description}")
        print("-" * 48)


def track_series(
    items: Iterable[_T],
    description: str = "Collecting traffic series",
) -> Iterator[_T]:
    """Wrap the existing series iterator in a visual progress bar without changing it."""
    if not (_RICH and console):
        yield from items
        return

    total = len(items) if hasattr(items, "__len__") else None
    with Progress(
        SpinnerColumn(style="bright_cyan"),
        TextColumn("{task.description}", style="cyan"),
        BarColumn(bar_width=28),
        TaskProgressColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=False,
        expand=True,
        refresh_per_second=8,
    ) as progress:
        yield from progress.track(
            items,
            description=description,
            total=total,
        )




def dual_panels(left_title: str, left_rows: list[tuple[str, Any]], right_title: str, right_rows: list[tuple[str, Any]]) -> None:
    """Side-by-side status panels when Rich is available."""
    if _RICH and console:
        from rich.columns import Columns
        def _mini(title: str, rows: list[tuple[str, Any]]) -> Panel:
            table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1), expand=True)
            table.add_column("k", style="dim", min_width=12)
            table.add_column("v")
            for k, v in rows:
                table.add_row(_text(k), _text(v))
            return Panel(table, title=_text(title, "bold bright_cyan"), border_style="bright_cyan", expand=True)
        console.print(Columns([_mini(left_title, left_rows), _mini(right_title, right_rows)], equal=True, expand=True))
    else:
        kv_table(left_title, left_rows)
        kv_table(right_title, right_rows)


def sleep_with_countdown(seconds: float, label: str = "Next collect") -> None:
    """In-place countdown on one line (does not scroll the terminal)."""
    total = max(0.0, float(seconds))
    if total <= 0:
        return
    end_at = time.monotonic() + total
    # Prefer a lightweight single-line countdown over multi-line progress spam.
    while True:
        left = end_at - time.monotonic()
        if left <= 0:
            break
        pct = max(0.0, min(100.0, (1.0 - left / total) * 100.0)) if total else 100.0
        bar_w = 24
        filled = int(bar_w * pct / 100.0)
        bar = "█" * filled + "░" * (bar_w - filled)
        status_line(f"{label}  [{bar}]  {left:5.0f}s left  ({pct:5.1f}%)")
        time.sleep(min(1.0, max(0.05, left)))
    end_status_line()
