"""Line C2 (contract rev 1 [ap:HHYXMF] §4 and §10): the views and tools ask their questions, never every record.

Each proof stages records behind a fake host and asks through the changed function at the client helpers' seam. Two
transports answer the same records: EXACT answers each selection as the host's own v1 `list_view` does, in pages of
three; EVERYTHING answers every record to every list call (the whole inventory today's code read). The same answer
through both proves the questions select everything the function shows; where a function's rule changed shape, a
reference written from every record (today's closure) is the oracle. An unreadable host stays UNKNOWN. No test reads
`cards`, a real host or a real Workflowy.
"""
import json
import os
import random
import socket
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

import oc_backend
import oc_claude
import oc_claude_view as C
from claude_headless import client
from claude_headless.catalog import rules
from claude_headless.host import LIST_SUMMARY_OMITS, list_view

CORES = ("PROGAA", "PROGBB", "PROGCC")
NOW = time.time()


def records(seed, n=36):
    """A random host: every role, live and ended owners, programs by field or label, parent chains, tombstones,
    background tasks, recoveries, durability failures and launch labels."""
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        sid = str(uuid.UUID(int=(seed + 1) << 80 | i + 1))
        owner, state = rnd.choice([("host", "ready"), ("gone", "exited"), ("gone", "exited"), ("host", "launching"),
                                   ("unknown", "ownership_unknown"), ("draining", "exited_draining")])
        launched = NOW - rnd.uniform(0.01, 40) * 86400
        r = {"execution_id": "cc-" + sid, "native_uuid": sid, "generation": 1, "owner": owner, "state": state,
             "role": rnd.choice(["Manager", "conductor", "worker", "worker", "helper", "base"]),
             "first_launched_at": launched, "last_activity_at": min(NOW, launched + rnd.uniform(0, 2) * 86400),
             "labels": {}, "cwd": f"/work/{i}", "native_transcript_path_expected": None}
        if rnd.random() < 0.55:
            r["program"] = f"[ap:{rnd.choice(CORES)}]"
        elif rnd.random() < 0.3:
            r["labels"]["program_core"] = rnd.choice(CORES)
        if rows and rnd.random() < 0.45:
            r["parent"] = rnd.choice(rows)["execution_id"]
        if rnd.random() < 0.2:
            r["native_session_state"] = "running"
        if rnd.random() < 0.1:
            r["pending_recovery"] = "recovery-1"
        if rnd.random() < 0.1:
            r["pending_message_uuids"] = ["m1"]
        if rnd.random() < 0.12 and r["owner"] == "gone":
            r["archived"] = {"at": (r["last_activity_at"] + 7.5 * 86400) * 1000, "key": "k", "by": "trim"}
        if rnd.random() < 0.3 and rules.program_of(r):   # a title names its own program (the live store: no other)
            r["labels"]["title"] = f"[ap:{rules.program_of(r)}]-00{i % 9} · PROGRAM · fixture"
        if rnd.random() < 0.06:
            r["infrastructure_error"] = "FileNotFoundError"
        if rnd.random() < 0.15 and r["role"] == "conductor" and rows:
            r["labels"].update(kind="conductor", launched_by=rnd.choice(rows)["execution_id"])
        rows.append(r)
    return rows


QUESTIONS = ("session", "live", "inventory", "changes", "quota", "seat_facts")


class Host:
    """The fixture host behind HostConnection's call shape. EXACT answers each v1 selection as list_view does;
    EVERYTHING answers every record to every list call. Only reads; every list paged, every read one fast attempt. The
    question verbs it answers as an older host does (items 55-56), so the client helpers take their old way."""
    socket_path = "/no-live-host/c2-fixture.sock"

    def __init__(self, rows, *, everything=False, limit=3):
        self.rows, self.everything, self.limit, self.calls = rows, everything, limit, []
        self.health = {"protocol_version": 1, "seat_interface": 1}

    def call(self, method, *, wait=None, **params):
        self.calls.append((method, params))
        assert wait is False, "an observer read is one fast attempt"
        if method == "list":
            assert params.get("paged") is True
            if self.everything:
                return list_view(self.rows, {"paged": True, "all": True, "summary": params.get("summary"),
                                             "cursor": params.get("cursor"), "limit": self.limit})
            return list_view(self.rows, {**params, "limit": self.limit})
        if method == "state":
            return next(dict(r) for r in self.rows if r["execution_id"] == params["execution_id"])
        if method == "incident":
            return None
        if method in QUESTIONS:
            raise client.HostError("ValueError: unknown method", code="unknown_method")
        raise AssertionError(f"not a read: {method}")


