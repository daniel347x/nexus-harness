"""W6 of WorkOrder [ap:RZ9HAO] ([ap:67KUB1]/F6): the live index listed two landed legs of [ap:KAGHVA], [ap:5V1IYD]
and [ap:NQMFIO], as dispatched. Its rows were written by an earlier engine before Meta's listing named a socket's node
(a3b584f2: node NULL on every row), so no write was ever matched to them and their notes were never read again; and a
rebuild alone would index [ap:5V1IYD] dispatched again, because its title's last word (STOP) is no status and the
listing is read by titles only.

Through the real Meta on an isolated store holding those rows as that engine left them (Meta's index at schema 2, no
``noted`` column), with their current titles and Results supplied through the records adapter (the in-memory one, and
once the production ``WorkflowyRecords`` over a daemon double in a real keeper pass): the supported upgrade (the step's
``_rehydrate``, a few a pass, never announced), the existing rebuild (``oc.sh meta rebuild``: ``index.drop``, then a
cold start), the fresh read, and their bounds. No record is written anywhere: the records adapters have no write."""
from __future__ import annotations

import asyncio
import json

from engine.meta import (FRESH_NOTES, LEG_NOTES_PER_PASS, UNNOTED, Meta, _claude_row, coverage_state, format_coverage,
                         index)
from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import FILE_NAME, Store
from test_engine_meta import card
from workflowy_invocation import PassDeadline, pass_deadline

T0 = 1_800_000_000.0
DAY = 86_400.0
PROG = "[ap:KAGHVA]"
ROOT = "6b3a0e58-0000-4000-8000-00000000c0de"
COND = "ses_dca28f222ffep1ur4BlAFJr403"                     # the program's newest registry row (session 8)
WORKER = "cc-6e38ed05-df28-46ca-a9d2-52c6ef113a82"           # the worker of a leg that is running now
STOP, DONE, LIVE = "[ap:5V1IYD]", "[ap:NQMFIO]", "[ap:S1TQV0]"
NODES = {STOP: "7c6b990c-b95a-4615-afb5-dcf0fedbdb64", DONE: "3d2bedc3-aa16-43d1-a377-e6c84cc76689",
         LIVE: "51a7c0de-0000-4000-8000-000000000006"}
TITLES = {   # their titles now, as the records hold them
    STOP: f"{STOP} ⚖️ RESULT · One engine · unit 2 · M1a · Leg 8 · contract [ap:VXED27] · c8391279 · STOP #prog-result",
    DONE: f"{DONE} ⚖️ RESULT · One engine · unit 2 · TE · Leg 1 · contract [ap:VXED27] · 8b8274d4 · done #prog-result",
    LIVE: f"{LIVE} ⚡ QUICK · IMPLEMENTER · repair W6 the stale index · quick-opus55-max #prog-result"}
THEN = {     # the titles the earlier engine indexed them under, at dispatch: no status word, so dispatched
    STOP: "⚖️ DISPATCHED · One engine · unit 2 · M1a · Leg 8 · contract [ap:VXED27]",
    DONE: "⚖️ DISPATCHED · One engine · unit 2 · TE · Leg 1 · contract [ap:VXED27]",
    LIVE: "⚡ QUICK · IMPLEMENTER · repair W6 the stale index · quick-opus55-max"}
ROOT_NOTE = "```yaml\npolicy:\n  profile: minimal\n```\n"
REGISTRY = [{"number": 8, "execution": {"backend": "opencode", "id": COND}}]


def note(result_at: int | None, human: str | None = None) -> str:
    """A socket's note: its prompt, with headings of its own and a line naming the Result heading it asks for (never a
    marker), then from line ``result_at`` (0-based) its ``## Result`` and that section's For the human pointer."""
    lines = [f"The prompt, line {i + 1}." for i in range(result_at or 30)]
    for i, heading in ((5, "## Your range"), (12, "## Tests"), (20, "## Bring back")):
        lines[i] = heading
    lines[21] = "`## Result`, retitled `… · done | continues`."
    if result_at is None:
        return "\n".join(lines)
    return "\n".join(lines + ["## Result", "", f"For the human → {human}", "", "Outcome: STOP.", "### Done lines",
                              "1. Not done."])


NOTES = {STOP: note(44, "[ap:L8T9G2]"), DONE: note(82, "[ap:LUL722]"), LIVE: note(None)}   # Results at lines 45, 83


