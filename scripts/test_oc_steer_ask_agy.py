"""Targeted offline tests for Piece E: incoming oc.sh steer and oc.sh ask on Antigravity (Neon, agy-).

Mocks the Antigravity host against Piece C's committed ABI (only_if_idle, SendBusy, turn_reply,
receipt_state, wait). Never connects to a live host or reads ~/.gemini directly.
"""
from __future__ import annotations

import asyncio
import copy
import io
import json
import uuid
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_agy
import oc_ask
import oc_backend
import oc_common
import oc_seat
import oc_steer
import seat_turn
from test_turn_end_on_card import phase_card
from claude_headless.client import HostError
from claude_headless.errors import SEND_BUSY
from claude_headless.host import SendBusy
from engine.meta.rules import ConductorUnknown

PROG = "[ap:PROG99]"
EID = "agy-11111111-2222-3333-4444-555555555555"
EID2 = "agy-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
UNKNOWN_WHO = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}


def make_record(eid: str = EID, **overrides) -> dict:
    rec = {
        "execution_id": eid,
        "host_uuid": eid[4:],
        "generation": 1,
        "backend": "antigravity",
        "role": "worker",  # Q4: Antigravity launch keeps role='worker', Conductor identity in labels
        "agent": "quick-neon-xhigh",
        "model": "gemini-4-neon",
        "effort": "xhigh",
        "program": PROG,
        "socket": None,
        "parent": None,
        "owner": "owned",
        "durability": "verified",
        "state": "ready",
        "ready": True,
        "setup_complete": True,
        "choices": {"verified": True, "native_model_id": "gemini-4-neon-xhigh"},
        "own_turn": "idle",
        "active_response": None,
        "pending_inputs": [],
        "pending_message_uuids": [],
        "wake_pending": False,
        "native_retry_active": False,
        "tasks": {"coverage": "complete", "items": []},
        "fully_idle": True,
        "phase": "done",
        "labels": {"title": f"{PROG}-001 · Neon Conductor", "standing_role": "conductor", "result_required": "false"},
        "context": {
            "ok": True,
            "backend": "antigravity",
            "execution_id": eid,
            "occupancy": 100_000,
            "planning_reference": {"tokens": 498_303},
            "advisory": {"target_fraction": 0.90, "preparation_fraction": 0.90, "strong_landing_fraction": 0.95},
        },
    }
    rec.update(overrides)
    return rec