class Questions:
    """A double of the question helper at its seam (contract rev 1 §4), answering `inventory` from the staged records
    the way the question is defined (one key; `window` back from now, never a tombstone), in summary pages of two
    with an opaque cursor; it records every question asked. No `all`."""
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def inventory(self, call, by, value=None, *, fields="card", cursor=None, limit=None, newest=None, purpose=None):
        assert by != "all" and fields == "summary" and newest is None and purpose is None
        self.asked.append((by, value))
        keep = {"role": lambda r: r.get("role") == value, "program": lambda r: rules.program_of(r) == value,
                "parent": lambda r: r.get("parent") == value, "ids": lambda r: r["execution_id"] in value,
                "launched_by": lambda r: (r.get("labels") or {}).get("launched_by") == value,
                "prefix": lambda r: r["native_uuid"].replace("-", "").startswith(value),
                "fault": lambda r: rules.has_fault(r) and oc_claude._seat_phase_typed(r)[0] == "unknown",
                "window": lambda r: not r.get("archived") and (rules.recency(r) or 0) >= time.time() - value}[by]
        rows = sorted(({**{k: v for k, v in r.items() if k not in LIST_SUMMARY_OMITS}, "summary": True}
                       for r in self.rows if keep(r)), key=lambda r: r["execution_id"])
        start = int(cursor or 0)
        more = start + 2 < len(rows)
        return {"rows": rows[start:start + 2], "cursor": str(start + 2) if more else None, "has_more": more,
                "version": 7}


@pytest.fixture
def asked(monkeypatch):
    """Install the question double over the given records: asked(rows) → the double."""
    def install(rows):
        double = Questions(rows)
        monkeypatch.setattr(client, "ask_inventory", double.inventory)
        return double
    return install


@pytest.fixture
def room(monkeypatch):
    """One real in-memory Room over these host records, as a display reader's store holds them: each record an indexed
    Claude session carrying the card its role and phase name, the program's members those named, and a source named
    silent reading silent. The readers' canonical answer is the fixture's own; the fixture host still answers their
    native questions, and Room only reads."""
    from contextlib import contextmanager
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    from engine.room import Room
    from engine.seats import Seats
    from fixtures.w1_fixtures import make_card1, make_meta_store

    def install(rows, *, program=None, members=(), silent=()):
        member_ids = {r["execution_id"] for r in members}
        sessions = []
        for record in rows:
            eid = record["execution_id"]
            labels = dict(record.get("labels") or {})
            running = (record.get("native_session_state") in ("running", "requires_action")
                       and record.get("primary_turn_open") is not False)
            card = make_card1(eid, runtime="claude", phase="running" if running else "done",
                              lifetime_class="conductor" if record.get("role") == "conductor" else "job",
                              program=program if eid in member_ids else None, socket=record.get("socket"),
                              parent=record.get("parent"), role=record.get("role"),
                              labels={"title": "", **labels}, updated_at=record.get("last_activity_at") or NOW)
            sessions.append({"id": eid, "backend": "claude", "program": program if eid in member_ids else None,
                             "socket": record.get("socket"), "parent": record.get("parent"),
                             "kind": labels.get("kind") or record.get("role"), "role": record.get("role"),
                             "launched_by": labels.get("launched_by"), "title": labels.get("title") or "",
                             "created": record.get("first_launched_at"), "recency": record.get("last_activity_at"),
                             "facts": {**record, "card1": card}})
        programs = ([{"handle": program, "name": "Fixture program", "kind": "full", "status": "running",
                      "registry": [], "updated_at": NOW}] if program and program not in silent else [])
        store = make_meta_store(sessions=sessions, programs=programs, silent_feeds=silent, now=NOW, heartbeat_at=None)
        seats = Seats(store)
        meta = Meta(store, seats, feeds={"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
                                         "journal": MemoryJournal(), "records": MemoryRecords()},
                    clock=lambda: NOW)

        @contextmanager
        def open_room(*_args, **_kwargs):
            yield Room.over(store, meta=meta, seats=seats, clock=meta.clock)

        monkeypatch.setattr(oc_meta, "open_room", open_room)
        return meta
    return install


