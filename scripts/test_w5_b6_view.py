"""W5-B.6 Pillar 1: the batched NOW consumers read ONE indexed Room projection.

Every case builds a real engine index (the same stores, cards and Room the live keeper writes) and reads the
producers' own answers through ``Room``; nothing stubs the projection it measures. The estate is Dan-scale:
11,600+ sessions across 750 programs, every cohort a NOW window needs (live of any age, active since the cut, exact
native candidates, shell owners, and a brand-new id the index has not seen), then the same estate with a silent
backend to prove explicit UNKNOWN survives.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import oc_view_now as N
from engine.meta import Meta, index
from engine.meta.feeds import MemoryHistory, MemoryOpenCode
from engine.room import Room
from fixtures.w1_fixtures import make_card1, make_meta_store

pytestmark = pytest.mark.exclusive     # a wall-clock budget: run_tests.sh keeps it out of the parallel pass

T0 = 1_800_000_000.0
NOW_MS = int(T0 * 1000)
CUT_MS = NOW_MS - 48 * 3_600_000
CUT_S = CUT_MS / 1000.0
SESSIONS_TOTAL = 11_600
PROGRAM_TOTAL = 750
BUDGET_S = 5.0

PROGRAMS = [f"[ap:Q{i:05d}]" for i in range(PROGRAM_TOTAL)]
RUNNING = "ses_running_old"      # live now, started before the window: Room's running page alone names it
IN_WINDOW = "ses_in_window"      # done, active inside the window: the since cohort
NATIVE_OLD = "ses_native_old"    # done, older than the window, named by a native reader: sessions_by_id
SHELL_OLD = "ses_shell_old"      # done and old, holding a live shell: sessions_by_id + the shell waiting overlay
FRESH = "ses_fresh_new"          # born between keeper passes: absent from the index, probed fresh
UNRELATED = "ses_unrelated_old"  # indexed, old, named by nobody: must stay out (no full-table drain)


class _Cards:
    """ProgramCards' load()/all() seam: no 📇 card here says a kind, so the patched Meta read answers."""

    def load(self, core):
        return None

    def all(self):
        return {}


class _History(MemoryHistory):
    """History's archive adapter with the batched reads Room uses (MemoryHistory keeps the pruned rows)."""

    def pruned_for_programs(self, handles):
        return {handle: self.pruned(handle) for handle in handles}

    def program_members_summary(self, handles):
        out = {handle: {"ids": set(), "first_created_at": None} for handle in handles}
        for handle in handles:
            for row in self.pruned(handle):
                out[handle]["ids"].add(row["id"])
                if row.get("created") is not None:
                    previous = out[handle]["first_created_at"]
                    out[handle]["first_created_at"] = (row["created"] if previous is None
                                                       else min(previous, row["created"]))
        return out


def _row(sid, program, phase, recency, *, closed=False):
    return {"id": sid, "backend": "opencode", "program": program, "kind": "job", "role": "worker",
            "facts": {"card1": make_card1(sid, runtime="opencode", phase=phase, program=program,
                                          close_state="closed" if closed or phase == "done" else None,
                                          updated_at=recency)},
            "created": recency - 60, "recency": recency, "updated_at": recency}


def _native(sid, program, updated_ms):
    return {"id": sid, "title": sid, "agent": "worker", "metadata": {"program": program},
            "time": {"created": updated_ms - 60_000, "updated": updated_ms}}


