"""U06-L1 targeted regressions: 3-backend liveness & inventory across oc_view_now, oc_running,
oc_running_accounts, oc_engage, Meta rules/calling_session, and all five sibling callers.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import allocator_actuation
import oc_agy
import oc_backend
import oc_claude_view
import oc_client
import oc_common
import oc_engage
import oc_managers
import oc_meta
import oc_optimizer
import oc_registry
import oc_running
import oc_running_accounts
import oc_steer
import oc_switchboard
import oc_view
import oc_view_now
from claude_headless import conductor_notice, observer_recovery
from engine.meta import Meta, calling_session, feeds as meta_feeds, rules
from engine.store import Store

T0 = 1_800_000_000.0
PROG = "[ap:U3R37B]"
AGY_COND = "agy-11111111-2222-4333-8444-555555555501"
AGY_OLD = "agy-11111111-2222-4333-8444-555555555500"
AGY_WORK = "agy-11111111-2222-4333-8444-5555555555a1"
CC_COND = "cc-11111111-2222-4333-8444-555555555502"
SES_COND = "ses_1111111122223333"


def _agy_card(
    eid: str,
    *,
    program: str | None = PROG,
    socket: str | None = None,
    parent: str | None = None,
    role: str = "conductor",
    kind: str = "conductor",
    conductor_n: int | None = 1,
    phase: str = "done",
    busy: bool = False,
    owner: str = "owned",
    occupied: bool = False,
    archived: bool = False,
    forgotten: dict | None = None,
    created: float = T0 - 300,
    recency: float = T0 - 60,
    title: str = "",
    launched_by: str | None = None,
    standing_role: str | None = None,
) -> dict:
    labels = {"kind": kind, "title": title or f"{program or ''}-{conductor_n or 0:03d} · Neon"}
    if conductor_n is not None and kind == "conductor":
        labels["conductor_n"] = conductor_n
    if launched_by:
        labels["launched_by"] = launched_by
    if standing_role:
        labels["standing_role"] = standing_role
    card = {
        "id": eid,
        "execution_id": eid,
        "host_uuid": eid[4:] if eid.startswith("agy-") else eid,
        "backend": "antigravity",
        "native_session_id": "nat-" + eid[-6:],
        "generation": 1,
        "version": 1,
        "agy_version": 1,
        "updated_at": recency,
        "role": role,
        "agent": "quick-neon-xhigh",
        "model": "gemini-4-neon",
        "effort": "xhigh",
        "program": program,
        "socket": socket,
        "parent": parent,
        "labels": labels,
        "created": created,
        "recency": recency,
        "last_input_uuid": "in-1",
        "last_input_at": recency,
        "owner": owner,
        "durability": "verified",
        "state": "ready",
        "phase": phase,
        "delivery_attention": False,
        "occupied": occupied,
        "busy": busy,
        "ready": not archived,
        "archived": archived,
        "own_turn": "running" if busy else "idle",
        "fully_idle": not busy,
        "wake_pending": False,
        "tasks": {"coverage": "complete", "count": 0},
        "pending_inputs": [],
        "delivery": {
            "complete": True,
            "required_incomplete": False,
            "observation_pending": False,
            "hook_coverage_known": True,
            "incomplete_count": 0,
            "source": "stored host delivery report",
        },
        "terminal_error": None,
        "reasons": [],
    }
    if forgotten is not None:
        card["forgotten"] = forgotten
        card["forget_pending"] = bool(forgotten.get("pending"))
    return card


def _meta_with_agy(
    *,
    roots: dict | None = None,
    agy_cards: list[dict] = (),
    claude_cards: list[dict] = (),
    opencode_sessions: list[dict] = (),
    silent: tuple[str, ...] = (),
    indexed: bool = False,
    now: float = T0,
) -> Meta:
    mem_agy = meta_feeds.MemoryAntigravity()
    for c in agy_cards:
        mem_agy.put(c["id"], **{k: v for k, v in c.items() if k != "id"})
    feeds = {
        "claude": meta_feeds.MemoryClaude(claude_cards),
        "opencode": meta_feeds.MemoryOpenCode(opencode_sessions),
        "antigravity": meta_feeds.HostAntigravity(mem_agy),
        "journal": meta_feeds.MemoryJournal(),
        "records": meta_feeds.MemoryRecords(),
        "history": meta_feeds.MemoryHistory(),
    }
    for handle, root in (roots or {}).items():
        feeds["records"].roots[rules.program_handle(handle) or handle] = {
            "id": f"root-{handle}",
            "children": [],
            **root,
        }

    def down(*_, **__):
        raise ConnectionError("source down")

    for name in silent:
        for verb in ("select", "session", "page", "active", "changes", "inputs", "phase", "root", "registry", "children"):
            if hasattr(feeds[name], verb):
                setattr(feeds[name], verb, down)

    meta = Meta(Store.memory(), None, feeds=feeds, clock=lambda: now)
    if indexed:
        for _ in range(len(roots or {}) + 1):
            assert meta.step(now)["errors"] == []
    return meta


def _room_of(monkeypatch, **kwargs) -> Meta:
    """The genuine in-memory Meta/Room the readers open (Wave 1 D; test_oc_view_now.meta_of's shape):
    ``_meta_with_agy``'s real feeds stepped into the index, every feed's cursor read, and an owned reader for each
    ``open_room()`` the production code opens, so no fixture store is closed under it."""
    import oc_meta
    from engine.meta import index as meta_index
    meta = _meta_with_agy(indexed=True, **kwargs)
    with meta.store.write("meta") as tx:
        for backend in ("claude", "opencode", "workflowy", "antigravity", "opencode.history"):
            meta_index.set_cursor(tx, backend, "0", now=kwargs.get("now", T0))

    def open_meta(**kwargs):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    return meta


def _engage_look(prog: str = PROG, rows: list[dict] | None = None) -> dict:
    return {
        "handle": prog,
        "error": None,
        "ap": prog,
        "uuid": "11111111-2222-4333-8444-555555555555",
        "title": "Neon handover program",
        "kind": "full",
        "archived": False,
        "rows": rows or [{"number": 1, "state": "running", "execution": {"backend": "antigravity", "id": AGY_COND,
                                                                         "model": "antigravity/gemini-4-neon",
                                                                         "variant": "xhigh"}}],
        "rows_error": None,
        "quick_state": {},
        "job": None,
        "seal": {"state": "open", "why": "open"},
        "card": {"parts": {"purpose": {"at": T0, "by": "M", "text": "Purpose."}, "result": None, "owed": None},
                 "source": "workflowy", "error": None},
    }


class _StubRooms(oc_engage.Rooms):
    def __init__(self, readings: dict | None = None):
        super().__init__()
        self._readings = readings or {}

    def reading(self, session: dict):
        found = self._readings.get(session["id"])
        return (found, "") if found else (None, "no measured model call yet")


# ----------------------------------------------------------------------------- Case 3: oc_engage


def test_engage_live_agy_conductor_stays_live_with_opencode_ok_and_opencode_down():
    """Case 3 ([ap:HP182G]/[ap:2250HK]): live Neon Conductor stays LIVE via Meta regardless of OpenCode status."""
    assert not hasattr(oc_engage, "live_status"), "2-backend live_status must be deleted"
    lk = _engage_look()
    cond_card = _agy_card(AGY_COND, phase="done", busy=False)
    work_card = _agy_card(AGY_WORK, socket="[ap:SOCK01]", role="worker", kind="seat", conductor_n=None,
                          phase="done", busy=False, title="⚡ Neon worker")
    meta = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": lk["rows"]}},
        agy_cards=[cond_card, work_card],
    )
    view = meta.program(PROG, fresh=True)
    agy_sessions = [rules.agy_session(cond_card), rules.agy_session(work_card)]

    # 1. OpenCode ok, window holds Neon sessions (and worker shows up in workers)
    win_ok = oc_view_now.Window(
        sessions=agy_sessions,
        status={},
        status_ok=True,
        agy=agy_sessions,
        source_status={"opencode": "ok", "claude": "ok", "antigravity": "ok"},
    )
    card_ok = oc_engage.build_card(lk, win_ok, rooms=_StubRooms(), questions=lambda _: [], view=view)
    assert card_ok["conductor"]["live"] is True
    assert card_ok["conductor"]["status"] == "idle"
    assert card_ok["conductor"]["backend"] == "antigravity"
    assert card_ok["conductor"]["room"]["past"] is False
    moves_ok = {m["move"]: m for m in card_ok["moves"]}
    assert moves_ok["ask"]["open"] and moves_ok["tell"]["open"] and moves_ok["offer"]["open"]
    assert not moves_ok["resume"]["open"]
    assert [w["session"] for w in card_ok["workers"]] == [AGY_WORK]
    assert card_ok["workers"][0]["askable"] is True

    # 3. oc_engage.main calls Meta.program(PROG, fresh=True) directly
    fresh_calls = []

    class FakeMeta:
        def program(self, handle, *, fresh=False):
            fresh_calls.append((handle, fresh))
            return view

    old_open = oc_meta.open_meta
    old_reads = oc_engage.read_programs
    old_inv = oc_engage.inventory
    old_rooms = oc_engage.Rooms
    try:
        oc_meta.open_meta = lambda **_: FakeMeta()
        oc_engage.read_programs = AsyncMock(return_value=[lk])
        oc_engage.inventory = lambda progs: (win_ok, None)
        oc_engage.Rooms = _StubRooms
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            assert oc_engage.main([PROG, "--json"]) == 0
        payload = json.loads(out_buf.getvalue())
        assert payload[0]["conductor"]["live"] is True
        assert payload[0]["conductor"]["backend"] == "antigravity"
        assert fresh_calls == [(PROG, True)]
    finally:
        oc_meta.open_meta = old_open
        oc_engage.read_programs = old_reads
        oc_engage.inventory = old_inv
        oc_engage.Rooms = old_rooms
    # 2. OpenCode unavailable AND window=None: live Neon Conductor MUST stay LIVE with ask/tell/offer OPEN
    meta_oc_down = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": lk["rows"]}},
        agy_cards=[cond_card],
        silent=("opencode",),
    )
    view_oc_down = meta_oc_down.program(PROG, fresh=True)
    win_down = oc_view_now.Window(
        sessions=[],
        status={},
        status_ok=False,
        source_status={"opencode": "unavailable", "claude": "ok", "antigravity": "ok"},
    )
    for w, w_err in ((win_down, None), (None, "inventory down")):
        card_down = oc_engage.build_card(lk, w, rooms=_StubRooms(), window_error=w_err, questions=lambda _: [],
                                         view=view_oc_down)
        assert card_down["conductor"]["live"] is True
        assert card_down["conductor"]["status"] == "idle"
        moves_down = {m["move"]: m for m in card_down["moves"]}
        assert moves_down["ask"]["open"] and moves_down["tell"]["open"] and moves_down["offer"]["open"]
        assert not moves_down["resume"]["open"]

    # 3. LIVE with unreadable phase ("UNKNOWN" -> status "live") keeps tell/follow-up/ask/offer open and resume closed
    unknown_phase = _agy_card(AGY_COND, phase="unknown", busy=False)
    meta_unk = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": lk["rows"]}},
        agy_cards=[unknown_phase],
    )
    card_unk = oc_engage.build_card(lk, None, rooms=_StubRooms(), questions=lambda _: [],
                                    view=meta_unk.program(PROG, fresh=True))
    assert card_unk["conductor"]["live"] is True
    assert card_unk["conductor"]["status"] == "live"
    assert card_unk["conductor"]["room"]["past"] is False
    moves_unk = {m["move"]: m for m in card_unk["moves"]}
    assert moves_unk["tell"]["open"] and moves_unk["follow-up"]["open"] and moves_unk["ask"]["open"]
    assert moves_unk["offer"]["open"] and not moves_unk["resume"]["open"]


def test_engage_forgotten_agy_tombstone_reads_gone_via_meta():
    """Forgotten Neon tombstone (fd5a15d3) reads gone via Meta with resume open and tell/offer closed."""
    lk = _engage_look()
    tomb = _agy_card(AGY_COND, phase="done", busy=False, owner="gone", occupied=False, archived=True,
                     forgotten={"at": T0 - 10, "decider": {"kind": "history"}, "pending": False})
    meta = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": lk["rows"]}},
        agy_cards=[tomb],
    )
    card = oc_engage.build_card(lk, None, rooms=_StubRooms(), questions=lambda _: [],
                                view=meta.program(PROG, fresh=True))
    assert card["conductor"]["live"] is False
    assert card["conductor"]["status"] == "gone"
    moves = {m["move"]: m for m in card["moves"]}
    assert moves["resume"]["open"]
    assert not moves["tell"]["open"] and not moves["offer"]["open"] and not moves["ask"]["open"]


def test_engage_rooms_reading_handles_antigravity_without_hitting_opencode(monkeypatch):
    """Rooms.reading dispatches agy- to Antigravity context report and never hits oc_recent_messages."""
    monkeypatch.setattr(oc_client, "oc_recent_messages",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("OpenCode called for agy-")))

    class FakeHost:
        health = {"antigravity_interface": True, "antigravity_operations": ["select", "context"]}

        def call(self, method, **params):
            assert method == "antigravity"
            if params["operation"] == "select":
                return {"rows": [{"execution_id": AGY_COND, "generation": 1, "model": "gemini-4-neon",
                                  "context": {"ok": True, "occupancy": 100_000, "planning_reference": {"tokens": 500_000},
                                              "advisory": {"target_fraction": 0.9}}}]}
            if params["operation"] == "context":
                return {"ok": True, "occupancy": 100_000, "planning_reference": {"tokens": 500_000},
                        "advisory": {"target_fraction": 0.9}}
            raise AssertionError(params)

    rooms = oc_engage.Rooms()
    rooms._host = FakeHost()
    reading, why = rooms.reading({"id": AGY_COND})
    assert reading is not None and why == ""
    assert reading["used"] == 100_000


# ----------------------------------------------------------------------------- Case 4a: oc_view_now


def test_view_now_positive_busy_states_rejects_attention_failed_unknown():
    assert oc_view_now.BUSY_STATES == frozenset({"busy", "retry", "starting", "recovering", "bg-wait"})
    for tok in ("busy", "retry", "starting", "recovering", "bg-wait"):
        assert oc_view_now._busy(tok) is True
    for tok in (None, "", "idle", "idle?", "attention", "failed", "unknown", "UNKNOWN"):
        assert oc_view_now._busy(tok) is False


def test_view_now_neon_handover_busy_and_recent_idle_within_grace_not_stuck(monkeypatch):
    """Case 4a ([ap:U3R37B]): bare oc.sh view classifies busy AND recent idle Neon handovers as running, never stuck."""
    import oc_pins
    import oc_seal_ledger
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    now_s = time.time()
    now_ms = now_s * 1000
    card_data = {"title": "Neon handover", "kind": "full", "purpose": {"at": 1, "by": "M", "text": "P"}, "owed": {"at": 1, "by": "M", "items": []}}
    cards = SimpleNamespace(load=lambda core: card_data if core == "U3R37B" else None)

    # Busy Neon Conductor
    busy_card = _agy_card(AGY_COND, phase="running", busy=True, created=now_s - 600, recency=now_s - 5)
    meta_busy = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": [{"number": 2, "state": "running",
                                                                       "execution": {"backend": "antigravity", "id": AGY_COND}}]}},
        agy_cards=[busy_card],
        indexed=True,
        now=now_s,
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_busy)
    inv_busy = oc_view_now.agy_inventory(cut_ms=now_ms - 3600_000, meta=meta_busy)
    assert inv_busy["status"] == "ok" and inv_busy["status_map"][AGY_COND] == "busy"
    win_busy = oc_view_now.Window(inv_busy["sessions"], inv_busy["status_map"], True, agy=inv_busy["sessions"])
    rows_busy = oc_view_now.program_rows(win_busy, cards=cards, now_ms=now_ms)
    assert rows_busy[0].group == "running" and rows_busy[0].lead["id"] == AGY_COND and rows_busy[0].number == 2

    # Live idle Neon Conductor updated 2 minutes ago (within QUIET_GRACE=600s) -> running, NOT stuck
    idle_card = _agy_card(AGY_COND, phase="done", busy=False, created=now_s - 300, recency=now_s - 120)
    meta_idle = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": [{"number": 2, "state": "running",
                                                                       "execution": {"backend": "antigravity", "id": AGY_COND}}]}},
        agy_cards=[idle_card],
        indexed=True,
        now=now_s,
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_idle)
    inv_idle = oc_view_now.agy_inventory(cut_ms=now_ms - 3600_000, meta=meta_idle)
    assert inv_idle["status"] == "ok" and AGY_COND not in inv_idle["status_map"]
    win_idle = oc_view_now.Window(inv_idle["sessions"], {}, True, agy=inv_idle["sessions"])
    rows_idle = oc_view_now.program_rows(win_idle, cards=cards, now_ms=now_ms)
    assert rows_idle[0].group == "running"

    # Forgotten tombstone is NEVER marked busy
    tomb = _agy_card(AGY_COND, phase="running", busy=True, archived=True,
                     forgotten={"at": now_s - 10, "pending": False}, created=now_s - 300, recency=now_s - 10)
    meta_tomb = _meta_with_agy(agy_cards=[tomb], indexed=True, now=now_s)
    inv_tomb = oc_view_now.agy_inventory(cut_ms=now_ms - 3600_000, meta=meta_tomb)
    assert AGY_COND not in inv_tomb["status_map"]


def test_view_now_retired_busy_actor_never_hides_gone_conductor_while_current_worker_does(monkeypatch):
    """Retired busy Conductor or superseded worker never turns group(live=True) green when newest Conductor is gone."""
    import oc_pins
    import oc_seal_ledger
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    now_s = time.time()
    old_s = now_s - 3600
    card_data = {"title": "Handover test", "kind": "full", "purpose": {"at": 1, "by": "M", "text": "P"}, "owed": {"at": 1, "by": "M", "items": []}}
    cards = SimpleNamespace(load=lambda core: card_data if core == "U3R37B" else None)

    reg = [
        {"number": 1, "state": "stopped", "execution": {"backend": "antigravity", "id": AGY_OLD}},
        {"number": 2, "state": "running", "execution": {"backend": "antigravity", "id": AGY_COND}},
    ]
    # 1. Retired -001 is busy, newest -002 is gone (archived) -> needs_you (stuck), NEVER running!
    c_old_busy = _agy_card(AGY_OLD, conductor_n=1, phase="running", busy=True, created=old_s - 600, recency=old_s)
    c_new_gone = _agy_card(AGY_COND, conductor_n=2, phase="gone", busy=False, archived=True, created=old_s - 100, recency=old_s)
    meta = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Test", "note": "", "registry": reg}},
        agy_cards=[c_old_busy, c_new_gone],
        indexed=True,
        now=now_s,
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    sessions = [rules.agy_session(c_old_busy), rules.agy_session(c_new_gone)]
    win = oc_view_now.Window(sessions, {AGY_OLD: "busy"}, True, agy=sessions)
    rows = oc_view_now.program_rows(win, cards=cards, now_ms=now_s * 1000)
    assert rows[0].group == "needs_you" and rows[0].reason == "stuck"
    assert rows[0].busy == []

    # 2. Legitimately busy current worker with gone newest Conductor -> running AND lead flags no live Conductor
    w_cur = _agy_card(AGY_WORK, socket="[ap:SOCK01]", role="worker", kind="seat", conductor_n=None,
                      phase="running", busy=True, created=old_s, recency=now_s - 10)
    meta2 = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Test", "note": "", "registry": reg}},
        agy_cards=[c_new_gone, w_cur],
        indexed=True,
        now=now_s,
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta2)
    sessions2 = [rules.agy_session(c_new_gone), rules.agy_session(w_cur)]
    win2 = oc_view_now.Window(sessions2, {AGY_WORK: "busy"}, True, agy=sessions2)
    rows2 = oc_view_now.program_rows(win2, cards=cards, now_ms=now_s * 1000)
    assert rows2[0].group == "running"
    assert [s["id"] for s in rows2[0].busy] == [AGY_WORK]
    assert "no live Conductor" in oc_view_now.lead_text(rows2[0], win2.status, now_s * 1000)

    # 3. Superseded socket worker (w1 busy created=old_s-50 vs newer w2 idle created=old_s on same socket) -> retired!
    w_superseded = _agy_card("agy-11111111-2222-4333-8444-5555555555a2", socket="[ap:SOCK99]", role="worker",
                             kind="seat", conductor_n=None, phase="running", busy=True,
                             created=old_s - 50, recency=now_s - 5)
    w_newer_idle = _agy_card("agy-11111111-2222-4333-8444-5555555555a3", socket="[ap:SOCK99]", role="worker",
                             kind="seat", conductor_n=None, phase="done", busy=False,
                             created=old_s, recency=old_s)
    meta3 = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Test", "note": "", "registry": reg}},
        agy_cards=[c_new_gone, w_superseded, w_newer_idle],
        indexed=True,
        now=now_s,
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta3)
    sessions3 = [rules.agy_session(c_new_gone), rules.agy_session(w_superseded), rules.agy_session(w_newer_idle)]
    win3 = oc_view_now.Window(sessions3, {w_superseded["id"]: "busy"}, True, agy=sessions3)
    rows3 = oc_view_now.program_rows(win3, cards=cards, now_ms=now_s * 1000)
    assert rows3[0].group == "needs_you" and rows3[0].reason == "stuck"
    assert rows3[0].busy == []


def test_view_now_agy_program_on_not_offered_host_is_unknown_never_stuck(monkeypatch):
    """A known agy- program on a host with antigravity='not_offered' has incomplete coverage (live=None, never stuck)."""
    import oc_pins
    import oc_seal_ledger
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    _room_of(monkeypatch)   # program_rows now acquires its liveness through one canonical Room; this one holds no answer
    now_s = time.time()
    old_s = now_s - 3600
    card_data = {"title": "Neon prog", "kind": "full", "purpose": {"at": 1, "by": "M", "text": "P"}, "owed": {"at": 1, "by": "M", "items": []}}
    cards = SimpleNamespace(load=lambda core: card_data if core == "U3R37B" else None)
    agy_s = rules.agy_session(_agy_card(AGY_COND, created=old_s - 100, recency=old_s))
    win = oc_view_now.Window([agy_s], {}, True, agy=[agy_s],
                             source_status={"opencode": "ok", "claude": "ok", "antigravity": "not_offered"})
    assert oc_view_now.session_status(win, AGY_COND) is None
    rows = oc_view_now.program_rows(win, cards=cards, now_ms=now_s * 1000)
    assert rows[0].group != "needs_you"


def test_view_now_program_sessions_never_queries_opencode_sqlite_for_agy_ids(monkeypatch):
    """program_sessions splits Room's program members 3 ways and NEVER passes agy- ids to OpenCode SQLite db_sessions."""
    queried_ids: list[str] = []

    def spy_db(where, params):
        queried_ids.extend(params)
        return [{"id": sid, "title": sid, "time": {"created": 1, "updated": 1}, "metadata": {"program": PROG}}
                for sid in params]

    monkeypatch.setattr(oc_view_now, "db_sessions", spy_db)
    agy_s = rules.agy_session(_agy_card(AGY_COND))
    cc_s = {"id": CC_COND, "backend": "claude", "title": "cc", "metadata": {"program": PROG}}
    _room_of(monkeypatch,
             roots={PROG: {"name": f"{PROG} program", "note": "", "registry": []}},
             opencode_sessions=[{"id": SES_COND, "title": "ses",
                                 "time": {"created": 1_000, "updated": 1_000},
                                 "metadata": {"program": PROG, "kind": "seat"}}],
             claude_cards=[{"id": CC_COND, "role": "worker", "program": PROG, "title": "cc", "created": 1_000,
                            "labels": {}}],
             agy_cards=[_agy_card(AGY_COND)])
    found = oc_view_now.program_sessions([PROG], [cc_s], [agy_s])
    assert queried_ids == [SES_COND]
    assert AGY_COND not in queried_ids and CC_COND not in queried_ids
    assert {s["id"] for s in found} == {SES_COND, CC_COND, AGY_COND}


def test_view_now_agy_inventory_bounded_changes_fallback_never_calls_unfiltered_records(monkeypatch):
    """When Meta index is absent, agy_inventory pages bounded host 'changes' and never calls oc_agy.records."""
    monkeypatch.setattr(oc_agy, "records", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unfiltered records forbidden")))
    calls = []
    c1 = _agy_card(AGY_COND, phase="running", busy=True, created=T0 - 200, recency=T0 - 10)
    c1["version"] = 5
    c1["card_version"] = 5
    c1["card_pending"] = False
    c1["card1"] = meta_feeds.double_card(
        AGY_COND, "neon", "running", owner=c1["owner"], absence_proved=c1["occupied"] is False,
        labels=c1["labels"], identity=c1, generation=c1["generation"],
    )

    class FakeHost:
        health = {"antigravity_feed": 1, "antigravity_operations": ["changes", "select"]}

        def call(self, method, **params):
            assert method == "antigravity"
            calls.append((params["operation"], params.get("since"), params.get("limit")))
            if params["operation"] == "changes":
                if params["since"] == 0:
                    return {"rows": [c1], "version": 5, "has_more": True}
                return {"rows": [], "version": 5, "has_more": False}
            if params["operation"] == "select":
                return {"rows": [c1], "has_more": False}
            raise AssertionError(params)

    _room_of(monkeypatch, agy_cards=[c1])
    got = oc_view_now.agy_inventory(cut_ms=(T0 - 3600) * 1000, programs=[PROG], host=FakeHost())

    assert got["status"] == "ok"
    assert got["status_map"][AGY_COND] == "busy"
    assert [s["id"] for s in got["sessions"]] == [AGY_COND]
    assert ("changes", 0, 200) in calls and ("changes", 5, 200) in calls


def test_view_now_agy_inventory_reads_meta_index_first_without_host_calls(monkeypatch):
    """agy_inventory reads Meta's SQLite index first with zero host calls, excluding forgotten/archived tombstones."""
    live_card = _agy_card(AGY_COND, phase="running", busy=True, created=T0 - 200, recency=T0 - 5)
    tombstone = _agy_card(AGY_OLD, phase="running", busy=False, archived=True, created=T0 - 300, recency=T0 - 2)
    tombstone["forgotten"] = {"at": T0 - 1, "decider": {"kind": "human"}, "pending": False}
    tombstone["reasons"] = ["forgotten: this execution was forgotten; its stored rows are deleted and its tombstone remains"]
    meta = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Test", "note": "", "registry": []}},
        agy_cards=[live_card, tombstone],
        indexed=True,
        now=T0,
    )
    monkeypatch.setattr(oc_backend, "connect",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("host connect must not run when Meta index is fresh")))
    got = oc_view_now.agy_inventory(live_only=True, meta=meta)
    assert got["status"] == "ok"
    assert got["status_map"] == {AGY_COND: "busy"}
    assert [s["id"] for s in got["sessions"]] == [AGY_COND]


