"""E2.6: E1's two-pass orphan becomes one item, and a recorded base removal remains a release."""
from __future__ import annotations

from engine.seats import queue
from test_engine_meta import C1, T0, card
from test_meta_hold_plan import hold, stepped


def test_role_retired_without_handover_raises_item():
    meta, feeds, port, _ = stepped([card(C1, holds=[hold("tenure", "role:inbox")], generation=3)])
    meta.admit_holds(T0 + 1)
    assert queue.open_items(queue.read(meta.store, "watch")) == []
    meta.admit_holds(T0 + 2)
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    assert opened["source"] == "program_core"
    assert opened["item"]["key"] == [C1, 3, "hold_orphaned"]
    assert opened["item"]["detail"]["holds"][0]["ref"] == "role:inbox"
    meta.admit_holds(T0 + 3)
    assert len(queue.read(meta.store, "watch")["items"]) == 1 and port.calls == []
    feeds["claude"].put(card(C1, holds=[], generation=3, recency=T0 + 4))
    meta.step(T0 + 4)
    meta.admit_holds(T0 + 4)
    assert queue.open_items(queue.read(meta.store, "watch")) == []


def test_base_unregistered_raises_item():
    """A base hold with no registration record is an orphan; leaving a readable registry is not."""
    meta, _, _, _ = stepped([card(C1, holds=[hold("base", "retained base")], generation=2)])
    meta.admit_holds(T0 + 1)
    meta.admit_holds(T0 + 2)
    [opened] = queue.open_items(queue.read(meta.store, "watch"))
    assert opened["item"]["key"] == [C1, 2, "hold_orphaned"]
