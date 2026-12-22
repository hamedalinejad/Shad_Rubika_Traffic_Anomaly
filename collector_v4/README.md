# Collector V4

See the [Persian setup guide](../README-FA.md) for installation, time semantics and baseline configuration.

- The two entries in registry.json define the Shad/Rubika queries. The original templates supply datasource, item ID and alias. The collector builds a half-open time range, preserves exact decimal text and removes the template row limit.
- Each graph has an independent OS writer lock and a short snapshot lock. Hot and Cold use separate SQLite stores with raw revision counters. Migration checks the full copied rows before deleting Hot copies.
- Failed requests have a retry budget. Missing observations use separate delayed recovery jobs. Late observations from catch-up ranges are eligible backfill. A repeated source timestamp with differing values is recorded as a conflict and excluded from modeling.
- grid.py implements the 120-second odd-minute grid, five-minute release lag and 60-second grace. Exact timestamps stay in storage. When several valid timestamps map to one slot, the latest wins in the model.
- baseline_source.py reads the stores without writing telemetry. src/builder.py supplies the same versioned data to both the offline command and the dashboard. The old Core and Bus are not required.
