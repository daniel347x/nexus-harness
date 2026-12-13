"""W1-D T, F2: engagement, NOW/running acquisition and four non-card reader sites.

Contract: T938KJ section 6 W1-D, ZHDPVE and QNZU3R Dispositions 2, 4, 5, 7, 9.
D2.02 and D2.06 reuse the existing controls named below; they gain no decorative
Room call. The remaining cases execute public acquisition paths with real Room.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import inspect
import json
from types import SimpleNamespace

import pytest

from engine.meta import index, rules
from test_w1d_p1_host_conductor_h02 import (
    IDS, P, S, T0, WORKERS, Scene, native_session, scene,
)


PRESERVED_SCENARIOS = {
    "D2.02": "test_oc_engage.py: existing context-capacity and unknown-room controls",
    "D2.06": "test_oc_running_json.py: existing envelope, pool and usage projections",
}


def wire_sources(state, monkeypatch):
    """Only existing external read edges are scripted; no Room/Meta answer is replaced."""
    import oc_agy
    import oc_backend
    import oc_claude_view as cv
    import oc_client
    import oc_doorbells
    import oc_manager_fork
    import oc_running
    import oc_seat
    import oc_view_now as now
    import seat_turn
    from engine.meta.feeds import MemoryHistory

    # W5-B.6: program members of any age are Room's include_history page, so the scene's fixture sources must offer
    # History's batched ports; its empty archive answers exactly (never a missing source).
    state.feeds.setdefault("history", MemoryHistory())

    def rows(backend):
        return [deepcopy(s) for s in state.native if rules.backend_of(s["id"]) == backend]

    def token(sid):
        phase = state.raw[sid]["phase"]
        return {"running": "busy", "waiting": "bg-wait", "starting": "starting",
                "recovering": "recovering", "unknown": "unknown", "attention": "attention"}.get(phase)

    def get(path, *args, **kwargs):
        if path == "/api/session/active":
            return {s["id"]: {"type": "busy"} for s in rows("opencode")
                    if token(s["id"]) in ("busy", "starting", "recovering")}
        if path == "/api/session":
            return rows("opencode")
        if path.startswith("/api/session/"):
            sid = path.split("/")[3]
            return next((deepcopy(s) for s in state.native if s["id"] == sid), None)
        if path.startswith(("/api/shell", "/api/debug/location")):
            return []
        raise AssertionError(f"The isolated source did not expect {path}.")

    def listed(path, *args, **kwargs):
        if path == "/api/session":
            return rows("opencode")
        if path.endswith("/message"):
            sid = path.split("/")[3]
            return deepcopy(getattr(state, "messages", {}).get(sid, []))
        return get(path, *args, **kwargs)

    def inventory(**kwargs):
        selected = rows("claude")
        if kwargs.get("ids") is not None:
            selected = [s for s in selected if s["id"] in kwargs["ids"]]
        return {"ok": True, "note": "", "sessions": selected,
                "status": {s["id"]: token(s["id"]) for s in selected if token(s["id"])},
                "records": {s["id"]: deepcopy(state.raw[s["id"]]) for s in selected}}

    class Host:
        socket_path = "/fixture/no-live-host.sock"
        health = {"seat_interface": 1, "antigravity_interface": 1, "antigravity_feed": 1,
                  "antigravity_operations": ["state", "select", "changes", "card", "receipt", "events", "resolve"]}

        def call(self, method, **params):
            if method == "health":
                return self.health
            if method == "state":
                return deepcopy(state.raw.get(params.get("execution_id") or params.get("id")))
            if method == "session":
                sid = params.get("id") or params.get("execution_id")
                row = state.feeds["claude"].session(sid)
                return {"row": row, "store": "fixture", "version": 1,
                        "writer": {"tick_age_ms": 0, "stalled": False}}
            if method == "antigravity":
                op = params["operation"]
                sid = params.get("execution_id") or params.get("id")
                if op == "state":
                    return deepcopy(state.raw.get(sid))
                if op == "card":
                    return {"card": deepcopy(state.cards.get(sid)), "writer": {"tick_age_ms": 0}}
                if op == "select":
                    by, value = params["by"], params["value"]
                    selected = [r for sid, r in state.raw.items() if sid.startswith("agy-")]
                    if by == "execution_id":
                        selected = [r for r in selected if r["execution_id"] == value]
                    elif by == "program":
                        selected = [r for r in selected if r.get("program") == value
                                    or r.get("program", "")[4:-1] == value]
                    elif by == "role":
                        selected = [r for r in selected if r.get("role") == value]
                    return {"rows": deepcopy(selected), "has_more": False, "store": "fixture"}
                if op == "changes":
                    return {"rows": rows("antigravity"), "has_more": False, "version": 1, "store": "fixture"}
                if op == "receipt":
                    return deepcopy(getattr(state, "receipts", {}).get((sid, params.get("message_uuid")), {}))
                if op == "events":
                    return {"rows": [], "has_more": False, "total": 0, "epoch": "fixture", "store": "fixture"}
                if op == "resolve":
                    return {"execution_id": sid}
            if method in ("receipt", "recoveries"):
                return {} if method == "receipt" else []
            if method in ("list", "inventory"):
                return [deepcopy(r) for sid, r in state.raw.items() if sid.startswith("cc-")]
            raise AssertionError(f"The isolated host did not expect {method}: {params}.")

    host = Host()
    monkeypatch.setattr(oc_backend, "connect", lambda *args, **kwargs: host)
    monkeypatch.setattr(oc_agy, "connect", lambda *args, **kwargs: host)
    monkeypatch.setattr(oc_agy, "state", lambda conn, sid: deepcopy(state.raw.get(sid)))
    monkeypatch.setattr(cv, "inventory", inventory)
    monkeypatch.setattr(cv, "host_record", lambda sid: deepcopy(state.raw.get(sid)))
    monkeypatch.setattr(oc_running, "proxy_states", lambda: None)
    monkeypatch.setattr(now, "db_sessions", lambda *args, **kwargs: rows("opencode"))
    for module in (oc_client, oc_seat, oc_running, oc_doorbells, oc_manager_fork, now):
        for name, value in (
            ("oc_get", get), ("oc_list", listed), ("oc_sessions", lambda: rows("opencode")),
            ("oc_session", lambda sid: get(f"/api/session/{sid}")),
            ("oc_status", lambda: (True, {s["id"]: token(s["id"]) for s in rows("opencode") if token(s["id"])})),
            ("oc_running_shells", lambda: {}), ("oc_inbox", lambda sid: []),
            ("oc_messages", lambda sid: deepcopy(getattr(state, "messages", {}).get(sid, []))),
        ):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    # This is the external card transport, not turn_end, read_state, Room or a phase evaluator.
    monkeypatch.setattr(seat_turn, "card", lambda sid, **kwargs: deepcopy(state.cards[sid]))
    monkeypatch.setattr(seat_turn, "_host_client", lambda: host)
    return host


def open_scene_rooms(monkeypatch, state):
    """Direct ``Room.open()`` callers read this scene's real store through a fresh closable reader each time."""
    from engine.room import Room
    from engine.seats import Seats

    def opening(cls, path=None):
        meta = state.open_meta_snapshot()
        return Room.over(meta.store, meta=meta, seats=Seats(meta.store, roles=state.seats.roles), clock=meta.clock)

    monkeypatch.setattr(Room, "open", classmethod(opening))


