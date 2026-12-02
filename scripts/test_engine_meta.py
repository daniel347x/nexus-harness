"""Meta (spec [ap:VXED27] §3–§7, §25 M0): the five questions from one place through in-memory adapters; a silent,
stale or contradictory source gives UNKNOWN and a named problem, never a pick; each authority row; ``running`` is a
list; the questions never write; and the budgets (a pass over 5,000 cards within 1 s, a cold ``program()`` within
3 s, an indexed one within 50 ms)."""
from __future__ import annotations

import asyncio
import time

import pytest

from engine.meta import Meta, NoSuchProgram, NoSuchSession, NoSuchSocket, index, rules
from engine.meta.feeds import MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.store import FILE_NAME, Store

T0 = 1_800_000_000.0
P = "[ap:PROG01]"
C1, C2 = "cc-11111111-0000-0000-0000-000000000001", "cc-22222222-0000-0000-0000-000000000002"
W1, H1 = "cc-33333333-0000-0000-0000-000000000003", "cc-44444444-0000-0000-0000-000000000004"
QUICK_NOTE = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n```\n"


def card(sid, *, program=P, socket=None, busy=False, title="", parent=None, labels=None, created=T0, **kw):
    return {"id": sid, "title": title, "role": kw.pop("role", "seat"), "program": program, "socket": socket,
            "parent": parent, "model": "claude-opus-5-5", "created": created, "busy": busy, "state": "ready",
            "labels": {"title": title, **(labels or {})}, "archived": kw.pop("archived", False), "recency": created,
            **kw}


def socket_name(core, line, leg, status="", tag=True):
    return (f"[ap:{core}] ⚖️ DISPATCHED · RESULT · Demo · {line} · Leg {leg}" + (f" · {status}" if status else "")
            + (" #prog-result" if tag else ""))


def build(*, registry=None, note=QUICK_NOTE, children=None, **meta_kw):
    store = Store.memory()
    feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    feeds["records"].roots[P] = {"name": f"{P} ⚡ QUICK · Demo program #prog", "note": note, "id": "root-uuid",
                                 "registry": registry if registry is not None else
                                 [{"number": 1, "execution": {"backend": "claude", "id": C1}}],
                                 "children": children or []}
    clock = {"now": T0}
    meta = Meta(store, None, feeds=feeds, clock=lambda: clock["now"], **meta_kw)
    return meta, feeds, clock


def kinds(meta, since=0):
    return [(e.kind, e.session, e.subject) for e in meta.changes(since).events]


def meta_over(*, roots=None, opencode=(), claude=(), silent=(), now=T0, history=None):
    """The real Meta on in-memory adapters holding these facts, for a rewired reader's own tests (never a stubbed
    answer): ``roots`` {handle: {name, note, registry, children}}, ``opencode`` the server's session dicts, ``claude``
    cards (``card()``'s shape: the host's records as the Catalog shows them), ``history`` History's pruned sessions
    by program ({handle: [{id, backend, …}]}; None: no History adapter), ``silent`` the sources whose every read raises
    (``claude`` · ``opencode`` · ``records`` · ``history``), so Meta's coverage reads them silent."""
    feeds = {"claude": MemoryClaude(claude), "opencode": MemoryOpenCode(opencode), "journal": MemoryJournal(),
             "records": MemoryRecords()}
    if history is not None:
        feeds["history"] = MemoryHistory(history)
    for handle, root in (roots or {}).items():
        feeds["records"].roots[rules.program_handle(handle) or handle] = {"id": f"root-{handle}", "children": [],
                                                                          **root}

    def down(*_, **__):
        raise ConnectionError("this source is down")
    for name in silent:
        for verb in ("select", "session", "page", "active", "changes", "inputs", "phase", "root", "registry",
                     "children", "socket", "card", "pruned"):
            if hasattr(feeds[name], verb):
                setattr(feeds[name], verb, down)
    # The production records adapter (feeds.WorkflowyRecords._run) runs each Workflowy read in its own event loop, so
    # a caller inside a running loop must hand Meta to a thread (asyncio.to_thread): these reads keep that property.
    for verb in ("root", "registry", "children", "socket"):
        def looped(*a, _read=getattr(feeds["records"], verb), **k):
            async def go():
                return _read(*a, **k)
            return asyncio.run(go())
        setattr(feeds["records"], verb, looped)
    return Meta(Store.memory(), None, feeds=feeds, clock=lambda: now)


def meta_indexed(*, roots=None, opencode=(), claude=(), busy=(), seats=None, now=T0, history=None):
    """``meta_over``'s real Meta with its index built: the keeper's step run over these facts until every root it can
    read is indexed (one first-seen root a pass), so ``overview()`` lists the programs and every answer reads the index,
    as a display reader on the live store does. ``busy``: the OpenCode sessions in the active set at the step."""
    meta = meta_over(roots=roots, opencode=opencode, claude=claude, now=now, history=history)
    meta.seats = seats
    meta.feeds["opencode"].busy = set(busy)
    for _ in range(len(roots or {}) + 1):
        assert meta.step(now)["errors"] == []
    return meta


def test_sessions_is_question_one_for_many_at_once_reading_the_holders_and_coverage_once():
    """``Meta.sessions(ids)`` (M2: the snapshot's states for ~2,700 sessions): each indexed id's answer is
    ``session(id)``'s, read from the index with the four standing holders read once for the whole batch, never once a
    session; an id the index does not hold reads UNKNOWN, never idle; ``fresh=True`` reads each backend's busy now
    (OpenCode's active set, a Claude session by id) and a backend unread now reads UNKNOWN."""
    import types

    class Seats:
        reads = 0

        def holder(self, role):
            Seats.reads += 1
            return types.SimpleNamespace(session="ses_two") if role == "inbox" else None
    opencode = [{"id": sid, "title": sid, "time": {"created": T0 * 1000, "updated": T0 * 1000},
                 "metadata": {"program": P, "kind": "seat"}} for sid in ("ses_one", "ses_two")]
    meta = meta_indexed(roots={P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                                   "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}},
                        opencode=opencode, claude=[card(C1, title=f"{P}-001 · Demo")], busy={"ses_two"}, seats=Seats())
    Seats.reads = 0
    views = meta.sessions(["ses_one", "ses_two", C1, "ses_never", "ses_one"])
    assert Seats.reads == 4 and list(views) == ["ses_one", "ses_two", C1, "ses_never"]   # four roles, once
    assert {sid: v.state.value for sid, v in views.items()} == {"ses_one": "idle", "ses_two": "busy", C1: "idle",
                                                                "ses_never": "UNKNOWN"}
    assert views["ses_two"].holds == "the inbox's holder" and views["ses_one"].program == P
    assert views["ses_never"].place == "UNKNOWN" and views["ses_never"].coverage["index"].startswith("not indexed")
    assert all(views[sid] == meta.session(sid) for sid in ("ses_one", "ses_two", C1))   # one answer per question
    meta.feeds["opencode"].busy = {"ses_one"}                                            # turned busy since the step
    meta.feeds["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    now = meta.sessions(["ses_one", "ses_two", C1], fresh=True)
    assert [now[s].state.value for s in ("ses_one", "ses_two", C1)] == ["busy", "idle", "busy"]
    assert now["ses_one"].coverage["opencode"] == "ok: read now" and now[C1].coverage["claude"] == "ok: read now"
    assert meta.sessions(["ses_one"])["ses_one"].state.value == "idle"                  # the index is untouched

    def down(*_, **__):
        raise ConnectionError("the server is down")
    meta.feeds["opencode"].active = down
    unread = meta.sessions(["ses_one", C1], fresh=True)
    assert unread["ses_one"].state.value == "UNKNOWN" and unread["ses_one"].coverage["opencode"].startswith("silent")
    assert unread[C1].state.value == "busy"                                              # Claude was read: known


def test_a_programs_members_join_the_sessions_history_pruned_and_a_cold_read_says_whether_its_links_are_current():
    """M1-seal (spec VXED27 §5 M7, §30.8): ``program(p).members`` joins the sessions History pruned from their
    backends (Meta's History adapter; coverage ``history``), on the index and on a fresh read alike; a member a backend
    still lists keeps its own row. A cold read's ``linked`` coverage says whether the index its linked sessions come
    from is current: ``ok`` indexed and current, ``stale since T`` past the keeper's heartbeat, ``silent: never read``
    with no index. History unread is coverage, never an exception, and its members are then simply not listed."""
    roots = {P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}}
    pruned = {P: [{"id": "ses_gone1", "backend": "opencode", "kind": "session", "title": "an old seat",
                   "created": T0 - 9e5, "pruned_at": T0 - 8e5},
                  {"id": C1, "backend": "claude", "kind": "session", "title": "restored since", "pruned_at": T0 - 8e5}]}
    claude = [card(C1, title=f"{P}-001 · Demo", busy=True)]
    cold = meta_over(roots=roots, claude=claude, history=pruned)
    view = cold.program(P, fresh=True)
    assert set(view.members) == {C1, "ses_gone1"} and view.coverage["history"] == "ok"
    assert view.coverage["linked"].startswith("silent: never read")                 # no index on this store
    assert view.status == "running" and view.conductor["session"] == C1             # C1 keeps the host's own row
    indexed = meta_indexed(roots=roots, claude=claude, history=pruned)
    assert indexed.program(P, fresh=True).coverage["linked"] == "ok"
    assert set(indexed.program(P).members) == {C1, "ses_gone1"}                     # the index path joins them too
    with indexed.store.write("engine") as tx:                                        # the keeper stopped long ago
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at) VALUES (1, 9, ?, ?)",
                   (T0 - 900, T0 - 900))
    assert indexed.program(P, fresh=True).coverage["linked"].startswith("stale since")
    down = meta_over(roots=roots, claude=claude, history=pruned, silent=("history",))
    view = down.program(P, fresh=True)
    assert view.coverage["history"].startswith("silent") and set(view.members) == {C1}
    assert "history" not in meta_over(roots=roots, claude=claude).program(P).coverage   # no History adapter at all


def test_a_fresh_read_of_sessions_reads_every_one_now_indexed_or_not():
    """``sessions(ids, fresh=True)``, the acting reader's last look (the seal's quiescence, a delete): a session the
    index lacks is read whole from its backend now (busy or idle, its place UNKNOWN), one no backend holds reads ended
    (a session History pruned), never UNKNOWN while its backend answers; a backend that cannot be read leaves its
    sessions UNKNOWN."""
    opencode = [{"id": "ses_old", "title": "an old seat", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                 "metadata": {"program": P, "kind": "seat"}}]
    meta = meta_over(opencode=opencode, claude=[card(W1, busy=True)])
    said = meta.sessions(["ses_old", W1, "ses_pruned", "cc-55555555-0000-0000-0000-000000000005"], fresh=True)
    assert {sid: v.state.value for sid, v in said.items()} == {
        "ses_old": "idle", W1: "busy", "ses_pruned": "ended", "cc-55555555-0000-0000-0000-000000000005": "ended"}
    assert said["ses_old"].place == "UNKNOWN" and said["ses_old"].coverage["opencode"] == "ok: read now"
    meta.feeds["opencode"].busy = {"ses_old"}
    assert meta.sessions(["ses_old"], fresh=True)["ses_old"].state.value == "busy"
    assert meta.sessions(["ses_old"])["ses_old"].state.value == "UNKNOWN"            # not fresh: the index alone
    blind = meta_over(opencode=opencode, silent=("opencode",))
    assert blind.sessions(["ses_old"], fresh=True)["ses_old"].state.value == "UNKNOWN"


def line(*, outcome=None, state=None, at=T0):
    """One seal index line (``oc_seal_ledger``'s shape) for P."""
    out = {"core": "PROG01", "sealed_at": at * 1000, "seal": "[ap:SEAL01]", "by": "oc_seal", "at": at * 1000}
    return {**out, **({"outcome": outcome} if outcome else {}), **({"state": state} if state else {})}


def test_a_programs_lifecycle_comes_from_the_seal_records_and_a_sealed_program_has_no_conductor():
    """R8 ([ap:R8L9XH]) and R9's sealed clause ([ap:S0QDQS]): the lifecycle is read from the Program Seal record (the
    seal index line: completed, or stopped; a reopen unseals) on the index and on a fresh read alike; a sealed program
    reads status sealed, activity sealed, and has no Conductor (the acting answer says why), while its last Conductor
    stays the program's Conductor again once it is reopened (the newest bound row, live). A root pointer the index
    lacks is a problem, never a pick."""
    roots = {P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}}
    meta = meta_indexed(roots=roots, claude=[card(C1, title=f"{P}-001 · Demo")])
    view = meta.program(P)
    assert view.lifecycle["sealed"] is None and view.conductor["session"] == C1 and view.activity == "resting"
    meta.feeds["records"].seals[P] = line()
    for view in (meta.program(P), meta.program(P, fresh=True)):
        assert (view.status, view.activity, view.conductor) == ("sealed", "sealed", None)
        assert (view.lifecycle["sealed"], view.lifecycle["seal"], view.lifecycle["sealed_at"]) == (
            "completed", "[ap:SEAL01]", T0)
        assert rules.acting_conductor(view) == (None, "the program is sealed (completed): a sealed program takes nothing")
    meta.feeds["records"].seals[P] = line(outcome="stopped")
    assert meta.program(P).lifecycle["sealed"] == "stopped"
    meta.feeds["records"].seals[P] = line(state="reopened")                   # Unseal: its last Conductor again
    view = meta.program(P)
    assert view.lifecycle["sealed"] is None and view.conductor["session"] == C1 and view.status != "sealed"
    del meta.feeds["records"].seals[P]
    meta.feeds["records"].roots[P]["note"] = ('```yaml\nprogram_interface:\n  schema_version: 1\n'
                                              '  seal: "[ap:SEAL01]"\n```\n' + QUICK_NOTE)
    view = meta.program(P, fresh=True)
    assert view.lifecycle["sealed"] is None and view.records["seal"] == "[ap:SEAL01]"
    assert any("points at seal [ap:SEAL01]" in p for p in view.problems)
    assert rules.conductor_now([{"number": 1, "session": C1, "live": True}], sealed="stopped")[0] is None


