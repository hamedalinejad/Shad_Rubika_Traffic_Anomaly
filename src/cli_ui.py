"""Shared CLI UI for Core (main.py) — rich optional."""

from __future__ import annotations

from typing import Any

_RICH = False
try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich import box
    _RICH = True
    console = Console(highlight=False)
except Exception:
    console = None


def has_rich() -> bool:
    return _RICH


def header(title: str) -> None:
    if _RICH and console:
        console.print()
        console.print(Panel.fit(f"[bold cyan]{title}[/]", border_style="cyan"))
    else:
        print()
        print("=" * 55)
        print(f"  {title}")
        print("=" * 55)


def menu_header(title: str) -> None:
    header(title)


def section(title: str) -> None:
    if _RICH and console:
        console.print(f"[dim]--- {title} ---[/]")
    else:
        print(f"  --- {title} ---")


def item(key: str, label: str) -> None:
    if _RICH and console:
        console.print(f"  [cyan]{key}.[/] {label}")
    else:
        print(f"  {key}. {label}")


def ok(msg: str) -> None:
    if _RICH and console:
        console.print(f"[green]OK[/]  {msg}")
    else:
        print(f"[OK]  {msg}")


def err(msg: str) -> None:
    if _RICH and console:
        console.print(f"[red]ERR[/]  {msg}")
    else:
        print(f"[ERR]  {msg}")


def warn(msg: str) -> None:
    if _RICH and console:
        console.print(f"[yellow]WARN[/]  {msg}")
    else:
        print(f"[WARN]  {msg}")


def dim(msg: str) -> None:
    if _RICH and console:
        console.print(f"[dim]{msg}[/]")
    else:
        print(msg)


def menu_footer() -> None:
    if _RICH and console:
        console.print("[dim]" + ("-" * 55) + "[/]")
    else:
        print("  " + "-" * 55)