def display_window(state):
    """Existing Window shape over source metadata, with no substituted canonical answer."""
    from oc_view_now import Window
    tokens = {"running": "busy", "waiting": "bg-wait", "starting": "starting",
              "recovering": "recovering", "unknown": "unknown", "attention": "attention"}
    status = {sid: tokens[r["phase"]] for sid, r in state.raw.items() if r["phase"] in tokens}
    cc = [deepcopy(s) for s in state.native if s["id"].startswith("cc-")]
    agy = [deepcopy(s) for s in state.native if s["id"].startswith("agy-")]
    return Window(deepcopy(state.native), status, True, [], "fixture", cc,
                  {"claude": "ok", "opencode": "ok", "antigravity": "ok"}, agy=agy)


class DirectTurnCall(Exception):
    pass


def prohibit_leftover_calls(monkeypatch):
    """Count only the four prohibited direct sites; retained diagnostic owners are not banned."""
    import seat_turn
    original, calls = seat_turn.turn_end, []
    sites = {
        ("oc_preflight.py", "other_busy_conductors"), ("oc_preflight.py", "prior_session"),
        ("oc_doorbells.py", "render"), ("oc_view_now.py", "_agy_card_status"),
    }

    def checked(*args, **kwargs):
        caller = inspect.currentframe().f_back
        site = (caller.f_code.co_filename.rsplit("/", 1)[-1], caller.f_code.co_name)
        if site in sites and (kwargs.get("record") or {}).get("format") != "card/1":
            calls.append(site)
            raise DirectTurnCall("The old non-card per-row turn_end read was reached.")
        return original(*args, **kwargs)

    monkeypatch.setattr(seat_turn, "turn_end", checked)
    return calls


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase", ["running", "done", "attention", "unknown", "gone"])
def test_d2_01_engage_acquires_room_without_losing_its_card(scene, monkeypatch, capsys, backend, phase):
    """D2.01 migration: exercise the actual CLI acquisition, not a replacement build_card."""
    import oc_engage as engage
    import oc_view_cache
    from test_oc_engage import look

    state = scene(backend=backend, phase=phase, workers=False)
    wire_sources(state, monkeypatch)

    async def looks(handles):
        return [look(rows=deepcopy(state.registry))]

    monkeypatch.setattr(engage, "read_programs", looks)
    monkeypatch.setattr(engage, "inventory", lambda handles: (display_window(state), None))
    monkeypatch.setattr(oc_view_cache.Cache, "questions", lambda self, **kwargs: [])
    assert engage.main([P, "--json"]) == 0
    [shown] = json.loads(capsys.readouterr().out)
    assert shown["resolved"] and shown["handle"] == P
    conductor = shown["conductor"]
    if phase == "unknown":
        assert conductor["status"] == "unknown" and conductor["live"] is None
    elif phase == "gone":
        assert conductor["status"] == "gone" and conductor["live"] is False
    else:
        assert conductor["session"] == state.sid and conductor["live"] is True
        if phase == "attention":
            assert conductor["status"] == "attention" and conductor["why"] == "needs attention"
    assert set(shown) >= {"card", "workers", "moves", "company_facing", "state"}
    state.require("program", "holder", scenario="D2.01")


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase, expected, wording", [
    ("running", "mid-turn", "mid-turn"),
    ("starting", "mid-turn", "mid-turn"),
    ("recovering", "mid-turn", "mid-turn"),
    ("waiting", "background", "its turn is closed; a background wait runs"),
    ("done", "idle", "idle"),
    ("attention", "attention", "needs attention"),
])
def test_chain1_f4_conductor_card_preserves_room_holder_phase(backend, phase, expected, wording):
    """The canonical holder envelope must not erase attention or change the other phase projections."""
    import oc_engage
    from test_oc_engage import Rooms

    holder = {"session": IDS[backend], "number": 7, "status": "live", "state": "open", "phase": phase}
    card = oc_engage.conductor_card({"data": {"holder": holder}, "error": None}, {}, None, [], Rooms())
    assert card["session"] == IDS[backend] and card["backend"] == backend
    assert card["live"] is True
    assert (card["status"], card["why"]) == (expected, wording)