def _world(monkeypatch, *, silent=(), programs=PROGRAM_TOTAL, sessions=SESSIONS_TOTAL):
    """A real index at Dan scale (11,600 sessions over 750 programs) and a real Room over it."""
    rows = [_row(RUNNING, PROGRAMS[0], "running", CUT_S - 3_600),
            _row(IN_WINDOW, PROGRAMS[1], "done", T0 - 60),
            _row(NATIVE_OLD, PROGRAMS[2], "done", CUT_S - 7_200),
            _row(SHELL_OLD, PROGRAMS[3], "waiting", CUT_S - 10_800),
            _row(UNRELATED, PROGRAMS[4], "done", CUT_S - 90_000)]
    for i in range(max(0, sessions - len(rows))):
        program = PROGRAMS[i % max(1, programs)]
        rows.append(_row(f"ses_bulk_{i:06d}", program,
                         "done", T0 - (i % 120) * 60 if i % 40 == 0 else CUT_S - 60 - (i % 5000) * 60))
    store = make_meta_store(sessions=rows,
                            programs=[{"handle": handle, "kind": "full"} for handle in PROGRAMS[:programs]],
                            silent_feeds=silent)
    feed = MemoryOpenCode([{"id": FRESH, "title": "fresh", "agent": "worker",
                            "metadata": {"program": PROGRAMS[0]},
                            "time": {"created": (T0 - 30) * 1000, "updated": T0 * 1000}}])
    feed.busy = {FRESH}
    meta = Meta(store, feeds={"opencode": feed, "history": _History({})}, clock=lambda: T0)
    return SimpleNamespace(store=store, meta=meta, room=Room.over(store, meta=meta, clock=lambda: T0),
                           feed=feed, rows=rows)


def _window_rows(world):
    """The window's native candidates as window_inventory hands them over: the OpenCode window and shell owners."""
    return ([{"id": FRESH}, {"id": RUNNING}, {"id": NATIVE_OLD}], {SHELL_OLD: [{"id": "sh-1"}]})


def _stub_native(monkeypatch, world):
    """The native readers around the projection (OpenCode SQL, Claude host, shells): the Room answer stays real."""
    def db(where, params):
        if where.startswith("id in"):
            return [_native(sid, PROGRAMS[0], NOW_MS - 60_000) for sid in params]
        return [_native(FRESH, PROGRAMS[0], NOW_MS), _native(IN_WINDOW, PROGRAMS[1], NOW_MS - 60_000)]
    monkeypatch.setattr(N, "db_sessions", db)
    monkeypatch.setattr("oc_client.oc_running_shells", lambda: {SHELL_OLD: [{"id": "sh-1"}]})
    monkeypatch.setattr("oc_claude_view.inventory",
                        lambda *a, **k: {"ok": True, "sessions": [], "status": {}, "note": ""})
    import program_cards
    monkeypatch.setattr(program_cards, "ProgramCards", lambda: _Cards())
    monkeypatch.setattr(program_cards, "pauses", lambda cores=None, **kw: {})
    import oc_pins
    import oc_seal_ledger
    import oc_meta
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    monkeypatch.setattr(oc_meta, "kinds", lambda handles, **kw: {})
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: world.meta)
    monkeypatch.setattr(N.time, "time", lambda: T0)     # NOW's clock is the fixture's, so the window is 48h
    monkeypatch.setattr(N, "history_sources", lambda: ({}, {}, None))
    monkeypatch.setattr(N, "mark_relays", lambda rows: None)
    monkeypatch.setattr("oc_relay_marker.relay_footer", lambda *a: [])


class _Calls:
    """Count one real Room's calls (the projection itself is untouched): the shape a batched read must have."""

    def __init__(self):
        self.calls = []

    def wrap(self, name):
        original = getattr(Room, name)

        def counted(room_self, *args, **kwargs):
            self.calls.append((name, args, kwargs))
            return original(room_self, *args, **kwargs)
        return counted

    def named(self, name, **match):
        return [call for call in self.calls
                if call[0] == name and all(call[2].get(key) == value for key, value in match.items())]


def _install(monkeypatch, names):
    calls = _Calls()
    for name in names:
        monkeypatch.setattr(Room, name, calls.wrap(name))
    return calls