class FakeAgyHost:
    """In-memory Antigravity host implementing Piece C's ABI."""

    def __init__(self, record: dict | None = None, *, health: dict | None = None):
        self.health = dict(health) if health is not None else {
            "protocol_version": 1,
            "antigravity_interface": 1,
            "antigravity_send_only_if_idle": 1,
            "antigravity_operations": ["launch", "state", "list", "receipt", "send", "context", "turn_reply", "close",
                                       "changes", "card", "select", "resolve"],
        }
        self.records: dict[str, dict] = {}
        if record is not None:
            self.records[record["execution_id"]] = record
        self.states_queue: list[dict] = []
        self.receipts: dict[tuple[str, str], dict] = {}
        self.replies: dict[tuple[str, str], dict] = {}
        self.sent: list[dict] = []
        self.send_errors: list[Exception] = []
        self.context_override: dict | None = None
        self.calls: list[tuple[str, dict]] = []
        self.version = 1

    def stored_card(self, eid):
        record = self.records[eid]
        phase = record.get("phase", "done")
        if record.get("owner") == "unknown":
            phase = "unknown"
        elif record.get("owner") == "owned" and (record.get("own_turn") == "running" or record.get("active_response")):
            phase = "running"
        card = phase_card(phase, "neon", eid)
        if phase == "unknown":
            card["process"]["state"] = "unknown"
        card["episode"]["input"] = record.get("last_input_uuid")
        return {**record, "card1": card, "version": self.version, "card_version": self.version}

    def advance_card(self, eid):
        if self.states_queue:
            self.records[eid] = self.states_queue.pop(0)
            self.version += 1

    def call(self, method: str, **params):
        assert method == "antigravity"
        op = params.pop("operation")
        self.calls.append((op, copy.deepcopy(params)))
        if op == "list":
            assert params, "never an unfiltered list"
            return list(self.records.values())
        if op == "changes":
            for eid in params.get("ids") or list(self.records):
                self.advance_card(eid)
            return {"rows": [self.stored_card(eid) for eid in params.get("ids") or list(self.records)],
                    "store": "fixture", "has_more": False, "version": self.version, "writer": {"tick_age_ms": 1}}
        if op == "resolve":
            assert set(params) == {"prefix"}
            matches = [eid for eid in self.records if eid[4:].replace("-", "").startswith(params["prefix"])][:2]
            if len(matches) != 1:
                raise oc_backend.SeatError("The prefix is ambiguous" if matches else "No prefix matches",
                                          code="prefix_ambiguous" if matches else "prefix_not_found")
            return {"execution_id": matches[0]}
        eid = params["value"] if op == "select" else params["execution_id"]
        if op == "card":
            if eid not in self.records:
                return None
            self.advance_card(eid)
            return {"card": self.stored_card(eid), "store": "fixture", "version": self.version,
                    "card_version": self.version, "writer": {"tick_age_ms": 1}}
        if op == "select":
            from claude_headless import agy_reads
            return {"rows": [agy_reads._record_fields(self.records[eid])] if eid in self.records else [], "has_more": False}
        if op == "state":
            if self.states_queue:
                rec = self.states_queue.pop(0)
                self.records[eid] = rec
                return {**rec, "version": self.version, "card_version": self.version}
            rec = self.records.get(eid)
            return None if rec is None else {**rec, "version": self.version, "card_version": self.version}
        if op == "context":
            if self.context_override is not None:
                return self.context_override
            rec = self.records.get(eid) or {}
            return rec.get("context") or {"ok": False, "reason": "no completed invocation"}
        if op == "send":
            if self.send_errors:
                raise self.send_errors.pop(0)
            mid = params["message_uuid"]
            rec = self.records[eid]
            receipt = {
                "backend": "antigravity",
                "execution_id": eid,
                "generation": params["generation"],
                "message_uuid": mid,
                "original": params["original"],
                "submitted": params["submitted"],
                "stamp": params.get("stamp"),
                "only_if_idle": bool(params.get("only_if_idle")),
                "accepted": True,
                "consumed": False,
                "responded": False,
                "completed": False,
                "status": "accepted",
            }
            self.receipts[(eid, mid)] = receipt
            self.sent.append(copy.deepcopy(params))
            rec["last_input_uuid"] = mid
            return receipt
        if op == "receipt":
            return self.receipts.get((eid, params["message_uuid"]))
        if op == "turn_reply":
            mid = params.get("message_uuid") or (self.records.get(eid) or {}).get("last_input_uuid")
            return self.replies.get((eid, mid))
        raise AssertionError(f"unexpected op: {op}")


def make_seat_busy(reason: str, detail: str = "busy") -> oc_backend.SeatBusy:
    """Exercise HostConnection._call_once's real SendBusy -> SeatBusy decoding."""
    err = SendBusy(reason, detail)
    host_err = HostError(str(err), error=err.error)

    class _Adapter:
        def call(self, method, **params):
            raise host_err

    conn = oc_backend.HostConnection("/tmp/unused.sock", client=_Adapter(), wait=False)
    try:
        conn.call("antigravity", operation="send")
    except oc_backend.SeatBusy as busy:
        return busy
    raise AssertionError("HostConnection did not raise SeatBusy")


# --------------------------------------------------------------------------- E1: oc_steer.py

class FakeWF:
    def __init__(self, name: str, note: str):
        self.name = name
        self.note = note
        self.reads = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def read_note(self, handle):
        self.reads += 1
        return self.name, self.note