def records(sockets=(STOP, DONE, LIVE), *, notes=None, titles=None, missing=()) -> MemoryRecords:
    """The program's records now: its root, registry and listing, and each socket's title and note (by handle)."""
    notes, titles = {**NOTES, **(notes or {})}, {**TITLES, **(titles or {})}
    r = MemoryRecords()
    r.roots[PROG] = {"name": f"{PROG} PROGRAM · Inbox and allocator → one engine #prog-root", "note": ROOT_NOTE,
                     "id": ROOT, "registry": REGISTRY,
                     "children": [{"id": NODES.get(s, f"node-{s}"), "name": titles[s], "created": born(s, sockets)}
                                  for s in sockets]}
    for s in sockets:
        if s not in missing:
            r.sockets[s] = {"name": titles[s], "note": notes[s], "id": NODES.get(s, f"node-{s}")}
    return r


def born(socket: str, sockets) -> float:
    return T0 - DAY + list(sockets).index(socket)          # dispatched in this order, a second apart


def stopped(sockets) -> dict:
    """Titles like [ap:5V1IYD]'s now: a Result's title whose last word (STOP) is no status, so only the note can say."""
    return {s: f"{s} ⚖️ RESULT · One engine · Leg {i} · STOP #prog-result" for i, s in enumerate(sockets)}


def feeds(recs: MemoryRecords | None = None, *, cards=()) -> dict:
    return {"claude": MemoryClaude(list(cards)), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
            "records": recs or records()}


def worker_card(**kw) -> dict:
    # P3 E2.1: the worker's ignition fact (it took its launch input) is what makes its leg a running line; its card/1
    # is the feed's now, so a row written from a raw host card alone reads unknown (the earlier engine's did).
    return card(WORKER, program=PROG, socket=LIVE, busy=True, created=T0 - 600, last_input_uuid="u1", **kw)


def earlier_engine(store: Store, sockets=(STOP, DONE, LIVE)) -> Store:
    """Meta's index as the earlier engine left it on the live store, written through Meta's own index writers (no
    file outside Meta names its tables: guard §9): schema 2 (no ``noted``); the program's row; its legs as that step
    wrote them from the root's listing before the listing named nodes (node NULL, the status the title said then, no
    marker or pointer), by that engine's ``put_leg`` (its columns had no ``noted``); the running leg's worker; and every
    feed read (coverage ok)."""
    store.schema(index.SCHEMA_NAME, index.SCHEMA[:2])
    session = {**_claude_row(worker_card()), "program": PROG, "place": "PROGRAM", "tracked": 1, "problems": [],
               "conductor": None, "updated_at": T0 - 5}
    # schema 2's columns: a leg's through ``human`` (``noted`` is step 3, U05's attribution step 4), a session's through
    # ``updated_at`` (U05's ``assignment`` is step 4)
    columns = (index.LEG_COLUMNS, index.SESSION_COLUMNS)
    index.LEG_COLUMNS = index.LEG_COLUMNS[:index.LEG_COLUMNS.index("human") + 1]
    index.SESSION_COLUMNS = index.SESSION_COLUMNS[:index.SESSION_COLUMNS.index("updated_at") + 1]
    try:
        with store.write("meta") as tx:
            index.put_program(tx, {"handle": PROG, "core": "KAGHVA", "root_id": ROOT, "kind": "full",
                                   "name": "PROGRAM · Inbox and allocator → one engine", "registry": REGISTRY,
                                   "read_at": T0 - DAY, "version": 7, "updated_at": T0 - DAY})
            for s in sockets:
                index.put_leg(tx, {"socket": s, "program": PROG, "title": THEN.get(s, f"DISPATCHED · {s}"),
                                   "status": "dispatched", "dispatched_at": born(s, sockets),
                                   "read_at": born(s, sockets)})
            index.put_sessions(tx, [session])
            for feed in ("claude", "opencode", "workflowy"):
                index.set_cursor(tx, feed, None, now=T0 - 5)
    finally:
        index.LEG_COLUMNS, index.SESSION_COLUMNS = columns
    return store


def running(view) -> list[str]:
    return [r.socket for r in view.running]


def statuses(view) -> dict:
    return {leg["socket"]: leg["status"] for line in view.lines for leg in line["legs"]}


