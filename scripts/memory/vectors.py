"""Piece B replaces this keyword-only source.

source(store, phrasings, levels, *, cfg=None) -> None | dict.
The result dictionary has:
  lists: {level: [ranked_for_phrasing_0, ranked_for_phrasing_1, ...]}
    Each ranked list contains (chunk_id, cosine_score) pairs, best first, up to
    200 candidates so search can filter to list_depth.
  model: a printable model/provider description, mode: contextual or flat.
  reason: optional explanation when no meaning lists could be made.
Search owns filters, RRF, protection, copies, time, climbs and rendering.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def source(store, phrasings: list[str], levels: list[int], *, cfg: dict | None = None) -> dict | None:
    """No vectors until piece B lands; keyword search always remains available."""
    return None