def test_the_cards_typed_seal_request_is_fulfilled_by_a_seal_and_status_reads_the_cards_current_result():
    """R8 (c) and the status of [ap:JRXE4M]: the 📇 card's typed seal request (never an Owed line) reads as
    seal_requested, unfulfilled until a seal is recorded at or after it, then fulfilled with nothing written; a full or
    quick program's status reads done or halted from the card's current Result, and a resume after it supersedes it."""
    roots = {P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE,
                 "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}}
    meta = meta_over(roots=roots, claude=[card(C1, title=f"{P}-001 · Demo")])
    meta.feeds["records"].cards[P] = {"result": {"state": "done", "at": T0, "text": "done"}, "owed": {"items": []},
                                      "seal_request": {"by": "Conductor -001", "at": T0 + 10, "why": "finished"}}
    view = meta.program(P, fresh=True)
    assert view.status == "done" and view.lifecycle["seal_requested"] == {
        "by": "Conductor -001", "at": T0 + 10, "why": "finished", "fulfilled": False}
    assert view.records["card"]["owed"] == []                                  # the request is not an Owed item
    meta.feeds["records"].seals[P] = line(at=T0 + 20)
    view = meta.program(P, fresh=True)
    assert view.lifecycle["seal_requested"]["fulfilled"] is True and view.status == "sealed"
    meta.feeds["records"].seals[P] = line(at=T0 + 20, state="reopened")       # reopened: still fulfilled by that seal
    assert meta.program(P, fresh=True).lifecycle["seal_requested"]["fulfilled"] is True
    del meta.feeds["records"].seals[P]
    meta.feeds["records"].cards[P] = {"result": {"state": "halted", "at": T0, "text": "a question"}}
    assert meta.program(P, fresh=True).status == "halted"
    meta.feeds["records"].cards[P] = {"result": {"state": "done", "at": T0, "text": "done"}, "resumed_at": T0 + 5}
    assert meta.program(P, fresh=True).status == "running"                    # superseded: quick_state says running


def test_a_programs_activity_is_a_reading_over_its_status_conductor_and_sessions():
    """[ap:JRXE4M]: activity is read, never stored: sealed; working while anyone is busy; waiting while its Conductor's
    turn ended on its own work; resting while its Conductor is idle, a leg open or not; no live Conductor (R9's
    nobody home); UNKNOWN while its Conductor's backend cannot be read."""
    conductor = {"session": C1, "number": 1}
    assert rules.program_activity("sealed", None, "the program is sealed", busy=True) == "sealed"
    assert rules.program_activity("running", {**conductor, "state": "idle"}, "", busy=True) == "working"
    assert rules.program_activity("running", {**conductor, "state": "busy"}, "", busy=False) == "working"
    assert rules.program_activity("running", {**conductor, "state": "waiting"}, "", busy=False) == "waiting"
    assert rules.program_activity("running", {**conductor, "state": "idle"}, "", busy=False) == "resting"
    assert rules.program_activity("done", None, "the newest bound row -001 has no live session",
                                  busy=False) == "no live Conductor"
    assert rules.program_activity("running", None, "UNKNOWN: row -001 …", busy=False) == "UNKNOWN"


def test_the_five_questions_answer_from_one_place():
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, clock = build(children=children)
    meta.step(T0 - 5)                                               # the first look: the baseline
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True, labels={"row": "IMPL.primary",
                                                                                   "launched_by": C1}))
    report = meta.step(T0)
    assert report["errors"] == [] and "observed" in report["did"][0]
    program = meta.program(P)
    assert program.kind == "quick" and program.conductor["session"] == C1 and program.conductor["number"] == 1
    assert program.status == "running" and set(program.members) == {C1, W1}
    assert [(r.socket, r.line, r.leg) for r in program.running] == [("[ap:SOCK01]", "build", 1)]
    worker = meta.session(W1)
    assert (worker.program, worker.socket, worker.line, worker.leg, worker.state.value, worker.place, worker.role) == (
        P, "[ap:SOCK01]", "build", 1, "busy", "PROGRAM", "IMPL.primary")
    assert worker.started_by == C1 and worker.coverage["claude"] == "ok"
    sock = meta.socket("[ap:SOCK01]")
    assert sock.program == P and [s.id for s in sock.sessions] == [W1] and sock.status == "dispatched"
    overview = meta.overview()
    assert [c.handle for c in overview.programs] == [P] and overview.programs[0].status == "running"
    seen = kinds(meta)
    assert ("seat.started", C1, None) in seen and ("seat.started", W1, "SOCK01") in seen
    assert not any(k == "leg.changed" for k, _, _ in seen)          # a first-seen program's legs are history
    f["records"].roots[P]["children"].append({"id": "sock2", "name": socket_name("SOCK02", "test", 1)})
    f["journal"].append({"kind": "create", "outcome": "accepted", "parent": "root-uuid", "target": None})
    meta.step(T0 + 5)
    assert ("leg.changed", None, "[ap:SOCK02]") in kinds(meta)       # a leg dispatched since is news
    after = meta.changes().cursor
    assert meta.changes(after).events == () and meta.changes(after).cursor == after