def test_view_now_launchers_includes_neon_conductors():
    neon_cond = rules.agy_session(_agy_card(AGY_COND, kind="conductor", launched_by="agy-fork-123"))
    assert "agy-fork-123" in oc_view_now.launchers([neon_cond])
    neon_standing = rules.agy_session(_agy_card(AGY_COND, role="worker", kind="seat",
                                                standing_role="conductor", launched_by="agy-fork-456"))
    assert "agy-fork-456" in oc_view_now.launchers([neon_standing])


# ----------------------------------------------------------------------------- Case 4b: oc_running + oc_view.run


def test_view_running_all_three_routes_with_live_neon_opencode_ok_and_opencode_down(monkeypatch, capsys):
    """Case 4b: oc_view.run --running / --json / --records show live Neon from Room with OpenCode ok AND down."""
    from engine.room import Room

    neon_card = _agy_card(AGY_COND, phase="running", busy=True, title=f"{PROG}-001 · Neon")
    neon_card["account"] = {"label": "ultra"}

    def open_room_from(meta):
        """A fresh closable Room reader over one scene snapshot, exactly as oc_meta.open_room builds it."""
        store = Store.memory()
        meta.store.db.backup(store.db)
        reader = Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)
        return Room.over(store, meta=reader, seats=reader.seats, clock=reader.clock)

    def install_room(meta):
        monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: open_room_from(meta)))

    def forbidden(*args, **kwargs):
        raise AssertionError("a native running/account reader was called")

    for module, name in ((oc_client, "oc_get"), (oc_client, "oc_list"), (oc_client, "oc_running_shells"),
                         (oc_claude_view, "inventory"), (oc_view_now, "db_sessions"),
                         (oc_view_now, "agy_inventory")):
        monkeypatch.setattr(module, name, forbidden)
    monkeypatch.setattr(oc_running, "proxy_states", lambda: {})
    monkeypatch.setattr(oc_running_accounts, "resolve_pool_context",
                        lambda get=None: {"chatgpt_active": "work", "chatgpt_error": None,
                                          "plan_labels": {"neon": "ultra"}, "labels_error": None})
    monkeypatch.setattr(oc_running_accounts, "claude_default_label", lambda: "personal")
    monkeypatch.setattr(oc_view, "read_program_records_bounded",
                        AsyncMock(return_value=({PROG: "records: root [ap:U3R37B]"}, [])))

    # The genuine in-memory Meta/Room the running routes read (Wave 1 D): the busy Neon session is indexed and
    # every feed's cursor is read, so OpenCode's and Neon's coverage are whole until a section makes one unreadable.
    meta = _room_of(monkeypatch,
                    roots={PROG: {"name": f"{PROG} Neon", "note": "",
                                  "registry": [{"number": 1, "state": "running",
                                                "execution": {"backend": "antigravity", "id": AGY_COND}}]}},
                    agy_cards=[neon_card])
    install_room(meta)

    # 1. OpenCode ok + busy Neon across all 3 production entry routes
    code_txt = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=False, records=False,
                                                          no_workflowy=True, verify_programs=False)))
    out_txt = capsys.readouterr().out
    assert code_txt == 0 and AGY_COND[:12] in out_txt and "busy" in out_txt
    # A plan-selected Neon label is no longer a login witness: no Room account means pool ?, never neon:ultra.
    assert "pool ?" in out_txt and "neon:ultra" not in out_txt

    code_json = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=True, records=False,
                                                           no_workflowy=True, verify_programs=False)))
    wire = json.loads(capsys.readouterr().out)
    assert code_json == 0 and wire["status"] == "ok"
    assert len(wire["sessions"]) == 1
    assert wire["sessions"][0]["sid"] == AGY_COND
    assert wire["sessions"][0]["backend"] == "antigravity"
    assert wire["sessions"][0]["pool"] is None          # no Room account; a plan label never guesses a login
    assert "follows_active" not in wire["sessions"][0]

    code_rec = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=False, records=True,
                                                          no_workflowy=False, verify_programs=False)))
    out_rec = capsys.readouterr().out
    assert code_rec == 0 and PROG in out_rec and "records: root [ap:U3R37B]" in out_rec

    # 2. OpenCode down (silent Room coverage) + busy Neon -> survives across all 3 routes with exit 2 / partial
    from engine.meta import index as meta_index
    with meta.store.write("meta") as tx:   # Room's OpenCode feed unreadable: its coverage is silent, never idle
        meta_index.set_silent(tx, "opencode", "fixture: OpenCode is down", now=T0)

    code_txt2 = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=False, records=False,
                                                           no_workflowy=True, verify_programs=False)))
    out_txt2 = capsys.readouterr().out
    assert code_txt2 == 2 and AGY_COND[:12] in out_txt2 and "opencode: silent" in out_txt2

    code_json2 = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=True, records=False,
                                                            no_workflowy=True, verify_programs=False)))
    wire2 = json.loads(capsys.readouterr().out)
    assert code_json2 == 2 and wire2["status"] == "partial"
    assert wire2["sessions"][0]["sid"] == AGY_COND and wire2["sessions"][0]["backend"] == "antigravity"
    assert any("opencode" in n.lower() and "silent" in n for n in wire2["notes"])

    code_rec2 = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=False, records=True,
                                                           no_workflowy=False, verify_programs=False)))
    out_rec2 = capsys.readouterr().out
    assert code_rec2 == 2 and PROG in out_rec2 and "records: root [ap:U3R37B]" in out_rec2

    # 3. Silent OpenCode + ZERO active Claude/Neon -> a partial answer that says coverage is unknown, never "empty".
    done_meta = _room_of(monkeypatch,
                         roots={PROG: {"name": f"{PROG} Neon", "note": "",
                                       "registry": [{"number": 1, "state": "stopped",
                                                     "execution": {"backend": "antigravity", "id": AGY_COND}}]}},
                         agy_cards=[_agy_card(AGY_COND, phase="done", busy=False,
                                              title=f"{PROG}-001 · Neon")])
    with done_meta.store.write("meta") as tx:
        meta_index.set_silent(tx, "opencode", "fixture: OpenCode is down", now=T0)
    install_room(done_meta)
    code_err = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=False, records=False,
                                                          no_workflowy=True, verify_programs=False)))
    out_err = capsys.readouterr().out
    assert code_err == 2 and "No running sessions observed" in out_err and "No sessions running" not in out_err

    code_err_json = asyncio.run(oc_view.run(argparse.Namespace(running=True, json=True, records=False,
                                                               no_workflowy=True, verify_programs=False)))
    wire_err = json.loads(capsys.readouterr().out)
    assert code_err_json == 2 and wire_err["status"] == "partial" and wire_err["sessions"] == []
    assert any("opencode" in n.lower() and "silent" in n for n in wire_err["notes"])