@pytest.mark.parametrize("backend", IDS)
def test_chain1_f4_unknown_coverage_does_not_present_holder_attention_as_known(backend):
    """Keep the existing unknown-coverage precedence even when the envelope contains an attention phase."""
    import oc_engage
    from test_oc_engage import Rooms

    holder = {"session": IDS[backend], "number": 7, "status": "live", "state": "open", "phase": "attention"}
    view = {"data": {"holder": holder}, "error": {"code": "unknown_coverage", "message": "Coverage is unknown."}}
    card = oc_engage.conductor_card(view, {}, None, [], Rooms())
    assert card["status"] == "unknown" and card["live"] is None
    assert card["why"] == "Coverage is unknown."


@pytest.mark.parametrize("boundary", ["window", "program-members", "neon"], ids=[
    "D2.03-window", "D2.03-program-members", "D2.03-neon",
])
def test_d2_03_now_inventory_uses_room_and_does_not_truncate_members(scene, monkeypatch, boundary):
    """D2.03 migration: complete CLI inventory, not a repeated test of Room's page implementation."""
    import oc_view_now as now
    state = scene(extra=23)
    wire_sources(state, monkeypatch)
    if boundary == "window":
        result = now.window_inventory((T0 - 1) * 1000, programs=(P,))
        found = {s["id"] for s in result.sessions}
        assert set(state.cards) <= found
        state.require("program", "sessions", scenario="D2.03")
    elif boundary == "program-members":
        result = now.program_sessions([P], display_window(state).claude, display_window(state).agy)
        assert set(state.cards) <= {s["id"] for s in result}
        state.require("sessions", scenario="D2.03")
    else:
        result = now.agy_inventory(programs=(P,), meta=state.meta)
        assert result["status"] == "ok"
        assert WORKERS["antigravity"] in {s["id"] for s in result["sessions"]}
        state.require("sessions", "program", "session", scenario="D2.03")