def _agy_root_note(sid: str = EID, *, number: int = 1, extra_rows: str = "", sealed: bool = False) -> str:
    seal_line = '  seal: "[ap:SEAL01]"\n' if sealed else ""
    return (
        "```yaml\n"
        "program_interface:\n"
        f'  program: "{PROG}"\n'
        f"{seal_line}"
        "  sessions:\n"
        f"{extra_rows}"
        f"    - number: {number}\n"
        "      execution:\n"
        "        backend: antigravity\n"
        f'        id: "{sid}"\n'
        "      entry_action: start\n"
        '      state: running\n'
        "```\n"
    )


def test_steer_resolve_conductor_explicit_agy_sid_and_prefix_with_opencode_down(monkeypatch):
    host = FakeAgyHost(make_record())
    wf = FakeWF(f"{PROG} Neon Program", _agy_root_note())
    monkeypatch.setattr(oc_agy, "connect", lambda **k: host)
    monkeypatch.setattr(oc_steer, "Workflowy", lambda: wf)
    monkeypatch.setattr(oc_steer, "_all_room_tenures", lambda program: [{"session": EID}])

    target, _, short, row = asyncio.run(oc_steer.resolve_conductor(PROG, EID, None, "connection refused"))
    assert target["backend"] == "antigravity"
    assert target["id"] == EID
    assert target["_program_conductor"] is True
    assert short == "Neon Program"
    assert row is None

    # 8-hex agy- prefix resolves via oc_agy.resolve_id without touching OpenCode
    target2, *_ = asyncio.run(oc_steer.resolve_conductor(PROG, EID[:12], None, "connection refused"))
    assert target2["id"] == EID


def test_steer_resolve_conductor_meta_acting_conductor_and_clean_degradation(monkeypatch):
    host = FakeAgyHost(make_record())
    monkeypatch.setattr(oc_agy, "connect", lambda **k: host)

    # 1. Meta with Piece D antigravity feed returns agy- acting_conductor (even with OpenCode down)
    view_d = SimpleNamespace(
        name=f"{PROG} Neon",
        conductor={"number": 2, "session": EID, "state": "running"},
        tenures=[{"number": 2, "session": EID, "state": "running", "live": True}],
        lifecycle={"sealed": None},
        coverage={"antigravity": "ok", "opencode": "silent"},
    )
    async def meta_d(prog):
        return view_d, ""
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_d)
    target, _, _, row = asyncio.run(oc_steer.resolve_conductor(PROG, None, None, "connection refused"))
    assert target["backend"] == "antigravity" and target["id"] == EID and row == {"number": 2, "session": EID}

    # 2. _agy_without_meta_feed is deleted (U06-L3): a non-live newest agy- row refuses cleanly without --sid remedy
    assert not hasattr(oc_steer, "_agy_without_meta_feed")
    view_not_live = SimpleNamespace(
        name=f"{PROG} Neon",
        conductor=None,
        tenures=[
            {"number": 1, "session": "ses_old1", "state": "stopped", "live": True},
            {"number": 2, "session": EID, "state": "running", "live": False},
        ],
        lifecycle={"sealed": None},
        coverage={"opencode": "ok", "claude": "ok", "workflowy": "ok"},
    )
    async def meta_not_live(prog):
        return view_not_live, ""
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_not_live)
    with pytest.raises(SystemExit) as exc_not_live:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, [{"id": "ses_old1"}]))
    assert "no registry row has a LIVE session" in str(exc_not_live.value.code)
    assert "give --sid" not in str(exc_not_live.value.code)

    # 3. Meta completely unavailable: degrades cleanly to SystemExit without --sid remedy
    async def meta_down(prog):
        return None, "unavailable (RuntimeError: store locked)"
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_down)
    with pytest.raises(SystemExit) as exc:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, []))
    assert "Meta unavailable" in str(exc.value.code) and "give --sid" not in str(exc.value.code)