def test_the_upgrade_reads_the_earlier_rows_from_their_notes_and_the_landed_legs_leave_running(tmp_path):
    """The supported upgrade in place: the released code opens the store the earlier engine left (no rebuild). Until
    its step has read them, the program's answer still lists the three open legs, and its legs coverage names them as
    not yet read from their notes (never a healthy answer on the old rows alone). The first pass migrates the index
    (``noted``) and reads each open leg from its socket's note: [ap:5V1IYD] and [ap:NQMFIO] are done, from their real
    ``## Result`` headings (lines 45 and 83), with their markers and pointers; the running leg stays running. Their
    nodes come from the read, so a later write to one is matched again (a Continuation reopens it, announced as news),
    while the upgrade itself announces nothing and invents no landing time. The records are only read."""
    path = tmp_path / FILE_NAME
    earlier_engine(Store.open(path)).close()
    recs = records()
    meta = Meta(Store.open(path), None, feeds=feeds(recs, cards=[worker_card()]), clock=lambda: T0,
                library=tmp_path / "library")
    before = meta.program(PROG)
    assert running(before) == [STOP, DONE, LIVE] and before.coverage["workflowy"] == {"state": "ok", "since": None}
    assert coverage_state(before.coverage["legs"]) == "unnoted"
    assert format_coverage(before.coverage["legs"]) == (
        f"3 open leg(s) {UNNOTED}, listed on their titles alone and possibly landed: {STOP}, {DONE}, {LIVE}")
    assert coverage_state(meta.socket(STOP).coverage["legs"]) == "unnoted"
    assert format_coverage(meta.socket(STOP).coverage["legs"]).startswith(f"this open leg is {UNNOTED}")

    report = meta.step(T0)
    assert report["errors"] == [] and "legs: 3 open leg(s) read from their socket's note, 2 had landed" in report["did"]
    view = meta.program(PROG)
    assert running(view) == [LIVE] and "legs" not in view.coverage and view.coverage["workflowy"] == {
        "state": "ok", "since": None}
    assert statuses(view) == {STOP: "done", DONE: "done", LIVE: "running"}
    for socket, marker, human in ((STOP, "44:## Result", "[ap:L8T9G2]"), (DONE, "82:## Result", "[ap:LUL722]")):
        sock = meta.socket(socket)
        assert (sock.status, sock.heading, sock.marker, sock.human, sock.landed) == ("done", "## Result", marker,
                                                                                   human, None)
        assert "legs" not in sock.coverage
        row = index.leg(meta.store, socket)
        assert (row["node"], row["noted"]) == (NODES[socket], T0)           # its identity, from the read
    assert index.leg(meta.store, LIVE)["worker"] == WORKER
    assert [e.kind for e in meta.changes().events if e.kind == "leg.changed"] == []   # history: never announced

    reads = recs.reads
    assert meta.step(T0 + 5)["errors"] == [] and recs.reads == reads         # read once: nothing more to read
    recs.sockets[STOP]["note"] += "\n## Continuation\nThe next leg starts."
    meta.feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": NODES[STOP], "parent": None})
    assert meta.step(T0 + 10)["errors"] == []
    changed = [e for e in meta.changes().events if e.kind == "leg.changed"]
    assert [(e.subject, e.facts["previous"], e.facts["status"]) for e in changed] == [(STOP, "done", "dispatched")]
    assert recs.sockets[STOP]["name"] == TITLES[STOP] and recs.sockets[DONE]["note"] == NOTES[DONE]   # never written


def test_the_rebuild_indexes_from_titles_then_reads_each_open_leg_from_its_note(tmp_path):
    """The existing rebuild (``oc.sh meta rebuild``: ``index.drop``, then a cold start), as the release obligation of
    [ap:PDMPM4] runs it: the program first seen is indexed from its root's listing, titles only, so [ap:5V1IYD] (its
    title ends STOP, no status word) is dispatched again while [ap:NQMFIO]'s title says done. Now that answer names it
    as not yet read from its note; the next pass reads it, and only the running leg is left."""
    store = earlier_engine(Store.open(tmp_path / FILE_NAME))
    meta = Meta(store, None, feeds=feeds(cards=[worker_card()]), clock=lambda: T0, library=tmp_path / "library")
    index.drop(store)
    assert meta.step(T0)["errors"] == []                                     # the cold start: the program first seen
    view = meta.program(PROG)
    assert set(running(view)) == {LIVE, STOP, DONE}                          # title status words are not trusted
    assert coverage_state(view.coverage["legs"]) == "unnoted"
    assert format_coverage(view.coverage["legs"]).startswith(f"3 open leg(s) {UNNOTED}, ")
    assert all(s in format_coverage(view.coverage["legs"]) for s in (STOP, DONE, LIVE))
    assert [e.kind for e in meta.changes().events if e.kind == "leg.changed"] == []
    assert meta.step(T0 + 5)["errors"] == []
    view = meta.program(PROG)
    assert running(view) == [LIVE] and "legs" not in view.coverage
    assert statuses(view) == {STOP: "done", DONE: "done", LIVE: "running"}
    assert index.leg(store, STOP)["node"] == NODES[STOP] and index.leg(store, STOP)["marker"] == "44:## Result"


