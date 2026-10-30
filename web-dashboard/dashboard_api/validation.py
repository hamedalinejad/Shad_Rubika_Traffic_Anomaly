"""Shared validation primitives for the dashboard API."""
from __future__ import annotations

import re

# SQLite identifiers cannot be supplied as SQL parameters. Accept only plain
# unquoted identifiers; all values are still quoted when interpolated into SQL.
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