def test_a_sessions_line_is_its_stamp_first_then_a_follow_ups_then_its_sockets_title():
    """§4 its socket, line and leg (M2, Meta's choice 2): the line a start stamped (engine.meta.vocab: a Claude label
    or OpenCode metadata) answers before its socket's title; a follow-up whose send stamp names another line replaces
    it; an unstamped session still reads its socket's title (one parser)."""
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, _ = build(children=children)
    meta.step(T0 - 5)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True, last_input_uuid="u1",
                         labels={"row": "IMPL.primary", "line": "M2 the write side"}))
    f["claude"].put(card(H1, socket="[ap:SOCK01]", parent=W1, busy=True))
    f["opencode"].write({"id": "ses_w", "title": "w", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                         "metadata": {"program": P, "kind": "seat", "socket": "[ap:SOCK01]", "line": "M2 on OpenCode"}})
    assert meta.step(T0)["errors"] == []
    assert (meta.session(W1).line, meta.session(H1).line) == ("M2 the write side", "build")
    assert meta.session("ses_w").line == "M2 on OpenCode"
    f["claude"].take_input(W1, "u2", {"v": 1, "kind": "follow-up", "sender": C1, "sender_kind": "conductor",
                                      "leg": 2, "socket": "[ap:SOCK02]", "line": "M3 the shape"}, busy=True)
    assert meta.step(T0 + 5)["errors"] == []
    assert meta.session(W1).line == "M3 the shape"                   # the newest stamp's line
    assert meta.sessions([W1])[W1].line == "M3 the shape"


def test_a_sessions_conductor_number_and_parent_are_metas_answers_for_the_apps_tree():
    """§5 M13 (MA): the App's tree asks question 1 for program, Conductor number and parent. The number is the
    session's own registry tenure when the registry binds it, else the number its start stamped, else the tenure of the
    Conductor its start named, else a Conductor title's own; the parent is who started it (§4, ``rules.started_by``:
    the session that launched it, then the seat that started it, its native parent, the Conductor its start named)."""
    W2, C3, LAUNCHER = ("cc-55555555-0000-0000-0000-000000000005", "cc-77777777-0000-0000-0000-000000000007",
                        "cc-66666666-0000-0000-0000-000000000006")
    meta, f, _ = build(registry=[{"number": 1, "execution": {"backend": "claude", "id": C1}},
                                 {"number": 2, "execution": {"backend": "claude", "id": C2}}])
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", role="conductor", labels={"launched_by": LAUNCHER}))
    f["claude"].put(card(C2, title=f"{P}-002 · Demo", role="conductor", busy=True))
    f["claude"].put(card(C3, title=f"{P}-003 · Demo", role="conductor"))          # no registry row binds it yet
    f["claude"].put(card(W1, socket="[ap:SOCK01]", labels={"conductor_n": 2, "conductor_id": C2}))
    f["claude"].put(card(H1, socket="[ap:SOCK01]", parent=W1, role="helper", labels={"conductor_id": C2}))
    f["claude"].put(card(W2, socket="[ap:SOCK02]"))                                  # an older start: none stamped
    f["opencode"].write({"id": "ses_seat", "title": "seat", "time": {"created": T0 * 1000, "updated": T0 * 1000},
                         "metadata": {"program": P, "kind": "seat", "conductor_sid": C1}})
    assert meta.step(T0)["errors"] == []
    views = meta.sessions([C1, C2, C3, W1, H1, W2, "ses_seat", "ses_never"])
    got = {sid: (v.program, v.conductor_n, v.started_by) for sid, v in views.items()}
    assert got == {C1: (P, 1, LAUNCHER), C2: (P, 2, None), C3: (P, 3, None), W1: (P, 2, C2), H1: (P, 2, W1),
                   W2: (P, None, None), "ses_seat": (P, 1, C1), "ses_never": (None, None, None)}
    assert (meta.session(H1).conductor_n, meta.session(H1).started_by) == (2, W1)     # question 1 alone: the same