def test_running_lean_row_never_queries_opencode_proxy_for_agy(monkeypatch):
    import oc_relay_marker
    monkeypatch.setattr(oc_relay_marker, "backoff_note",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("proxy called for agy-")))
    monkeypatch.setattr(oc_relay_marker, "relay_marker",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("proxy called for agy-")))
    neon_s = rules.agy_session(_agy_card(AGY_COND, phase="running", busy=True))
    inv = rules.ViewEntries([neon_s])
    row = oc_running.lean_row(inv, AGY_COND, neon_s, {AGY_COND: "busy"}, True, {AGY_COND: AGY_COND[:12]}, {}, proxy={})
    assert AGY_COND[:12] in row and "busy" in row


# ----------------------------------------------------------------------------- Meta caller & 6 sibling callers


def test_calling_session_and_switchboard_caller_read_agy_context_execution_id(monkeypatch):
    monkeypatch.setenv("AGY_CONTEXT_EXECUTION_ID", AGY_COND)
    assert calling_session() == AGY_COND
    assert oc_switchboard._caller() == AGY_COND


def test_rules_and_oc_common_current_conductor_delegate_to_meta_across_three_backends(monkeypatch):
    reg = [{"number": 3, "state": "running", "execution": {"backend": "antigravity", "id": AGY_COND}}]
    meta = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": reg}},
        agy_cards=[_agy_card(AGY_COND, conductor_n=3)],
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    assert asyncio.run(rules.current_conductor(PROG)) == (AGY_COND, 3)
    assert asyncio.run(oc_common.current_conductor(PROG)) == (AGY_COND, 3)

    # Silent Antigravity -> ConductorUnknown
    meta_silent = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": reg}},
        silent=("antigravity",),
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_silent)
    with pytest.raises(rules.ConductorUnknown):
        asyncio.run(oc_common.current_conductor(PROG))

    # Forgotten tombstone -> None
    tomb = _agy_card(AGY_COND, conductor_n=3, owner="gone", occupied=False, archived=True,
                     forgotten={"at": T0, "pending": False})
    meta_tomb = _meta_with_agy(
        roots={PROG: {"name": f"{PROG} Neon", "note": "", "registry": reg}},
        agy_cards=[tomb],
    )
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_tomb)
    assert asyncio.run(oc_common.current_conductor(PROG)) is None

    # Caller-supplied workflowy factory (e.g. stdlib WorkflowyHTTP inside claude_host.sh) is honored on Meta's records feed
    used_wf = []

    class CustomWF:
        async def __aenter__(self):
            used_wf.append("enter")
            return self

        async def __aexit__(self, *a):
            return False

        async def read_note_text(self, handle):
            return (f"{PROG} Neon\n```yaml\nprogram_interface:\n  schema_version: 1\n  sessions:\n"
                    f"    - number: 3\n      execution: {{\"backend\": \"antigravity\", \"id\": \"{AGY_COND}\"}}\n"
                    f"      state: running\n```\n")

        async def read_note(self, handle):
            text = await self.read_note_text(handle)
            first, _, body = text.partition("\n")
            return first, body

        async def call(self, family, verb, params):
            return json.dumps({"uuid": "11111111-2222-4333-8444-555555555555"})

    mem_agy = meta_feeds.MemoryAntigravity()
    c = _agy_card(AGY_COND, conductor_n=3)
    mem_agy.put(c["id"], **{k: v for k, v in c.items() if k != "id"})
    feeds = {
        "claude": meta_feeds.MemoryClaude([]),
        "opencode": meta_feeds.MemoryOpenCode([]),
        "antigravity": meta_feeds.HostAntigravity(mem_agy),
        "journal": meta_feeds.MemoryJournal(),
        "records": meta_feeds.WorkflowyRecords(),
    }
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0))
    assert asyncio.run(oc_common.current_conductor(PROG, workflowy=CustomWF)) == (AGY_COND, 3)
    assert used_wf and all(x == "enter" for x in used_wf)


