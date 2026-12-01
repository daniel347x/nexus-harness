"""Observational job selection for the boom; no I/O, caches or program creation.

The grouping lives in Meta's rules (spec [ap:VXED27] §5 M1): re-exported here until its callers move (M1a)."""
from engine.meta.rules import Entry, ViewEntries, activity, links  # noqa: F401
