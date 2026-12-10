"""Offline tests for oc_preflight Antigravity Conductor support (Piece A5): read-only oc_agy.state checks."""
import asyncio
from contextlib import redirect_stdout
import io
from types import SimpleNamespace

import pytest

import oc_agy
import oc_backend
import oc_managers
import oc_meta
import oc_preflight

PROG = "[ap:PROG01]"
AGY_1 = "agy-11111111-1111-4111-8111-111111111111"
AGY_2 = "agy-22222222-2222-4222-8222-222222222222"


def agy_idle(eid=AGY_1):
    return {
        "execution_id": eid, "owner": "owned", "durability": "verified", "phase": "done",
        "own_turn": "idle", "active_response": False, "pending_inputs": [], "pending_message_uuids": [],
        "tasks": {"coverage": "complete", "items": []}, "wake_pending": False, "fully_idle": True, "reasons": [],
    }


def agy_gone_proved(eid=AGY_1):
    return {
        "execution_id": eid, "owner": "gone", "durability": "verified", "phase": "done",
        "process_witness": "w1", "generation": 1, "run_dir": "/tmp/run-1",
        "owner_evidence": {"process_witness": "w1", "generation": 1, "run_dir": "/tmp/run-1",
                           "process_checked": True, "process_absent": True, "lock_held": False},
        "reasons": [],
    }


def agy_running(eid=AGY_1, phase="running"):
    return {
        "execution_id": eid, "owner": "owned", "durability": "verified", "phase": phase,
        "own_turn": "running" if phase == "running" else "idle", "active_response": phase == "running",
        "pending_inputs": [], "tasks": {"coverage": "complete", "items": [{"id": "t1"}] if phase == "waiting" else []},
        "wake_pending": False, "fully_idle": False, "reasons": [],
    }


