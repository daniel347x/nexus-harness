"""A program's shape (spec [ap:VXED27] §8, §25 M0): the host redesign's sample (``fixtures/meta/``) folds to its
``.shape.json`` in any order; the journal's own kinds fold through the same step; the two renderers draw it; the
Library export appends each event once, rotates past 1 MB and rewrites the shape."""
from __future__ import annotations

import json
from pathlib import Path
import random

from engine.meta import Meta, export, fold, index, render, rules
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store
from test_engine_meta import C1, C2, P as PROG, build, card, socket_name

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "meta"
EVENTS = [json.loads(line) for line in (FIXTURES / "sample-shape-RT86BM.events.jsonl").read_text(encoding="utf-8")
          .splitlines() if line.strip()]
SHAPE = json.loads((FIXTURES / "sample-shape-RT86BM.shape.json").read_text(encoding="utf-8"))


def test_the_host_redesigns_sample_folds_to_its_shape_in_any_order():
    want = {**SHAPE, "shape_version": fold.SHAPE_VERSION}
    assert fold.fold(EVENTS, as_of=SHAPE["as_of"], unplaced=SHAPE["unplaced"]) == want
    for seed in (1, 2, 3):
        shuffled = list(EVENTS)
        random.Random(seed).shuffle(shuffled)
        assert fold.fold(shuffled, as_of=SHAPE["as_of"], unplaced=SHAPE["unplaced"]) == want


def test_the_journals_own_kinds_fold_through_the_same_step():
    t = 1_800_000_000.0
    journal = [
        {"id": 1, "at": t, "kind": "conductor.seated", "program": "[ap:P]", "session": "cc-c1", "number": 1},
        {"id": 2, "at": t + 1, "kind": "leg.changed", "program": "[ap:P]", "subject": "[ap:SOCK01]",
         "status": "dispatched", "line": "build", "leg": 1},
        {"id": 3, "at": t + 2, "kind": "seat.started", "program": "[ap:P]", "session": "cc-w1", "subject": "SOCK01",
         "role": "IMPL.primary"},
        {"id": 4, "at": t + 3, "kind": "seat.started", "program": "[ap:P]", "session": "cc-h1", "subject": "HELP01",
         "role": "HELPER.quick"},
        {"id": 5, "at": t + 4, "kind": "steer.arrived", "program": "[ap:P]", "session": "cc-w1", "cause": "ask"},
        {"id": 6, "at": t + 5, "kind": "seat.ended", "program": "[ap:P]", "session": "cc-h1", "phase": "done"},
        {"id": 7, "at": t + 6, "kind": "leg.changed", "program": "[ap:P]", "subject": "[ap:SOCK01]", "status": "done"},
    ]
    shape = fold.fold(list(reversed(journal)), as_of=t + 10)
    leg = shape["lanes"][0]["legs"][0]
    assert (shape["lanes"][0]["name"], leg["socket"], leg["status"], leg["landed"]) == ("build", "SOCK01", "done", t + 6)
    assert [s["sid"] for s in leg["sessions"]] == ["cc-w1"] and shape["tenures"][0]["sid"] == "cc-c1"
    assert [(s["sid"], s["to"]) for s in shape["support"]] == [("cc-h1", t + 5)]


def test_a_legs_lane_is_its_sessions_stamped_line_first_then_its_sockets_title():
    """§4 (M2's stamped line, MA): a seat.started naming the line its start stamped moves its leg to that line's lane,
    in any order of arrival, the newest stamp winning; a lane left empty goes; an unstamped start moves nothing."""
    t = 1_800_000_000.0
    journal = [
        {"id": 1, "at": t, "kind": "leg.changed", "program": "[ap:P]", "subject": "[ap:SOCK01]", "status": "dispatched",
         "line": "build", "leg": 1},
        {"id": 2, "at": t, "kind": "leg.changed", "program": "[ap:P]", "subject": "[ap:SOCK02]", "status": "dispatched",
         "line": "audit", "leg": 1},
        {"id": 3, "at": t + 1, "kind": "leg.changed", "program": "[ap:P]", "subject": "[ap:SOCK03]",
         "status": "dispatched", "line": "audit", "leg": 2},
        {"id": 4, "at": t + 2, "kind": "seat.started", "program": "[ap:P]", "session": "cc-w1", "subject": "SOCK01",
         "line": "M2 the write side"},
        {"id": 5, "at": t + 3, "kind": "seat.started", "program": "[ap:P]", "session": "cc-w2", "subject": "SOCK02"},
        {"id": 6, "at": t + 4, "kind": "seat.started", "program": "[ap:P]", "session": "cc-w3", "subject": "SOCK01",
         "line": "MA the shape view"},
    ]
    for order in (journal, list(reversed(journal))):
        shape = fold.fold(order, as_of=t + 10)
        assert [(lane["name"], [leg["socket"] for leg in lane["legs"]]) for lane in shape["lanes"]] == [
            ("audit", ["SOCK02", "SOCK03"]), ("MA the shape view", ["SOCK01"])]
        assert [s["sid"] for s in shape["lanes"][1]["legs"][0]["sessions"]] == ["cc-w1", "cc-w3"]