def test_oc_managers_inbox_entry_and_conversation_use_three_backend_dispatch():
    agent = {"session": AGY_COND, "title": "Inbox-200", "page": "[ap:INBX01]", "status": "covering", "reason": ""}
    assert oc_managers.inbox_conversation(agent)["backend"] == "antigravity"
    assert oc_managers._inbox_entry(agent)["backend"] == "antigravity"


def test_oc_optimizer_ring_conductor_routes_antigravity_to_run_agy(monkeypatch):
    routed = []

    async def fake_resolve(program, sid, sessions, error):
        return {"id": AGY_COND, "backend": "antigravity", "title": "Neon", "host": object(), "record": {}}, "", "Neon", {"number": 1}

    async def fake_run_agy(args, session, short, row, text, nnn, who=None):
        routed.append(("agy", session["id"], text))
        print("ok")
        return 0

    monkeypatch.setattr(oc_common, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_steer, "resolve_conductor", fake_resolve)
    monkeypatch.setattr(oc_steer, "run_agy", fake_run_agy)
    monkeypatch.setattr(oc_steer, "run_opencode",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("misrouted agy- to run_opencode")))
    code, line = oc_optimizer.ring_conductor(PROG, "ping")
    assert code == 0 and line == "ok" and routed == [("agy", AGY_COND, "ping")]


