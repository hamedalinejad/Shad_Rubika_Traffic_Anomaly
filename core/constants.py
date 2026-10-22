"""Shared Core constants — keep strings consistent across modules."""

from __future__ import annotations

# Detector hit status
STATUS_OK = "OK"
STATUS_HIGH = "HIGH"
STATUS_LOW = "LOW"
STATUS_SKIP = "SKIP"

# Alert severity
SEV_NONE = "none"
SEV_WARNING = "warning"
SEV_CRITICAL = "critical"

# Operational directions (ops_monitor + alerts)
DIR_SPIKE_UP = "SPIKE_UP"
DIR_SPIKE_DOWN = "SPIKE_DOWN"
DIR_MISSING = "MISSING"
DIR_FLATLINE = "FLATLINE"
DIR_HIGH = "HIGH"
DIR_LOW = "LOW"
DIR_MIXED = "MIXED"

# Labels
LABEL_NORMAL = "NORMAL"
LABEL_NO_BASELINE = "NO_BASELINE"
LABEL_BASELINE_INSUFFICIENT = "BASELINE_INSUFFICIENT"
LABEL_DISABLED = "DISABLED"

CORE_VERSION = "1.2.0"
