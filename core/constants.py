"""Shared constants — alert taxonomy, severities, directions."""

from __future__ import annotations

# Detector statuses
STATUS_OK = "OK"
STATUS_HIGH = "HIGH"
STATUS_LOW = "LOW"
STATUS_SKIP = "SKIP"

# Alert severity ladder
SEV_NONE = "none"
SEV_INFO = "info"
SEV_WARNING = "warning"
SEV_CRITICAL = "critical"

SEVERITY_RANK = {
    SEV_NONE: 0,
    SEV_INFO: 1,
    SEV_WARNING: 2,
    SEV_CRITICAL: 3,
}

# Alert rule families (stored in detail.rule / used for routing)
RULE_OPS_POINT_CHANGE = "ops_point_change"
RULE_OPS_MISSING = "ops_missing"
RULE_OPS_FLATLINE = "ops_flatline"
RULE_BASELINE_DETECT = "baseline_detect"
RULE_HARD_ZERO = "hard_zero"
RULE_HARD_CLIP = "hard_clip"
RULE_DRIFT_EWMA = "drift_ewma"
RULE_DRIFT_CUSUM = "drift_cusum"

# Operational / baseline directions (fingerprint second half)
DIR_SPIKE_UP = "SPIKE_UP"
DIR_SPIKE_DOWN = "SPIKE_DOWN"
DIR_MISSING = "MISSING"
DIR_FLATLINE = "FLATLINE"
DIR_HIGH = "HIGH"
DIR_LOW = "LOW"
DIR_MIXED = "MIXED"
DIR_HARD_ZERO = "HARD_ZERO"
DIR_HARD_CLIP = "HARD_CLIP"
DIR_DRIFT_UP = "DRIFT_UP"
DIR_DRIFT_DOWN = "DRIFT_DOWN"

# Detection labels
LABEL_NORMAL = "NORMAL"
LABEL_NO_BASELINE = "NO_BASELINE"
LABEL_BASELINE_INSUFFICIENT = "BASELINE_INSUFFICIENT"
LABEL_DISABLED = "DISABLED"
LABEL_ANOMALY_HIGH = "ANOMALY_HIGH"
LABEL_ANOMALY_LOW = "ANOMALY_LOW"
LABEL_ANOMALY_MIXED = "ANOMALY_MIXED"

# Series behaviour profiles (phase 1)
PROFILE_STABLE = "stable"
PROFILE_VOLATILE = "volatile"
PROFILE_COUNTER = "counter"
PROFILE_UNKNOWN = "unknown"

CORE_VERSION = "2.0.0"


# Canonical rule evaluation results (PHASE C2.1) — exactly four values
EVAL_MATCH = "MATCH"
EVAL_NO_MATCH = "NO_MATCH"
EVAL_SKIPPED = "SKIPPED"
EVAL_ERROR = "ERROR"
EVAL_STATUSES = frozenset({EVAL_MATCH, EVAL_NO_MATCH, EVAL_SKIPPED, EVAL_ERROR})
