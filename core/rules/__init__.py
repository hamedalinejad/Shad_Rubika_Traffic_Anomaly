"""Rule engines: canonical PHASE C rules + legacy hard/drift/multi_window."""
from core.rules.hard import HardRulesEngine
from core.rules.drift import DriftEngine
from core.rules.multi_window import MultiWindowGate
from core.rules.canonical import (
    CANONICAL_RULE_IDS,
    evaluate_all_canonical,
    RuleResult,
)
from core.rules.config_rules import (
    RuleConfigError,
    validate_rules_section,
    resolve_rules_for_series,
    default_rules_section,
)

__all__ = [
    "HardRulesEngine",
    "DriftEngine",
    "MultiWindowGate",
    "CANONICAL_RULE_IDS",
    "evaluate_all_canonical",
    "RuleResult",
    "RuleConfigError",
    "validate_rules_section",
    "resolve_rules_for_series",
    "default_rules_section",
]
