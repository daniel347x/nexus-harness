"""F2 snapshots Store module: etch-only Workflowy session snapshot records."""
from __future__ import annotations

from .schema import SCHEMA_NAME, SNAPSHOTS_SCHEMA, ensure

__all__ = ("SCHEMA_NAME", "SNAPSHOTS_SCHEMA", "ensure")