def test_agy_gate_covers_open_background_wait_and_refuse_states():
    from claude_headless import antigravity
    assert not hasattr(oc_steer, "_agy_waiting_in_background")
    # Idle -> open
    assert oc_steer.agy_gate(make_record())[0] == "open"
    # Own turn idle with background task -> open (via shared antigravity.idle_blocker + has_background_work)
    waiting_rec = make_record(tasks={"coverage": "complete", "items": [{"id": "t1"}]}, fully_idle=False, phase="waiting")
    assert antigravity.idle_blocker(waiting_rec, include_tasks=False) is None
    assert antigravity.has_background_work(waiting_rec) is True
    v, reason = oc_steer.agy_gate(waiting_rec)
    assert v == "open" and "background" in reason
    # Wait reasons matching Native.idle_blocker
    assert oc_steer.agy_gate(make_record(own_turn="running"))[0] == "wait"
    assert oc_steer.agy_gate(make_record(active_response="rpc-1"))[0] == "wait"
    assert oc_steer.agy_gate(make_record(pending_inputs=["m1"]))[0] == "wait"
    assert oc_steer.agy_gate(make_record(wake_pending=True))[0] == "wait"
    assert oc_steer.agy_gate(make_record(native_retry_active=True))[0] == "wait"
    assert oc_steer.agy_gate(make_record(state="initializing", setup_complete=False))[0] == "wait"
    # Refuse states
    assert oc_steer.agy_gate(make_record(owner="gone", state="closed"))[0] == "refuse"
    assert oc_steer.agy_gate(make_record(owner="unknown"))[0] == "refuse"
    assert oc_steer.agy_gate(make_record(durability="unknown"))[0] == "refuse"
    assert oc_steer.agy_gate(make_record(state="closing"))[0] == "refuse"
    assert oc_steer.agy_gate(make_record(role="Manager"))[0] == "refuse"


# --------------------------------------------------------------------------- E2: oc_ask.py

@pytest.fixture
def agy_ask_env(monkeypatch, tmp_path):
    host = FakeAgyHost(make_record())
    env = SimpleNamespace(host=host, recorded=[], edits=[], pointers=[], asker=dict(UNKNOWN_WHO))
    monkeypatch.setattr(oc_agy, "connect", lambda **k: host)
    monkeypatch.setattr(oc_ask, "SPILL_DIR", tmp_path / "spill")
    monkeypatch.setattr(oc_ask, "load_config", lambda: {"manager_session": "362"})
    monkeypatch.setattr(oc_ask, "asker", lambda: dict(env.asker))
    monkeypatch.setattr(oc_ask, "POLL", 0.0)
    monkeypatch.setenv("OC_ASK_DIR", str(tmp_path / "asks"))

    async def rec(*a, **k):
        env.recorded.append({**k, "parent": a[0]})
        return f'{{"success": true, "ap_id": "QA{len(env.recorded):04d}"}}'

    monkeypatch.setattr(oc_steer, "record_steer", rec)
    monkeypatch.setattr(oc_steer, "freeze_record", lambda *a, **k: asyncio.sleep(0, result=None))
    monkeypatch.setattr(oc_ask, "edit_note", lambda h, n: env.edits.append((h, n)))
    monkeypatch.setattr(oc_ask, "append_line", lambda h, line: env.pointers.append((h, line)))

    def _offline_resolve(handle: str):
        from engine.seats import ResolveStatus, address as addr_mod
        h = (handle or "").strip().strip("`'\"")
        return addr_mod.Resolved(h, "session", target=h, status=ResolveStatus.LIVE,
                                 session=h, canonical=f"session:{h}")

    monkeypatch.setattr(oc_ask, "_resolve_full", _offline_resolve)
    q = tmp_path / "q.md"
    q.write_text("What is the status of Piece E?", encoding="utf-8")
    env.question = q
    return env