def test_observer_recovery_route_and_conductor_notices_handle_antigravity_cleanly(tmp_path):
    from claude_headless.store import Store as HostStore
    route = observer_recovery._route((AGY_COND, 4))
    assert route == {"status": "resolved", "backend": "antigravity", "session": AGY_COND, "number": 4}

    hstore = HostStore(tmp_path / "state")
    try:
        owner = observer_recovery.ObserverRecovery(hstore)
        owner.stage(
            "op-1",
            [{"observation_id": "o1", "program": PROG, "session": "cc-w", "role": "worker",
              "target": {"backend": "claude", "session": "cc-w"}}],
            transition={"request": {"kind": "account_switch", "account": "personal"},
                        "service": {"account": {"label": "personal"}}},
        )
        rec = owner.read("op-1")
        rec["conductor_notices"] = {
            PROG: {"program": PROG, "status": "due", "staged_at": T0, "next_attempt_at": 0, "attempts": 0,
                   "recipient": None, "message_id": None, "text": None, "problem": None}
        }
        owner._save(rec)
        host = SimpleNamespace(store=hstore, agenda=None, sessions={})
        notices = conductor_notice.ConductorNotices(
            host,
            clock=lambda: T0 + 1,
            resolve=lambda prog: (AGY_COND, 4),
            opencode=SimpleNamespace(prompt=lambda *a, **k: (_ for _ in ()).throw(AssertionError("opencode called for agy-"))),
        )
        asyncio.run(notices.advance("op-1", PROG))
        entry = hstore.get("observer_recoveries", "", "op-1")["conductor_notices"][PROG]
        assert entry["status"] == "inapplicable"
        assert entry["recipient"]["backend"] == "antigravity"
    finally:
        hstore.db.close()