def test_a_fresh_read_takes_each_open_legs_status_from_its_note_and_writes_nothing(tmp_path):
    """``program(p, fresh=True)`` on the store the earlier engine left, before any pass of the released code: every
    listed leg over its index row (the index's rows were skipped before), its open legs read from their notes, so the
    two landed legs are not current work, and nothing is written (the rows and the schema stay as they were)."""
    path = tmp_path / FILE_NAME
    earlier_engine(Store.open(path)).close()
    meta = Meta(Store.open(path), None, feeds=feeds(cards=[worker_card()]), clock=lambda: T0,
                library=tmp_path / "library")
    view = meta.program(PROG, fresh=True)
    assert running(view) == [LIVE] and "legs" not in view.coverage
    assert statuses(view) == {STOP: "done", DONE: "done", LIVE: "running"}
    rows = {r["socket"]: r for r in index.legs(meta.store, PROG)}
    assert all(r["status"] == "dispatched" and r["node"] is None for r in rows.values()) and "noted" not in rows[STOP]
    assert meta.store.read("SELECT version FROM engine_schema WHERE name=?", (index.SCHEMA_NAME,))[0]["version"] == 2


def test_the_audits_old_row_probe_is_rehydrated_by_the_fresh_read():
    """The end audit's own probe ([ap:XDU22U], test_existing_leg_without_node_is_rehydrated_from_current_records), as
    it ran but for its name and one line: a node-less dispatched leg (written back through Meta's ``put_leg``, where the
    probe ran SQL against the table itself), its Result supplied through the records adapter."""
    from test_engine_meta import C1, P as MP, build
    socket = "[ap:SOCK01]"
    child = {"id": "socket-uuid", "name": f"{socket} RESULT · Demo · build · Leg 1 · done #prog-result"}
    meta, f, clock = build(children=[child])
    f["claude"].put(card(C1))
    meta.step(clock["now"])
    row = index.leg(meta.store, socket)
    with meta.store.write("meta") as tx:
        index.put_leg(tx, {**row, "node": None, "status": "dispatched"})
    f["records"].sockets[socket] = {"id": "socket-uuid", "name": child["name"], "note": "## Result\nDone."}
    view = meta.program(MP, fresh=True)
    assert not any(leg.socket == socket for leg in view.running), view.running


def test_a_fresh_read_past_its_note_budget_names_the_open_legs_it_left_unread(tmp_path):
    """Fourteen open legs, as the live answer listed, each landed by its note while its title says nothing: a fresh
    read reads at most FRESH_NOTES notes (those still read from their titles first, newest first) and the two it left
    unread are still listed, its legs coverage naming them, never presented as read."""
    sockets = [f"[ap:OLDL{i:02d}]" for i in range(14)]
    path = tmp_path / FILE_NAME
    earlier_engine(Store.open(path), sockets).close()
    recs = records(sockets, notes={s: note(40, "[ap:HUMAN1]") for s in sockets}, titles=stopped(sockets))
    asked = []
    socket_read = recs.socket
    recs.socket = lambda handle: asked.append(handle) or socket_read(handle)
    view = Meta(Store.open(path), None, feeds=feeds(recs), clock=lambda: T0,
                library=tmp_path / "library").program(PROG, fresh=True)
    assert asked == sockets[::-1][:FRESH_NOTES]                              # newest first
    assert running(view) == sockets[:2]
    assert coverage_state(view.coverage["legs"]) == "unnoted"
    assert format_coverage(view.coverage["legs"]) == (
        f"2 open leg(s) {UNNOTED}, listed on their titles alone and possibly landed: {sockets[0]}, {sockets[1]}")


