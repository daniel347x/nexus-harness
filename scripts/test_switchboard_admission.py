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
    # The allocator's typed queue/holds are a separate Room authority; this file's subject is the closure policy.
    monkeypatch.setattr(admission, "_queue_and_hold", lambda program: (None, None))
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


def test_running_counts_the_shared_room_only_execution_envelope(monkeypatch):
    """`_running` consumes `oc_running.running_envelope` and the allocator's existing observe/room_execution."""
    import oc_allocator_loop
    import oc_running

    attribution = {"schemaVersion": 1, "mode": "running", "status": "ok",
                   "sessions": [], "accounts": {}}
    calls = {}

    async def envelope():
        return attribution

    def room_execution(*, attribution=None):
        calls["attribution"] = attribution
        return {"status": "ok", "programs": {}}

    def observe(programs, observed, counting):
        calls["observed"] = observed
        counting["programs"][P] = {"observed_lines": 3}

    monkeypatch.setattr(oc_running, "running_envelope", envelope)
    monkeypatch.setattr(oc_allocator_loop, "room_execution", room_execution)
    monkeypatch.setattr(oc_allocator_loop, "observe", observe)
    assert admission._running(P, ["implementer"]) == 3
    assert calls["attribution"] is attribution and calls["observed"] == {"status": "ok", "programs": {}}


def test_running_never_counts_an_error_or_degraded_envelope(monkeypatch):
    import oc_allocator_loop
    import oc_running

    async def error():
        return {"status": "error", "error": "running sessions UNKNOWN: store unreadable"}

    monkeypatch.setattr(oc_running, "running_envelope", error)
    with pytest.raises(RuntimeError, match="UNKNOWN"):
        admission._running(P, ["implementer"])

    async def partial():
        return {"status": "partial", "notes": ["opencode: silent"]}

    monkeypatch.setattr(oc_running, "running_envelope", partial)
    monkeypatch.setattr(oc_allocator_loop, "room_execution", lambda *, attribution=None: {"status": "partial"})
    with pytest.raises(RuntimeError, match="partial"):
        admission._running(P, ["implementer"])
