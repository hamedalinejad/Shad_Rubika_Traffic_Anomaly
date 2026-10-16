"""Terminal UI — rich panels/tables/progress when available."""

from __future__ import annotations

import time
from typing import Any

_RICH = False
try:
    from rich.console import Console
    from rich.table import Table
    from rich.panel import Panel
    from rich.progress import Progress, BarColumn, TextColumn, TimeRemainingColumn
    from rich import box
    _RICH = True
    console = Console(highlight=False, soft_wrap=True)
except Exception:
    console = None


def has_rich() -> bool:
    return _RICH


def rule(title: str = "") -> None:
    if _RICH and console:
        console.rule(f"[cyan]{title}[/]" if title else "", style="cyan")
    else:
        print(("=" * 16) + (f" {title} " if title else "") + ("=" * 16))


def header(title: str, subtitle: str = "") -> None:
    if _RICH and console:
        body = f"[bold cyan]{title}[/]"
        if subtitle:
            body += f"\n[dim]{subtitle}[/]"
        console.print()
        console.print(Panel(body, border_style="cyan", padding=(0, 1)))
    else:
        print()
        print("=" * 60)
        print(f"  {title}")
        if subtitle:
            print(f"  {subtitle}")
        print("=" * 60)


def ok(msg: str) -> None:
    if _RICH and console:
        console.print(f"[bold green]OK[/]   {msg}")
    else:
        print(f"[OK]   {msg}")


def warn(msg: str) -> None:
    if _RICH and console:
        console.print(f"[bold yellow]WARN[/] {msg}")
    else:
        print(f"[WARN] {msg}")


def error(msg: str) -> None:
    if _RICH and console:
        console.print(f"[bold red]ERR[/]  {msg}")
    else:
        print(f"[ERR]  {msg}")


def info(msg: str) -> None:
    if _RICH and console:
        console.print(f"[cyan]INFO[/] {msg}")
    else:
        print(f"[INFO] {msg}")


def dim(msg: str) -> None:
    if _RICH and console:
        console.print(f"[dim]{msg}[/]")
    else:
        print(msg)


def kv_table(title: str, rows: list[tuple[str, Any]]) -> None:
    if _RICH and console:
        t = Table(title=title, box=box.ROUNDED, show_header=False, padding=(0, 1))
        t.add_column("k", style="dim", min_width=14)
        t.add_column("v")
        for k, v in rows:
            t.add_row(str(k), str(v))
        console.print(t)
    else:
        print(f"  {title}")
        print("  " + "-" * 48)
        for k, v in rows:
            print(f"  {str(k):<18} {v}")
        print()


def points_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        warn("No points yet.")
        return
    if _RICH and console:
        t = Table(box=box.ROUNDED, title="Recent points")
        t.add_column("ID", style="dim")
        t.add_column("Flag")
        t.add_column("Series")
        t.add_column("timestamp_ms")
        t.add_column("value", justify="right")
        for r in rows:
            flag = "PEND" if not r.get("processed") else "DONE"
            style = "yellow" if flag == "PEND" else "green"
            t.add_row(
                str(r.get("id")),
                f"[{style}]{flag}[/]",
                str(r.get("series_id")),
                str(r.get("timestamp_ms")),
                f"{int(r.get('value') or 0):,}",
            )
        console.print(t)
    else:
        print("  Recent points")
        print("  " + "-" * 72)
        for r in rows:
            flag = "PEND" if not r.get("processed") else "DONE"
            print(
                f"  [{flag}] id={r.get('id')}  {r.get('series_id')}  "
                f"ts={r.get('timestamp_ms')}  value={r.get('value')}"
            )


def events_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        info("No collector events yet.")
        return
    if _RICH and console:
        t = Table(box=box.ROUNDED, title="Recent events")
        t.add_column("ID", style="dim")
        t.add_column("Lvl")
        t.add_column("Type")
        t.add_column("Series")
        t.add_column("Message")
        for r in rows:
            lvl = str(r.get("level") or "")
            style = {"error": "red", "warn": "yellow", "info": "cyan"}.get(lvl, "white")
            t.add_row(
                str(r.get("id")),
                f"[{style}]{lvl}[/]",
                str(r.get("event_type")),
                str(r.get("series_id") or "-"),
                str(r.get("message") or "")[:70],
            )
        console.print(t)
    else:
        print("  Recent events")
        print("  " + "-" * 72)
        for r in rows:
            print(
                f"  [{r.get('level')}] {r.get('event_type')}  "
                f"{r.get('series_id') or '-'}  {r.get('message')}"
            )


def menu_panel(items: list[tuple[str, str]]) -> None:
    if _RICH and console:
        lines = "\n".join(f"[bold cyan]{k}[/]  {v}" for k, v in items)
        console.print(Panel(lines, title="[bold]COLLECTOR[/]", border_style="cyan"))
    else:
        print()
        print("=" * 42)
        print("  COLLECTOR")
        print("-" * 42)
        for k, v in items:
            print(f"  {k}. {v}")
        print("-" * 42)


def sleep_with_countdown(seconds: float, label: str = "Next collect") -> None:
    """Visual countdown until next cycle (rich bar or plain ticks)."""
    total = max(1, int(seconds))
    if _RICH and console:
        try:
            with Progress(
                TextColumn(),
                BarColumn(bar_width=40),
                TimeRemainingColumn(),
                console=console,
                transient=True,
            ) as progress:
                task = progress.add_task(f"[cyan]{label}[/]", total=total)
                for _ in range(total):
                    time.sleep(1)
                    progress.advance(task)
            return
        except Exception:
            pass
    # plain fallback
    print(f"  {label}: sleep {total}s")
    step = 10 if total >= 30 else 5
    left = total
    while left > 0:
        chunk = min(step, left)
        time.sleep(chunk)
        left -= chunk
        if left > 0:
            print(f"  ... {left}s left")
