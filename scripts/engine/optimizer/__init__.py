"""Optimizer pass declarations in the engine's one store (F4 §3.14.5)."""
from __future__ import annotations

from .schema import OPTIMIZER_SCHEMA, SCHEMA_NAME, ensure
from .store import record_pass_event

__all__ = ("SCHEMA_NAME", "OPTIMIZER_SCHEMA", "ensure", "record_pass_event")