def test_the_two_renderers_draw_the_shape():
    shape = fold.fold(EVENTS, as_of=SHAPE["as_of"])
    svg = render.svg(shape)
    legs = sum(len(lane["legs"]) for lane in shape["lanes"])
    assert svg.startswith("<svg") and svg.endswith("</svg>") and svg.count("<rect") == legs == 73   # a bar per leg
    gantt = render.mermaid(shape)
    assert gantt.startswith("gantt") and gantt.count("section ") == 17 and "-006 :milestone" in gantt


def test_the_export_appends_each_event_once_rotates_and_rewrites_the_shape(tmp_path, monkeypatch):
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    meta = Meta(Store.memory(), None, feeds=feeds, library=tmp_path, clock=lambda: 1_800_000_100.0)
    for i in range(3):
        meta.store.event("meta", "leg.changed", at=1_800_000_000.0 + i, program="[ap:PROG01]",
                         subject=f"[ap:SOCK0{i}]", status="dispatched", line="build", leg=i + 1)
    assert export.export_program(meta, "[ap:PROG01]", now=1_800_000_100.0) == 3
    assert export.export_program(meta, "[ap:PROG01]", now=1_800_000_101.0) == 0          # once each
    folder = tmp_path / "PROG01"
    lines = (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["k"] for x in lines] == ["leg.changed"] * 3 and all(len(x) < 200 for x in lines)
    shape = json.loads((folder / "shape.json").read_text(encoding="utf-8"))
    assert shape["shape_version"] == 1 and len(shape["lanes"][0]["legs"]) == 3
    monkeypatch.setattr(export, "ROTATE_BYTES", 10)
    meta.store.event("meta", "leg.changed", at=1_800_000_010.0, program="[ap:PROG01]", subject="[ap:SOCK09]",
                     status="dispatched", line="build", leg=9)
    assert export.export_program(meta, "[ap:PROG01]", now=1_800_000_200.0) == 1
    assert sorted(p.name for p in folder.iterdir()) == ["events-2027-01.jsonl", "events.jsonl", "shape.json"]
    assert export.export_program(meta, "[ap:PROG01]", now=1_800_000_201.0) == 0          # the rotated file counts
    no_library = Meta(Store.memory(), None, feeds=feeds)
    assert export.library_root(no_library) is None                                       # a test store exports nowhere


# ---------------------------------------------------------------- U04 G3.2 · the shape reads the leg rows (§6.11)
# The fixtures are Meta's own step over the in-memory feeds the engine's tests use (test_engine_meta.build:
# MemoryRecords roots, children and sockets over a memory store): a program first seen, its legs dispatched by the
# listing, a landing the journal never announced. Journal events are written as the export test above writes them; a
# leg row no journal announced is planted through Meta's own index writer (the way the leg-row tests write an earlier
# engine's rows), because that is the state §6.0 fact 6 describes: the row says landed, the journal is silent.

T0 = 1_800_000_000.0


def _indexed(**kw):
    """The real Meta over test_engine_meta's program, indexed by its step: a Conductor's session names it, so the step
    reads its root and its children once and writes the program and leg rows the five questions and the shape read."""
    meta, feeds, clock = build(**kw)
    feeds["claude"].put(card(C1, title=f"{PROG}-001 · Demo"))
    assert meta.step(clock["now"])["errors"] == []
    return meta, feeds, clock