def test_the_upgrade_reads_a_few_legs_a_pass_newest_first_and_asks_once_for_a_socket_no_record_returns(tmp_path):
    """The upgrade's cost: at most LEG_NOTES_PER_PASS sockets a pass, newest first, until none is left. A socket the
    records do not return is asked once by this process (its program's answer keeps naming it), never every pass; a
    restarted process asks it once more. A read the keeper's deadline cut ends that pass's reading without giving up on
    the leg: the next pass reads it."""
    sockets = [f"[ap:OLDL{i:02d}]" for i in range(7)]
    path = tmp_path / FILE_NAME
    earlier_engine(Store.open(path), sockets).close()
    gone = sockets[5]
    recs = records(sockets, notes={s: note(40, "[ap:HUMAN1]") for s in sockets}, titles=stopped(sockets),
                   missing={gone})
    asked, cut = [], {"socket": sockets[6], "deadline": None}
    socket_read = recs.socket

    def read(handle):
        asked.append(handle)
        if handle == cut["socket"] and cut["deadline"] is not None:
            raise cut["deadline"].expire("node.read")                        # no answer within the pass's deadline
        return socket_read(handle)
    recs.socket = read
    meta = Meta(Store.open(path), None, feeds=feeds(recs), clock=lambda: T0, library=tmp_path / "library")
    cut["deadline"] = PassDeadline(25)
    with pass_deadline(cut["deadline"]):
        report = meta.step(T0)
    assert asked == [sockets[6]] and "legs [ap:OLDL06]: WorkflowyUnreachable" in report["errors"][0]
    cut["deadline"] = None
    passes = []
    for n in range(4):
        asked.clear()
        assert meta.step(T0 + 5 * (n + 1))["errors"] == []
        passes.append(list(asked))
    assert passes == [sockets[6:3:-1], sockets[3:0:-1], sockets[:1], []]
    assert LEG_NOTES_PER_PASS == 3 and running(meta.program(PROG)) == [gone]
    assert coverage_state(meta.program(PROG).coverage["legs"]) == "unnoted"
    assert format_coverage(meta.program(PROG).coverage["legs"]).endswith(f"possibly landed: {gone}")
    asked.clear()
    restarted = Meta(meta.store, None, feeds=meta.feeds, clock=lambda: T0, library=tmp_path / "library")
    restarted.step(T0 + 30)
    restarted.step(T0 + 35)
    assert asked == [gone]


class Daemon:
    """The Workflowy daemon as ``WorkflowyRecords`` reads a socket: node.read's text (its name line, a blank line, its
    note) and node.resolve's uuid; a handle it does not hold answers an error, as the daemon does."""

    def __init__(self, recs: MemoryRecords):
        self.recs, self.asked = recs, []

    async def read_note_text(self, handle):
        self.asked.append(handle)
        found = self.recs.sockets.get(handle)
        if found is None:
            return json.dumps({"success": False, "error": {"code": "not_found", "message": handle}})
        return f"[name: not editable] {found['name']}\n\n{found['note']}"

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "resolve"), (family, verb)
        return json.dumps({"uuid": self.recs.sockets[params["node_handle"]]["id"]})


def test_the_released_keepers_first_pass_upgrades_the_earlier_rows_through_the_production_records_adapter():
    """The release itself: a real keeper over a store holding the earlier engine's rows, its first pass running Meta's
    step under its PassDeadline, the sockets read through the production adapter (``WorkflowyRecords.socket``: the
    daemon's node.read text and node.resolve's uuid). The two landed legs leave the program's running list (a reader's
    answer from the index), each with its node, marker and pointer."""
    from engine.meta.feeds import WorkflowyRecords
    from test_engine_keeper import keeper, memory_feeds
    from test_engine_seats import wired
    s, _ = wired()
    earlier_engine(s.store)
    daemon = Daemon(records())
    adapter = WorkflowyRecords()
    adapter._run = lambda work: asyncio.run(work(daemon))
    adapter.card = adapter.seal = lambda handle: None                     # the Library's local files: none here
    k = keeper(s, meta={"feeds": {**memory_feeds(), "claude": MemoryClaude([worker_card()]), "records": adapter}})
    report = k.run_pass(T0)
    assert "meta" not in report["errors"], report["errors"]
    assert "legs: 3 open leg(s) read from their socket's note, 2 had landed" in report["steps"]["meta"]
    assert daemon.asked == [LIVE, DONE, STOP]                               # newest first
    view = Meta(s.store, None, feeds=k.meta.feeds, clock=lambda: T0).program(PROG)
    assert running(view) == [LIVE] and "legs" not in view.coverage
    for socket, marker, human in ((STOP, "45:## Result", "[ap:L8T9G2]"), (DONE, "83:## Result", "[ap:LUL722]")):
        sock = k.meta.socket(socket)
        assert (sock.status, sock.marker, sock.human) == ("done", marker, human)   # the daemon's text: line 1 is blank
        assert index.leg(s.store, socket)["node"] == NODES[socket]