def test_ask_resolve_recognises_agy_id_socket_and_program(monkeypatch):
    from engine.meta import Meta
    from engine.meta.feeds import (
        HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords,
    )
    from engine.seats import Seats
    from engine.store import Store

    store = Store.memory()
    seats = Seats(store)
    agy_host = MemoryAntigravity(feed=True)
    agy_host.put(EID, program=PROG, socket=None, created=100.0, owner="owned", occupied=True, phase="done",
                 busy=False, labels={"title": "Cond", "program": PROG, "standing_role": "conductor"})
    W_AGY = "agy-99999999-1111-4000-8000-000000000099"
    agy_host.put(W_AGY, program=PROG, socket="[ap:SOCK9]", created=200.0, owner="owned", occupied=True, phase="done",
                 busy=False, labels={"title": "Worker", "program": PROG, "socket": "[ap:SOCK9]"})
    records = MemoryRecords()
    records.roots[PROG] = {
        "name": "Prog", "note": "", "id": "u-prog",
        "registry": [{"number": 4, "execution": {"backend": "antigravity", "id": EID}, "state": "running"}],
    }
    feeds = {
        "claude": MemoryClaude(), "opencode": MemoryOpenCode(),
        "antigravity": HostAntigravity(agy_host),
        "journal": MemoryJournal(), "records": records, "history": MemoryHistory(),
    }
    meta = Meta(store, seats, feeds=feeds, clock=lambda: 500.0)
    meta.step(500.0)
    monkeypatch.setattr(oc_ask, "_open_resolver", lambda: (seats, meta, lambda: None))

    assert oc_ask.resolve(EID)[0] == EID
    assert oc_ask.resolve("[ap:SOCK9]")[0] == W_AGY
    assert oc_ask.resolve("[ap:SOCK9]")[2] == "[ap:SOCK9]"
    assert oc_ask.resolve(PROG)[0] == EID
    assert oc_ask.resolve(PROG)[3] == PROG


def test_ask_agy_print_answer_spill_uses_agy_short_prefix(monkeypatch, tmp_path):
    monkeypatch.setattr(oc_ask, "SPILL_DIR", tmp_path)
    monkeypatch.setattr(oc_ask, "SPILL_BYTES", 10)
    lines = []
    path = oc_ask.print_answer("0123456789abcdef", EID, out=lines.append)
    assert path is not None and f"answer-{EID[4:12]}-" in path


# --------------------------------------------------------------------------- E3: oc_common.current_conductor