def test_a_legs_line_is_its_sessions_stamped_line_in_the_programs_lines_and_its_shape():
    """M2's finding 2, closed in MA: a leg's line in program(p).lines, its running list and the shape's lanes is the line
    its session's start stamped (§4: the stamp first), else its socket's title; an unstamped leg keeps its title's."""
    W2 = "cc-55555555-0000-0000-0000-000000000005"
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    assert meta.step(T0)["errors"] == []                                         # the program first seen
    f["records"].roots[P]["children"] = [{"id": "sock1", "name": socket_name("SOCK01", "build", 1), "created": T0},
                                         {"id": "sock2", "name": socket_name("SOCK02", "audit", 1), "created": T0}]
    f["journal"].append({"kind": "create", "outcome": "accepted", "target": "sock1", "parent": "root-uuid"})
    assert meta.step(T0 + 5)["errors"] == []                                     # both legs, on their titles' lines
    f["claude"].put(card(W1, socket="[ap:SOCK01]", busy=True, created=T0 + 6,
                         labels={"line": "MA the shape view", "conductor_id": C1}))
    f["claude"].put(card(W2, socket="[ap:SOCK02]", busy=True, created=T0 + 6))
    assert meta.step(T0 + 10)["errors"] == []
    program = meta.program(P, shape=True)
    assert {line["name"]: [leg["socket"] for leg in line["legs"]] for line in program.lines} == {
        "MA the shape view": ["[ap:SOCK01]"], "audit": ["[ap:SOCK02]"]}
    assert {r.socket: r.line for r in program.running} == {"[ap:SOCK01]": "MA the shape view", "[ap:SOCK02]": "audit"}
    assert {lane["name"]: [leg["socket"] for leg in lane["legs"]] for lane in program.shape["lanes"]} == {
        "MA the shape view": ["SOCK01"], "audit": ["SOCK02"]}


def test_running_is_a_list_seven_lines_give_seven():
    children = [{"id": f"s{i}", "name": socket_name(f"SOCK0{i}", f"line {i}", 1), "created": T0 + i} for i in range(7)]
    meta, f, _ = build(children=children)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    running = meta.program(P).running
    assert isinstance(running, tuple) and len(running) == 7 and {r.line for r in running} == {f"line {i}"
                                                                                             for i in range(7)}


def test_a_silent_source_gives_unknown_and_decides_nothing():
    meta, f, clock = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    phases = []
    f["claude"].phase = lambda sid: phases.append(sid) or ("done", [])

    def down(*a, **k):
        raise ConnectionError("the host is down")
    f["claude"].changes = down
    report = meta.step(T0 + 5)
    assert report["errors"] and report["errors"][0].startswith("claude: ConnectionError")
    view = meta.session(C1)
    assert view.state.value == "UNKNOWN" and view.coverage["claude"].startswith("silent since")
    program = meta.program(P)                                       # its Conductor is UNKNOWN, never a guess (R9)
    assert program.conductor is None and rules.acting_conductor(program)[1].startswith("UNKNOWN: row -001")
    assert index.program(meta.store, P)["conductor"] == C1 and phases == []      # nothing decided, nothing moved


def test_a_stale_keeper_makes_every_answer_stale():
    meta, f, clock = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    meta.step(T0)
    with meta.store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at) VALUES (1, 9, ?, ?)", (T0, T0))
    clock["now"] = T0 + 600
    assert meta.session(C1).coverage["claude"].startswith("stale since")
    assert meta.program(P).coverage["opencode"].startswith("stale since")


def test_sources_that_disagree_become_a_problem_never_a_silent_pick():
    other = "[ap:OTHER1]"
    meta, f, _ = build(registry=[{"number": 1, "execution": {"backend": "claude", "id": C1}}])
    meta.feeds["records"].roots[other] = {"name": f"{other} Other #prog", "note": "", "id": "other-uuid",
                                         "registry": [{"number": 1, "execution": {"backend": "claude", "id": C1}}]}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    f["claude"].put(card(W1, program=other, socket="[ap:SOCKX1]"))
    f["claude"].put(card(H1, program=P, socket="[ap:SOCKX1]"))
    meta.step(T0)
    meta.step(T0 + 1)                                             # both roots indexed (one first-seen root a pass)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", recency=T0 + 2))
    meta.step(T0 + 3)
    assert "conflicting registry bindings" in " ".join(meta.session(C1).problems)
    assert meta.session(C1).program is None                      # never a pick between the two
    sock = meta.socket("[ap:SOCKX1]")
    assert sock.program is None and "name different programs" in sock.problems[0]


def test_one_ladder_on_both_paths_an_unstamped_registry_bound_session_is_a_member():
    """Point 2 of [ap:XIQ2GU] (§4 a session's program: the registry binding is the ladder's first rung; Meta._owners,
    the one place it is built): an unstamped Conductor its program's registry binds is a member on the fresh read (read
    by id, judged by the ladder with the registry read now) and on the index, even when it changed in the very pass that
    first saw the program (the registry read binds it at once: no event, a binding learned); the two paths agree."""
    registry = _claude_rows((1, C1, "running"))
    unstamped = card(C1, program=None, title="a Conductor with no stamp", busy=True)
    worker = card(W1, socket="[ap:SOCK01]", parent=C1, busy=True)
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": registry}}
    fresh = meta_over(roots=roots, claude=[unstamped, worker]).program(P, fresh=True)
    assert set(fresh.members) == {C1, W1} and fresh.conductor["session"] == C1
    meta, f, _ = build(registry=registry)
    meta.step(T0 - 5)                                 # the first look: the baseline
    f["claude"].put(unstamped)
    f["claude"].put(worker)
    meta.step(T0)                                     # W1's stamp names P: P first seen, its registry read this pass
    indexed = meta.program(P)
    assert set(indexed.members) == {C1, W1} and meta.session(C1).program == P and indexed.conductor["session"] == C1
    started = [(e.session, e.program) for e in meta.changes().events if e.kind == "seat.started"]
    assert started == [(W1, P)]                       # C1's binding was learned, not a seat started
    assert set(meta.program(P, fresh=True).members) == set(indexed.members)   # the same ladder: the same members


def test_the_authority_rows():
    note_full = "```yaml\npolicy:\n  profile: full\n```\n"
    meta, f, _ = build(note=note_full, registry=[{"number": 1, "execution": {"backend": "claude", "id": C1}},
                                                 {"number": 2, "execution": {"backend": "claude", "id": C2}}])
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    f["claude"].put(card(C2, title=f"{P}-002 · Demo", archived=True))   # the newest row's session is gone
    meta.step(T0)
    view = meta.program(P)
    assert view.kind == "full" and view.conductor is None    # the newest bound row's session is gone: never the older
    assert [t["number"] for t in view.tenures] == [1, 2]
    assert rules.program_of_row("[ap:STAMP1]", "[ap:ROOT01]") == "[ap:STAMP1]"
    assert rules.program_of_row(None, "[ap:ROOT01]") == "[ap:ROOT01]" and rules.program_of_row(None, "x") is None
    assert rules.role_group("IMPL.repair") == "doing" and rules.role_group("AUDIT_NEW.x") == "auditors"
    assert rules.role_group("PROMPT_AUTHOR") == "authors" and rules.role_group("") == "other"
    assert rules.leg_status("## Result\ndone") == ("done", "## Result")
    assert rules.leg_status("## Result\n## Continuation\n")[0] == "dispatched"
    assert rules.leg_status("x\n## PARTIAL\n", started=True) == ("partial", "## PARTIAL")
    assert rules.leg_status("## Result", socket_name("S", "l", 2, "continues"))[0] == "continues"
    assert rules.parse_title(f"{P}-007 · Demo")["number"] == 7