def test_the_window_reads_only_its_five_cohorts_from_one_batched_room(monkeypatch):
    """All five cohorts come from one Room in bounded reads; an old session nobody names is never drained in."""
    world = _world(monkeypatch)
    calls = _install(monkeypatch, ("sessions", "sessions_by_id", "session"))
    candidates, shells = _window_rows(world)
    started = time.perf_counter()
    canonical, status, coverage = N._room_window_rows(candidates, shells, cut_ms=CUT_MS, room=world.room)
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S and world.store.read("SELECT COUNT(*) FROM meta_sessions")[0][0] >= SESSIONS_TOTAL
    # 1 · live of any age, 2 · active since the cut (both through Room's own index bounds).
    assert len(calls.named("sessions", running=True)) == 1
    assert len(calls.named("sessions", since=CUT_S)) == 1
    # 3 · the native candidates and shell owners in one batched id read; 4 · only the id that batch misses is fresh.
    assert len(calls.named("sessions_by_id")) == 1
    assert [call[1][0] for call in calls.named("session", fresh=True, index_only=False)] == [FRESH]
    # Every cohort is present with Room's own reading.
    assert canonical[RUNNING]["phase"] == "running" and status[RUNNING] == "busy"
    assert canonical[IN_WINDOW]["phase"] == "done"
    assert canonical[NATIVE_OLD]["state"] == "closed"
    assert status[SHELL_OLD] == "bg-wait"          # a live shell keeps an old, quiet session working
    assert canonical[FRESH]["state"] == "open" and status[FRESH] == "busy"
    assert UNRELATED not in canonical               # the full-table drain is gone, not merely faster
    assert coverage["opencode"]["state"] == "ok"
    assert 200 <= len(canonical) < SESSIONS_TOTAL // 10


def test_the_batched_consumers_cover_all_750_programs_without_per_program_reads(monkeypatch):
    """Programs, members and reach are each ONE indexed Room read over the whole 750-program estate."""
    world = _world(monkeypatch)
    _stub_native(monkeypatch, world)
    calls = _install(monkeypatch, ("sessions", "sessions_by_id", "session", "programs", "program_reach"))
    handles = list(PROGRAMS)
    reach_rows = [N.Row(("program", handle), "program", handle, handle, "finished", "", 0, [], None, None, None)
                  for handle in handles]
    window = N.Window([], {}, True, [], "database", room={"ok": True, "tokens": {}})
    started = time.perf_counter()
    info = N.room_inventory(CUT_MS, room=world.room)
    execution = N._program_execution(handles, room=world.room)
    members = N.program_sessions(handles[:20], room=world.room)
    N.program_reach(reach_rows, window, room=world.room)
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S
    assert info["ok"] is True and info["tokens"][RUNNING] == "busy" and info["tokens"][IN_WINDOW] == "idle"
    assert set(execution) == set(handles)                       # every listed program answered
    assert len(calls.named("programs", handles=handles)) == 1   # one batched programs() read, never 750
    assert len(calls.named("program_reach")) == 1               # one reach read, never a program_sessions drain
    assert len(calls.named("sessions", programs=handles[:20])) == 1
    assert len(members) > 100 and all(m["id"].startswith("ses_") for m in members)
    counted = sum(row.agents or 0 for row in reach_rows)
    assert counted == SESSIONS_TOTAL and all(row.first for row in reach_rows)
    assert all(row.agents_partial is False for row in reach_rows)


def test_build_now_opens_one_shared_room_and_loses_no_cohort(monkeypatch):
    """``oc.sh view``'s build: ONE Room for inventory, rows, completion and reach; the cohorts survive it."""
    world = _world(monkeypatch)
    _stub_native(monkeypatch, world)
    import oc_meta
    opened = []
    real_open_room = oc_meta.open_room

    import contextlib

    @contextlib.contextmanager
    def counted_open_room(*args, **kwargs):
        opened.append(1)
        with real_open_room(*args, **kwargs) as room:
            yield room

    monkeypatch.setattr(oc_meta, "open_room", counted_open_room)
    args = SimpleNamespace(since=None, program=[], verbose=False, all=False, records=False,
                           no_workflowy=True, summary=False)
    started = time.perf_counter()
    snapshot = asyncio.run(N.build_now(args))
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S
    assert len(opened) == 1                                   # build_now's one shared read-only Room
    window = snapshot.window
    assert window.room["ok"] is True and window.room["coverage"]["opencode"] == "ok"
    assert window.status[RUNNING] == "busy" and window.status[SHELL_OLD] == "bg-wait"
    assert window.status[FRESH] == "busy"                     # the fresh probe's own reading
    visible = {session["id"] for session in window.sessions}
    assert {RUNNING, IN_WINDOW, FRESH} <= visible
    assert window.source_status == {"opencode": "ok", "claude": "ok", "antigravity": "ok"}
    assert window.notes == []
    assert UNRELATED not in window.status


