"""Meta's OpenCode history mark (spec [ap:VXED27] §3, §6; DECISION [ap:PDMPM4] on STOP [ap:5V1IYD] item 2): an index
whose OpenCode history does not reach the beginning answers every listing of sessions (a program's members, a socket's
sessions, the overview) with ``backfill incomplete`` in its OpenCode coverage, with the floor when the record has one,
and the reader that shows them names them unread, never the count as the whole; a whole index is not marked. Through
the real Meta on in-memory adapters (the reader contract's seam); nothing here fills the history."""
from __future__ import annotations

from datetime import datetime, timezone

import oc_meta
from engine.meta import HISTORY, Meta, index, unread
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import Store

T0 = 1_800_000_000.0
P = "[ap:PROG01]"
SOCKET = "[ap:SOCK01]"
NOTE = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n```\n"
MISSING = ": older sessions may be missing"


def opencode(i):
    """The server's session ``i``: stamped with the program and its socket, last updated ``i`` seconds after T0."""
    ms = (T0 + i) * 1000
    return {"id": f"ses_{i:04d}", "title": f"seat {i}", "metadata": {"program": P, "socket": SOCKET},
            "time": {"created": ms, "updated": ms}}


def meta_over(sessions, *, page_size):
    """The real Meta over an OpenCode server holding ``sessions`` (listed ``page_size`` a page, newest updated first),
    one program root with one socket, and an empty Claude host and journal."""
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(sessions, page_size=page_size),
             "journal": MemoryJournal(), "records": MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} ⚡ QUICK · Demo #prog", "note": NOTE, "id": "root-uuid", "registry": [],
                                 "children": [{"id": "sock-uuid", "created": T0, "name": f"{SOCKET} ⚖️ DISPATCHED · "
                                               "RESULT · Demo · build · Leg 1 #prog-result"}]}
    return Meta(Store.memory(), None, feeds=feeds, clock=lambda: T0 + 60), feeds


def since(i) -> str:
    return "backfill incomplete since " + datetime.fromtimestamp(T0 + i, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def test_a_short_index_marks_every_listing_and_the_reader_names_it_unread(monkeypatch, capsys):
    meta, _ = meta_over([opencode(i) for i in range(10)], page_size=2)
    meta.step(T0 + 60)              # a cold start reads three pages of two: the six newest, never the four older
    view = meta.program(P)
    assert sorted(view.members) == [f"ses_{i:04d}" for i in range(4, 10)]      # short: the server holds ten
    assert view.coverage["opencode"] == since(4) + MISSING and view.coverage["claude"] == "ok"
    assert unread(view.coverage) == ("opencode",)
    text = oc_meta.show_program(view)
    assert "Members at least 6, unread: opencode ·" in text and "Members 6 ·" not in text
    # every answer that lists sessions from the index says so: a fresh read (it joins the index's members to those
    # stamped now), a socket's sessions, the overview; one session's own answer lists none and is not marked
    fresh = meta.program(P, fresh=True)
    assert len(fresh.members) == 10 and fresh.coverage["opencode"] == "ok: read now; " + since(4) + MISSING
    sock = meta.socket(SOCKET)
    assert len(sock.sessions) == 6 and unread(sock.coverage) == ("opencode",)
    assert "  Sessions: at least 6, unread: opencode" in oc_meta.show_socket(sock)
    assert unread(meta.overview().coverage) == ("opencode",)
    assert meta.session("ses_0009").coverage["opencode"] == "ok"
    # the command itself, through the opener every reader uses
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    assert oc_meta.main(["program", P]) == 0
    assert "Members at least 6, unread: opencode" in capsys.readouterr().out
    # nothing fills the history: later passes leave the four older sessions unindexed and the mark standing
    meta.step(T0 + 65)
    meta.step(T0 + 70)
    assert len(meta.program(P).members) == 6 and meta.program(P).coverage["opencode"] == since(4) + MISSING


def test_a_whole_index_is_not_marked():
    meta, _ = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)              # a cold start that reached the list's end: the beginning is recorded
    view = meta.program(P)
    assert len(view.members) == 10 and view.coverage["opencode"] == "ok" and unread(view.coverage) == ()
    assert "Members 10 ·" in oc_meta.show_program(view)
    assert unread(meta.socket(SOCKET).coverage) == () and unread(meta.overview().coverage) == ()
    assert meta.program(P, fresh=True).coverage["opencode"] == "ok: read now"
    meta.step(T0 + 65)              # a later pass that reached its cursor changes nothing
    assert meta.program(P).coverage["opencode"] == "ok"


def down(*_, **__):
    raise ConnectionError("the server is down")


def test_an_index_with_no_floor_recorded_reads_incomplete():
    """The live store's case: its cold start ran before the record existed, so nothing says it reached the beginning
    (here the record is cleared through the index's own writer); and an index with no record at all."""
    meta, _ = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)
    with meta.store.write("meta") as tx:
        index.set_cursor(tx, HISTORY, None)
    meta.step(T0 + 65)              # a pass that reached its cursor records nothing: still not known whole
    view = meta.program(P)
    assert view.coverage["opencode"] == "backfill incomplete (no floor recorded)" + MISSING
    assert "Members at least 10, unread: opencode" in oc_meta.show_program(view)
    meta, feeds = meta_over([opencode(i) for i in range(10)], page_size=200)
    feeds["opencode"].page = down   # silent on the cold start: no record at all; the feed's own reading stays first
    meta.step(T0 + 60)
    reading = meta.overview().coverage["opencode"]
    assert reading.startswith("silent since") and reading.endswith("; backfill incomplete (no floor recorded)" + MISSING)
    del feeds["opencode"].page
    meta.step(T0 + 65)              # its first read reaches the list's end: the beginning is recorded
    assert meta.overview().coverage["opencode"] == "ok"


def test_a_later_read_past_its_pages_moves_the_floor_and_a_rebuild_records_again():
    meta, feeds = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)
    feeds["opencode"].page_size = 2
    for i in range(20, 27):         # seven written since the cursor: one pass reads three pages of two
        feeds["opencode"].write(opencode(i))
    meta.step(T0 + 65)
    view = meta.program(P)
    assert "ses_0020" not in view.members and "ses_0021" in view.members     # the gap the cursor stepped over
    assert view.coverage["opencode"] == since(21) + MISSING
    feeds["opencode"].page = down   # a silent feed keeps its own reading first; the mark follows it
    meta.step(T0 + 70)
    opencode_reading = meta.program(P).coverage["opencode"]
    assert opencode_reading.startswith("silent since") and opencode_reading.endswith("; " + since(21) + MISSING)
    assert meta.session("ses_0021").state.value == "UNKNOWN"                # a silent backend decides nothing
    del feeds["opencode"].page
    feeds["opencode"].page_size = 200
    index.drop(meta.store)          # oc.sh meta rebuild: the next pass is a cold start, recorded again
    meta.step(T0 + 75)
    assert meta.program(P).coverage["opencode"] == "ok" and len(meta.program(P).members) == 17
