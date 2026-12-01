"""Meta's feeds (spec [ap:VXED27] §6, §25 M0): each cursor; a changed Catalog store resyncs; OpenCode paging stops at
the cursor; the write journal across a month's file boundary; every input between two passes read, and the doubt rule
when one cannot be."""
from __future__ import annotations

import json

from engine.meta import Meta
from engine.meta.feeds import (LibraryJournal, MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords,
                               read_claude, read_journal, read_opencode)
from engine.store import Store

T0 = 1_800_000_000.0
P = "[ap:PROG01]"
C1 = "cc-11111111-0000-0000-0000-000000000001"


def card(sid, n=0, **kw):
    return {"id": sid, "title": f"{P}-001 · Demo" if sid == C1 else f"seat {n}", "program": P, "created": T0 + n,
            "busy": False, "labels": {}, "role": "seat", **kw}


def test_the_claude_cursor_pages_while_more_and_a_changed_store_resyncs_from_zero():
    port = MemoryClaude([card(f"cc-{i:08x}-0000-0000-0000-000000000000", i) for i in range(5)])
    first = read_claude(port, None, limit=2)
    assert len(first.items) == 5 and first.cursor == {"v": 5, "store": "store-1"} and first.complete
    assert read_claude(port, first.cursor, limit=2).items == []          # nothing changed since
    port.put(card("cc-00000001-0000-0000-0000-000000000000", 1, busy=True))
    again = read_claude(port, first.cursor, limit=2)
    assert [c["id"] for c in again.items] == ["cc-00000001-0000-0000-0000-000000000000"] and not again.reset
    capped = read_claude(port, None, limit=2, pages=2)                   # a cold start catches up over passes
    assert len(capped.items) == 4 and not capped.complete and capped.cursor["v"] == 5
    port.store = "store-2"                                               # the Catalog was rebuilt
    reset = read_claude(port, again.cursor, limit=2)
    assert reset.reset and len(reset.items) == 5 and reset.cursor["store"] == "store-2"


def test_opencode_paging_stops_at_the_cursor_and_reads_the_active_set_once():
    port = MemoryOpenCode([{"id": f"ses_{i:03d}", "time": {"created": i, "updated": 1000 + i}} for i in range(450)],
                          page_size=100)
    cold = read_opencode(port, None, pages=10)
    assert len(cold.items) == 450 and cold.cursor == 1449 and port.pages_read == 5
    port.write({"id": "ses_new", "time": {"created": 2000, "updated": 2000}})
    port.busy.add("ses_new")
    port.pages_read = 0
    warm = read_opencode(port, cold.cursor)
    assert [s["id"] for s in warm.items] == ["ses_new", "ses_449"] and port.pages_read == 1   # stops at the cursor
    assert warm.cursor == 2000 and warm.extra["active"] == {"ses_new"}


def test_the_write_journal_crosses_a_month_file_boundary(tmp_path):
    (tmp_path / "activity-2026-11.jsonl").write_text(json.dumps({"t": "a", "kind": "edit", "target": "x"}) + "\n",
                                                     encoding="utf-8")
    port = LibraryJournal(tmp_path)
    cold = read_journal(port, None)                                     # a cold start begins at the journal's end
    assert cold.items == [] and cold.cursor.startswith("activity-2026-11.jsonl:")
    with open(tmp_path / "activity-2026-11.jsonl", "a", encoding="utf-8") as out:
        out.write(json.dumps({"t": "b", "kind": "create", "parent": "y"}) + "\n")
        out.write('{"t": "half a line')                                 # never read until it is whole
    (tmp_path / "activity-2026-12.jsonl").write_text(json.dumps({"t": "c", "kind": "edit", "target": "z"}) + "\n",
                                                     encoding="utf-8")
    later = read_journal(port, cold.cursor)
    assert [e["t"] for e in later.items] == ["b", "c"] and later.cursor.startswith("activity-2026-12.jsonl:")
    assert read_journal(port, later.cursor).items == []


def test_the_production_card_reader_reads_the_librarys_local_file_and_never_workflowy():
    """R7: the 📇 card is read through program_cards (the one reader, conftest's private Library), never Workflowy."""
    from program_cards import ProgramCards

    from engine.meta.feeds import WorkflowyRecords
    from engine.meta.rules import card_records
    records = WorkflowyRecords()
    assert records.card(P) is None                                       # no card yet
    folder = ProgramCards().folder
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "PROG01.json").write_text(json.dumps({"core": "PROG01", "result": {"state": "done", "at": T0, "text":
                                        "Done.  For the human → [ap:HUMAN1]"}, "owed": {"items": ["x"]},
                                        "resumed_at": None}), encoding="utf-8")
    records._run = None                                                   # no Workflowy client is ever asked
    assert card_records(records.card(P)) == {"state": "done", "at": T0, "text": "Done. For the human → [ap:HUMAN1]",
                                             "owed": ["x"], "resumed_at": None}


def world():
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} Demo #prog", "note": "", "id": "root",
                                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}
    return Meta(Store.memory(), None, feeds=feeds), feeds


def stamp(kind, sender_kind):
    return {"v": 1, "kind": kind, "sender": "x", "sender_kind": sender_kind}


def test_every_input_between_two_passes_is_read_with_its_cause():
    meta, f = world()
    sid = "ses_worker"
    session = {"id": sid, "title": "w", "time": {"created": T0 * 1000, "updated": T0 * 1000},
               "metadata": {"program": P}}
    f["opencode"].write(session)
    f["opencode"].messages[sid] = [{"id": "m1", "time": {"created": (T0 - 1) * 1000},
                                    "metadata": {"stamp": stamp("launch", "conductor")}}]
    meta.step(T0)
    f["opencode"].messages[sid] += [{"id": "m2", "time": {"created": (T0 + 1) * 1000},
                                     "metadata": {"stamp": stamp("question", "worker")}},
                                    {"id": "m3", "time": {"created": (T0 + 2) * 1000},
                                     "metadata": {"stamp": stamp("steer", "manager")}}]
    f["opencode"].write({**session, "time": {"created": T0 * 1000, "updated": (T0 + 4) * 1000}})
    meta.step(T0 + 5)
    steers = [(e.facts["input"], e.facts["cause"]) for e in meta.changes().events if e.kind == "steer.arrived"]
    assert steers == [("m2", "ask"), ("m3", "manager")]                 # both, in order, each with its cause
    f["opencode"].messages[sid].append({"id": "m4", "time": {"created": (T0 + 6) * 1000},
                                        "metadata": {"stamp": stamp("relay", "inbox")}})
    f["opencode"].write({**session, "time": {"created": T0 * 1000, "updated": (T0 + 7) * 1000}})
    meta.step(T0 + 10)
    assert [e.facts["input"] for e in meta.changes().events if e.kind == "steer.arrived"][-1:] == ["m4"]


def test_an_input_that_cannot_be_read_one_by_one_is_recorded_in_doubt():
    meta, f = world()
    f["claude"].put(card(C1, last_input_uuid="u1", busy=True))
    meta.step(T0)
    f["claude"].unreadable.add(C1)                                       # the host cannot list the inputs between
    f["claude"].take_input(C1, "u2", stamp("steer", "manager"))
    f["claude"].take_input(C1, "u3", stamp("follow-up", "conductor"), busy=True)
    meta.step(T0 + 5)
    steers = [(e.facts["input"], e.facts["cause"], bool(e.facts.get("doubt"))) for e in meta.changes().events
              if e.kind == "steer.arrived"]
    assert steers == [(None, "unknown", True), ("u3", "resume", False)]   # the unread earlier one rings in doubt