def _wire_preflight_room(monkeypatch, states, registry):
    """Keep stored cards and native occupancy diagnostics distinct behind a real Meta/Room reader.

    W4-A: the preflight reads the program's tenures from the engine store's ``seats_tenures``, so the fixture seeds the
    authority from the note-shaped ``registry`` beside one stored card per host record (published through the host's own
    feed conversion); a missing native diagnostic never erases its previously published stored card."""
    from engine.meta import Meta
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryOpenCode, MemoryRecords
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_meta_store
    import oc_binding
    host, coverage = MemoryAntigravity(), {"down": False}

    def open_meta(**kwargs):
        host.down = coverage["down"]
        host.cards = {sid: card for sid, card in host.cards.items() if sid in states}
        for sid, rec in states.items():
            if rec is None:  # a missing native diagnostic does not erase its previously published stored card
                continue
            occupied = not bool((rec.get("owner_evidence") or {}).get("process_absent"))
            host.put(sid, **{**rec, "program": PROG, "occupied": occupied,
                             "labels": {"program": PROG, "kind": "conductor"}})
        records = MemoryRecords()
        records.roots[PROG] = {"name": f"{PROG} Fixture program #prog-root", "note": "",
                               "registry": registry, "children": []}
        published = [] if coverage["down"] else HostAntigravity(host).select("program", PROG)
        cards = [{"id": row["id"], "backend": "antigravity", "program": PROG, "kind": "conductor",
                  "role": "conductor", "facts": {"card1": row.get("card1")}} for row in published]
        tenures = [{"program": PROG, "number": int(r.get("number") or 0), "session": oc_binding.row_session_id(r),
                    "state": str(r.get("state") or "running")}
                   for r in registry if oc_binding.row_session_id(r)]
        store = make_meta_store(sessions=cards, tenures=tenures, now=T0)
        return Meta(store, Seats(store), feeds={"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
                    "antigravity": HostAntigravity(host), "records": records}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    return coverage


def test_other_busy_conductors_checks_antigravity_read_only_without_collection_or_wait_ready(monkeypatch):
    assert not hasattr(oc_preflight, "_agy_state_busy")
    states = {AGY_1: agy_running(AGY_1, "running"), AGY_2: agy_idle(AGY_2)}
    connect_calls = []
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: connect_calls.append(kw) or object())
    monkeypatch.setattr(oc_agy, "state", lambda _host, sid: states.get(sid))
    monkeypatch.setattr(oc_agy, "collection", lambda *a, **k: pytest.fail("preflight must never call oc_agy.collection"))
    monkeypatch.setattr(oc_agy, "wait_ready", lambda *a, **k: pytest.fail("preflight must never call oc_agy.wait_ready"))

    r1 = {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}}
    r2 = {"number": 2, "execution": {"backend": "antigravity", "id": AGY_2}}
    r3 = {"number": 3, "opencode_session_id": "ses_new3"}
    coverage = _wire_preflight_room(monkeypatch, states, [r1, r2, r3])
    found = oc_preflight.other_busy_conductors([r1, r2, r3], r3, {}, True, {})
    assert len(found) == 1 and AGY_1 in found[0][0] and "(Antigravity)" in found[0][0]
    assert connect_calls == [{"wait": False}]

    # Proved gone or absent record is not busy; unproved gone or unknown ownership IS busy
    states[AGY_1] = agy_gone_proved(AGY_1)
    assert oc_preflight.other_busy_conductors([r1, r2, r3], r3, {}, True, {}) == []

    states[AGY_1] = {"execution_id": AGY_1, "owner": "gone", "durability": "verified", "phase": "done"}
    found_unproved = oc_preflight.other_busy_conductors([r1, r3], r3, {}, True, {})
    assert len(found_unproved) == 1 and AGY_1 in found_unproved[0][0]

    states[AGY_1] = {"execution_id": AGY_1, "owner": "unknown", "durability": "verified", "phase": "unknown"}
    found_unknown = oc_preflight.other_busy_conductors([r1, r3], r3, {}, True, {})
    assert len(found_unknown) == 1 and "unknown" in found_unknown[0][1]

    states.pop(AGY_1)
    assert oc_preflight.other_busy_conductors([r1, r3], r3, {}, True, {}) == []

    # Host unreachable leaves every older Antigravity row reported as "cannot say"
    def absent(**_kw):
        raise oc_backend.SeatError("❌ no Claude host", oc_backend.EXIT_NO_HOST)
    coverage["down"] = True
    monkeypatch.setattr(oc_agy, "connect", absent)
    found_down = oc_preflight.other_busy_conductors([r1, r3], r3, {}, True, {})
    assert len(found_down) == 1 and "(Antigravity)" in found_down[0][0] and "cannot say" in found_down[0][1]


def test_prior_session_branches_on_antigravity_and_recognises_own_conductor_caller(monkeypatch):
    row = {"number": 2, "execution": {"backend": "antigravity", "id": AGY_2}}
    older = {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}}
    rows = [older, row]

    states = {AGY_1: agy_gone_proved(AGY_1), AGY_2: agy_idle(AGY_2)}
    coverage = _wire_preflight_room(monkeypatch, states, rows)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: object())
    monkeypatch.setattr(oc_agy, "state", lambda _host, sid: states.get(sid))
    monkeypatch.setattr(oc_agy, "collection", lambda *a, **k: pytest.fail("must not call collection"))
    monkeypatch.setattr(oc_agy, "wait_ready", lambda *a, **k: pytest.fail("must not call wait_ready"))

    def run_prior(who=None):
        r, out = oc_preflight.Report(), io.StringIO()
        caller = who or {"kind": "unknown", "program": None, "conversation": None}
        monkeypatch.setattr(oc_managers, "caller_identity", lambda: caller)
        with redirect_stdout(out):
            asyncio.run(oc_preflight.prior_session(r, PROG, rows, model=None, oc_up=True, by_id={},
                                                   sessions=[], status_ok=True, status={}))
        return r, out.getvalue()

    # Idle prior Antigravity Conductor -> passes and records r.antigravity
    r, out = run_prior()
    assert r.fail == 0 and r.antigravity and f"prior conductor -002 {AGY_2} (Antigravity) done" in out

    # Busy prior Antigravity Conductor -> fails
    states[AGY_2] = agy_running(AGY_2, "running")
    r, out = run_prior()
    assert r.fail == 1 and f"❌ prior conductor -002 {AGY_2} (Antigravity) running" in out

    # Calling from that Antigravity Conductor itself (MOU3W0 standing_role=conductor identity) -> exempted as a note
    own = oc_managers.identity_of(
        {"conversation": AGY_2, "backend": "antigravity", "manager": False, "numbers": []},
        {"role": "worker", "program": PROG, "labels": {"standing_role": "conductor", "result_required": "false", "registry_n": 2}},
    )
    r, out = run_prior(who=own)
    assert r.fail == 0 and "prior conductor -002 is the caller (this program's own Conductor): not counted" in out

    # Missing record on live_row -> fails loudly as "cannot say"
    states[AGY_2] = None
    r, out = run_prior()
    assert r.fail == 1 and "the Antigravity host cannot say: no record for this session" in out

    # Unreachable host -> fails loudly as "cannot say"
    def absent(**_kw):
        raise oc_backend.SeatError("❌ no Claude host", oc_backend.EXIT_NO_HOST)
    coverage["down"] = True
    monkeypatch.setattr(oc_agy, "connect", absent)
    r, out = run_prior()
    assert r.fail >= 1 and "the Antigravity host cannot say" in out


