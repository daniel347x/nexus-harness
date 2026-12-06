"""Piece 6 of [ap:7R7RDY] ([ap:E7O4O0] §2.3 item 8): Program Core finds legs by stored record kind, not by a tag in a
name. Through the real Meta on in-memory adapters: the step's children loop, a cold read, and the views over the index.
"""
from __future__ import annotations

from engine.meta import index, records
from test_engine_meta import C1, P, T0, build, card

HELPER = {"id": "helper-node", "name": "[ap:HELP01] ⚡ Helper · a sweep of the callers", "created": T0}
TAGGED = {"id": "tagged-node", "name": "[ap:RTYP01] ⚖️ DISPATCHED · RESULT · a page retyped · Leg 1 #prog-result",
          "created": T0}
CITES = {"id": "cites-node", "name": "A note that cites [ap:CITE01] #prog-result", "created": T0}


def legs(meta, program=P):
    return {leg["socket"] for leg in index.legs(meta.store, program)}


def view_legs(view):
    return {leg["socket"] for line in view.lines for leg in line["legs"]}


def test_the_step_finds_a_leg_by_its_kind_and_never_by_the_tag_alone():
    """A helper's socket with no ``#prog-result`` tag is a leg (its kind is socket); a tagged page that a deliberate
    retype calls a decision is not; a citation of another page's AP never is."""
    meta, feeds, _ = build(children=[HELPER, TAGGED, CITES])
    records.ensure(meta.store)
    records.retype(meta.store, "[ap:RTYP01]", "decision", "a test", "it is a decision")
    feeds["claude"].put(card(C1, title="the Conductor", busy=True))
    assert meta.step(T0)["errors"] == []
    assert legs(meta) == {"[ap:HELP01]"}
    assert records.record(meta.store, "[ap:HELP01]")["kind"] == "socket"     # the step stored its judgment once
    assert records.record(meta.store, "[ap:RTYP01]")["kind"] == "decision"   # a retype is never judged again


def test_a_cold_read_judges_an_untyped_page_in_memory_and_types_nothing():
    meta, feeds, _ = build(children=[HELPER, TAGGED])
    view = meta.program(P, fresh=True)
    assert view_legs(view) == {"[ap:HELP01]", "[ap:RTYP01]"}       # no stored kind yet: the one-time judge's answer
    assert records.kinds_of(meta.store, ["[ap:HELP01]", "[ap:RTYP01]"]) is None   # no table: nothing was typed


def test_the_views_leave_out_a_leg_row_its_stored_kind_contradicts_and_keep_one_with_no_stored_kind():
    meta, feeds, _ = build(children=[HELPER])
    feeds["claude"].put(card(C1, title="the Conductor", busy=True))
    assert meta.step(T0)["errors"] == []
    with meta.store.write("meta") as tx:      # two rows an earlier engine left: one retyped since, one never typed
        for socket in ("[ap:RTYP01]", "[ap:GONE01]"):
            index.put_leg(tx, {"socket": socket, "program": P, "status": "dispatched", "dispatched_at": T0})
    records.retype(meta.store, "[ap:RTYP01]", "note", "a test", "not a socket")
    assert legs(meta) == {"[ap:HELP01]", "[ap:RTYP01]", "[ap:GONE01]"}          # the index keeps every row
    assert view_legs(meta.program(P)) == {"[ap:HELP01]", "[ap:GONE01]"}
    assert view_legs(meta.program(P, fresh=True)) == {"[ap:HELP01]", "[ap:GONE01]"}
    assert "[ap:RTYP01]" not in {r.socket for r in meta.program(P).running}
