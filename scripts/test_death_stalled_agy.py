"""E2.8: a Neon stall is a reading of the stored card, never a host probe."""
from __future__ import annotations

import pytest

from engine.switchboard import death

AGY = "agy-11111111-2222-4333-8444-555555555555"
NOW = 1_800_000_000.0


def test_turn_in_progress_past_threshold_reads_stalled(monkeypatch):
    monkeypatch.setattr(death, "_cheap_activity", lambda *a: pytest.fail("no host activity read"))
    card = {"turn": {"state": "in_progress", "boundary_at": {"mono": 10, "boot_id": "host", "at": NOW - 901}}}
    got = death.stalled(AGY, NOW, {"card": lambda sid: card})
    assert got and got["stalled"] and got["minutes"] == 15
    card["turn"]["boundary_at"]["at"] = NOW - 60
    assert death.stalled(AGY, NOW, {"card": lambda sid: card})["stalled"] is False
    card["turn"]["state"] = "idle"
    card["turn"]["boundary_at"]["at"] = NOW - 10000
    assert death.stalled(AGY, NOW, {"card": lambda sid: card})["stalled"] is False


def test_neon_threshold_is_at_least_two_minutes(monkeypatch):
    monkeypatch.setattr(death, "HANG_MINUTES", 0.1)
    card = {"turn": {"state": "in_progress", "boundary_at": {"at": NOW - 119}}}
    assert death.stalled(AGY, NOW, {"card": lambda sid: card})["stalled"] is False
    card["turn"]["boundary_at"]["at"] = NOW - 121
    assert death.stalled(AGY, NOW, {"card": lambda sid: card})["stalled"] is True