@pytest.mark.parametrize("row,seat_role,agent,title,expected", [
    ("AUDIT_IMPL.findings", "quick worker", None, None, ("AUDIT_IMPL.findings", False)),   # its own row, as given
    (None, "quick worker", None, None, ("IMPL", True)),            # the ledger's word, a row through LEDGER_ROWS
    (None, "Conductor", None, None, ("CONDUCTOR", True)),
    (None, "Manager", "manager", None, ("MANAGER", True)),
    (None, "spec author", None, None, ("SPEC_AUTHOR.write", True)),   # oc_stamp.ROLE_ROWS
    (None, "focused auditor", None, None, ("AUDIT_REMED.focused", True)),   # AUDIT_ROLES, a role that fixes its family
    (None, "findings auditor", None, None, ("AUDIT.findings", True)),       # no family known: its position only
    (None, "adjudicator / verdict", None, None, ("AUDIT.adjudicator", True)),
    (None, "pre-pass fork", None, None, ("PREPASS", True)),
    (None, "RECON", None, None, ("RECON_FALLBACK", True)),
    # the ledger holds a word: no title or agent words are read, even where they would name a role
    (None, "not a role", "conductor", "· IMPLEMENTER ·", ("unknown", True)),
    # the ledger holds neither (no word, or "unknown"): the agent's, then the title's words
    (None, "unknown", "conductor", None, ("CONDUCTOR", True)),
    (None, None, None, "▸ ⚡ quick worker · [ap:ABC123] · SPEC AUTHOR · U2", ("SPEC_AUTHOR.write", True)),
    (None, None, "build", "oc_cache_check", ("unknown", True)),
])
def test_a_sessions_role_is_its_row_else_one_derived_reading(row, seat_role, agent, title, expected):
    """§4 "its role" (ruling [ap:72T3YU] item 3): the session's own row as given; with none, one derived reading every
    role reader's no-row path takes, marked derived; posture's groups read it through ROLE_GROUPS."""
    assert rules.role_reading(row, seat_role, agent=agent, title=title) == expected
    assert rules.role_group(rules.role_reading(None, "series author")[0]) == "authors"
    assert rules.title_role("worker · STEP UP IMPLEMENTER · piece P1") == "STEP UP IMPLEMENTER"
    assert rules.label_role("strictness pass") == "STRICTNESS PASS" and rules.label_role("whatever") is None


def test_a_titles_role_words_have_one_home_every_reader_shares():
    """The title's role words (rules.title_role / label_role) are one parser: Meta's derived reading, telemetry and the
    usage ledger's own reading (usage_db_sources.role, the word the derived reading starts from) read the same one."""
    import oc_telemetry
    import usage_db_sources
    assert oc_telemetry.role_of_title is usage_db_sources.role_of_title is rules.title_role
    assert oc_telemetry.role_of_label is usage_db_sources.role_of_label is rules.label_role
    assert oc_telemetry.ROLE_RULES is rules.ROLE_RULES


def test_the_conductor_a_caller_may_act_on_is_unknown_past_a_newer_row_it_cannot_read():
    """rules.acting_conductor over the real Meta's cold read (§4: backend silent → UNKNOWN): an OpenCode row newer than
    the live Claude Conductor is read when OpenCode answers, and makes the answer UNKNOWN when it does not."""
    oc1, oc3 = "ses_one000000000000000001", "ses_three0000000000000003"
    registry = [{"number": 1, "execution": {"backend": "opencode", "id": oc1}},
                {"number": 2, "execution": {"backend": "claude", "id": C2}}]
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": registry}}
    claude = [card(C2, title=f"{P}-002 · Demo")]
    opencode = [{"id": oc1, "title": f"{P}-001 · Demo", "metadata": {"program": P}}]
    view = meta_over(roots=roots, claude=claude, opencode=opencode).program(P, fresh=True)
    assert rules.acting_conductor(view) == ({"session": C2, "number": 2, "state": "idle"}, "")
    # OpenCode down: the Claude row is still the newest bound row, so it may be acted on
    view = meta_over(roots=roots, claude=claude, opencode=opencode, silent=("opencode",)).program(P, fresh=True)
    assert view.coverage["opencode"].startswith("silent") and rules.acting_conductor(view)[0]["session"] == C2
    # a newer OpenCode row: read when OpenCode answers, UNKNOWN (never the older Claude row) when it does not
    newer = {P: {**roots[P], "registry": [*registry, {"number": 3, "execution": {"backend": "opencode", "id": oc3}}]}}
    opencode3 = [*opencode, {"id": oc3, "title": f"{P}-003 · Demo", "metadata": {"program": P}}]
    view = meta_over(roots=newer, claude=claude, opencode=opencode3).program(P, fresh=True)
    assert rules.acting_conductor(view)[0]["session"] == oc3
    view = meta_over(roots=newer, claude=claude, opencode=opencode3, silent=("opencode",)).program(P, fresh=True)
    found, why = rules.acting_conductor(view)
    assert found is None and why.startswith("UNKNOWN: row -003") and view.conductor is None   # one answer (R9)
    # nothing live, nothing bound
    gone = meta_over(roots=roots, claude=[card(C2, archived=True)]).program(P, fresh=True)
    assert rules.acting_conductor(gone) == (None, f"the newest bound row -002 ({C2}) has no live session")
    unbound = meta_over(roots={P: {**roots[P], "registry": [{"number": 1}]}}).program(P, fresh=True)
    assert rules.acting_conductor(unbound) == (None, "no registry row is bound to a session")


C3 = "cc-55555555-0000-0000-0000-000000000005"


def test_a_registry_that_could_not_be_read_is_unknown_never_unbound():
    """5a of [ap:AATW97], through the real Meta: Workflowy silent on a cold read (no index, so no tenures) never read
    the registry, so the Conductor a caller may act on is UNKNOWN, never "no registry row is bound"; the same program
    read with Workflowy answering names its Conductor, and a registry read with no bound row still says so."""
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": _claude_rows((1, C1, "running"))}}
    claude = [card(C1, title=f"{P}-001 · Demo")]
    view = meta_over(roots=roots, claude=claude, silent=("records",)).program(P, fresh=True)
    assert view.coverage["workflowy"].startswith("silent") and view.tenures == () and view.conductor is None
    found, why = rules.acting_conductor(view)
    assert found is None and why == ("UNKNOWN: its registry could not be read (Workflowy silent: ConnectionError)")
    assert rules.acting_conductor(meta_over(roots=roots, claude=claude).program(P, fresh=True))[0]["session"] == C1
    unbound = meta_over(roots={P: {**roots[P], "registry": [{"number": 1}]}}, claude=claude).program(P, fresh=True)
    assert rules.acting_conductor(unbound) == (None, "no registry row is bound to a session")


def _claude_rows(*rows):
    """Registry rows bound to Claude sessions: (number, session, state)."""
    return [{"number": n, "state": state, "execution": {"backend": "claude", "id": sid}} for n, sid, state in rows]


OC4 = "ses_four0000000000000000004"
IDLE2, IDLE3 = card(C2, title=f"{P}-002 · Demo"), card(C3, title=f"{P}-003 · Demo")
NOBODY3 = f"the newest bound row -003 ({C3}) has no live session"


