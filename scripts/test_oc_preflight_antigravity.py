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


def test_prior_session_reads_one_room_active_conductor_verdict(monkeypatch):
    row = {"number": 2, "execution": {"backend": "antigravity", "id": AGY_2}}
    older = {"number": 1, "execution": {"backend": "antigravity", "id": AGY_1}}
    rows = [older, row]
    answers = {"next": {}}

    class FakeRoom:
        store = SimpleNamespace(close=lambda: None)

        def active_conductor_blocker(self, program, caller_session=None, fresh=True):
            return answers["next"]

    monkeypatch.setattr("engine.room.Room.open", classmethod(lambda cls: FakeRoom()))

    def run_prior(who=None):
        r, out = oc_preflight.Report(), io.StringIO()
        caller = who or {"kind": "unknown", "program": None, "conversation": None}
        monkeypatch.setattr(oc_managers, "caller_identity", lambda: caller)
        with redirect_stdout(out):
            asyncio.run(oc_preflight.prior_session(r, PROG, rows, model=None, oc_up=True, by_id={},
                                                   sessions=[], status_ok=True, status={}))
        return r, out.getvalue()

    # An idle or absent prior holder passes and names Room's code.
    answers["next"] = {"ok": True, "data": {"blocked": False, "code": "no_open_holder",
                                            "reason": "no open Conductor holder", "holder": {}}}
    r, out = run_prior()
    assert r.fail == 0 and "no_open_holder" in out

    # An active or socket-occupied holder refuses.
    holder = {"number": 2, "session": AGY_2}
    answers["next"] = {"ok": False, "data": {"blocked": True, "code": "holder_turn_live",
                                             "reason": f"the current holder {AGY_2} is mid-turn", "holder": holder}}
    r, out = run_prior()
    assert r.fail == 1 and "holder_turn_live" in out and "no second active Conductor" in out

    # Unknown coverage fails closed.
    answers["next"] = {"ok": False, "data": {"blocked": None, "code": "unknown_coverage",
                                             "reason": "program holder coverage is unknown", "holder": holder}}
    r, out = run_prior()
    assert r.fail == 1 and "unknown_coverage" in out

    # The calling Conductor of this program is a note, never counted.
    own = oc_managers.identity_of(
        {"conversation": AGY_2, "backend": "antigravity", "manager": False, "numbers": []},
        {"role": "worker", "program": PROG,
         "labels": {"standing_role": "conductor", "result_required": "false", "registry_n": 2}},
    )
    answers["next"] = {"ok": True, "data": {"blocked": False, "code": "caller_is_holder",
                                            "reason": f"caller {AGY_2} is the current open Conductor holder",
                                            "holder": holder}}
    r, out = run_prior(who=own)
    assert r.fail == 0 and "(this program's own Conductor): not counted" in out

    # A retired tenure drains and never blocks.
    answers["next"] = {"ok": True, "data": {
        "blocked": False, "code": "no_open_holder", "reason": "no open Conductor holder", "holder": {},
        "retired_draining": [{"session": AGY_1, "number": 1, "state": "closed", "phase": "done"}]}}
    r, out = run_prior()
    assert r.fail == 0 and "retired conductor" in out and "does not block launch" in out

    # An unreadable guard is a failure, never a pass.
    class Broken:
        store = SimpleNamespace(close=lambda: None)

        def active_conductor_blocker(self, *args, **kwargs):
            raise TimeoutError("store busy")
    monkeypatch.setattr("engine.room.Room.open", classmethod(lambda cls: Broken()))
    r, out = run_prior()
    assert r.fail == 1 and "could not be read" in out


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