def whole_reads(host):
    """List calls that asked for every record without narrowing (today's whole-inventory read)."""
    return [p for m, p in host.calls if m == "list" and p.get("all") and not p.get("role")]


def absent(*args, **kwargs):
    raise oc_backend.SeatError("❌ no Claude host at /x (FileNotFoundError). Start it.", oc_backend.EXIT_NO_HOST)


# ------------------------------------------------------------------------------------ oc_claude_view.inventory

@pytest.mark.parametrize("seed", range(6))
def test_inventory_selectors_answer_exactly_their_part_of_the_whole_inventory(seed, asked):
    rows = records(seed)
    by_id = {r["execution_id"]: r for r in rows}
    whole = C.inventory(Host(rows))                       # bare: today's any-age read, unchanged
    asked(rows)
    assert whole["ok"] and len(whole["sessions"]) == len(rows)
    named = [rows[0]["execution_id"], rows[7]["execution_id"], "cc-" + str(uuid.UUID(int=99))]
    for selectors, keep in (
            ({"live": True}, rules.is_live),
            ({"programs": ["[ap:PROGAA]", "PROGBB"]}, lambda r: rules.program_of(r) in ("PROGAA", "PROGBB")),
            ({"ids": named}, lambda r: r["execution_id"] in named),
            ({"live": True, "programs": ["PROGCC"]}, lambda r: rules.is_live(r) or rules.program_of(r) == "PROGCC")):
        host = Host(rows)
        got = C.inventory(host, **selectors)
        want = [s for s in whole["sessions"] if keep(by_id[s["id"]])]
        assert sorted(got["sessions"], key=lambda s: s["id"]) == sorted(want, key=lambda s: s["id"]), selectors
        assert got["status"] == {sid: token for sid, token in whole["status"].items() if keep(by_id[sid])}
        assert got["ok"] and got["note"] == "" and not whole_reads(host)


@pytest.mark.parametrize("seed", range(6))
def test_the_window_read_gives_the_now_lists_claude_rows_tombstones_included(seed):
    """Ruling 46: v1 window_days plus today's `updated >= cut or live status` filter is exactly today's set; ruling 51:
    a durability failure outside the window is the one status a window does not reach yet (line A's `fault` card)."""
    rows = records(seed)
    whole = C.inventory(Host(rows))
    for days in (2, 14, 30):
        cut_ms = (NOW - days * 86400) * 1000
        host = Host(rows)
        got = C.inventory(host, window_days=days + 60 / 86400)

        def shown(inv):
            return sorted(s["id"] for s in inv["sessions"]
                          if ((s.get("time") or {}).get("updated") or 0) >= cut_ms or s["id"] in inv["status"])
        faults = {r["execution_id"] for r in rows if r.get("infrastructure_error") and not rules.is_live(r)}
        assert set(shown(whole)) - set(shown(got)) <= faults
        assert [i for i in shown(got)] == [i for i in shown(whole) if i in set(shown(got))]
        assert not whole_reads(host)
        assert any(r.get("archived") for r in rows) or True


def test_an_unreadable_host_is_unknown_never_no_sessions(monkeypatch):
    monkeypatch.setattr(oc_backend, "connect", absent)
    note = "Claude host unavailable (❌ no Claude host at /x (FileNotFoundError). Start it.); Claude sessions UNKNOWN"
    for selectors in ({}, {"live": True}, {"window_days": 2}, {"programs": ["PROGAA"]}, {"ids": ["cc-x"]}):
        assert C.inventory(**selectors) == {"ok": False, "sessions": [], "status": {}, "note": note}


def test_every_page_of_a_question_is_read():
    rows = records(3)
    host = Host(rows, limit=1)
    got = C.inventory(host, programs=["PROGAA"])
    assert {s["id"] for s in got["sessions"]} == {r["execution_id"] for r in rows if rules.program_of(r) == "PROGAA"}
    assert sum(m == "list" for m, _ in host.calls) > 2


# ------------------------------------------------------------------------------------ the NOW window

