"""W1-F2 cards-perf: one seal-index batch read per program listing, never one per program (the GIL-storm regression)."""
from __future__ import annotations

import re

from engine.meta import Meta, index
from engine.meta.feeds import MemoryRecords
from engine.store import Store
from fixtures.w1_fixtures import T0, make_card1, make_meta_store


def _core(handle):
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else str(handle or "")


def _line(core, at=T0, *, outcome="completed"):
    return {"core": core, "sealed_at": at * 1000, "seal": "[ap:SEAL01]", "by": "oc_seal", "at": at * 1000,
            "outcome": outcome}


class BatchRecords:
    """The production WorkflowyRecords shape for a listing: a callable ``seals()`` batch beside ``seal(handle)``."""

    def __init__(self, entries=None):
        self.seal_entries = dict(entries or {})
        self.batch_calls = 0
        self.single_calls = 0

    def seal(self, handle):
        self.single_calls += 1
        found = self.seal_entries.get(_core(handle))
        return dict(found) if found is not None else None

    def seals(self):
        self.batch_calls += 1
        return {core: dict(entry) for core, entry in self.seal_entries.items()}


class SingleRecords:
    """A records port without a batch method: the fallback Meta.programs must keep for test doubles."""

    def __init__(self, entries=None):
        self.seal_entries = dict(entries or {})
        self.single_calls = 0

    def seal(self, handle):
        self.single_calls += 1
        found = self.seal_entries.get(_core(handle))
        return dict(found) if found is not None else None


def _programs(count):
    return [{"handle": f"[ap:P{n:05d}]", "core": f"P{n:05d}", "name": f"Program {n}", "kind": "quick",
             "status": "running", "records": {}} for n in range(count)]


def test_meta_programs_reads_the_seal_ledger_once_for_the_whole_listing():
    """One ``seals()`` batch serves all 750 program views; ``seal(handle)`` is never called per program."""
    store = Store.memory()
    index.ensure(store)
    with store.write("meta") as tx:
        for row in _programs(750):
            index.put_program(tx, {**row, "updated_at": T0, "version": 0})
    records = BatchRecords({"P00007": _line("P00007")})
    views = Meta(store, feeds={"records": records}, clock=lambda: T0).programs()
    assert len(views) == 750
    assert records.batch_calls == 1 and records.single_calls == 0
    assert next(v for v in views if v.handle == "[ap:P00007]").lifecycle["sealed"] == "completed"


def test_meta_programs_batch_seals_keeps_each_view_identical_to_the_per_row_fallback():
    """The batch path and the per-row fallback project the same lifecycle, status and activity for every program."""
    session = make_card1("cc-00000000-0000-4000-8000-0000000000c1", phase="done", program="[ap:P00001]")
    programs = [{"handle": "[ap:P00001]", "core": "P00001", "name": "Sealed full", "kind": "full",
                 "status": "sealed", "records": {"seal": "[ap:SEAL01]"}},
                {"handle": "[ap:P00002]", "core": "P00002", "name": "Open quick", "kind": "quick",
                 "status": "running", "records": {}}]
    store = make_meta_store(sessions=[session], programs=programs,
                            tenures=[{"program": "[ap:P00001]", "number": 1, "session": session["id"]}])
    entries = {"P00001": _line("P00001"), "P00002": {**_line("P00002"), "state": "reopened"}}
    batched = Meta(store, feeds={"records": BatchRecords(entries)}, clock=lambda: T0).programs()
    fallback_records = SingleRecords(entries)
    fallback = Meta(store, feeds={"records": fallback_records}, clock=lambda: T0).programs()
    assert fallback_records.single_calls == len(fallback)
    assert [(v.handle, v.status, v.lifecycle, v.turn_live, v.quiet_since, v.pause) for v in batched] == \
           [(v.handle, v.status, v.lifecycle, v.turn_live, v.quiet_since, v.pause) for v in fallback]


def test_meta_overview_also_reads_seals_once():
    store = Store.memory()
    index.ensure(store)
    with store.write("meta") as tx:
        for row in _programs(40):
            index.put_program(tx, {**row, "updated_at": T0, "version": 0})
    records = BatchRecords()
    overview = Meta(store, feeds={"records": records}, clock=lambda: T0).overview()
    assert len(overview.programs) == 40
    assert records.batch_calls == 1 and records.single_calls == 0


def test_grouped_index_reads_match_their_per_program_queries():
    """The listing's three grouped reads answer exactly what legs()/sessions(program=)/tenures() answer per program."""
    store = make_meta_store(
        sessions=[make_card1("cc-00000000-0000-4000-8000-0000000000a1", program="[ap:P00001]"),
                  make_card1("cc-00000000-0000-4000-8000-0000000000b1", program="[ap:P00002]")],
        programs=_programs(3),
        tenures=[{"program": "[ap:P00002]", "number": 1, "session": "cc-00000000-0000-4000-8000-0000000000b1"}])
    with store.write("meta") as tx:
        for socket, program, at in (("[ap:SOCK01]", "[ap:P00001]", T0 + 30), ("[ap:SOCK02]", "[ap:P00001]", T0 + 10),
                                    ("[ap:SOCK03]", "[ap:P00002]", T0 + 20)):
            index.put_leg(tx, {"socket": socket, "program": program, "status": "landed", "dispatched_at": at})
    legs_by = index.legs_by_program(store)
    sessions_by = index.sessions_by_program(store)
    tenures_by = index.tenures_by_program(store)
    subset = ("id", "backend", "program", "socket", "parent", "kind", "role", "place", "line", "leg",
              "title", "created", "recency", "phase", "phase_at", "archived", "busy", "facts", "updated_at",
              "state", "state_at", "state_source", "closed_at", "ended_at", "end_reason", "last_input")
    for program in ("[ap:P00001]", "[ap:P00002]", "[ap:P00003]"):
        assert legs_by.get(program, []) == index.legs(store, program)
        full = index.sessions(store, program=program)
        assert sessions_by.get(program, []) == [{key: row[key] for key in subset} for row in full]
        assert tenures_by.get(program, []) == index.tenures(store, program)
