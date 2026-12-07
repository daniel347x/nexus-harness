"""E2.8: the Neon context watchdog uses the stored context report, not OpenCode."""
from __future__ import annotations

import pytest

from engine.switchboard import checks

AGY = "agy-11111111-2222-4333-8444-555555555555"


def test_reads_card_context_not_opencode(monkeypatch):
    import oc_client
    monkeypatch.setattr(oc_client, "oc_get", lambda *a, **kw: pytest.fail("no OpenCode read for Neon"))
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda *a, **kw: pytest.fail("no OpenCode messages for Neon"))
    report = {"ok": True, "backend": "antigravity", "occupancy": 350000, "planning_reference": {"tokens": 498303},
              "advisory": {"target_fraction": 0.7}}
    card = {"id": AGY, "context": report, "labels": {}}
    fraction, target = checks.context_of(AGY, card=card)
    assert fraction == pytest.approx(350000 / 498303) and target == 0.7
    assert checks.context_of(AGY, card={"id": AGY, "context": None}) == (None, 1.0)
