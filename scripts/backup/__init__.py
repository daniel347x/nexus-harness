"""Core WSL backup package (MasterSpec [ap:K22O85] §5.1).

Exports the explicit Asset Catalog (`catalog`), the pure-stdlib shared decision
ledger seam (`decisions`), vault primitives (`vault`), atomic 3-state health
evaluation/publication (`health`), and the backup execution engine (`engine`).
"""
from __future__ import annotations

from . import catalog, decisions, engine, health, vault

__all__ = ["catalog", "decisions", "vault", "health", "engine"]
