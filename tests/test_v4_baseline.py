"""Focused contracts for the time grid, causal bands and visible transitions."""
import unittest

import numpy as np
from collector_v4.grid import GRID_MS, due_slot, mature_slot, map_source, next_poll
from collector_v4.collector import load_registry, _expected_grid_coverage
from src.builder_v4 import settings
from src.baseline_v4 import DAY, WEEK, evaluate, episodes


class LiveContracts(unittest.TestCase):
    def test_publication_boundary(self):
        minute = 60000
        self.assertEqual(due_slot(10 * minute), 5 * minute)
        self.assertEqual(mature_slot(11 * minute - 1), 3 * minute)
        self.assertEqual(map_source(6 * minute), (5 * minute, minute))
        self.assertEqual(next_poll(10 * minute + 12000, True), 11 * minute + 5000)
        check = _expected_grid_coverage(5 * minute, 9 * minute, [(6 * minute, 42)], now_ms=11 * minute)
        self.assertEqual((check["expected_points"], check["missing_points"]), (1, 0))

    def test_weekly_rise_distinct_from_burst(self):
        cfg, graph = settings(), load_registry()["graphs"][0]
        ts = np.arange(9 * WEEK + 60, dtype=np.int64) * GRID_MS + 60_000
        slots = np.arange(len(ts))
        y = 900 + 350 * np.sin(slots / DAY * 2 * np.pi)
        for w in [6,7,8,9]:
            y[w*WEEK:w*WEEK+40] *= 1.6
        y[-10:] = np.nan
        before = evaluate(ts, y, cfg, graph)
        self.assertEqual(before["status"][-40], "inside")
        y[-38:-34] *= 1.7
        y[-28:-26] = 0
        y[-26] = np.nan
        after = evaluate(ts, y, cfg, graph)
        for key in ("expected","high","low"):
            self.assertEqual(before[key][-38], after[key][-38])
        self.assertEqual(after["status"][-38:-33].tolist(), ["above"]*4+["inside"])
        events = episodes(ts, y, after, 40)
        self.assertTrue(any(e["returned"]==ts[-34] and e["slots"]==4 for e in events))
        self.assertTrue(any(e["start"]==ts[-28] and e["endType"]=="unknown" for e in events))
        self.assertTrue(np.isfinite(after["expected"][-10:]).all())
        self.assertTrue((after["status"][-10:]=="forecast").all())