def _leg_event(meta, at, socket, *, status="dispatched", line="build", leg=1):
    """One ``leg.changed`` in the store's journal, as the export test writes one: the shape's only source of a leg."""
    return meta.store.event("meta", "leg.changed", at=at, program=PROG, subject=f"[ap:{socket}]", status=status,
                            line=line, leg=leg)


def _leg_row(meta, *rows):
    """Leg rows through Meta's own index writer, as the program view reads them (``index.legs``)."""
    with meta.store.write("meta") as tx:
        for row in rows:
            index.put_leg(tx, {"program": PROG, "line": "build", "leg": 1, "title": None, "status": "dispatched",
                               "dispatched_at": None, "started_at": None, "landed_at": None, "read_at": T0, **row})


def _drawn(shape):
    """Every leg the shape draws, by its socket core (the lanes' legs alone: ``unplaced`` draws none)."""
    return {leg["socket"]: leg for lane in shape["lanes"] for leg in lane["legs"]}


def _core(socket):
    """A socket's bare core: the shape draws ``SOCK01``, a program view names ``[ap:SOCK01]``."""
    return str(socket or "").upper().removeprefix("[AP:").removesuffix("]")


def test_shape_takes_leg_status_from_the_rows():
    """§6.11 and §6.12 item 4 ([ap:GNKOZO]): after the fold every shape leg whose socket core a leg row names takes
    the row's status — a landing the journal never announced reads landed, its time the row's ``landed_at``; a leg
    the journal did land keeps the journal's time over the row's; a row still open leaves ``landed`` null, never the
    time its row happens to carry. The seam: ``legs`` defaults to the index's rows, and an empty list means no rows."""
    meta, _feeds, _clock = _indexed()
    _leg_event(meta, T0 + 10, "SOCK01")
    _leg_event(meta, T0 + 20, "SOCK02")
    _leg_event(meta, T0 + 30, "SOCK03")
    _leg_event(meta, T0 + 40, "SOCK02", status="done")                     # the journal's own landing
    _leg_row(meta, {"socket": "[ap:SOCK01]", "status": "done", "dispatched_at": T0 + 10, "landed_at": T0 + 50},
             {"socket": "[ap:SOCK02]", "status": "done", "dispatched_at": T0 + 20, "landed_at": T0 + 90},
             {"socket": "[ap:SOCK03]", "status": "dispatched", "dispatched_at": T0 + 30, "landed_at": T0 + 95})
    bare = _drawn(fold.shape_of(meta, PROG, legs=[]))                      # a passed empty list: no rows
    assert (bare["SOCK01"]["status"], bare["SOCK01"]["landed"]) == ("dispatched", None)
    assert (bare["SOCK02"]["status"], bare["SOCK02"]["landed"]) == ("done", T0 + 40)
    assert (bare["SOCK03"]["status"], bare["SOCK03"]["landed"]) == ("dispatched", None)
    shape = meta.program(PROG, shape=True).shape
    drawn = _drawn(shape)
    assert (drawn["SOCK01"]["status"], drawn["SOCK01"]["landed"]) == ("done", T0 + 50)      # the row's landing
    assert (drawn["SOCK02"]["status"], drawn["SOCK02"]["landed"]) == ("done", T0 + 40)      # the journal's time
    assert (drawn["SOCK03"]["status"], drawn["SOCK03"]["landed"]) == ("dispatched", None)   # open: no time
    assert {s: (leg["status"], leg["landed"]) for s, leg in _drawn(fold.shape_of(meta, PROG)).items()} == \
        {s: (leg["status"], leg["landed"]) for s, leg in drawn.items()}                    # the same rows


