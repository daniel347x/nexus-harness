"""Meta's OpenCode history mark and its fill (spec [ap:VXED27] §3, §6; DECISION [ap:PDMPM4] on STOP [ap:5V1IYD] item
2): an index whose OpenCode history does not reach the beginning answers every listing of sessions (a program's members,
a socket's sessions, the overview) with ``backfill incomplete`` in its OpenCode coverage, with the floor when the record
has one, and the reader that shows them names them unread, never the count as the whole; a whole index is not marked.
The fill: the older pages drain a few a pass (the keeper's step, or ``oc.sh meta backfill`` beside it), the floor
lowering as they go to "0" at the list's end; a stopped drain keeps its floor; a gap drained in mid-history restores the
floor held before it. Through the real Meta on in-memory adapters (the reader contract's seam)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import oc_meta
from engine.meta import BACKFILL, HISTORY, Meta, coverage_entry, coverage_state, format_coverage, index, is_incomplete, is_silent, unread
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
    assert view.coverage["opencode"] == {"state": "ok", "since": None, "incomplete": True, "floor": T0 + 4}
    assert format_coverage(view.coverage["opencode"]) == since(4) + MISSING
    assert view.coverage["claude"] == {"state": "ok", "since": None}
    assert unread(view.coverage) == ("opencode",)
    text = oc_meta.show_program(view)
    assert "Members at least 6, unread: opencode ·" in text and "Members 6 ·" not in text
    # every answer that lists sessions from the index says so: a fresh read (it joins the index's members to those
    # stamped now), a socket's sessions, the overview; one session's own answer lists none and is not marked
    fresh = meta.program(P, fresh=True)
    assert len(fresh.members) == 10 and fresh.coverage["opencode"] == {
        "state": "ok", "since": None, "fresh": True, "incomplete": True, "floor": T0 + 4}
    assert format_coverage(fresh.coverage["opencode"]) == "ok: read now; " + since(4) + MISSING
    sock = meta.socket(SOCKET)
    assert len(sock.sessions) == 6 and unread(sock.coverage) == ("opencode",)
    assert "  Sessions: at least 6, unread: opencode" in oc_meta.show_socket(sock)
    assert unread(meta.overview().coverage) == ("opencode",)
    assert meta.session("ses_0009").coverage["opencode"] == {"state": "ok", "since": None}
    # the command itself, through the opener every reader uses
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    assert oc_meta.main(["program", P]) == 0
    assert "Members at least 6, unread: opencode" in capsys.readouterr().out
    # the next pass drains the four older sessions (two pages, the backfill's budget): the list's end, the mark lifts
    meta.step(T0 + 65)
    assert len(meta.program(P).members) == 10 and meta.program(P).coverage["opencode"] == {"state": "ok", "since": None}


def test_a_whole_index_is_not_marked():
    meta, _ = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)              # a cold start that reached the list's end: the beginning is recorded
    view = meta.program(P)
    assert len(view.members) == 10 and view.coverage["opencode"] == {"state": "ok", "since": None} and unread(view.coverage) == ()
    assert "Members 10 ·" in oc_meta.show_program(view)
    assert unread(meta.socket(SOCKET).coverage) == () and unread(meta.overview().coverage) == ()
    assert meta.program(P, fresh=True).coverage["opencode"] == {"state": "ok", "since": None, "fresh": True}
    meta.step(T0 + 65)              # a later pass that reached its cursor changes nothing
    assert meta.program(P).coverage["opencode"] == {"state": "ok", "since": None}


def down(*_, **__):
    raise ConnectionError("the server is down")


def test_an_index_with_no_floor_recorded_reads_incomplete():
    """The live store's case: its cold start ran before the record existed, so nothing says it reached the beginning
    (here the record is cleared through the index's own writer); and an index with no record at all."""
    meta, _ = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)
    with meta.store.write("meta") as tx:
        index.set_cursor(tx, HISTORY, None)
    view = meta.program(P)
    assert view.coverage["opencode"] == {"state": "ok", "since": None, "incomplete": True, "floor": None}
    assert format_coverage(view.coverage["opencode"]) == "backfill incomplete (no floor recorded)" + MISSING
    assert "Members at least 10, unread: opencode" in oc_meta.show_program(view)
    meta.step(T0 + 65)              # not known whole: the next pass drains the list from its top and records the end
    assert meta.program(P).coverage["opencode"] == {"state": "ok", "since": None}
    meta, feeds = meta_over([opencode(i) for i in range(10)], page_size=200)
    feeds["opencode"].page = down   # silent on the cold start: no record at all; the feed's own reading stays first
    meta.step(T0 + 60)
    reading = meta.overview().coverage["opencode"]
    assert is_silent(reading) and is_incomplete(reading) and reading["floor"] is None
    formatted = format_coverage(reading)
    assert formatted.startswith("silent since") and formatted.endswith("; backfill incomplete (no floor recorded)" + MISSING)
    del feeds["opencode"].page
    meta.step(T0 + 65)              # its first read reaches the list's end: the beginning is recorded
    assert meta.overview().coverage["opencode"] == {"state": "ok", "since": None}


