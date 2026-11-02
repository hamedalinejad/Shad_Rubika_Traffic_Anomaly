"""Rule engines package.

Import canonical helpers directly from submodules to avoid circular imports:
  from core.rules.canonical import evaluate_all_canonical
  from core.rules.config_rules import validate_rules_section

Legacy engines (lazy):
  from core.rules.hard import HardRulesEngine
"""

from __future__ import annotations

__all__ = [
    "HardRulesEngine",
    "DriftEngine",
    "MultiWindowGate",
]


def __getattr__(name: str):
    if name == "HardRulesEngine":
        from core.rules.hard import HardRulesEngine
        return HardRulesEngine
    if name == "DriftEngine":
        from core.rules.drift import DriftEngine
        return DriftEngine
    if name == "MultiWindowGate":
        from core.rules.multi_window import MultiWindowGate
        return MultiWindowGate
    raise AttributeError(name)
