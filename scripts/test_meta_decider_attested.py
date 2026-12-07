"""P3 [ap:Y1I5DT] §4.4, E1.1: the typed decider carries ``attested``, and ``keeper`` is a decider kind."""
import pytest

from engine.meta import _close_fact, holds
from engine.meta.feeds import double_card


def test_decider_carries_attested():
    assert "keeper" in holds.DECIDER_KINDS                   # the engine's own rule (a release, the 24-hour card)
    assert holds.decider("session", "cc-1") == {"kind": "session", "ref": "cc-1", "attested": False}
    assert holds.decider("manager", "cc-2", attested=True) == {"kind": "manager", "ref": "cc-2", "attested": True}
    assert holds.decider("keeper", "seatbases:h1") == {"kind": "keeper", "ref": "seatbases:h1", "attested": False}
    assert holds.decider("unknown") == {"kind": "unknown", "ref": None, "attested": False}
    for told in (1, "true", None, 0.0):                       # the host sets it, as a bool; nothing else is a proof
        with pytest.raises(ValueError):
            holds.decider("dan", attested=told)


def test_close_fact_keeps_card_decider_unchanged():
    """P3 [ap:Y1I5DT] E2.1: the decider is read from the session's card (``facts.card1.close.decider``), a double's
    ``decider`` field landing there; all three keys are carried unchanged."""
    proven = {"kind": "session", "ref": "cc-1", "attested": True}
    row = {"backend": "claude", "facts": {"state": "exited", "owner": "gone",
                                          "card1": double_card("cc-1", "claude", "gone", owner="gone",
                                                               decider=dict(proven))}}
    assert _close_fact(row)["decider"] == proven              # all three keys, unchanged
    keeper = {"kind": "keeper", "ref": "role:inbox", "attested": False}
    row = {"backend": "antigravity", "facts": {"owner": "gone", "occupied": False,
                                               "card1": double_card("agy-1", "neon", "gone", owner="gone",
                                                                    absence_proved=True, decider=dict(keeper))}}
    assert _close_fact(row)["decider"] == keeper
    row = {"backend": "antigravity", "facts": {"owner": "gone", "occupied": False,
                                                "card1": double_card("agy-1", "neon", "gone", owner="gone",
                                                                     absence_proved=True,
                                                                     decider={"kind": "watch_seat", "ref": "item:3"})}}
    assert _close_fact(row)["decider"] == {"kind": "watch_seat", "ref": "item:3", "attested": False}   # none: false
    row = {"backend": "claude", "facts": {"owner": "gone", "close_reason": "collected"}}
    assert _close_fact(row)["decider"] == {"kind": "collector", "ref": "close_reason:collected", "attested": False}
    row = {"backend": "claude", "facts": {"owner": "gone",
                                          "card1": double_card("cc-1", "claude", "gone", owner="gone",
                                                               decider={"kind": "dan", "ref": "x", "attested": "yes"})}}
    assert _close_fact(row)["decider"] == {"kind": "unknown", "ref": None, "attested": False}   # untyped: no decider
