"""Live, thread-safe CLI progress view for parallel panel collection."""
from __future__ import annotations

import threading
import time
from typing import Any, Iterable

from collector import ui

try:
    from rich.console import Group
    from rich.live import Live
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeElapsedColumn,
    )
    from rich.table import Table
    from rich.text import Text
    _RICH_LIVE = True
except Exception:
    Group = Live = Progress = Table = Text = None  # type: ignore[assignment]
    _RICH_LIVE = False


_FINAL_STATES = {
    "NEW", "NEW OFF-GRID", "OFF_GRID DUPLICATE", "DUPLICATE", "FAILED", "CIRCUIT OPEN", "SKIPPED",
    "INVALID QUERY", "STALE/DUP", "RETRY EXHAUSTED", "BUDGET SKIP", "QUEUE TIMEOUT",
}


def _truncate(value: Any, limit: int = 74) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


class ParallelCollectionProgress:
    """One aggregate progress bar plus a compact live table of per-series states."""

    def __init__(self, series_ids: Iterable[str], *, max_workers: int) -> None:
        self.series_ids = list(series_ids)
        self.total = len(self.series_ids)
        self.max_workers = max(1, int(max_workers))
        self._lock = threading.RLock()
        self._done: set[str] = set()
        self._started_at = time.monotonic()
        self._states: dict[str, dict[str, Any]] = {
            series_id: {
                "endpoint": "—",
                "state": "QUEUED",
                "attempt": "—",
                "detail": "Waiting for a worker",
                "updated_at": self._started_at,
            }
            for series_id in self.series_ids
        }
        self._progress = None
        self._progress_task_id = None
        self._live = None
        self._rich_enabled = bool(_RICH_LIVE and ui.has_rich() and ui.console is not None)

    def __enter__(self) -> "ParallelCollectionProgress":
        if self._rich_enabled:
            self._progress = Progress(
                SpinnerColumn(style="bright_cyan"),
                TextColumn("[bold cyan]{task.description}[/bold cyan]"),
                BarColumn(bar_width=34),
                TaskProgressColumn(),
                MofNCompleteColumn(),
                TimeElapsedColumn(),
                console=ui.console,
                expand=True,
                refresh_per_second=8,
                transient=False,
            )
            self._progress_task_id = self._progress.add_task(
                f"Panel workers · max {self.max_workers}", total=self.total
            )
            self._live = Live(
                self._render_group(),
                console=ui.console,
                refresh_per_second=8,
                transient=False,
                vertical_overflow="ellipsis",
            )
            self._live.start(refresh=True)
        else:
            print("=" * 92)
            print(f"PARALLEL COLLECTOR | workers={self.max_workers} | panels={self.total}")
            print("=" * 92)
        return self

    def _render_table(self) -> Any:
        table = Table(title="Live panel intake", box=None, expand=True, pad_edge=False)
        table.add_column("Panel", style="bold", max_width=31, overflow="ellipsis")
        table.add_column("Endpoint", max_width=13, overflow="ellipsis")
        table.add_column("State", max_width=17, overflow="ellipsis")
        table.add_column("Attempt", justify="right", max_width=9)
        table.add_column("Latest detail", overflow="ellipsis")
        with self._lock:
            running = [
                (key, item) for key, item in self._states.items()
                if key not in self._done and item["state"] != "QUEUED"
            ]
            recent_done = sorted(
                [(key, item) for key, item in self._states.items() if key in self._done],
                key=lambda pair: pair[1]["updated_at"],
                reverse=True,
            )
            queued_count = sum(
                1 for key, item in self._states.items()
                if key not in self._done and item["state"] == "QUEUED"
            )
            rows = running[:8]
            room = max(0, 13 - len(rows))
            rows.extend(recent_done[:room])
            if not rows and queued_count:
                table.add_row("—", "—", "QUEUED", "—", f"{queued_count} panel(s) waiting for a worker")
            else:
                for key, item in rows:
                    state = str(item["state"])
                    style = (
                        "green" if state in {"NEW", "NEW OFF-GRID"} else
                        "cyan" if state in {"QUERYING", "CONNECTING"} else
                        "yellow" if state in {"WAIT SLOT", "RETRYING", "DUPLICATE", "STALE/DUP", "RETRY EXHAUSTED", "OFF_GRID DUPLICATE"} else
                        "red" if state in {"FAILED", "CIRCUIT OPEN", "INVALID QUERY", "QUEUE TIMEOUT"} else
                        "dim"
                    )
                    table.add_row(
                        _truncate(key, 31),
                        _truncate(item["endpoint"], 13),
                        Text(state, style=style),
                        str(item["attempt"]),
                        _truncate(item["detail"], 74),
                    )
            total_waiting = queued_count
            if total_waiting:
                table.caption = f"{total_waiting} queued · {len(running)} active · {len(self._done)}/{self.total} completed"
            else:
                table.caption = f"{len(running)} active · {len(self._done)}/{self.total} completed"
        return table

    def _render_group(self) -> Any:
        return Group(self._progress, self._render_table())

    def update(
        self,
        series_id: str,
        *,
        endpoint: str | None = None,
        state: str | None = None,
        attempt: int | str | None = None,
        detail: str | None = None,
    ) -> None:
        with self._lock:
            current = self._states.setdefault(
                series_id,
                {"endpoint": "—", "state": "QUEUED", "attempt": "—", "detail": "", "updated_at": time.monotonic()},
            )
            if endpoint is not None:
                current["endpoint"] = endpoint
            if state is not None:
                current["state"] = state
            if attempt is not None:
                current["attempt"] = str(attempt)
            if detail is not None:
                current["detail"] = _truncate(detail, 110)
            current["updated_at"] = time.monotonic()
            complete_now = state in _FINAL_STATES and series_id not in self._done
            if complete_now:
                self._done.add(series_id)
                if self._progress is not None and self._progress_task_id is not None:
                    self._progress.advance(self._progress_task_id, 1)
            live = self._live
            rich = self._rich_enabled
        if live is not None and rich:
            try:
                live.update(self._render_group(), refresh=True)
            except Exception:
                # Rendering failure must never be a collection failure.
                self._rich_enabled = False
        elif not rich and (state in _FINAL_STATES or state == "RETRYING" or state == "QUERYING"):
            with self._lock:
                count = len(self._done)
                current = self._states.get(series_id, {})
                print(
                    f"[{count:>3}/{self.total}] {str(current.get('state','?')):<15} "
                    f"{series_id} | {current.get('detail','')}",
                    flush=True,
                )

    def final_table(self) -> Any:
        """Build the final result table after workers have finished."""
        if not (_RICH_LIVE and ui.has_rich() and ui.console is not None):
            with self._lock:
                print("\nFINAL PANEL RESULTS")
                for series_id in self.series_ids:
                    item = self._states.get(series_id, {})
                    print(
                        f"{str(item.get('state','UNKNOWN')):<16} {series_id} "
                        f"| {item.get('detail','')}"
                    )
            return None
        table = Table(title="Cycle results", expand=True)
        table.add_column("Panel", style="bold", overflow="ellipsis")
        table.add_column("Endpoint")
        table.add_column("Final state")
        table.add_column("Attempts", justify="right")
        table.add_column("Details", overflow="fold")
        with self._lock:
            for series_id in self.series_ids:
                item = self._states.get(series_id, {})
                state = str(item.get("state", "UNKNOWN"))
                color = "green" if state in {"NEW", "NEW OFF-GRID"} else "yellow" if state in {"DUPLICATE","STALE/DUP","RETRY EXHAUSTED","BUDGET SKIP","OFF_GRID DUPLICATE"} else "red" if state in {"FAILED","CIRCUIT OPEN","INVALID QUERY","QUEUE TIMEOUT"} else "white"
                table.add_row(
                    series_id,
                    str(item.get("endpoint", "—")),
                    Text(state, style=color),
                    str(item.get("attempt", "—")),
                    str(item.get("detail", "")),
                )
        return table

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._live is not None:
            try:
                self._live.stop()
            except Exception:
                pass
        if self._progress is not None:
            try:
                self._progress.stop()
            except Exception:
                pass
