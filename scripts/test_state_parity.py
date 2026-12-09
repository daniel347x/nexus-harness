"""F2-A C19 vectors and its ProgramCards fence; no native service or live App is used."""
from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.meta import Meta, index
from engine.room import Room
from fixtures.w1_fixtures import T0, make_card1, make_meta_store
import session_card

P = "[ap:PARITY]"


def projected(case, runtime="opencode"):
    """One shared source vector, with real producer construction and canonical coverage."""
    sid = {"opencode": "ses_parity123", "claude": "cc-00000000-0000-4000-8000-000000000001",
           "neon": "agy-00000000-0000-4000-8000-000000000001"}[runtime]
    phase = {"resident done": "done", "done advisory": "done", "closed resumable": "done",
             "owned watches": "done", "long wait": "waiting", "silent": "done",
             "stale writer": "done", "generation change": "running"}.get(case, case)
    card = make_card1(sid, runtime=runtime, phase=phase, program=P,
                      owner_gone=case == "closed resumable",
                      close_state="closed" if case == "closed resumable" and runtime == "opencode" else None,
                      generation=7 if case == "generation change" and runtime != "opencode" else
                      None if runtime == "opencode" else 1)
    if case == "done advisory":
        card["work"]["advisories"] = ["background_level_unknown"]
    if case == "stale writer":
        card.setdefault("writer", {})["stalled"] = True
    watched = 1 if case == "owned watches" else 0
    store = make_meta_store(sessions=[{"id": sid, "program": P,
        "facts": {"card1": card, "watched": watched}}],
        programs=[{"handle": P, "kind": "full", "records": {"card": {"state": "done"}}}],
        silent_feeds=[{"opencode": "opencode", "claude": "claude", "neon": "antigravity"}[runtime]]
        if case == "silent" else ())
    return card, watched, Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)


@pytest.mark.parametrize("runtime", ["opencode", "claude", "neon"])
@pytest.mark.parametrize("case,phase,live", [
    ("done advisory", "done", False), ("resident done", "done", False),
    ("closed resumable", "done", False), ("starting", "starting", True),
    ("recovering", "recovering", True), ("owned watches", "waiting", True),
    ("long wait", "waiting", True), ("silent", "unknown", None),
    ("stale writer", "unknown", None), ("generation change", "running", True),
])
def test_c19_room_cli_posture_and_allocator_share_execution(case, phase, live, runtime, monkeypatch):
    import oc_allocator
    import oc_posture
    import oc_standing
    import seat_turn
    import oc_view_now
    from engine.meta import items
    card, watched, room = projected(case, runtime)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, *a, **kw: room))
    monkeypatch.setattr(oc_view_now, "window_inventory", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("Private runtime inventory must not be read.")))
    row = room.session(card["id"], index_only=True)["data"]
    assert (row["phase"], row["turn_live"]) == (phase, live)
    assert row["assessment"]["work"]["phase"] == phase
    assert bool(room.sessions(running=True)["items"]) is (live is True)
    view = room.programs(include_sealed=True)["items"][0]
    assert view["turn_live"] is live
    posture, _ = oc_posture.read_view()
    assert posture[P]["turn_live"] is live
    assert bool(posture[P]["busy_sessions"]) is (live is True)
    assert bool(oc_allocator.observed_running()["sessions"]) is (live is True)
    raw = index.session(room.store, card["id"])
    assert items._live(raw, meta=room.meta) is (None if phase == "unknown" else True)
    if case != "silent":
        turn = seat_turn._card_turn(card, watched=watched)
        assert turn.phase == phase and turn.live is live
        if case == "done advisory":
            assert row["settled"] is False
            assert "collection_blocked:advisory" in row["assessment"]["diagnostics"]["codes"]
            assert "settled" not in seat_turn.format_state_line(card["id"], runtime, turn)
    # Standing existence/resumability is a lifecycle fact, independent of work.
    monkeypatch.setattr(room, "session", lambda *a, **kw: {"data": row})
    held = oc_standing.read_session(card["id"])
    assert held.holder_exists and held.resumable_holder is (None if phase == "unknown" else True)
    assert held == oc_standing.read_session(card["id"], resumable=True)


@pytest.mark.parametrize("status,owed,expected", [
    ("done", None, "forgettable"), ("done", {"items": ["Dan: read"]}, "needs_you"),
    ("running", None, "running"), ("paused", None, "paused"), ("unknown", None, "unjudged"),
])
def test_surface_groups_keep_obligations_and_unknown_distinct(status, owed, expected):
    from program_cards import surface_group
    assert surface_group(status, owed=owed) == expected


