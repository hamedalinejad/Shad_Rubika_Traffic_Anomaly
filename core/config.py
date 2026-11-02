"""Load config/core.json — NOC-editable thresholds and toggles."""

from __future__ import annotations

import hashlib
import json
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from core.rules.config_rules import (
    RuleConfigError,
    default_rules_section,
    migrate_l1_thresholds_into_rules,
    validate_rules_section,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "core.json"
COLLECTOR_CONFIG_PATH = ROOT / "config" / "collector.json"


class ConfigurationError(Exception):
    """Raised when core.json is missing, unreadable, or structurally invalid."""
