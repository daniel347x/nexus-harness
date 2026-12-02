"""A program's shape (spec [ap:VXED27] §8, §25 M0): the host redesign's sample (``fixtures/meta/``) folds to its
``.shape.json`` in any order; the journal's own kinds fold through the same step; the two renderers draw it; the
Library export appends each event once, rotates past 1 MB and rewrites the shape."""
from __future__ import annotations

import json
from pathlib import Path
import random

from engine.meta import Meta, export, fold, render
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store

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