@pytest.mark.parametrize("variant, expected", [(None, "xhigh"), ("xhigh", "xhigh"), ("high", "high")])
def test_conductor_route_and_check_agy_host(monkeypatch, variant, expected):
    r, out = oc_preflight.Report(), io.StringIO()
    with redirect_stdout(out):
        oc_preflight.conductor_route(r, "antigravity/gemini-4-neon", variant)
    assert r.fail == 0 and r.antigravity and not r.opencode and not r.claude
    assert f"→ Antigravity — gemini-4-neon · {expected}" in out.getvalue()

    r_bad, out_bad = oc_preflight.Report(), io.StringIO()
    with redirect_stdout(out_bad):
        oc_preflight.conductor_route(r_bad, "antigravity/gemini-4-neon", "low")
    assert r_bad.fail == 1 and r_bad.antigravity and "gemini-4-neon" in out_bad.getvalue()

    # All-Antigravity program does not treat OpenCode server problems as fatal
    r.server.append(("server /api/info", "connection refused"))
    out_srv = io.StringIO()
    with redirect_stdout(out_srv):
        oc_preflight.judge_server(r)
    assert r.fail == 0 and "OpenCode is not needed" in out_srv.getvalue()

    # check_agy_host probes oc_agy.connect(wait=False)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: SimpleNamespace(
        socket_path="/tmp/host.sock", health={"antigravity_interface": 1, "host_pid": 42}))
    out_host = io.StringIO()
    with redirect_stdout(out_host):
        oc_preflight.check_agy_host(r)
    assert r.fail == 0 and "✅ Antigravity host" in out_host.getvalue()


@pytest.mark.parametrize("effort", ["xhigh", "high"])
@pytest.mark.parametrize("variant, model", [
    ("", ""), ("", "antigravity/gemini-4-neon"), ("", "explicit suffix"), ("explicit variant", ""),
])
def test_native_alias_preflight_uses_its_registered_level(effort, variant, model):
    r = oc_preflight.Report()
    if variant:
        variant = effort
    if model == "explicit suffix":
        model = f"antigravity/gemini-4-neon#{effort}"
    oc_preflight.thinking_level_check(r, "worker", f"quick-neon-{effort}", variant, seat=False, model=model)
    assert r.fail == 0 and r.antigravity


@pytest.mark.parametrize("variant, model", [
    ("xhigh", ""), ("", "antigravity/gemini-4-neon#xhigh"), ("low", ""),
])
def test_native_high_alias_preflight_still_rejects_a_different_or_unregistered_level(variant, model):
    r = oc_preflight.Report()
    oc_preflight.thinking_level_check(r, "worker", "quick-neon-high", variant, seat=False, model=model)
    assert r.fail == 1 and r.antigravity