def test_d2_04_now_program_rows_use_room_holder_and_keep_unknown_honest(scene, monkeypatch):
    """D2.04 migration: retain the classifier's conservative result and its card metadata."""
    import oc_pins
    import oc_seal_ledger
    import oc_view_now as now
    from test_oc_view_now import Cards, card

    state = scene(phase="unknown", workers=False)
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    rows = now.program_rows(display_window(state), cards=Cards({"PROG01": card("running")}),
                            now_ms=(T0 + 100) * 1000)
    assert len([row for row in rows if row.handle == P]) == 1
    rendered = "\n".join(now.render_compact(rows, display_window(state), "48h", now_ms=(T0 + 100) * 1000))
    assert "UNKNOWN" in rendered
    state.require("program", "holder", scenario="D2.04")


@pytest.mark.parametrize("backend", IDS)
def test_d2_05_running_acquires_positive_room_state_on_each_backend(scene, monkeypatch, backend):
    """D2.05 migration: a positively running session survives the three-runtime collector."""
    import oc_running
    state = scene(backend=backend, phase="running", workers=False)
    wire_sources(state, monkeypatch)
    open_scene_rooms(monkeypatch, state)
    result = asyncio.run(oc_running.collect_running(no_workflowy=True))
    assert "error" not in result and result["empty"] is False
    assert state.sid in result["active"]
    assert state.sid in {s["id"] for s in result["sessions"]}
    state.require("sessions", scenario="D2.05")


def test_d2_05_unread_running_source_is_not_an_empty_idle_proof(scene, monkeypatch):
    """D2.05 migration: retained concrete work and partial coverage are different from no running work."""
    import oc_running
    state = scene(backend="opencode", phase="running", silent=("antigravity",), workers=True)
    wire_sources(state, monkeypatch)
    open_scene_rooms(monkeypatch, state)
    result = asyncio.run(oc_running.collect_running(no_workflowy=True))
    assert "error" not in result and state.sid in result["active"]
    assert result["exit"] != 0 and result["notes"], "D2.05: Silent Room coverage was presented as complete."
    assert any("antigravity" in note and "silent" in note for note in result["notes"])
    state.require("sessions", scenario="D2.05")


