"""F2-B: admission consumes the same SQLite-only closure authority as a real seat start."""
from __future__ import annotations

import pytest

from engine.switchboard import admission
from oc_seat_posture import Closure

P = "[ap:PROG01]"


@pytest.fixture
def reading(monkeypatch):
    import oc_seat_posture as posture
    import oc_view_research
    monkeypatch.setattr(admission, "_note", lambda handle: "allocator_status:\n  programs: []")
    import oc_posture
    monkeypatch.setattr(oc_posture, "parse_queue", lambda note: {"entries": []})
    monkeypatch.setattr(posture, "seat_model", lambda agent: "openai/gpt-6.1-sol#xhigh")
    monkeypatch.setattr(posture, "call_families", lambda: {"openai": "chatgpt"})
    monkeypatch.setattr(posture, "read_bands", lambda: ({"chatgpt": "cold"}, "now", None))
    monkeypatch.setattr(oc_view_research, "company_facing", lambda p: False)
    monkeypatch.setattr(admission, "_lines", lambda program, closure: (closure.lines_cap or 2, ["implementer"]))
    monkeypatch.setattr(admission, "_running", lambda program, roles: 0)
    return posture


def test_admission_reads_shared_closure_without_recorded_callback(reading, monkeypatch):
    calls = []
    monkeypatch.setattr(reading, "closed_families",
                        lambda program: calls.append(program) or Closure(lines_cap=2))
    ok, why = admission.read({"program": P, "agent": "quick-sol61-xhigh"})
    assert ok and calls == [P] and "0 of 2" in why


def test_admission_unknown_allocator_never_silently_opens(reading, monkeypatch):
    monkeypatch.setattr(reading, "closed_families",
                        lambda program: (_ for _ in ()).throw(RuntimeError("fixture engine unreadable")))
    ok, why = admission.read({"program": P, "agent": "quick-sol61-xhigh"})
    assert not ok and "allocator authority unreadable" in why


@pytest.mark.parametrize("closure", [
    Closure({"chatgpt": ["policy"]}), Closure(state="paused"), Closure(state="stopped"),
    Closure(state="halted"), Closure(lines_cap=0),
])
def test_admission_typed_closed_or_held_policy_refuses(reading, monkeypatch, closure):
    monkeypatch.setattr(reading, "closed_families", lambda program: closure)
    ok, why = admission.read({"program": P, "agent": "quick-sol61-xhigh"})
    assert not ok and ("closed" in why or "holds" in why)