def test_never_ignited_sockets_leave_running_while_ignited_unknown_turn_stays_running(tmp_path):
    """B2: a socket whose seat never received its first input (native last_input_uuid null, not busy) is not a
    running line in ProgramView.running / `oc.sh meta program --now`, decided from that typed ignition fact rather
    than titles or tags; an ignited socket whose turn is unknown still stays running, and a silent backend never
    drops open legs."""
    import oc_meta
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity

    dead_closed = "[ap:DEAD01]"
    dead_ready = "[ap:DEAD02]"
    ignited_unknown = "[ap:IGNU01]"
    ignited_busy = "[ap:IGNB01]"
    retried = "[ap:RETR01]"
    sockets = (dead_closed, dead_ready, ignited_unknown, ignited_busy, retried)
    titles = {s: f"{s} ⚖️ DISPATCHED · RESULT · Demo · line {i} · Leg 1 · quick-neon-xhigh #prog-result"
              for i, s in enumerate(sockets, 1)}
    notes = {s: note(None) for s in sockets}
    recs = records(sockets, notes=notes, titles=titles)
    host = MemoryAntigravity(feed=True)

    def put_agy(suffix: int, socket: str, **kw):
        eid = f"agy-00000000-0000-4000-8000-{suffix:012d}"
        host.put(eid, program=PROG, socket=socket, created=T0 - 60, recency=T0 - 30,
                 labels={"program": PROG, "socket": socket, "kind": "seat", "row": "IMPL.primary"}, **kw)
        return eid

    put_agy(1, dead_closed, state="closed", phase="attention", own_turn="idle", last_input_uuid=None)
    put_agy(2, dead_ready, state="ready", phase="unknown", own_turn="idle", last_input_uuid=None)
    e_unk = put_agy(3, ignited_unknown, state="ready", phase="unknown", own_turn="running")
    host.take_input(e_unk, "u-ignited-unk", at=T0 - 50)
    host.put(e_unk, state="ready", phase="unknown", own_turn="running")
    e_busy = put_agy(4, ignited_busy, state="ready", phase="running", own_turn="running")
    host.take_input(e_busy, "u-ignited-busy", at=T0 - 40)
    host.put(e_busy, state="ready", phase="running", own_turn="running")
    put_agy(5, retried, state="closed", phase="attention", own_turn="idle", last_input_uuid=None)
    e_retry2 = put_agy(6, retried, state="ready", phase="unknown", own_turn="running")
    host.take_input(e_retry2, "u-ignited-retry", at=T0 - 20)
    host.put(e_retry2, state="ready", phase="unknown", own_turn="running")

    f = {**feeds(recs), "antigravity": HostAntigravity(host)}
    meta = Meta(Store.open(tmp_path / FILE_NAME), None, feeds=f, clock=lambda: T0, library=tmp_path / "library")
    assert meta.step(T0)["errors"] == []
    view = meta.program(PROG)
    assert set(running(view)) == {ignited_unknown, ignited_busy, retried}
    assert dead_closed not in running(view) and dead_ready not in running(view)

    # Rehydrate all 5 notes so every open leg has noted set (and status='running' for legs with sessions);
    # the never-ignited sockets must STILL stay excluded from Running (and from `meta program --now`).
    assert meta.step(T0 + 5)["errors"] == []
    assert meta.step(T0 + 10)["errors"] == []
    view = meta.program(PROG)
    assert set(running(view)) == {ignited_unknown, ignited_busy, retried}
    assert "legs" not in view.coverage

    shown = oc_meta.show_program(view, now=True)
    assert "Running (3):" in shown
    for s in (ignited_unknown, ignited_busy, retried):
        assert s in shown
    assert dead_closed not in shown and dead_ready not in shown

    # When the antigravity feed is silent, never drop open legs on unverified state.
    host.down = True
    meta.step(T0 + 15)
    silent_view = meta.program(PROG)
    assert set(running(silent_view)) == set(sockets)