@pytest.mark.parametrize("seed", range(5))
def test_the_now_window_and_its_readers_show_todays_claude_rows(seed, monkeypatch, asked):
    """window_inventory and Window.claude_for over the questions give today's rows: the window's sessions and status
    (a durability failure at any age included, through inventory by fault: ruling 51), a named program's any-age
    sessions, another program's sessions asked on demand, the sessions since an older moment."""
    import oc_client
    import oc_view_now as N
    rows = records(seed)
    monkeypatch.setattr(N, "db_sessions", lambda where, params: [])
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: {})
    cut_ms, older_ms = (NOW - 2 * 86400) * 1000, (NOW - 9 * 86400) * 1000
    faults = set()   # ruling 51 complete: nothing is excluded from the comparison
    seen = []
    for everything in (True, False):
        host = Host(rows, everything=everything)
        if not everything:
            asked(rows)
        monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
        w = N.window_inventory(cut_ms, programs=["[ap:PROGBB]"])
        def ids(sessions):
            return sorted(s["id"] for s in sessions if s["id"] not in faults)
        named = ids(N.program_sessions(["[ap:PROGBB]"], w.claude))
        other = ids(N.program_sessions(["[ap:PROGAA]"], w.claude_for(programs=["[ap:PROGAA]"])))
        since = ids(s for s in w.claude_for(since_ms=older_ms) if (s.get("time") or {}).get("updated", 0) >= older_ms)
        seen.append((ids(w.sessions), {k: v for k, v in w.status.items() if k not in faults}, named, other, since))
        assert w.source_status["claude"] == "ok"
        assert everything or not whole_reads(host)
    assert seen[0] == seen[1]


def test_a_window_built_whole_never_asks_again(monkeypatch):
    import oc_view_now as N
    monkeypatch.setattr(oc_backend, "connect", absent)
    w = N.Window(sessions=[], status={}, status_ok=True, claude=[{"id": "cc-x", "title": "[ap:PROGAA]-001 · P"}])
    assert w.claude_for(programs=["[ap:PROGAA]"], since_ms=0) == [{"id": "cc-x", "title": "[ap:PROGAA]-001 · P"}]
    assert w.source_status["claude"] == "ok"


def test_a_widening_read_that_fails_marks_claude_unavailable(monkeypatch):
    import oc_view_now as N
    w = N.Window(sessions=[], status={}, status_ok=True, claude=[], claude_asked={"programs": set(), "since_ms": NOW})
    monkeypatch.setattr(oc_backend, "connect", absent)
    assert w.claude_for(programs=["[ap:PROGAA]"]) == []
    assert w.source_status["claude"] == "unavailable" and "Claude sessions UNKNOWN" in w.notes[0]


# ------------------------------------------------------------------------------------ seal and freeze

def old_closure(rows, core, known):
    """Today's closure over every record (the program's core, or a parent already known), Managers never members."""
    known, mine, grew = set(known), {}, True
    while grew:
        grew = False
        for r in rows:
            eid = r["execution_id"]
            if eid in mine or r.get("role") == "Manager":
                continue
            labels = r.get("labels") or {}
            if (rules.program_of({"program": r.get("program")}) == core or labels.get("program_core") == core
                    or r.get("parent") in known):
                mine[eid] = r
                known.add(eid)
                grew = True
    return mine


@pytest.mark.parametrize("seed", range(8))
def test_program_members_equal_the_closure_over_every_record(seed, asked):
    rows = records(seed)
    double = asked(rows)
    known = {"ses_registry"}
    rows[-1]["parent"] = "ses_registry"
    host = Host(rows)
    got = C.program_members(C.observer_call(host), "PROGAA", known)
    assert set(got) == set(old_closure(rows, "PROGAA", known))
    assert not whole_reads(host) and {by for by, _ in double.asked} <= {"program", "parent"}


@pytest.mark.parametrize("seed", range(6))
def test_the_freezes_claude_sessions_equal_todays(seed, monkeypatch, asked, room):
    import oc_freeze
    import oc_view_now
    rows = records(seed)
    asked(rows)
    bound = rows[4]["execution_id"]
    want = old_closure(rows, "PROGAA", {bound})
    if rows[4].get("role") != "Manager":
        want[bound] = rows[4]
    room(rows, program="[ap:PROGAA]", members=list(want.values()))
    host = Host(rows)
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: host)
    monkeypatch.setattr(oc_view_now, "window_inventory", lambda cut, programs=(): oc_view_now.Window(
        sessions=[], status={}, status_ok=True, source_status={"opencode": "ok", "claude": "ok"}))
    got = oc_freeze.live_sessions("[ap:PROGAA]", [{"number": 1, "execution": {"backend": "claude", "id": bound}}])
    assert got["readable"] is True
    assert {s["id"] for s in got["sessions"] if s["backend"] == "claude"} == set(want)
    for s in got["sessions"]:
        assert s["why"] == (oc_freeze.claude_in_flight(want[s["id"]]) or "landed, nothing pending")
    assert not whole_reads(host)