def test_current_conductor_resolves_agy_row_and_enforces_r9(monkeypatch):
    import oc_meta
    from engine.meta import Meta, feeds as meta_feeds
    from engine.store import Store
    from test_engine_meta import T0, meta_over

    def _agy_card(sid, **over):
        rec = {
            "id": sid, "execution_id": sid, "backend": "antigravity", "role": "worker",
            "owner": "owned", "occupied": True, "archived": False, "forgotten": None,
            "state": "ready", "ready": True, "own_turn": "idle", "fully_idle": True,
            "program": PROG, "created": T0, "updated": T0,
            "labels": {"standing_role": "conductor", "program_core": "PROG99", "registry_n": 2},
        }
        rec.update(over)
        return rec

    def _build_meta(*, roots, agy_cards=(), opencode=(), silent=()):
        m = meta_over(roots=roots, opencode=list(opencode), silent=set(silent) - {"antigravity"})
        mem_agy = meta_feeds.MemoryAntigravity()
        for c in agy_cards:
            mem_agy.put(c["id"], **{k: v for k, v in c.items() if k != "id"})
        m.feeds["antigravity"] = meta_feeds.HostAntigravity(mem_agy)
        if "antigravity" in silent:
            def down(*_, **__):
                raise ConnectionError("antigravity host down")
            for verb in ("select", "session", "page", "active", "changes", "inputs", "phase"):
                if hasattr(m.feeds["antigravity"], verb):
                    setattr(m.feeds["antigravity"], verb, down)
        return m

    reg_agy = [
        {"number": 1, "opencode_session_id": "ses_old1", "state": "stopped"},
        {"number": 2, "execution": {"backend": "antigravity", "id": EID}, "state": "running"},
    ]
    roots_agy = {PROG: {"name": f"{PROG} Neon", "note": "", "registry": reg_agy}}

    # OpenCode down does not break an agy- newest bound row
    m1 = _build_meta(roots=roots_agy, agy_cards=[_agy_card(EID)], silent={"opencode"})
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: m1)
    assert asyncio.run(oc_common.current_conductor(PROG)) == (EID, 2)

    # Host says session absent -> returns None, never falls back to older OpenCode row -001
    m2 = _build_meta(roots=roots_agy, agy_cards=[], opencode=[{"id": "ses_old1", "time": {"created": T0 * 1000, "updated": T0 * 1000}}])
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: m2)
    assert asyncio.run(oc_common.current_conductor(PROG)) is None

    # Host unreachable -> raises ConductorUnknown naming antigravity backend
    m3 = _build_meta(roots=roots_agy, silent={"antigravity"})
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: m3)
    with pytest.raises(ConductorUnknown) as exc:
        asyncio.run(oc_common.current_conductor(PROG))
    assert "antigravity" in str(exc.value)

    # Sealed program (recorded in the seal index ledger, R8) -> returns None even if host is unreachable
    roots_sealed = {PROG: {"name": f"{PROG} Sealed", "note": _agy_root_note(EID, number=2, sealed=True), "registry": reg_agy}}
    m4 = _build_meta(roots=roots_sealed, silent={"antigravity"})
    m4.feeds["records"].seals[PROG] = {"outcome": "completed", "seal": "[ap:SEAL01]", "sealed_at": 1000}
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: m4)
    assert asyncio.run(oc_common.current_conductor(PROG)) is None

    # Non-agy newest bound row delegates cleanly through Meta across OpenCode rows
    reg_oc = [{"number": 3, "opencode_session_id": "ses_live3", "state": "running"}]
    roots_oc = {PROG: {"name": f"{PROG} OpenCode", "note": "", "registry": reg_oc}}
    m5 = _build_meta(roots=roots_oc, opencode=[{"id": "ses_live3", "time": {"created": T0 * 1000, "updated": T0 * 1000}}])
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: m5)
    assert asyncio.run(oc_common.current_conductor(PROG)) == ("ses_live3", 3)


# --------------------------------------------------------------------------- Additional edge-case coverage


# --------------------------------------------------------------------------- E4: BACKEND_CAPABILITIES

def test_backend_capabilities_antigravity_resume_is_true():
    assert oc_seat.BACKEND_CAPABILITIES["antigravity"]["resume"] is True
    assert oc_seat.backend_supports_resume(EID) is True
    assert oc_seat.backend_supports_resume("cc-11111111-2222-3333-4444-555555555555") is True
    assert oc_seat.backend_supports_resume("ses_abc") is True