def test_d2_07_older_neon_preflight_uses_room_without_the_leftover_rpc(scene, monkeypatch):
    """D2.07 migration: the raw-record turn_end call must not hide inside an older-row check."""
    import oc_preflight
    state = scene(phase="running", workers=False)
    wire_sources(state, monkeypatch)
    calls = prohibit_leftover_calls(monkeypatch)
    newest = {"number": 8, "opencode_session_id": IDS["opencode"]}
    result = None
    try:
        result = oc_preflight.other_busy_conductors([*state.registry, newest], newest, {}, True, {})
    except DirectTurnCall:
        pass
    assert calls == [], f"D2.07: Prohibited direct per-row calls remain: {calls}"
    assert result and state.sid in result[0][0]
    state.require("session", "program", "sessions", scenario="D2.07")


@pytest.mark.parametrize("own", [False, True], ids=["prior-row", "own-conductor"])
def test_d2_08_prior_session_uses_room_and_keeps_the_own_caller_exemption(scene, monkeypatch, capsys, own):
    """D2.08 migration: keep the existing exemption while removing the non-card prior-row read."""
    import oc_managers
    import oc_preflight
    state = scene(workers=False)
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_managers, "caller_identity", lambda: {
        "kind": "conductor" if own else "unknown", "program": P if own else None,
        "conversation": state.sid if own else None,
    })
    calls = prohibit_leftover_calls(monkeypatch)
    report = oc_preflight.Report()
    try:
        asyncio.run(oc_preflight.prior_session(
            report, P, deepcopy(state.registry), model="antigravity/gemini-4-neon", oc_up=True,
            by_id={}, sessions=deepcopy(state.native), status_ok=True, status={},
        ))
    except DirectTurnCall:
        pass
    assert calls == [], f"D2.08: Prohibited direct per-row calls remain: {calls}"
    assert report.fail == 0
    if own:
        assert "is the caller" in capsys.readouterr().out
    state.require("holder", "program", "session", scenario="D2.08")


def test_d2_09_doorbell_fallthrough_uses_room_not_a_raw_record_rpc(scene, monkeypatch):
    """D2.09 migration: deliberately omit cached phase so the old render fallback is exercised."""
    import oc_doorbells
    state = scene(phase="running", workers=False)
    wire_sources(state, monkeypatch)
    calls = prohibit_leftover_calls(monkeypatch)
    session = {**deepcopy(state.native[0]), "record": deepcopy(state.raw[state.sid])}
    started = [{"session": session, "kind": "seat", "via": "fixture-manager"}]
    rendered = None
    try:
        rendered = oc_doorbells.render([], {}, [], started, [session], [], T0 + 100, registry=[])
    except DirectTurnCall:
        pass
    assert calls == [], f"D2.09: Prohibited direct per-row calls remain: {calls}"
    assert state.sid in rendered and "running" in rendered
    state.require("session", "sessions", scenario="D2.09")


@pytest.mark.parametrize("phase, expected", [("done", None), ("unknown", "unknown")])
def test_d2_10_neon_card_compatibility_reader_counts_swallowed_old_calls(scene, monkeypatch, phase, expected):
    """D2.10 migration: no raised exception is not proof that the old RPC was removed."""
    import oc_view_now
    state = scene(phase=phase, workers=False)
    wire_sources(state, monkeypatch)
    calls = prohibit_leftover_calls(monkeypatch)
    stored = state.agy_host._row(state.agy_host.cards[state.sid])
    token = oc_view_now._agy_card_status(stored)
    assert calls == [], f"D2.10: The compatibility reader caught but still made these old calls: {calls}"
    assert token == expected
    state.require("session", scenario="D2.10")
