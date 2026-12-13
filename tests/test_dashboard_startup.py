"""Bounded Formula V4 startup preparation retry contract."""
from __future__ import annotations

from unittest.mock import patch

import run_dashboard
from src import baseline_worker


class _InlineThread:
    def __init__(self, *, target, name, daemon):
        self.target = target
        self.name = name
        self.daemon = daemon

    def start(self):
        self.target()


def test_dashboard_startup_retries_transient_visual_prewarm_failure(capsys):
    results = [
        {"status": "FAILED", "error": "temporary SQLite busy", "series": {}},
        {"status": "PREPARED_FOR_VISUALS", "series": {}},
    ]
    with patch.object(run_dashboard, "_collector_v4_startup_readiness", return_value=(True, [])), \
         patch.object(run_dashboard.threading, "Thread", _InlineThread), \
         patch.object(run_dashboard.time, "sleep", return_value=None), \
         patch.object(
             baseline_worker,
             "_prepare_formula_v4_live_checkpoints",
             side_effect=results,
         ) as prepare:
        run_dashboard._start_background_formula_v4_preparation()

    assert prepare.call_count == 2
    output = capsys.readouterr().out
    assert "BACKGROUND RETRY" in output
    assert "BACKGROUND READY" in output