def test_door_and_steer_surface_bg_rpc_open_and_episode_open(monkeypatch):
    """P2 H4.1 §6: oc_steer.agy_gate, oc_agy.deliver, and engine.door.AgyAdapter surface typed bg_rpc_open and
    episode_open refusals strictly pre-input (zero runtime writes), admit M9-A bg waits cleanly, and allow
    re-admission after a rolled-back pre-write 'not admitted' receipt.

    Fails if oc_steer.agy_gate collapses bg_rpc_open/episode_open to own_turn, if AgyAdapter swallows the typed
    SendBusy reason or treats a rolled-back 'not admitted' receipt as uncertain, or if any send fires before gate pass.
    """
    import session_card
    from engine.door import AgyAdapter

    mid1 = str(uuid.uuid4())
    bg_rec = make_record(
        own_turn="idle",
        fully_idle=False,
        wake_pending=None,
        active_response="rpc-bg-1",
        active_responses={"rpc-bg-1": {"message_uuid": mid1, "seq": 1}},
        pending_inputs=[mid1],
        unconsumed_inputs=[],
        tasks={"coverage": "complete", "items": [{"id": "task-1", "generation": 1, "state": "running"}]},
    )
    wedged_rec = make_record(
        own_turn="idle",
        fully_idle=True,
        wake_pending=False,
        active_response="rpc-wedged-1",
        active_responses={"rpc-wedged-1": {"message_uuid": mid1, "seq": 1}},
        pending_inputs=[mid1],
        unconsumed_inputs=[],
        tasks={"coverage": "complete", "items": []},
    )

    # 1. oc_steer.agy_gate under M9-A vs M9-B and wedged episode_open
    monkeypatch.setattr(session_card, "NEON_BG_PROMPT_SUPPORTED", True)
    kind_a, why_a = oc_steer.agy_gate(bg_rec)
    assert kind_a == "open" and "background" in why_a
    kind_w_a, why_w_a = oc_steer.agy_gate(wedged_rec)
    assert kind_w_a == "wait" and why_w_a.startswith("episode_open:")

    monkeypatch.setattr(session_card, "NEON_BG_PROMPT_SUPPORTED", False)
    kind_b, why_b = oc_steer.agy_gate(bg_rec)
    assert kind_b == "wait" and why_b.startswith("bg_rpc_open:") and "own_turn" not in why_b
    kind_w_b, why_w_b = oc_steer.agy_gate(wedged_rec)
    assert kind_w_b == "wait" and why_w_b.startswith("episode_open:")

    # 2. AgyAdapter.send surfaces typed SEND_BUSY with exact reason (bg_rpc_open / episode_open) & writes nothing
    for code, rec in (("bg_rpc_open", bg_rec), ("episode_open", wedged_rec)):
        host = FakeAgyHost(copy.deepcopy(rec))
        monkeypatch.setattr(oc_backend, "connect", lambda *a, _h=host, **kw: _h)
        adapter = AgyAdapter()
        mid = str(uuid.uuid4())
        out = adapter.send(EID, "hello", message_id=mid, stamp=None, when="idle")
        assert out.state == "refused" and out.code == SEND_BUSY, out
        assert code in out.detail, out
        assert host.sent == [], f"expected zero host sends on pre-input {code} gate refusal"

    # 3. AgyAdapter.send also propagates typed Host SendBusy(bg_rpc_open / episode_open) when gate opened (race)
    monkeypatch.setattr(session_card, "NEON_BG_PROMPT_SUPPORTED", True)
    for code in ("bg_rpc_open", "episode_open"):
        host = FakeAgyHost(copy.deepcopy(bg_rec))
        host.send_errors.append(oc_backend.SeatBusy(f"busy: {code}: detail", reason=code))
        monkeypatch.setattr(oc_backend, "connect", lambda *a, _h=host, **kw: _h)
        adapter = AgyAdapter()
        mid = str(uuid.uuid4())
        out = adapter.send(EID, "hello", message_id=mid, stamp=None, when="idle")
        assert out.state == "refused" and out.code == SEND_BUSY and code in out.detail, out
        assert host.sent == []

    # 4. Rolled-back pre-write 'not admitted' receipt is treated as unsent (re-admittable, never uncertain)
    mid_retry = str(uuid.uuid4())
    idle_rec = make_record(own_turn="idle", fully_idle=True, wake_pending=False)
    host_retry = FakeAgyHost(copy.deepcopy(idle_rec))
    host_retry.receipts[(EID, mid_retry)] = {
        "execution_id": EID, "message_uuid": mid_retry, "original": "retry me", "submitted": "retry me",
        "status": "not admitted", "accepted": False, "admitted": False,
        "write_intent": False, "written": False, "possible_write": False, "reason": "own_turn",
    }
    monkeypatch.setattr(oc_backend, "connect", lambda *a, _h=host_retry, **kw: _h)
    adapter_retry = AgyAdapter()
    assert adapter_retry.look(EID, mid_retry) is None
    res = adapter_retry.send(EID, "retry me", message_id=mid_retry, stamp=None, when="idle")
    assert res.state == "pending" and len(host_retry.sent) == 1 and host_retry.sent[0]["message_uuid"] == mid_retry


