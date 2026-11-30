"""The Switchboard (spec [ap:D0GOY0] §8, §15; ruling [ap:1188XR]): the engine's acting module. Unit 1 builds its
first step, the Manager on duty's watches (``watches.py``): it writes only ``sb_*`` tables (and the journal through the
store), and imports the Store, the Door and Seats (§9), never the keeper. Unit 2 adds the commitments, the rules file
and the other owners.
"""
from __future__ import annotations

from .watches import Switchboard, cause

__all__ = ["Switchboard", "cause"]
