"""Canonical rules package (product scope).

Prefer:
  from core.rules.canonical import evaluate_all_canonical
  from core.rules.config_rules import validate_rules_section
"""

from __future__ import annotations

__all__ = ["evaluate_all_canonical", "validate_rules_section"]


def __getattr__(name: str):
    if name == "evaluate_all_canonical":
        from core.rules.canonical import evaluate_all_canonical
        return evaluate_all_canonical
    if name == "validate_rules_section":
        from core.rules.config_rules import validate_rules_section
        return validate_rules_section
    raise AttributeError(name)