@pytest.mark.parametrize("case,rows,claude,silent,expect", [
    # [ap:S0QDQS]'s table, row by row: (rows (number, session, state), live Claude sessions, silent backends, answer)
    ("B7: the newest's session gone, the handed-over predecessor idles", ((2, C2, "stopped"), (3, C3, "running")),
     (IDLE2,), (), NOBODY3),
    ("a newest open row not live, an older open row live: never an older row", ((2, C2, "running"), (3, C3, "running")),
     (IDLE2,), (), NOBODY3),
    ("self-resume: the successor bound and live", ((2, C2, "running"), (3, C3, "running")), (IDLE2, IDLE3), (), C3),
    ("self-resume: the predecessor closed, the successor live", ((2, C2, "stopped"), (3, C3, "running")),
     (IDLE2, IDLE3), (), C3),
    ("self-resume before the successor binds: an unbound row is no bound row", ((2, C2, "running"), (3, None, None)),
     (IDLE2,), (), C2),
    ("a Conductor stopped at a HALT: its row closed, its session waiting", ((3, C3, "stopped"),), (IDLE3,), (), C3),
    ("a finished program: its last row closed at the final stop, its session idle",
     ((2, C2, "stopped"), (3, C3, "stopped")), (IDLE2, IDLE3), (), C3),
    ("a finished program whose last session is gone", ((2, C2, "stopped"), (3, C3, "stopped")), (IDLE2,), (), NOBODY3),
    ("the newest bound row's backend cannot be read", ((2, C2, "running"), (4, OC4, "running")), (IDLE2,),
     ("opencode",), f"UNKNOWN: row -004 ({OC4}), the newest bound, is on the opencode backend, which cannot be read now"),
    ("... its row closed or not, never the older live row", ((2, C2, "running"), (4, OC4, "stopped")), (IDLE2,),
     ("opencode",), f"UNKNOWN: row -004 ({OC4}), the newest bound, is on the opencode backend, which cannot be read now"),
])
def test_r9_amended_the_newest_bound_row_if_live_never_an_older_row(case, rows, claude, silent, expect):
    """R9 as amended by [ap:S0QDQS] (§4 its Conductor now), through the real Meta (meta_over, a fresh read of both
    backends): the newest registry row bound to a session, if its backend reports it live; never an older row; UNKNOWN
    when that backend cannot be read; a row's closed state does not enter it, so a HALT's Conductor and a finished
    program's last one are reached by the root. program().conductor and acting_conductor agree (one function). A
    sealed program's none arrives with M1-seal (R8): Meta reads no completed seal into a program's status yet."""
    registry = [{"number": n, "state": state, **({"execution": {"backend": rules.backend_of(sid), "id": sid}} if sid
                                                 else {})} for n, sid, state in rows]
    roots = {P: {"name": f"{P} 🧰 PROGRAM: Demo", "note": QUICK_NOTE, "registry": registry}}
    opencode = [{"id": OC4, "title": f"{P}-004 · Demo", "metadata": {"program": P}}]
    view = meta_over(roots=roots, claude=list(claude), opencode=opencode, silent=silent).program(P, fresh=True)
    found, why = rules.acting_conductor(view)
    if expect.startswith(("cc-", "ses_")):
        assert found["session"] == expect and why == "" and view.conductor["session"] == expect, case
    else:
        assert found is None and view.conductor is None and why == expect, case


def test_point_3_a_conductor_turn_end_moves_the_index_without_a_registry_write():
    """Point 3 of [ap:IPTGJH]: Meta's step, recording a turn end of a program's current Conductor, decides the
    program's Conductor again by the one rule (its index row follows at once, with no registry write and no fresh
    read). Under R9 as amended ([ap:S0QDQS]) an older row never takes it, open or closed, live or not: nobody is home,
    told once with open work."""
    for older, expect in (("running", None), ("stopped", None)):
        meta, f, _ = build(registry=_claude_rows((1, C1, older), (2, C2, "running")), open_work=lambda p: True)
        f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
        f["claude"].put(card(C2, title=f"{P}-002 · Demo", busy=True))
        meta.step(T0)
        assert meta.program(P).conductor["session"] == C2 and index.program(meta.store, P)["conductor"] == C2
        f["claude"].phase = lambda sid: ("gone", ["its Claude session is gone"])
        f["claude"].put({**f["claude"].session(C2), "busy": False, "archived": True})
        meta.step(T0 + 5)
        assert index.program(meta.store, P)["conductor"] == expect        # the step's record moved: no registry write
        assert (meta.program(P).conductor or {}).get("session") == expect  # and the index's answer with it
        gone = [e.session for e in meta.changes().events if e.kind == "conductor.gone"]
        assert gone == ([] if expect else [C2])                            # someone home: no alert


def test_current_conductor_decides_through_the_one_rule(monkeypatch):
    """C1 (``current_conductor``, the re-export the Claude host imports) reads its own sources and decides by
    ``conductor_now``: the newest bound row decides, never the older -001 (live on the server), and a backend it
    cannot read is UNKNOWN (raised)."""
    import oc_common
    rows = [{"number": 1, "state": "stopped", "opencode_session_id": "ses_old000000000000000001"},
            *_claude_rows((2, C2, "running"))]

    class Workflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def read_note(self, handle):
            return handle, "the root note"
    monkeypatch.setattr(oc_common, "registry_rows", lambda note: rows)
    monkeypatch.setattr(oc_common, "sessions_by_id", lambda: {"ses_old000000000000000001": {}})
    for said, expect in ((True, (C2, 2)), (False, None)):
        monkeypatch.setattr(oc_common, "claude_live_checker", lambda said=said: (lambda sid: said))
        assert asyncio.run(rules.current_conductor(P, workflowy=Workflowy)) == expect   # never the closed -001
    monkeypatch.setattr(oc_common, "claude_live_checker", lambda: (lambda sid: None))   # the host does not answer
    with pytest.raises(rules.ConductorUnknown, match="UNKNOWN: row -002"):
        asyncio.run(rules.current_conductor(P, workflowy=Workflowy))
    def down():
        raise ConnectionError("the OpenCode server is down")
    monkeypatch.setattr(oc_common, "sessions_by_id", down)
    monkeypatch.setattr(oc_common, "claude_live_checker", lambda: (lambda sid: True))
    assert asyncio.run(rules.current_conductor(P, workflowy=Workflowy)) == (C2, 2)       # OpenCode down: -002 decides


def test_a_journal_line_re_reads_the_registry_and_the_socket_once():
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, _ = build(children=children)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True))
    meta.step(T0)
    start = meta.changes().cursor
    f["records"].sockets["[ap:SOCK01]"] = {"name": socket_name("SOCK01", "build", 1), "note": "task\n## Result\nok"}
    f["records"].roots[P]["registry"].append({"number": 2, "execution": {"backend": "claude", "id": C2}})
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": None})
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": None})
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-uuid", "parent": None})
    f["claude"].put(card(C2, title=f"{P}-002 · Demo", busy=True))
    reads = f["records"].reads
    meta.step(T0 + 5)
    seen = kinds(meta, start)
    assert ("leg.changed", W1, "[ap:SOCK01]") in seen and ("conductor.seated", C2, "-002") in seen
    assert f["records"].reads - reads == 3                          # one socket read, one root and one registry read
    assert meta.socket("[ap:SOCK01]").status == "done" and meta.program(P).conductor["session"] == C2


QUICK_RESULT = ("```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n  result: '[ap:SOCK01]'\n```\n")