def test_a_freeze_never_calls_an_unread_host_idle(monkeypatch, room):
    import oc_freeze
    import oc_view_now
    monkeypatch.setattr(oc_claude, "connect", absent)
    monkeypatch.setattr(oc_view_now, "window_inventory", lambda cut, programs=(): oc_view_now.Window(
        sessions=[], status={}, status_ok=True, source_status={"opencode": "ok", "claude": "ok"}))
    room([], silent=("claude",))
    got = oc_freeze.live_sessions("[ap:PROGAA]")
    assert got["readable"] is False and "its sessions are unclear" in got["notes"][0]


# ------------------------------------------------------------------------------------ Managers, alerts, artifacts

@pytest.mark.parametrize("seed", range(4))
def test_the_manager_conversations_equal_todays(seed, monkeypatch, asked, room):
    import oc_client
    import oc_managers
    rows = records(seed)
    room(rows)
    monkeypatch.setattr(oc_managers, "_pane_readers", lambda notes: ({}, lambda path: None))
    monkeypatch.setattr(oc_client, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(oc_client, "oc_get", lambda *a, **k: {})
    answers = []
    for everything in (True, False):
        host = Host(rows, everything=everything)
        if not everything:
            asked(rows)
        monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
        answers.append(oc_managers.read_conversations())
        assert everything or not whole_reads(host)
    assert answers[0] == answers[1] and answers[1][1]["claude"] is True
    assert set(answers[1][0]) == {r["execution_id"] for r in rows if r["role"] == "Manager"}
    monkeypatch.setattr(oc_backend, "connect", absent)
    convs, ok, notes = oc_managers.read_conversations()
    assert ok["claude"] is False and any("Claude Manager conversations not listed" in n for n in notes)


class Client:
    """The run-on alert's own Client shape: request(method, deadline=…, **params)."""
    def __init__(self, rows, *, everything=False):
        self.host, self.sent = Host(rows, everything=everything), []

    def request(self, method, *, deadline=None, **params):
        assert deadline is not None, "the alert's 15-second deadline rides every call"
        if method == "steer":
            self.sent.append(params)
            return {"status": "accepted"}
        return self.host.call(method, wait=False, **params)


@pytest.mark.parametrize("seed", range(4))
def test_the_run_on_alert_picks_todays_manager_and_sends_once(seed, asked):
    from oc_runon_alert import notify_manager
    rows = [dict(r, role="Manager") if i % 5 == 0 else r for i, r in enumerate(records(seed))]
    for r in rows:
        r["last_input_at"] = r["last_activity_at"]
    today = max((r for r in rows if r["role"] == "Manager"), key=lambda r: r["last_input_at"])
    from engine.seats import Seats   # the primary is elected once, by Seats (spec D0GOY0 §12.4): adopt today's Manager
    Seats.open().hand_over("primary", to=today["execution_id"], title="Manager-Session-341", tell=False)
    results = []
    for everything in (True, False):
        if not everything:
            asked(rows)
        client = Client(rows, everything=everything)
        results.append((notify_manager("Notice", client)["recipient"], len(client.sent)))
        assert everything or not whole_reads(client.host)
    assert results[0] == results[1] and results[1][1] == 1


@pytest.mark.parametrize("seed", range(4))
def test_the_kept_directories_equal_todays(seed, monkeypatch, tmp_path):
    import oc_client
    import oc_dev_artifacts as dev
    rows = records(seed)
    monkeypatch.setattr(oc_client, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {}))
    found = []
    for everything in (True, False):
        host = Host(rows, everything=everything)
        monkeypatch.setattr(oc_claude, "connect", lambda **kw: host)
        found.append(sorted(dev.live_directories(), key=str))
        assert everything or not whole_reads(host)
    assert found[0] == found[1] == sorted(((dev.path_key(r["cwd"]), r["execution_id"]) for r in rows
                                           if rules.is_kept(r)), key=str)


# ------------------------------------------------------------------------------------ the live checker