def test_a_later_read_past_its_pages_moves_the_floor_and_a_rebuild_records_again():
    meta, feeds = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)
    feeds["opencode"].page_size = 2
    for i in range(20, 27):         # seven written since the cursor: one pass reads three pages of two
        feeds["opencode"].write(opencode(i))
    meta.step(T0 + 65)
    view = meta.program(P)
    assert "ses_0020" not in view.members and "ses_0021" in view.members     # the gap the cursor stepped over
    assert view.coverage["opencode"] == {"state": "ok", "since": None, "incomplete": True, "floor": T0 + 21}
    assert format_coverage(view.coverage["opencode"]) == since(21) + MISSING
    feeds["opencode"].page = down   # a silent feed keeps its own reading first; the mark follows it
    meta.step(T0 + 70)
    opencode_reading = meta.program(P).coverage["opencode"]
    assert is_silent(opencode_reading) and is_incomplete(opencode_reading) and opencode_reading["floor"] == T0 + 21
    formatted = format_coverage(opencode_reading)
    assert formatted.startswith("silent since") and formatted.endswith("; " + since(21) + MISSING)
    assert meta.session("ses_0021").state.value == "UNKNOWN"                # a silent backend decides nothing
    del feeds["opencode"].page
    feeds["opencode"].page_size = 200
    index.drop(meta.store)          # oc.sh meta rebuild: the next pass is a cold start, recorded again
    meta.step(T0 + 75)
    assert meta.program(P).coverage["opencode"] == {"state": "ok", "since": None} and len(meta.program(P).members) == 17


# ------------------------------------------------------------------ the fill ([ap:PDMPM4]'s contract, written in [ap:6013LV])

def ms(i) -> float:
    return (T0 + i) * 1000


def floor(meta):
    """HISTORY's floor as a number (0: from the beginning; None: not known)."""
    value = (index.cursors(meta.store).get(HISTORY) or {}).get("cursor")
    return None if value is None else float(value)


def drain(meta):
    value = (index.cursors(meta.store).get(BACKFILL) or {}).get("cursor")
    return json.loads(value) if value else None


def ids(meta) -> set:
    return {r["id"] for r in index.sessions(meta.store)}