def test_allocator_actuation_steer_receipt_and_oc_registry_register_support_antigravity():
    result = {
        "stdout": f"STEER -> Neon [Antigravity]\n  sid: {AGY_COND}  status: idle\n"
                  + "-" * 20 + "\nmsg\n" + "-" * 20 + "\n✅ delivered: message_uuid=11111111-2222-4333-8444-555555555599\n",
        "stderr": "",
        "error": None,
    }
    receipt = allocator_actuation._steer_receipt(result, record=False)
    assert receipt["target"] == AGY_COND and receipt["backend"] == "antigravity"

    edited = {}
    state = {"note": "```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n```\n"}

    class FakeWF:
        async def read_note(self, handle):
            return f"{PROG} Program", state["note"]

        async def children(self, handle):
            return []

        async def call(self, family, verb, params):
            edited["params"] = params
            state["note"] = state["note"].replace(params["note_search"], params["note_replace"], 1)
            return json.dumps({"success": True})

    out = asyncio.run(oc_registry.register(FakeWF(), PROG, session_id=AGY_COND, authority="Dan",
                                           model="antigravity/gemini-4-neon", variant="xhigh"))
    assert out["number"] == 1 and out["session_id"] == AGY_COND
    rep = edited["params"]["note_replace"]
    assert '"backend": "antigravity"' in rep and AGY_COND in rep and "opencode_session_id" not in rep