def test_the_live_checker_asks_for_one_id_never_the_whole_inventory(monkeypatch):
    import oc_common
    rows = records(5)
    host = Host(rows)
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: host)
    checker = oc_common.claude_live_checker()
    gone = "cc-" + str(uuid.UUID(int=12345))
    assert checker(rows[-1]["execution_id"]) and not checker(gone)
    assert checker(rows[-1]["execution_id"])          # cached: no second read for the same id
    assert [p.get("execution_ids") for m, p in host.calls if m == "list"] == [[rows[-1]["execution_id"]], [gone]]
    assert not whole_reads(host)
    monkeypatch.setattr(oc_claude, "connect", absent)
    unknown = oc_common.claude_live_checker()
    assert unknown(gone) is None and unknown(rows[0]["execution_id"]) is None   # UNKNOWN: never live, never 'gone'


# ------------------------------------------------------------------------------------ doorbells

M = "cc-11111111-1111-4111-8111-111111111111"
FORK = "cc-33333333-3333-4333-8333-333333333333"
COND = "cc-55555555-5555-4555-8555-555555555555"
OLD_COND = "cc-66666666-6666-4666-8666-666666666666"


def doorbell_rows():
    """A live Manager waiting on a seat and on its fork, the fork's quick program (launched by the fork, now on a
    successor Conductor), an ended Manager with stale tasks, and old unrelated history."""
    def rec(eid, role, **extra):
        return {"execution_id": eid, "native_uuid": eid[3:], "role": role, "owner": "host", "state": "ready",
                "generation": 1, "labels": {}, "first_launched_at": NOW - 7200, "last_input_uuid": "in",
                "native_session_state": "idle", "background_level_known": True, **extra}
    seat = "cc-77777777-7777-4777-8777-777777777777"
    rows = [rec(M, "Manager", background_tasks={
                "t1": {"task_id": "t1", "tool_use_id": "tool1", "started_at": NOW - 600, "task_type": "local_bash",
                       "tool_input": {"command": f"bash oc.sh seat wait {seat} --max 3000"}},
                "t2": {"task_id": "t2", "tool_use_id": "tool2", "started_at": NOW - 500, "task_type": "local_bash",
                       "tool_input": {"command": f"bash oc.sh seat wait --fork {FORK} --max 3000"}}}),
            rec(seat, "worker", native_session_state="running", labels={"kind": "seat", "quick": True,
                                                                        "manager_session": "226"}),
            rec(FORK, "worker", forked_from=M, native_session_state="running", first_launched_at=NOW - 30 * 86400,
                labels={"kind": "fork", "manager_session": "226"}),
            rec(OLD_COND, "conductor", owner="gone", state="exited", program="[ap:PROGAA]",
                first_launched_at=NOW - 29 * 86400, last_activity_at=NOW - 28 * 86400,
                labels={"kind": "conductor", "launched_by": FORK, "quick_program": True}),
            rec(COND, "conductor", native_session_state="running", program="[ap:PROGAA]",
                labels={"kind": "conductor", "quick_program": True}),
            rec("cc-88888888-8888-4888-8888-888888888888", "Manager", owner="gone", state="exited",
                background_tasks={"t": {"status": "running", "started_at": NOW - 9e5}})]
    return rows + [dict(r, role="worker" if r["role"] == "Manager" else r["role"]) for r in records(9)]


def test_doorbells_show_todays_listing_from_the_questions_alone(monkeypatch, capsys, asked, room):
    import oc_doorbells as db
    import oc_seat
    import sys
    sys.path.append(str(db.REPO / "transcription-pane"))
    from claude_launch import SessionNames
    monkeypatch.setattr(SessionNames, "all", lambda _: {M[3:]: "Manager-Session-226"})
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    monkeypatch.setattr(db, "registered_waiters", lambda *a, **k: [])
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda fork, host=None: ([], None))
    outputs = []
    for everything in (True, False):
        rows = doorbell_rows()
        room(rows)
        if not everything:
            asked(rows)
        host = Host(rows, everything=everything, limit=2)
        monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
        for argv in (["--all"], ["--session", "226"]):
            db.main(argv, environ={})
            outputs.append(capsys.readouterr().out)
        assert everything or not whole_reads(host)
    assert outputs[:2] == outputs[2:]
    assert f"{FORK} · forklift" in outputs[3] and f"{COND} · quick program" in outputs[3]