def test_a_multi_page_history_drains_to_the_beginning_and_a_stopped_drain_keeps_its_floor():
    """Through the real Meta on Store.memory() ([ap:RVDI86]): the pages a cold start left drain OPENCODE_BACKFILL_PAGES a
    pass as history, never announced; HISTORY's floor lowers to the oldest session read as it goes, and a short answer
    still says incomplete; a drain stopped (the server down, then the keeper restarted) keeps its floor and resumes from
    its token; the list's end records "0"."""
    meta, feeds = meta_over([opencode(i) for i in range(30)], page_size=2)    # 15 pages: three on the cold start
    meta.step(T0 + 60)
    assert len(ids(meta)) == 6 and floor(meta) == ms(24) and drain(meta) == {"token": 6, "stop": None, "below": None}
    meta.step(T0 + 65)                          # two older pages a pass: four more, the floor lowering as it goes
    assert len(ids(meta)) == 10 and floor(meta) == ms(20) and drain(meta)["token"] == 10
    view = meta.program(P)
    assert view.coverage["opencode"] == {"state": "ok", "since": None, "incomplete": True, "floor": T0 + 20}
    assert format_coverage(view.coverage["opencode"]) == since(20) + MISSING
    assert "Members at least 10, unread: opencode" in oc_meta.show_program(view)
    feeds["opencode"].page = down               # the server goes away mid-drain: nothing read, the floor stays
    meta.step(T0 + 70)
    assert floor(meta) == ms(20) and drain(meta)["token"] == 10 and len(ids(meta)) == 10
    assert is_silent(meta.program(P).coverage["opencode"]) and is_incomplete(meta.program(P).coverage["opencode"])
    assert format_coverage(meta.program(P).coverage["opencode"]).endswith("; " + since(20) + MISSING)
    del feeds["opencode"].page
    meta = Meta(meta.store, None, feeds=feeds, clock=lambda: T0 + 60)    # the keeper restarts: resumes from its token
    feeds["opencode"].write(opencode(72))       # written meanwhile: the newest-first cursor's, and news
    meta.step(T0 + 75)
    assert {"ses_0072", "ses_0019", "ses_0017"} <= ids(meta) and floor(meta) == ms(17)
    for n in range(5):
        meta.step(T0 + 80 + 5 * n)
    assert floor(meta) == 0 and drain(meta) is None and len(ids(meta)) == 31    # drained: the beginning, every one
    assert {r["program"] for r in index.sessions(meta.store)} == {P}
    view = meta.program(P)
    assert len(view.members) == 31 and view.coverage["opencode"] == {"state": "ok", "since": None} and "Members 31 ·" in oc_meta.show_program(view)
    assert [e.session for e in meta.changes().events if e.kind == "seat.started"] == ["ses_0072"]   # history: no news
    assert set(meta.session("ses_0072").coverage) == {"claude", "opencode", "antigravity", "workflowy"}   # no record
    # is a source: the four feeds only (Neon Piece 1 added antigravity, not offered on a Meta without its adapter)


def test_a_gap_drained_in_mid_history_restores_the_floor_held_before_it():
    """A read past its pages opens a gap in mid-history; drained down to the cursor that read began from, HISTORY is the
    floor held before the gap: the beginning when the index was whole, and never the beginning otherwise (an index not
    known whole then drains from the list's top and records "0" only at its end)."""
    meta, feeds = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)
    assert floor(meta) == 0
    feeds["opencode"].page_size = 2
    for i in range(20, 27):                     # seven written since the cursor: one pass reads three pages of two
        feeds["opencode"].write(opencode(i))
    meta.step(T0 + 65)
    assert floor(meta) == ms(21) and "ses_0020" not in ids(meta)
    assert drain(meta) == {"token": 6, "stop": ms(9), "below": "0"}
    meta.step(T0 + 70)                          # the gap's one session, then its end: the floor held before the gap
    assert "ses_0020" in ids(meta) and floor(meta) == 0 and drain(meta) is None
    assert meta.program(P).coverage["opencode"] == {"state": "ok", "since": None}
    # the same gap on an index whole only since ses_0005: that floor holds again, never the beginning
    meta, feeds = meta_over([opencode(i) for i in range(10)], page_size=200)
    meta.step(T0 + 60)
    with meta.store.write("meta") as tx:
        index.set_cursor(tx, HISTORY, str(ms(5)))
    feeds["opencode"].page_size = 2
    for i in range(20, 27):
        feeds["opencode"].write(opencode(i))
    meta.step(T0 + 65)
    assert floor(meta) == ms(21) and drain(meta)["below"] == str(ms(5))
    meta.step(T0 + 70)
    assert "ses_0020" in ids(meta) and floor(meta) == ms(5) and drain(meta) is None
    assert meta.program(P).coverage["opencode"] == {"state": "ok", "since": None, "incomplete": True, "floor": T0 + 5}
    assert format_coverage(meta.program(P).coverage["opencode"]) == since(5) + MISSING
    for n in range(5):                          # not known whole: drained from the list's top, "0" at its end
        meta.step(T0 + 75 + 5 * n)
    assert floor(meta) == 0 and meta.program(P).coverage["opencode"] == {"state": "ok", "since": None}