def test_row_only_legs_are_unplaced_and_never_drawn():
    """§6.11 and §6.12 item 4: a leg row with no leg in the journal is listed in ``shape["unplaced"]`` exactly as
    §6.11 has it — its socket core, line and leg from the row, its status, its ``dispatched_at`` (null when the record
    gave none) and ``why`` — counted in ``shape["journal"]["unplaced"]`` and in the coverage sentence, never drawn in a
    lane, and with no time invented for it."""
    meta, _feeds, _clock = _indexed()
    _leg_event(meta, T0 + 10, "SOCK01")
    _leg_row(meta, {"socket": "[ap:SOCK01]", "status": "dispatched", "dispatched_at": T0 + 10},
             {"socket": "[ap:SOCK08]", "status": "dispatched", "dispatched_at": None, "line": "audit", "leg": 2},
             {"socket": "[ap:SOCK09]", "status": "running", "dispatched_at": T0 + 70, "line": "test", "leg": 3})
    shape = meta.program(PROG, shape=True).shape
    assert sorted(shape["unplaced"], key=lambda u: u["socket"]) == [
        {"socket": "SOCK08", "line": "audit", "leg": 2, "status": "dispatched", "dispatched": None,
         "why": "not in the journal"},
        {"socket": "SOCK09", "line": "test", "leg": 3, "status": "running", "dispatched": T0 + 70,
         "why": "not in the journal"}]
    assert set(_drawn(shape)) == {"SOCK01"}                                 # no lane bar for a row-only leg
    assert shape["journal"]["unplaced"] == 2
    assert "2 leg(s) known only from the rows are listed, not drawn" in shape["coverage"]


def test_shape_names_its_journal_start_and_store_horizon():
    """§6.11 and F11: ``shape["journal"]`` names this program's first journal event and the store's oldest event
    across every program (an older program's event makes them differ), ``legs_from`` says the legs come from the rows;
    a program with no journal events reads ``since`` null there, never the clock's time, and the coverage sentence
    names the journal's start in the record's UTC form."""
    quiet = "[ap:PROG02]"
    meta, feeds, clock = build()
    feeds["claude"].put(card(C1, title=f"{PROG}-001 · Demo"))
    feeds["claude"].put(card(C2, program=quiet, title=f"{quiet}-001 · Other"))
    feeds["records"].roots[quiet] = {"name": f"{quiet} · Another program", "note": "", "id": "root-two",
                                     "registry": [], "children": []}
    assert meta.step(T0)["errors"] == [] and meta.step(T0 + 1)["errors"] == []     # both first seen, one a pass
    assert meta.changes().events == ()                                     # the steps themselves wrote no event
    meta.store.event("meta", "leg.changed", at=T0 - 1000, program="[ap:OTHER1]", subject="[ap:SIDE01]",
                     status="dispatched", line="side", leg=1)              # another program's earlier event
    _leg_event(meta, T0 + 10, "SOCK01")
    _leg_event(meta, T0 + 20, "SOCK01", status="done")
    clock["now"] = T0 + 50_000                                             # a clock no record gave
    seen = meta.program(PROG, shape=True).shape
    assert seen["journal"] == {"since": T0 + 10, "store_since": T0 - 1000, "legs_from": "rows", "unplaced": 0}
    assert f"the store's journal since {rules._utc_text(T0 + 10)}" in seen["coverage"]
    assert "leg statuses from Program Core's leg rows" in seen["coverage"]
    assert "0 leg(s) known only from the rows are listed, not drawn" in seen["coverage"]
    assert rules._utc_text(clock["now"]) not in seen["coverage"]           # nothing comes from the clock
    silent = meta.program(quiet, shape=True).shape
    assert silent["journal"] == {"since": None, "store_since": T0 - 1000, "legs_from": "rows", "unplaced": 0}
    assert ("no journal events for this program (before unit 2, or nothing seen since): its root only"
            in silent["coverage"])
    assert "leg statuses from Program Core's leg rows" in silent["coverage"]
    assert rules._utc_text(clock["now"]) not in silent["coverage"]


def test_shape_coverage_stays_a_string():
    """Preserved (§6.11, §10 item 7): ``coverage`` stays a string beside the new ``journal`` — for a program with
    journal events and for one without — and ``shape_version`` stays 1, which is all the App reads."""
    meta, _feeds, _clock = _indexed()
    _leg_event(meta, T0 + 10, "SOCK01")
    quiet_meta, quiet_feeds, _ = build()
    quiet_feeds["claude"].put(card(C1, title=f"{PROG}-001 · Demo"))
    assert quiet_meta.step(T0)["errors"] == []
    for shape in (meta.program(PROG, shape=True).shape, quiet_meta.program(PROG, shape=True).shape):
        assert isinstance(shape["coverage"], str) and shape["coverage"]
        assert shape["shape_version"] == 1