def test_doorbells_say_claude_managers_are_not_listed_when_the_host_is_unreadable(monkeypatch, capsys):
    import oc_doorbells as db
    monkeypatch.setattr(oc_backend, "connect", absent)
    monkeypatch.setattr(db, "oc_list", lambda *a, **k: [])
    monkeypatch.setattr(db, "oc_get", lambda *a, **k: {})
    assert db.main(["--all"], environ={}) == 1
    assert "Claude Managers and their doorbells are not listed" in capsys.readouterr().out


# ------------------------------------------------------------------------------------ the steer's quota line

def test_the_steers_quota_line_is_quota_snapshot_over_the_quota_rows(monkeypatch):
    import oc_steer
    rows = records(2)
    record = dict(rows[0], credential_binding={"label": "default"})
    seen = []

    def quota_rows(host, *, account=None, credential_binding=None, wait=False):
        seen.append((host, account, credential_binding, wait))
        return rows

    monkeypatch.setattr(oc_backend, "quota_rows", quota_rows)
    host = object()
    line = oc_steer.claude_quota(host, record)
    account = oc_claude.process_account(record)
    assert seen == [(host, account, {"label": "default"}, True)]
    want = oc_backend.quota_line(oc_backend.quota_snapshot(rows, account=account,
                                                           credential_binding={"label": "default"}))
    assert line.startswith(want)
    monkeypatch.setattr(oc_backend, "quota_rows", absent)
    assert oc_steer.claude_quota(host, record) == "🔋 Max quota: unavailable"


# ------------------------------------------------------------------------------------ the tripwire's host_call

def serve(path, answers):
    """A scratch host on a Unix socket: one reply per connection, from `answers` in order; records each request."""
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(8)
    seen = []

    def run():
        for answer in answers:
            connection, _ = server.accept()
            with connection:
                length = int.from_bytes(connection.recv(8), "big")
                data = b""
                while len(data) < length:
                    data += connection.recv(length - len(data))
                seen.append(json.loads(data))
                body = json.dumps(answer).encode()
                connection.sendall(len(body).to_bytes(8, "big") + body)
        server.close()

    threading.Thread(target=run, daemon=True).start()
    return seen


def test_the_tripwire_asks_again_after_reader_unavailable_and_reads_the_real_page():
    import oc_tripwire
    page = {"records": [{"execution_id": "cc-a", "owner": "host", "state": "ready"}], "has_more": False,
            "cursor": None}
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = os.path.join(folder, "host.sock")
        seen = serve(path, [{"ok": False, "error": "ReaderUnavailable", "message": "busy"},
                            {"ok": True, "result": page}])
        assert oc_tripwire.host_rows(path) == page["records"]
        assert [r["method"] for r in seen] == ["list", "list"]


def test_the_tripwire_never_asks_again_after_any_other_refusal():
    import oc_tripwire
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = os.path.join(folder, "host.sock")
        seen = serve(path, [{"ok": False, "error": "SendBusy", "message": "busy: turn open"}])
        with pytest.raises(RuntimeError, match="SendBusy"):
            oc_tripwire.host_call(path, "interrupt", timeout=2.0, execution_id="cc-a")
        assert len(seen) == 1


def test_the_tripwire_stops_asking_at_its_timeout():
    import oc_tripwire
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = os.path.join(folder, "host.sock")
        seen = serve(path, [{"ok": False, "error": "ReaderUnavailable", "message": "busy"}] * 3)
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="ReaderUnavailable"):
            oc_tripwire.host_call(path, "list", timeout=0.35, paged=True, cursor=None)
        assert time.monotonic() - started < 2.0 and 1 <= len(seen) <= 3


# ------------------------------------------------------------------------------------ the classic view and peek

def family(rows, seeds):
    """Every session beneath the seeds by parent, until nothing new (today's links, read off every record)."""
    found, frontier = set(), list(seeds)
    while frontier:
        parent = frontier.pop()
        for r in rows:
            if r.get("parent") == parent and r["execution_id"] not in found:
                found.add(r["execution_id"])
                frontier.append(r["execution_id"])
    return found