def test_unread_decides_from_typed_coverage_fields_not_prose():
    """Typed coverage: reworded why text never flips silent/incomplete detection, and prose containing 'silent' or
    'backfill incomplete' on an ok entry does not make unread flag it."""
    cov = {
        "claude": coverage_entry("silent", why="completely different wording"),
        "opencode": coverage_entry("ok", why="mentions silent and backfill incomplete in prose"),
    }
    assert unread(cov) == ("claude",)
    cov2 = {
        "claude": coverage_entry("ok"),
        "opencode": coverage_entry("ok", why="custom text", incomplete=True, floor=T0),
    }
    assert unread(cov2) == ("opencode",)


def test_oc_sh_meta_backfill_fills_the_live_stores_history_beside_the_keeper(monkeypatch, capsys):
    """The live store's case: its cold start ran before the record existed (the cursor set, the older pages never read,
    no record and no drain). oc.sh meta backfill drains it now, beside the running keeper: only the sessions the index
    lacks and the history's two records are written (nothing announced, no program touched, no other cursor moved), a
    session written since the keeper's cursor is left to the keeper's next pass, a row written meanwhile is never
    replaced, and a dry run writes nothing."""
    meta, feeds = meta_over([opencode(i) for i in range(30)], page_size=2)
    meta.step(T0 + 60)                          # a cold start of three pages
    with meta.store.write("meta") as tx:        # as on the live store: no record and no drain
        index.set_cursor(tx, HISTORY, None)
        index.set_cursor(tx, BACKFILL, None)
    feeds["opencode"].write(opencode(70))       # written since the keeper's cursor: the keeper's, and news
    # its own two rows, the session rows' version sequence every session write advances (§2.6 of [ap:E7O4O0]), the
    # listing witnesses every session and program write advances (P0 #3: the App gates its drains on them) and W4-E's
    # materialized-summaries cursor
    own = (HISTORY, BACKFILL, index.VERSION, index.LISTING_PROGRAMS, index.LISTING_SESSIONS,
           index.PROGRAM_SUMMARIES_CURSOR)
    before = {k: v for k, v in index.cursors(meta.store).items() if k not in own}
    events, programs = len(meta.changes().events), index.programs(meta.store)
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    assert oc_meta.main(["backfill", "--dry-run"]) == 0
    assert ("Would index 24 OpenCode session(s) in 1 pass(es): history whole from the beginning"
            in capsys.readouterr().out)
    assert len(ids(meta)) == 6 and floor(meta) is None                   # a dry run writes nothing
    assert oc_meta.main(["backfill"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("pass 1: read 4, indexed 0 · history whole since ")
    assert "Indexed 24 OpenCode session(s) in 8 pass(es): history whole from the beginning" in out
    assert floor(meta) == 0 and drain(meta) is None and len(ids(meta)) == 30 and "ses_0070" not in ids(meta)
    assert len(meta.changes().events) == events and index.programs(meta.store) == programs
    assert {k: v for k, v in index.cursors(meta.store).items() if k not in own} == before
    meta.step(T0 + 75)                          # the keeper's next pass: the new session, announced
    assert "ses_0070" in ids(meta)
    assert [e.session for e in meta.changes().events if e.kind == "seat.started"] == ["ses_0070"]
    row = index.session(meta.store, "ses_0003")     # the backfill's writer never replaces a row the index holds
    with meta.store.write("meta") as tx:
        assert index.put_sessions(tx, [{**row, "title": "stale"}], replace=False) == 0
    assert index.session(meta.store, "ses_0003")["title"] == row["title"]


def test_typed_coverage_drives_silent_checks_and_five_shared_contract_cases():
    """One typed coverage reader across views, unread, and oc_meta._silent — covering all five shared contract cases
    with KAGHVA [ap:XX1K83]:
      1. A Claude-only decision is not held by an Antigravity-only outage.
      2. An Antigravity-dependent decision stays unknown when that feed is silent (or not_offered).
      3. Listing coverage includes Antigravity.
      4. not_offered stays non-blocking (never silent or incomplete).
      5. A whole-host outage keeps its behaviour.
    """
    from engine.meta import views

    # Prose wording inside why never flips typed state decisions.
    view = views.ProgramView(
        handle="[ap:TEST01]", name="Test", kind="full", promoted=None, status="running",
        launched_by=None, conductor=None,
        coverage={
            "workflowy": coverage_entry("silent", why="friendly custom wording"),
            "claude": coverage_entry("ok", why="silent: ignored"),
        },
    )
    assert views.source_silent(view, "workflowy") is True
    assert views.source_silent(view, "claude") is False
    assert views.any_silent(view) is True
    assert oc_meta._silent(view) is True

    healthy = views.ProgramView(
        handle="[ap:TEST01]", name="Test", kind="full", promoted=None, status="running",
        launched_by=None, conductor=None,
        coverage={"workflowy": coverage_entry("ok", why="silent wording")},
    )
    assert views.any_silent(healthy) is False and oc_meta._silent(healthy) is False

    # Shared coverage fixture shapes.
    ok = coverage_entry("ok")
    agy_silent = coverage_entry("silent", since=T0, why="SeatError: antigravity feed down")
    claude_silent = coverage_entry("silent", since=T0, why="SeatError: claude host down")
    agy_not_offered = coverage_entry("not_offered", why="host predates antigravity_feed")

    # 1. Claude-only session view is not held by an Antigravity-only outage.
    cc_view = views.SessionView(
        "cc-11111111-2222-4333-8444-555555555555", "claude", "PROGRAM", None, P, None, None, None, None, None,
        views.Reading("idle", T0), T0, None, None, (),
        {"claude": ok, "opencode": ok, "antigravity": agy_silent, "workflowy": ok},
    )
    assert views.any_silent(cc_view) is False and oc_meta._silent(cc_view, cc_view.backend) is False

    # 2. Antigravity-dependent session view stays unknown/silent when antigravity is silent or not_offered.
    agy_view_silent = views.SessionView(
        "agy-11111111-2222-4333-8444-555555555555", "antigravity", "PROGRAM", None, P, None, None, None, None, None,
        views.Reading("UNKNOWN", T0), T0, None, None, (),
        {"claude": ok, "opencode": ok, "antigravity": agy_silent, "workflowy": ok},
    )
    agy_view_not_offered = views.SessionView(
        "agy-11111111-2222-4333-8444-555555555555", "antigravity", "PROGRAM", None, P, None, None, None, None, None,
        views.Reading("UNKNOWN", T0), T0, None, None, (),
        {"claude": ok, "opencode": ok, "antigravity": agy_not_offered, "workflowy": ok},
    )
    assert views.any_silent(agy_view_silent) is True and oc_meta._silent(agy_view_silent, "antigravity") is True
    assert views.any_silent(agy_view_not_offered) is True and oc_meta._silent(agy_view_not_offered, "antigravity") is True

    # 3. Listing coverage (views.unread) includes Antigravity when silent.
    assert unread({"claude": ok, "opencode": ok, "antigravity": agy_silent, "workflowy": ok}) == ("antigravity",)

    # 4. not_offered stays non-blocking (never silent, never incomplete, never flags non-agy answers).
    assert views.is_not_offered(agy_not_offered) is True
    assert views.is_silent(agy_not_offered) is False
    assert views.is_incomplete(agy_not_offered) is False
    assert unread({"claude": ok, "opencode": ok, "antigravity": agy_not_offered, "workflowy": ok}) == ()
    assert views.any_silent({"claude": ok, "opencode": ok, "antigravity": agy_not_offered, "workflowy": ok}) is False
    assert views.format_coverage(agy_not_offered) == "not offered: host predates antigravity_feed"

    # 5. Whole-host outage (claude + antigravity both silent) keeps its behaviour everywhere.
    whole_host = {"claude": claude_silent, "opencode": ok, "antigravity": agy_silent, "workflowy": ok}
    assert unread(whole_host) == ("claude", "antigravity")
    assert views.any_silent(whole_host) is True
    assert views.any_silent(whole_host, backend="claude") is True
    assert views.any_silent(whole_host, backend="antigravity") is True