def test_export_and_program_view_draw_the_same_shape(tmp_path):
    """§6.11: ``export.export_program``'s shape.json and the program view's shape draw from the same leg rows — the
    same status on every leg, the same row-only legs in ``unplaced`` and the same ``journal`` (``as_of`` is each
    read's own time) — so a landing the journal never announced reads landed in both, at the row's time."""
    meta, _feeds, _clock = _indexed(library=tmp_path)
    _leg_event(meta, T0 + 10, "SOCK01")
    _leg_event(meta, T0 + 20, "SOCK02")
    _leg_row(meta, {"socket": "[ap:SOCK01]", "status": "done", "dispatched_at": T0 + 10, "landed_at": T0 + 60},
             {"socket": "[ap:SOCK02]", "status": "dispatched", "dispatched_at": T0 + 20},
             {"socket": "[ap:SOCK09]", "status": "running", "dispatched_at": T0 + 30, "line": "audit", "leg": 2})
    view = meta.program(PROG, shape=True).shape
    assert export.export_program(meta, PROG, now=T0 + 100, force=True) == 2
    written = json.loads((tmp_path / "PROG01" / "shape.json").read_text(encoding="utf-8"))
    assert {s: leg["status"] for s, leg in _drawn(written).items()} == \
        {s: leg["status"] for s, leg in _drawn(view).items()}
    assert written["unplaced"] == view["unplaced"] and written["journal"] == view["journal"]
    for shape in (written, view):
        assert (_drawn(shape)["SOCK01"]["status"], _drawn(shape)["SOCK01"]["landed"]) == ("done", T0 + 60)


def test_the_reported_mismatch_closes():
    """[ap:GNKOZO] in miniature (§6.0 fact 6, §6.11): legs dispatched in the journal, one landed only by rehydration
    (``_read_socket(..., announce=False)``) and one listed landed from the program's first sight
    (``_read_children(..., announce=False)``) — no ``leg.changed`` landing for either — and the shape's open legs now
    equal the program view's ``running``, with the landed leg drawn landed and no time invented for it."""
    meta, feeds, _clock = build(children=[{"id": "sock00", "name": socket_name("SOCK00", "audit", 1, "done"),
                                           "created": T0}])
    feeds["claude"].put(card(C1, title=f"{PROG}-001 · Demo"))
    feeds["records"].sockets["[ap:SOCK00]"] = {"id": "sock00", "name": socket_name("SOCK00", "audit", 1, "done"),
                                               "note": "## Result\nDone."}
    assert meta.step(T0)["errors"] == []                    # first seen: SOCK00 indexed unnoted, no leg.changed
    feeds["records"].roots[PROG]["children"] = [
        {"id": "sock00", "name": socket_name("SOCK00", "audit", 1, "done"), "created": T0},
        {"id": "sock01", "name": socket_name("SOCK01", "build", 1), "created": T0 + 10},
        {"id": "sock02", "name": socket_name("SOCK02", "build", 2), "created": T0 + 20}]
    feeds["journal"].append({"kind": "create", "outcome": "accepted", "target": "sock01", "parent": "root-uuid"})
    assert meta.step(T0 + 30)["errors"] == []               # SOCK00 rehydrated done; two new legs announced dispatched
    feeds["records"].sockets["[ap:SOCK01]"] = {"id": "sock01", "name": socket_name("SOCK01", "build", 1),
                                               "note": "## Result\nDone."}
    assert meta.step(T0 + 40)["errors"] == []               # SOCK01 rehydrated: done, no leg.changed
    assert [e for e in meta.changes().events if e.kind == "leg.changed" and e.facts.get("status") == "done"] == []
    view = meta.program(PROG)
    shape = meta.program(PROG, shape=True).shape
    drawn = _drawn(shape)
    open_legs = {socket for socket, leg in drawn.items() if leg["status"] in ("dispatched", "running")}
    assert open_legs == {_core(r.socket) for r in view.running}        # the gap the report names, closed
    assert open_legs == {"SOCK02"}                                     # one leg still running
    assert (drawn["SOCK01"]["status"], drawn["SOCK01"]["landed"]) == ("done", None)   # landed, no time invented
    assert [u["socket"] for u in shape["unplaced"]] == ["SOCK00"] and shape["unplaced"][0]["status"] == "done"