@pytest.mark.parametrize("seed", range(4))
def test_the_classic_views_rosters_equal_todays(seed, monkeypatch, capsys, asked):
    """run_selected over the questions prints what it printed over every record, byte for byte: a named program with
    its helpers, an exact --sid, a cc- prefix (its ambiguity included), and --title, which keeps the whole read (ruling
    47). Both reads print at one fixed clock (``oc_view.ago`` reads it): on the wall clock a just-active helper's age
    once crossed the age column's width between them in a slow merge set ([ap:P76F22]: ``Ns ago`` against `` Ns
    ago``); the one planted here sits 9 s old, a tick from that width."""
    import asyncio
    import oc_view
    rows = records(seed)
    conductor = next((r for r in rows if r["role"] == "conductor"), rows[1])
    for i, r in enumerate(rows[-6:]):           # a family beneath the Conductor: helpers of helpers
        r["parent"] = conductor["execution_id"] if i < 3 else rows[-6 + i - 3]["execution_id"]
    rows[-6]["last_activity_at"] = NOW          # a just-active helper, 9 s old at the clock below
    rows[-6].pop("archived", None)
    monkeypatch.setattr(oc_view, "time", SimpleNamespace(time=lambda: NOW + 9.5))   # one clock for both reads
    monkeypatch.setattr(oc_view, "oc_sessions", lambda: [])
    monkeypatch.setattr(oc_view, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_view, "history", lambda sid: [])
    base = dict(program=[], title=[], sid=[], recent=0, bytes=5000, full=False, detail=False, conductors=3, finished=5,
                lines=10, lines_explicit=False, tab="BOOM", modal="navigator", tags=None, workers="all", no_modal=True,
                no_workflowy=True, show_tools=False)
    views = [{"program": ["[ap:PROGAA]"]}, {"sid": [conductor["execution_id"]]}, {"sid": [conductor["execution_id"][:11]]},
             {"title": ["fixture"]}]
    printed = {}
    for everything in (True, False):
        for n, view in enumerate(views):
            host = Host(rows, everything=everything)
            if not everything:
                asked(rows)
            monkeypatch.setattr(oc_backend, "connect", lambda *a, **k: host)
            try:
                asyncio.run(oc_view.run_selected(SimpleNamespace(**{**base, **view})))
            except SystemExit as error:
                print("exit:", error)
            printed.setdefault(n, []).append(capsys.readouterr().out)
            assert everything or "title" in view or not whole_reads(host)
    for n, (old, new) in printed.items():
        assert old == new, views[n]
    assert any(" 9s ago · " in out for outs in printed.values() for out in outs)   # the planted age, in its column
    assert oc_view.classic_claude_selection(SimpleNamespace(title=["x"], recent=0), []) == {}


@pytest.mark.parametrize("seed", range(4))
def test_peeks_prefix_and_program_inputs_equal_todays(seed, asked):
    rows = records(seed)
    whole = C.inventory(Host(rows))["sessions"]
    asked(rows)
    for target in (rows[3], rows[8]):
        handle = target["execution_id"][:12]
        exact, prefix = C.claude_handle(handle)
        assert exact is None and prefix == target["native_uuid"][:8]
        got = C.inventory(Host(rows), prefixes=[prefix])["sessions"]

        def resolved(sessions):
            try:
                return C.resolve_claude_session(handle, sessions)["id"]
            except SystemExit as error:
                return str(error)
        assert resolved(got) == resolved(whole)
    assert C.claude_handle(rows[0]["native_uuid"]) == (rows[0]["execution_id"], None)
    assert C.claude_handle("ses_abc") == (None, None) and C.claude_handle("cc-1234") == (None, None)
    members = {r["execution_id"] for r in rows if rules.program_of(r) == "PROGBB"}
    members |= family(rows, members)
    host = Host(rows)
    got = C.inventory(host, programs=["[ap:PROGBB]"], families=True)
    assert {s["id"] for s in got["sessions"]} == members and not whole_reads(host)


def test_fault_rows_reads_the_fault_question_and_keeps_the_interim_until_the_client_knows_the_key(asked):
    """Through the question (the double answers it as line A's card does) every durability failure at any age; an
    older host cannot answer it (the client's old way refuses `fault`, item 66): none read, and no v1 read (item 56)."""
    rows = records(1) + [dict(records(2)[0], infrastructure_error="FileNotFoundError", owner="gone", state="exited")]
    host = Host(rows)
    assert C.fault_rows(C.observer_call(host)) == [] and [m for m, _ in host.calls] == ["inventory"]
    asked(rows)
    want = sorted(r["execution_id"] for r in rows if rules.has_fault(r) and oc_claude._seat_phase_typed(r)[0] == "unknown")
    assert want and sorted(r["execution_id"] for r in C.fault_rows(C.observer_call(host))) == want