def test_the_records_a_ring_reads_and_a_sockets_landing_marks_fill_where_the_step_re_reads():
    """R7 of [ap:2QSGA4]: ProgramView.records (quick_state's result and question, the 📇 card's state, time, text and
    Owed) and SocketView.marker and .human, filled where the step already re-reads a root or a socket, never on a clock:
    a second landing on one socket moves its marker (no second leg.changed: its status did not move); a write under the
    root re-reads only the card's local file."""
    children = [{"id": "sock-uuid", "name": socket_name("SOCK01", "build", 1), "created": T0}]
    meta, f, _ = build(note=QUICK_RESULT, children=children)
    f["records"].cards[P] = {"result": {"state": "running", "at": T0 - 60, "text": "Leg 1 is building."},
                             "owed": {"items": ["the Manager's call on the backup"]}}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True))
    meta.step(T0)                                                   # the program first seen: its root read once
    records = meta.program(P).records
    assert records["quick"] == {"state": "running", "result": "[ap:SOCK01]", "question": None}
    assert records["card"] == {"state": "running", "at": T0 - 60, "text": "Leg 1 is building.",
                               "owed": ["the Manager's call on the backup"], "resumed_at": None, "seal_request": None}
    assert records["why"] == [] and meta.socket("[ap:SOCK01]").marker is None
    start = meta.changes().cursor
    f["records"].sockets["[ap:SOCK01]"] = {"name": socket_name("SOCK01", "build", 1), "id": "sock-uuid", "note":
                                           "## Task\nFor the human → [ap:EXAMPL]\n## Result\nok\nFor the human → "
                                           "[ap:HUMAN1]\n"}
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": "root-uuid"})
    meta.step(T0 + 5)
    sock = meta.socket("[ap:SOCK01]")
    assert (sock.status, sock.marker, sock.human) == ("done", "2:## Result", "[ap:HUMAN1]")
    assert [(k, s) for k, _, s in kinds(meta, start)] == [("leg.changed", "[ap:SOCK01]")]
    landed_at = sock.landed
    f["records"].sockets["[ap:SOCK01]"]["note"] += "## Continuation\nnext leg\n## Result\nagain, no pointer\n"
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "sock-uuid", "parent": "root-uuid"})
    meta.step(T0 + 10)
    sock = meta.socket("[ap:SOCK01]")
    assert (sock.status, sock.marker, sock.human, sock.landed) == ("done", "7:## Result", None, T0 + 10)
    assert landed_at == T0 + 5 and [k for k, _, _ in kinds(meta, start)] == ["leg.changed"]   # status did not move
    reads, card_reads = f["records"].reads, f["records"].card_reads
    f["records"].cards[P] = {"result": {"state": "done", "at": T0 + 12, "text": "Done. For the human → [ap:HUMAN1]"},
                             "owed": {"items": []}, "resumed_at": T0 - 600}
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "card-uuid", "parent": "root-uuid"})
    meta.step(T0 + 15)
    assert meta.program(P).records["card"] == {"state": "done", "at": T0 + 12, "text": "Done. For the human → "
                                               "[ap:HUMAN1]", "owed": [], "resumed_at": T0 - 600, "seal_request": None}
    assert f["records"].reads == reads and f["records"].card_reads == card_reads + 1   # the local file only
    f["records"].roots[P]["note"] = QUICK_RESULT.replace("state: running", "state: halted\n  question: May I deploy?")
    f["records"].cards[P] = OSError("the Library is not mounted")
    f["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-uuid", "parent": None})
    meta.step(T0 + 20)
    records = meta.program(P).records
    assert records["quick"] == {"state": "halted", "result": "[ap:SOCK01]", "question": "May I deploy?"}
    assert records["card"] is None and "its card could not be read (OSError" in records["why"][0]   # named, never a pick


# oc.sh card's edit of the 📇 card node as the write journal records it (2026-12-02, [ap:31RYU5]'s card): an edit names
# no parent (only a create or a move does); its ancestors run from the top to the target itself
CARD_EDIT = {"kind": "edit", "outcome": "accepted", "seam": "node.edit", "target": "card-uuid", "parent": None,
             "ancestors": ["dock-uuid", "root-uuid", "card-uuid"], "tags": ["prog-card"]}


def test_the_cards_edit_as_the_journal_records_it_and_its_writers_turn_end_each_read_the_card_again():
    """[ap:I0OST4]: a full program's finish is its 📇 card's Result, which oc.sh card writes as an edit of the card node
    and then publishes to the Library file. The edit's line re-reads the card's local file (never Workflowy); a look that
    read the line before the file was published keeps the old card, and the writer's turn end reads it again, so the
    finish is indexed before that turn end is decided. A look with neither reads no card."""
    meta, f, _ = build(note="A full program's root: no quick_state.\n")
    f["records"].cards[P] = {"result": {"state": "running", "at": T0 - 60, "text": "Building."}, "owed": {"items": []}}
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    assert meta.program(P).kind == "full" and meta.program(P).records["card"]["state"] == "running"
    reads, card_reads = f["records"].reads, f["records"].card_reads
    f["records"].cards[P] = {"result": {"state": "continues", "at": T0 + 3, "text": "Leg 2."}, "owed": {"items": []}}
    f["journal"].append(dict(CARD_EDIT))
    meta.step(T0 + 5)                                               # the edit, its file published before this look
    assert meta.program(P).records["card"]["state"] == "continues"
    assert f["records"].card_reads == card_reads + 1                # the local file, once
    f["journal"].append(dict(CARD_EDIT))                            # the finish's edit, its file not yet published
    meta.step(T0 + 10)
    f["records"].cards[P] = {"result": {"state": "done", "at": T0 + 9, "text": "Done."}, "owed": {"items": []}}
    card_reads = f["records"].card_reads
    meta.step(T0 + 15)                                              # published since: no line, no turn end, no read
    assert f["records"].card_reads == card_reads and meta.program(P).records["card"]["state"] == "continues"
    f["claude"].phase = lambda sid: ("done", [])
    f["claude"].put({**f["claude"].session(C1), "busy": False})    # the Conductor's finishing turn ends
    meta.step(T0 + 20)
    assert [e.facts["phase"] for e in meta.changes().events if e.kind == "seat.ended"] == ["done"]
    assert meta.program(P).records["card"] == {"state": "done", "at": T0 + 9, "text": "Done.", "owed": [],
                                               "resumed_at": None, "seal_request": None}
    assert f["records"].reads == reads                              # never a Workflowy read for the card


def test_a_socket_not_indexed_answers_its_marks_read_now():
    meta, f, _ = build()
    f["records"].sockets["[ap:LOOSE1]"] = {"name": socket_name("LOOSE1", "fix", 2), "note":
                                           "```\n## Result\nFor the human → [ap:FENCED]\n```\n## PARTIAL\nhalf\n"}
    sock = meta.socket("[ap:LOOSE1]")
    assert (sock.status, sock.marker, sock.human) == ("partial", "4:## PARTIAL", None)
    marks = rules.socket_marks("## Result\n### Detail\nFor the human → [ap:INSIDE]\n## Next\nFor the human → [ap:OUTSDE]")
    assert marks == {"landed": "Result", "marker": "0:## Result", "human": "[ap:INSIDE]"}   # its own section only


def test_a_turn_end_reads_the_phase_once_and_inputs_carry_their_cause():
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True, last_input_uuid="u1"))
    meta.step(T0)
    phases = []
    f["claude"].phase = lambda sid: phases.append(sid) or ("done", [])
    f["claude"].take_input(C1, "u2", {"v": 1, "kind": "steer", "sender": "Manager-Session-342",
                                      "sender_kind": "manager"}, busy=True)
    meta.step(T0 + 5)
    f["claude"].put({**f["claude"].session(C1), "busy": False})
    meta.step(T0 + 10)
    meta.step(T0 + 15)                                              # nothing changed: no read
    steers = [e for e in meta.changes().events if e.kind == "steer.arrived"]
    assert [(e.facts["cause"], e.facts["input"]) for e in steers] == [("manager", "u2")]
    ended = [e for e in meta.changes().events if e.kind == "seat.ended"]
    assert phases == [C1] and [e.facts["phase"] for e in ended] == ["done"]


def test_a_dead_conductor_with_open_work_is_noticed_once():
    meta, f, _ = build(open_work=lambda program: True)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    meta.step(T0)
    f["claude"].phase = lambda sid: ("gone", ["its Claude session is gone"])
    f["claude"].put({**f["claude"].session(C1), "busy": False, "archived": True})
    meta.step(T0 + 5)
    meta.step(T0 + 10)
    gone = [e for e in meta.changes().events if e.kind == "conductor.gone"]
    assert len(gone) == 1 and gone[0].program == P and gone[0].session == C1