def test_cf32_agy_answer_returns_at_own_turn_stopped_and_bounds_wake_turn():
    """CF-32 ([ap:OA9HAW] 2(iv)): oc_ask.agy_answer returns at Stop(fullyIdle=False) once own_turn_stopped is
    stamped on a positively consumed receipt, bounds steps at < own_turn_stop_step + 1 even after wire completion
    with a later wake step, fails closed on missing/unconsumed/error states, and leaves legacy receipts unchanged.
    """
    mid = str(uuid.uuid4())
    host = FakeAgyHost(make_record(own_turn="idle", fully_idle=False))

    # 1. Stop(fullyIdle=False) stamped receipt with open wire RPC (completed=False, responded=False).
    stopped_receipt = {
        "execution_id": EID, "message_uuid": mid, "generation": 1,
        "status": "consumed", "consumed": True, "consumption_step": 4,
        "responded": False, "completed": False,
        "own_turn_stopped": True, "own_turn_stop_step": 5,
    }
    host.replies[(EID, mid)] = {
        "execution_id": EID, "generation": 1, "message_uuid": mid,
        "completed": False, "own_turn_stopped": True, "own_turn_stop_step": 5,
        "consumption_step": 4, "end_step": 5,
        "text": "M9_PONG", "texts": ["M9_PONG"],
        "steps": [{"step_index": 5, "cursor": "1:5", "model": "gemini-4-neon-xhigh", "texts": ["M9_PONG"]}],
    }
    assert oc_ask.agy_answer(host, EID, stopped_receipt, mid) == ("answered", "M9_PONG")

    # 2. After wire completion with a later wake step (step 7) present in reply.steps, step_index < stop_step + 1
    # keeps the answer strictly bounded to step 5 without concatenating BG_DONE.
    done_receipt = {**stopped_receipt, "status": "completed", "responded": True, "completed": True}
    host.replies[(EID, mid)] = {
        "execution_id": EID, "generation": 1, "message_uuid": mid,
        "completed": True, "own_turn_stopped": True, "own_turn_stop_step": 5,
        "consumption_step": 4, "end_step": 7,
        "text": "BG_DONE", "texts": ["M9_PONG", "BG_DONE"],
        "steps": [
            {"step_index": 5, "cursor": "1:5", "model": "gemini-4-neon-xhigh", "texts": ["M9_PONG"]},
            {"step_index": 7, "cursor": "1:7", "model": "gemini-4-neon-xhigh", "texts": ["BG_DONE"]},
        ],
    }
    assert oc_ask.agy_answer(host, EID, done_receipt, mid) == ("answered", "M9_PONG")

    # 3. Fail-closed checks: unconsumed, non-int stop_step, or unstopped reply must not answer prematurely.
    assert oc_ask.agy_answer(host, EID, {**stopped_receipt, "consumed": False}, mid) is None
    assert oc_ask.agy_answer(host, EID, {**stopped_receipt, "own_turn_stop_step": True}, mid) is None
    host.replies[(EID, mid)] = {"completed": False, "text": None, "texts": [], "steps": []}
    assert oc_ask.agy_answer(host, EID, stopped_receipt, mid) is None

    # 4. Ended receipt status still produces attention even if own_turn_stopped were present.
    bad = oc_ask.agy_answer(host, EID, {**stopped_receipt, "consumption_unknown": "ambiguous"}, mid)
    assert bad is not None and bad[0] == "attention"

    # 5. Legacy receipt without own_turn_stop_step behaves identically to today.
    legacy_open = {
        "execution_id": EID, "message_uuid": mid, "generation": 1,
        "status": "consumed", "consumed": True, "responded": False, "completed": False,
    }
    assert oc_ask.agy_answer(host, EID, legacy_open, mid) is None
    legacy_done = {**legacy_open, "status": "completed", "responded": True, "completed": True}
    host.replies[(EID, mid)] = {
        "completed": True, "text": "LEGACY_OK", "texts": ["LEGACY_OK"],
        "steps": [{"step_index": 2, "cursor": "1:2", "texts": ["LEGACY_OK"]}],
    }
    assert oc_ask.agy_answer(host, EID, legacy_done, mid) == ("answered", "LEGACY_OK")
