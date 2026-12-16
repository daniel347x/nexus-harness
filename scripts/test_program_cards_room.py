"""Unit 5 card-page and Room-only acceptance checks; every store is private."""
import asyncio
import inspect
import json

import pytest

from engine.prog.cards import CardsStore
from engine.prog.reports import ensure as reports_schema
from engine.room import Room
from engine.state import StateRefused, schema
from engine.store import Store
import program_cards as pc

P, C, S = "[ap:CARD01]", "[ap:PAGE01]", "ses_cards_writer"
NOW = 1800000000.0


@pytest.fixture
def world(tmp_path):
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        schema.ensure(store)
        CardsStore(store)
        reports_schema(store)
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, title, lifecycle, paused_until, pause_why, pause_ref) "
                       "VALUES (?, 'full', 'Card target', 'open', 'forever', 'Dan asked', '[ap:WORD01]')", (P,))
            tx.execute("INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                       "VALUES (?, 'opencode', 'worker', 0, 0, 0)", (S,))
        yield store


class PageWriter:
    """A test-named NEXUS collaborator, not a replacement repository module."""
    def __init__(self, capture_hook=None, fail=None):
        self.calls = []
        self.capture_hook, self.fail = capture_hook, fail

    async def call(self, family, verb, params):
        assert verb not in ("read", "scry", "export", "ancestors", "delete")
        self.calls.append((family, verb, params))
        if self.fail is not None:
            return json.dumps(dict(success=False, error=dict(code=self.fail, message="test refusal")))
        if verb == "point.capture":
            if self.capture_hook:
                self.capture_hook()
            return json.dumps(dict(success=True, detail=dict(ap_id=C)))
        return json.dumps(dict(success=True))


def test_no_parse_note_or_find_card():
    for name in ("parse_note", "find_card", "_state", "_terrain", "pauses", "surface_group", "group"):
        assert not hasattr(pc, name)
    for name in ("resume", "stop", "typed_wait", "scheduled_wait", "milestone", "_save", "_locked"):
        assert not hasattr(pc.ProgramCards, name)
    source = inspect.getsource(pc)
    assert "fcntl" not in source and "engine.meta" not in source


def test_render_without_writer_says_not_recorded():
    note = pc.render_note(dict(purpose=dict(text="Purpose words", at=None, by=None, rev=None, why=None)))
    assert "writer not recorded" in note
    assert "time not recorded" in note
    assert "oc.sh card · rev" not in note
    result = pc.render_note(dict(result=dict(text="Retained words", state=None, at=None, by=None)))
    assert "state not recorded" in result and "Retained words" in result


def test_no_inferred_state_or_made_up_owed(world):
    for state in (None, "running"):
        with pytest.raises(ValueError, match="explicit done or halted"):
            pc.replace_parts({}, by=S, at=NOW, result="Words", state=state)
    parts = pc.replace_parts({}, by=S, at=NOW, purpose="Purpose", result="A halt", state="halted")
    assert parts.get("owed") is None
    assert parts["purpose"]["why"] == "initial"
    changed = pc.replace_parts(parts, by=S, at=NOW + 1, purpose="Revised")
    assert changed["purpose"]["why"] is None
    unknown = pc.replace_parts(dict(purpose=dict(text="Earlier", rev=None, at=None, by=None)),
                               by=S, at=NOW, purpose="Revised", why="discovery")
    assert unknown["purpose"]["rev"] is None
    assert "discovery" in pc.render_note(unknown) and "rev 1" not in pc.render_note(unknown)
    with pytest.raises(ValueError, match="invalid_argument"):
        pc.replace_parts(parts, by=S, at=NOW, purpose="Revised", why="revised")
    done = pc.replace_parts(parts, by=S, at=NOW, result="Opening sentence. Later sentence.",
                            state="done", no_report="No report for this check")
    assert done["progress"]["text"] == "100% · done — Opening sentence."
    cards = pc.ProgramCards(store=world)
    with pytest.raises(StateRefused, match="no_authority"):
        asyncio.run(cards.write(PageWriter(), P, by=S, purpose="Not held"))
    assert CardsStore.get_card(world, P) is None
    with world.write("state") as tx:
        tx.execute("UPDATE sessions SET seat = ?, holds_seat = 1 WHERE id = ?", (f"program:{P}", S))
    asyncio.run(cards.write(PageWriter(), P, by=S, purpose="Held purpose", owed=[
        dict(owed_id="answer", text="Answer", owners=["dan"], state="open", action_kind="decision", urgency="batch")]))
    asyncio.run(cards.write(PageWriter(), P, by=S, progress="Next"))
    assert cards.load(P)["owed"]["items"][0]["state"] == "open"
    asyncio.run(cards.write(PageWriter(), P, by=S, owed="none"))
    assert cards.load(P)["owed"]["items"][0]["state"] == "withdrawn"
    with world.write("prog") as tx:
        for index in range(101):
            tx.execute("INSERT INTO prog_owed VALUES (?, ?, 'decision', 'Question', 'open', 'batch', NULL, 1, 1, 1)",
                       (P, f"large-{index}"))
            tx.execute("INSERT INTO prog_owed_owners VALUES (?, ?, 'dan')", (P, f"large-{index}"))
    assert len(CardsStore.needs_you_owed(world, P)) == 101


def test_report_items_from_room_reports_with_also(world):
    CardsStore(world).upsert_card(P, purpose_text="Purpose", purpose_at=NOW, purpose_by=S, purpose_rev=1)
    with world.write("prog") as tx:
        tx.execute("INSERT INTO prog_reports(report_ap, title, home_program, trigger_kind, state, created_at, version) "
                   "VALUES ('[ap:REPT01]', 'Secondary report', '[ap:OTHER1]', 'stop', 'writing', ?, 1)", (NOW,))
        tx.execute("INSERT INTO prog_report_links VALUES ('[ap:REPT01]', ?, 'also_program')", (P,))
        tx.execute("INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by) "
                   "VALUES ('[ap:REPT01]', 1, ?, ?)", (NOW, S))
    calls = []
    room = Room.over(world)
    original = room.reports
    def reports(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    room.reports = reports
    card = pc.ProgramCards(store=world).load(P, room=room)
    assert calls[0]["include_also"] is True and calls[0]["program"] == P
    assert card["reports"]["by"] == S
    assert card["reports"]["items"][0]["report_ap"] == "[ap:REPT01]"


def test_sync_needs_no_seat_and_writes_only_the_page(world):
    CardsStore(world).upsert_card(P, card_ap=C, purpose_text="Kept purpose")
    before = dict(world.read("SELECT * FROM prog_cards WHERE program = ?", (P,))[0])
    wf = PageWriter()
    cards = pc.ProgramCards(store=world, clock=lambda: NOW)
    assert asyncio.run(cards.sync(wf, P, caller=S)) == C
    assert [v for _, v, _ in wf.calls] == ["edit"]
    note = wf.calls[0][2]["note"]
    assert "until forever" in note and "why: Dan asked" in note and "ref: [ap:WORD01]" in note
    assert dict(world.read("SELECT * FROM prog_cards WHERE program = ?", (P,))[0]) == before
    # An App caller is passed by its already attested calling act and needs no seat.
    asyncio.run(cards.sync(wf, P, caller="app:oc-manager-app"))
    with world.write("state") as tx:
        tx.execute("UPDATE programs SET paused_until = NULL, pause_why = NULL, pause_ref = NULL WHERE id = ?", (P,))
    asyncio.run(cards.sync(wf, P, caller=S))
    assert "Paused ·" not in wf.calls[-1][2]["note"]
    with world.write("state") as tx:
        tx.execute("UPDATE programs SET paused_until = '2020-01-01T00:00:00Z' WHERE id = ?", (P,))
    asyncio.run(cards.sync(wf, P, caller=S))
    assert "Paused ·" not in wf.calls[-1][2]["note"]


def test_mirror_written_to_recorded_page_one_way(world):
    CardsStore(world).upsert_card(P, card_ap=C, progress_text="Room progress", progress_at=NOW, progress_by=S)
    wf = PageWriter()
    asyncio.run(pc.ProgramCards(store=world).sync(wf, P, caller=S))
    assert wf.calls[0][2]["node_handle"] == C
    assert "Room progress" in wf.calls[0][2]["note"]
    with pytest.raises(RuntimeError, match="frozen_target"):
        asyncio.run(pc.ProgramCards(store=world).sync(PageWriter(fail="frozen_target"), P, caller=S))


def test_first_render_creates_and_records_missing_page(world):
    wf = PageWriter()
    cards = pc.ProgramCards(store=world, clock=lambda: NOW)
    assert asyncio.run(cards.sync(wf, P, caller=S)) == C
    row = CardsStore.get_card(world, P)
    assert row["card_ap"] == C and row["purpose_text"] is None
    assert [v for _, v, _ in wf.calls] == ["point.capture", "move"]
    assert wf.calls[-1][2]["position"] == "top"
    assert "until forever" in wf.calls[0][2]["content"]
    assert "why: Dan asked" in wf.calls[0][2]["content"]
    with world.write("state") as tx:
        tx.execute("UPDATE programs SET pause_why = NULL, pause_ref = NULL WHERE id = ?", (P,))
    asyncio.run(cards.sync(wf, P, caller="app:oc-manager-app"))
    assert "why: not recorded" in wf.calls[-1][2]["note"]
    assert "ref: not recorded" in wf.calls[-1][2]["note"]


def test_duplicate_first_render_warns_and_keeps_page(world):
    warnings = []
    def competitor():
        CardsStore(world).record_card_page(P, "[ap:WINNER]", caller=S)
    wf = PageWriter(capture_hook=competitor)
    assert asyncio.run(pc.ProgramCards(store=world, warn=warnings.append).sync(wf, P, caller=S)) == "[ap:WINNER]"
    assert CardsStore.get_card(world, P)["card_ap"] == "[ap:WINNER]"
    assert any("card_page_duplicate" in w and C in w for w in warnings)
    assert not any(v == "delete" for _, v, _ in wf.calls)


def test_card_page_flag_records_a_named_page_before_sync(world):
    cards = pc.ProgramCards(store=world)
    with pytest.raises(StateRefused, match="no_authority"):
        cards.set_card_page(P, C, caller=S)
    with world.write("state") as tx:
        tx.execute("UPDATE sessions SET seat = 'role:primary', holds_seat = 1 WHERE id = ?", (S,))
    assert cards.set_card_page(P, C, caller=S) == C
    wf = PageWriter()
    asyncio.run(cards.sync(wf, P, caller=S))
    assert [v for _, v, _ in wf.calls] == ["edit"]
    assert wf.calls[0][2]["node_handle"] == C