def test_no_such_only_when_no_source_has_it_and_the_questions_never_write(tmp_path):
    meta, f, _ = build()
    with pytest.raises(NoSuchSession):
        meta.session("cc-99999999-0000-0000-0000-000000000009")
    with pytest.raises(NoSuchProgram):
        meta.program("[ap:NOPE01]")
    with pytest.raises(NoSuchSocket):
        meta.socket("[ap:NOPE02]")
    path = tmp_path / FILE_NAME
    Store.open(path).close()                                       # unit 1's store, no meta tables
    reader = Meta(Store.reader(path), None, feeds=meta.feeds, clock=meta.clock)
    f["claude"].put(card(C1, title=f"{P}-001 · Demo"))
    assert reader.program(P).conductor["session"] == C1            # answered fresh from the sources
    assert reader.session(C1).program == P and reader.overview().programs == ()
    assert not index.present(Store.open(path))                     # nothing was created on the read-only path


def test_a_handle_whose_sources_are_silent_answers_with_its_coverage_never_no_such():
    """Point 3 of [ap:XIQ2GU] (§3 Errors: only when no source has the handle; a dead source is coverage), through the
    real Meta: a program, a session and a socket whose sources are silent answer UNKNOWN with that coverage, never the
    exception, so a reader never mistakes "unread" for "none"; one silent source is enough (it might hold the handle)."""
    every = ("claude", "opencode", "records")
    view = meta_over(silent=every).program(P, fresh=True)
    assert (view.status, view.members, view.conductor) == ("UNKNOWN", (), None)
    assert all(view.coverage[s].startswith("silent") for s in ("claude", "opencode", "workflowy"))
    assert rules.acting_conductor(view)[1].startswith("UNKNOWN: its registry could not be read")
    assert meta_over(silent=every).program(P).coverage["opencode"].startswith("silent")      # unindexed: the same read
    assert meta_over(silent=("opencode",)).program("[ap:NOPE01]").coverage["opencode"].startswith("silent")
    session = meta_over(silent=every).session(C1)
    assert (session.state.value, session.program, session.place) == ("UNKNOWN", None, "UNKNOWN")
    assert session.coverage["claude"].startswith("silent")
    sock = meta_over(silent=every).socket("[ap:SOCK01]")
    assert (sock.status, sock.sessions) == ("UNKNOWN", ()) and sock.coverage["workflowy"].startswith("silent")
    with pytest.raises(NoSuchProgram):                  # every source answered, and none has it
        meta_over().program("[ap:NOPE01]")
    with pytest.raises(NoSuchSocket):
        meta_over().socket("[ap:NOPE02]")


def test_a_handle_with_no_ap_core_names_no_session_by_socket_never_every_one():
    """[ap:72T3YU] item 2 (Leg 5's spec point 1), through the real Meta: a socket handle with no ``[ap:]`` core (an 8-hex
    node prefix, as telemetry's handles are) names no session by socket, on the index and on the fresh read: an empty
    list with its coverage saying why, never every session the index holds, and no backend is asked (a stamp whose
    socket is that bare text names nothing); an ``[ap:]`` handle still names its own; ``oc_meta.on_sockets`` (on its
    worker thread) asks only a handle that can name any."""
    import oc_meta
    node = "3f3754e2"
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    f["claude"].put(card(W1, socket="[ap:SOCK01]", parent=C1, busy=True))
    meta.step(T0)
    assert {r["id"] for r in index.sessions(meta.store)} == {C1, W1}
    f["records"].sockets[f"[ap:{node}]"] = {"name": "a node read by its 8-hex handle", "note": ""}  # Memory's key
    view = meta.socket(node)
    assert view.sessions == () and view.coverage["sessions"].startswith("none named: a handle with no [ap:] core")
    assert [s.id for s in meta.socket("[ap:SOCK01]").sessions] == [W1]
    assert oc_meta.on_sockets([node, "[ap:SOCK01]"], meta=meta) == ({W1}, [])
    fresh = meta_over(claude=[card(H1, socket=node), card(W1, socket="[ap:SOCK01]")])
    fresh.feeds["records"].sockets[f"[ap:{node}]"] = {"name": "the same node", "note": ""}
    view = fresh.socket(node)
    assert view.sessions == () and view.coverage["sessions"].startswith("none named")
    assert "claude" not in view.coverage or not view.coverage["claude"].startswith("ok: read now")   # never asked
    assert [s.id for s in fresh.socket("[ap:SOCK01]").sessions] == [W1]
    assert rules.socket_core(node) is None and rules.socket_core(f"{node}-0000-0000-0000-000000000000") is None
    assert rules.socket_core("[ap:sock01]") == rules.socket_core("SOCK01") == "SOCK01"


def test_budgets_a_pass_over_5000_cards_a_cold_and_an_indexed_program():
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", busy=True))
    for i in range(4999):
        f["claude"].put(card(f"cc-{i:08x}-0000-0000-0000-000000000000", program=P if i % 10 == 0 else None,
                             socket=f"[ap:S{i % 50:05d}]", busy=i % 7 == 0, created=T0 + i))
    meta.feeds["claude"].changes = _all_pages(meta.feeds["claude"])
    began = time.monotonic()
    meta.step(T0)
    assert time.monotonic() - began < 1.0
    cold_meta, cold, _ = build()
    for i in range(500):
        cold["claude"].put(card(f"cc-{i:08x}-0000-0000-0000-000000000000", created=T0 + i))
    began = time.monotonic()
    assert cold_meta.program(P, fresh=True).handle == P
    assert time.monotonic() - began < 3.0
    began = time.monotonic()
    assert meta.program(P).conductor["session"] == C1
    assert time.monotonic() - began < 0.05


def _all_pages(port):
    real = port.changes
    return lambda since, limit: real(since, 5000)


def test_the_inbox_log_has_one_line_for_each_new_kind():
    import oc_inbox_agent
    base = {"at": T0, "program": P, "target": C1, "journal": True}
    lines = {kind: oc_inbox_agent.render_journal({**base, "event": kind, **fields}) for kind, fields in (
        ("seat.started", {"place": "PROGRAM", "role": "IMPL.primary", "key": "SOCK01"}),
        ("seat.ended", {"phase": "done"}), ("leg.changed", {"key": "[ap:SOCK01]", "status": "done",
                                                             "previous": "running", "heading": "## Result"}),
        ("conductor.seated", {"key": "-002"}), ("conductor.gone", {"cause": "its session is gone"}),
        ("timer.fired", {"rule": "context_watchdog"}), ("commitment.changed", {"key": "C-0041", "state": "armed"}),
        ("action.done", {"action": "start_seat", "outcome": "done", "to": "[ap:SOCK02]"}))}
    assert all(lines.values()) and set(lines) == set(rules_kinds()) - {"steer.arrived", "socket.landed", "seat.halted",
                                                                       "seat.gone", "seat.failed", "seat.rested",
                                                                       "seat.stalled", "seat.waiting"}
    assert "running → done" in lines["leg.changed"] and "seated Conductor -002" in lines["conductor.seated"]


def rules_kinds():
    from engine.store import EVENT_KINDS
    return EVENT_KINDS


def test_a_cold_start_indexes_every_session_and_announces_only_the_new():
    meta, f, _ = build()
    f["claude"].put(card(C1, title=f"{P}-001 · Demo", created=T0 - 3600, last_input_uuid="old"))
    meta.step(T0)                                                   # cold: indexed, never announced
    assert meta.changes().events == () and meta.session(C1).program == P
    f["claude"].put(card(W1, socket="[ap:SOCK01]", created=T0 + 1))
    meta.step(T0 + 5)
    assert [(e.kind, e.session) for e in meta.changes().events] == [("seat.started", W1)]