def test_the_forklift_relation_is_one_indexed_launcher_read(monkeypatch):
    """A job is a forklift only when a Conductor of any age names it: one launched_by read, never a helper fork."""
    from engine.store import Store
    lead, conductor, helper = "ses_joblead001", "ses_liftcond01", "ses_lifthelp01"
    rows = [{"id": sid, "backend": "opencode", "program": PROGRAMS[0], "kind": kind,
             "launched_by": lead if sid != lead else None,
             "facts": {"card1": make_card1(sid, runtime="opencode", phase="done", program=PROGRAMS[0],
                                           close_state="closed", updated_at=T0)},
             "created": T0 - 60, "recency": T0, "updated_at": T0}
            for sid, kind in ((lead, "seat"), (conductor, "conductor"), (helper, "helper"))]
    store = Store.memory()
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_sessions(tx, rows)
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            index.set_cursor(tx, backend, "0", now=T0)
        index.set_cursor(tx, "opencode.history", "0", now=T0)
        index.put_program(tx, {"handle": PROGRAMS[0], "kind": "full", "updated_at": T0, "version": 0})
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: T0), clock=lambda: T0)
    assert N._launched_by([lead], room=room) == {lead}
    assert N._launched_by([lead, "ses_nobody0001"], room=room) == {lead}
    assert N._launched_by([], room=room) == set()


def test_a_silent_backend_keeps_every_cohort_and_reads_explicit_unknown(monkeypatch):
    """A degraded OpenCode feed is said, never taken as idle or empty: rows stay, each reads UNKNOWN."""
    world = _world(monkeypatch, silent=("opencode",))
    _stub_native(monkeypatch, world)
    candidates, shells = _window_rows(world)
    canonical, status, coverage = N._room_window_rows(candidates, shells, cut_ms=CUT_MS, room=world.room)
    assert coverage["opencode"]["state"] == "silent"
    assert {RUNNING, IN_WINDOW, NATIVE_OLD, SHELL_OLD} <= set(canonical)
    assert status[RUNNING] == "unknown" and status[IN_WINDOW] == "unknown"
    assert UNRELATED not in canonical
    info = N.room_inventory(CUT_MS, room=world.room)
    assert info["ok"] is True and info["tokens"][IN_WINDOW] == "unknown"
    assert info["coverage"]["opencode"] == "silent"
    window = N.window_inventory(CUT_MS, room=world.room)
    assert window.source_status["opencode"] == "unavailable"
    assert any("UNKNOWN" in note for note in window.notes)
    assert any(session["id"] == IN_WINDOW for session in window.sessions)


def test_in_window_attention_and_unknown_are_kept_without_a_phase_or_degraded_full_scan(monkeypatch):
    world = _world(monkeypatch)
    ids = ("ses_attention_new", "ses_unknown_new")
    with world.store.write("meta") as tx:
        index.put_sessions(tx, [_row(ids[0], PROGRAMS[0], "attention", T0 - 5),
                                _row(ids[1], PROGRAMS[0], "unknown", T0 - 5)])
    calls = _install(monkeypatch, ("sessions", "session"))
    canonical, status, _ = N._room_window_rows([{"id": sid} for sid in ids], {}, cut_ms=CUT_MS, room=world.room)
    assert set(ids) <= canonical.keys()
    assert status[ids[0]] == "attention" and status[ids[1]] == "unknown"
    assert not calls.named("session", fresh=True)
    assert not calls.named("sessions", state="unknown")
    assert all("phase" not in call[2] for call in calls.named("sessions"))


def test_all_age_members_keep_pruned_history_without_native_display_rows(monkeypatch):
    world = _world(monkeypatch)
    handle = PROGRAMS[0]
    world.meta.feeds["history"].rows[handle] = [
        {"id": "ses_pruned_history", "backend": "opencode", "kind": "seat",
         "title": "Archived worker", "created": CUT_S - 1000, "pruned_at": T0 - 10}]
    monkeypatch.setattr(N, "db_sessions", lambda *args: [])
    found = N.program_sessions([handle], room=world.room)
    old = next(row for row in found if row["id"] == "ses_pruned_history")
    assert old["_room"]["state"] == "ended" and old["_room"]["end_reason"] == "trimmed"
    assert old["archived"] is True and old["metadata"]["program"] == handle