@pytest.mark.parametrize("method", ["write", "sync", "resume", "stop", "typed_wait", "milestone"])
@pytest.mark.parametrize("envelope_ok,hold,error", [(True, False, None), (True, None, {"code": "unknown_coverage"}),
                                                  (False, True, None)])
def test_program_cards_retired_or_unanswered_hold_is_exit_five_before_writes(
        method, envelope_ok, hold, error, tmp_path, monkeypatch):
    import program_cards
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_retired1")
    fake = SimpleNamespace(
        me=lambda: {"data": {"session": "ses_retired1", "role": "conductor", "program": P}},
        holds=lambda *a, **kw: {"ok": envelope_ok, "error": error,
                               "data": {"ok": hold, "refusal": "The current Conductor holds this program."}})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    cards = program_cards.ProgramCards(tmp_path / "cards", tmp_path / "locks", warn=lambda text: None)
    kwargs = {"write": {"by": "Conductor"}, "sync": {}, "resume": {},
              "stop": {"at": T0, "identity": ["DR-1"], "since": T0, "by": "Conductor"},
              "typed_wait": {"decision": "DR-1", "ref": "[ap:DECIDE]", "since": T0, "by": "Conductor"},
              "milestone": {"name": "Ready", "on": None, "at": T0, "record": "[ap:RESULT]", "by": "Conductor"}}[method]
    call = getattr(cards, method)
    with pytest.raises(SystemExit) as refusal:
        result = call(None, P, **kwargs) if method in ("write", "sync") else call(P, **kwargs)
        if inspect.isawaitable(result):
            asyncio.run(result)
    assert refusal.value.code == 5
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("role,hold", [("conductor", True), ("conductor_fork", True), ("manager", False),
                                      ("worker", False), ("helper", False)])
def test_program_cards_active_conductor_and_other_callers_continue(role, hold, tmp_path, monkeypatch):
    from program_cards import ProgramCards
    calls = []
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_current1")
    fake = SimpleNamespace(me=lambda: {"data": {"session": "ses_current1", "role": role, "program": P}},
        holds=lambda *a, **kw: (calls.append((a, kw)) or {"ok": True, "data": {"ok": hold}}))
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    cards = ProgramCards(tmp_path / "cards", tmp_path / "locks")
    cards._save({"core": "PARITY"})
    assert cards.resume(P, at=T0)["resumed_at"] == T0
    assert bool(calls) is (role in ("conductor", "conductor_fork"))


def test_program_cards_retired_conductor_fork_cannot_create_a_lock(tmp_path, monkeypatch):
    from program_cards import ProgramCards
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_retiredfork1")
    fake = SimpleNamespace(me=lambda: {"data": {"session": "ses_retiredfork1",
        "lifetime_class": "conductor_fork", "program": P}}, holds=lambda *a, **kw: {"ok": True, "data": {"ok": False}})
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: fake))
    with pytest.raises(SystemExit) as refusal:
        ProgramCards(tmp_path / "cards", tmp_path / "locks").resume(P)
    assert refusal.value.code == 5 and not list(tmp_path.iterdir())


def test_f2a_negative_static_contracts():
    root = Path(__file__).resolve().parents[1]
    turn = (root / "scripts/seat_turn.py").read_text()
    history = (root / "scripts/oc_history.py").read_text()
    assert "from session_card import LIVE_PHASES" in turn
    assert "LIVE_PHASES =" not in turn
    assert '("starting", "running", "waiting", "recovering")' not in history
    assert "_superseded_socket_workers" not in (root / "scripts/oc_view_now.py").read_text()
    assert "STANDING_NAME" not in (root / "transcription-pane/static/running-gauges.js").read_text()
    assert "LANES =" not in (root / "transcription-pane/pane_tokens.py").read_text()
    for filename, symbol in [("oc_doorbell.py", "proc_witness"), ("oc_view_run.py", "witness_matches"),
                             ("oc_view_cache.py", "witness_matches"), ("oc_export_git.py", "proc_witness"),
                             ("engine/switchboard/return_actions.py", "proc_witness"),
                             ("oc_inbox_agent.py", "witness_matches")]:
        assert symbol in (root / "scripts" / filename).read_text()
