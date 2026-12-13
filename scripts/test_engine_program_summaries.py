"""Immutable W4-E Meta/Room acceptance tests, [ap:HO3JKL] rev 2, §9.1.

W4EWorld is a test-only fixture shared by the five immutable files. Production
connections always enter through Store; no fixture ever opens SQLite directly.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import inspect
import json
import os
from statistics import median
import time

import pytest

from engine import room as room_module
from engine import store as store_module
from engine.meta import Meta, _lifecycle, index, rules
from engine.meta import closes as close_state
from engine.meta.feeds import HostAntigravity, MemoryAntigravity, MemoryClaude, MemoryHistory, MemoryJournal, MemoryOpenCode, MemoryRecords
from engine.meta.views import coverage_state
from engine.room import Room
from engine.seats import Seats, tenures
from engine.store import Store, StoreError
from fixtures.w1_fixtures import T0, make_card1


PROGRAM_KINDS = (
    "program.changed", "prog.record_changed", "prog.wait_changed", "prog.sealed",
    "prog.reopened", "prog.seal_request_changed", "tenure.changed",
)
SESSION_KINDS = (
    "seat.started", "seat.ended", "leg.changed", "conductor.seated", "conductor.gone",
    "session.closed", "session.captured", "session.forgotten", "session.context",
    "steer.arrived", "session.changed", "tenure.changed", "program.changed",
)
ENVELOPE = {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}


def utc(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


class BatchRecords(MemoryRecords):
    """A real records-port shape, with controllable batch faults and optional ProgRecords backing."""
    def __init__(self, store=None, prog_type=None):
        super().__init__()
        del self.seals  # MemoryRecords deliberately has an instance dict, not a class method.
        self.store, self.prog_type = store, prog_type
        self.seal_entries = {}
        self.batch_error = None
        self.batch_calls = self.single_calls = 0

    def seals(self, handles=None, *, store=None):
        self.batch_calls += 1
        if self.batch_error is not None:
            raise self.batch_error
        stored = self.prog_type.seals_latest(store or self.store, handles=handles) if self.prog_type is not None else {}
        result = {**stored, **self.seal_entries}
        if handles is not None:
            wanted = {handle[4:-1] if handle.startswith("[ap:") else handle for handle in handles}
            result = {core: row for core, row in result.items() if core in wanted}
        return deepcopy(result)

    def seal(self, handle):
        self.single_calls += 1
        core = handle[4:-1] if handle.startswith("[ap:") else handle
        if core in self.seal_entries:
            return deepcopy(self.seal_entries[core])
        return self.prog_type.seal_get(self.store, handle) if self.prog_type is not None else None


class SingleRecords:
    """No class-level seals method, even though unknown instance attributes are hostile."""
    def __init__(self):
        self.single_calls = 0
        self.unknown_reads = []

    def __getattr__(self, name):
        self.unknown_reads.append(name)
        if name == "seals":
            raise AssertionError("The seals capability must be checked on the class")
        raise AttributeError(name)

    def seal(self, handle):
        self.single_calls += 1
        return None


class W4EWorld:
    """Private ext4 store plus real writer Meta and read-only Room, with deterministic source ports."""
    def __init__(self, tmp_path, monkeypatch, *, programs=1, members=2, backend="opencode", phase="running"):
        self.clock = Clock()
        engine_dir = tmp_path / "engine"
        monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
        assert os.environ.get("OC_ENGINE_DIR") == str(engine_dir)
        self.store = Store.open(engine_dir / "engine.sqlite3")
        self.path = self.store.path
        self.reader = None
        self.room = None
        index.ensure(self.store)
        tenures.ensure(self.store)
        close_state.ensure(self.store)
        # The mark gate fails closed until a store records its migrated_at; this fixture store is seeded, never
        # imported from a legacy mark file (the App's own follower reads marks on every cold lap).
        from engine.mark.store import MarkStore
        MarkStore(self.store).admit_fresh(ts=self.clock())
        self.seats = Seats(self.store)
        self.prog = None
        prog_type = None
        # The task pins the old main, while W4-E consumes locked W4-B after the join.
        # This is fixture setup for either tree, not a production fallback.
        if importlib.util.find_spec("engine.prog") is not None:
            from engine.prog import ProgRecords, ensure
            ensure(self.store)
            self.prog = ProgRecords(self.store, clock=self.clock)
            self.prog.mark_migrated(at=self.clock())
            prog_type = ProgRecords
        self.records = BatchRecords(self.store, prog_type)
        self.feeds = {"claude": MemoryClaude(), "opencode": MemoryOpenCode(),
                      "antigravity": HostAntigravity(MemoryAntigravity()), "journal": MemoryJournal(),
                      "records": self.records, "history": MemoryHistory()}
        self.handles = [f"[ap:P{n:05d}]" for n in range(programs)]
        self.ids = []
        self.sockets = [f"[ap:S{n:05d}]" for n in range(programs)]
        session_rows, tenure_rows = [], []
        prefix = {"opencode": "ses_", "claude": "cc-", "antigravity": "agy-"}[backend]
        with self.store.write("meta") as tx:
            for number, handle in enumerate(self.handles):
                state = "done" if phase == "mixed" and number % 4 in (1, 2, 3) else phase
                state = "running" if state == "mixed" else state
                records = {"card": {"state": "done"}} if phase == "mixed" and number % 4 == 1 else {}
                if phase == "mixed" and number % 4 == 2:
                    records["pause"] = {"paused_at": utc(T0 - 5), "by": "dan", "why": "Fixture pause",
                                        "via": "acceptance", "ref": None, "unpaused_at": None}
                program = {"handle": handle, "core": handle[4:-1], "root_id": f"root-{number}",
                           "name": f"Program {number}", "kind": "full" if number % 2 == 0 else "quick",
                           "status": "halted" if phase == "mixed" and number % 4 == 3 else "running",
                           "records": records, "registry": [], "version": 1,
                           "read_at": T0, "updated_at": T0}
                index.put_program(tx, program)
                self.records.roots[handle] = {"id": f"root-{number}", "name": program["name"],
                                               "note": "", "registry": [], "children": []}
                current = None
                for member in range(members):
                    sid = f"{prefix}p{number:05d}m{member:03d}"
                    self.ids.append(sid)
                    current = current or sid
                    card = make_card1(sid, program=handle, socket=self.sockets[number],
                                      role="conductor" if member == 0 else "worker",
                                      lifetime_class="conductor" if member == 0 else "job",
                                      phase=state, updated_at=T0 - 1000)
                    session_rows.append(_lifecycle({
                        "id": sid, "backend": backend, "program": handle, "socket": self.sockets[number],
                        "kind": "conductor" if member == 0 else "worker",
                        "role": "conductor" if member == 0 else "worker", "place": "PROGRAM",
                        "created": T0 - 1000, "recency": T0 - 1000, "updated_at": T0,
                        "tracked": 1, "busy": 0, "archived": 0,
                        "facts": {"card1": card},
                    }, now=T0))
                if current:
                    program.update(conductor=current, conductor_n=2)
                    index.put_program(tx, program)
                    for num, sid, ended in ((1, f"{prefix}pruned{number:05d}", True), (2, current, False)):
                        tenure_rows.append((f"program:{handle}", "conductor", num, "",
                                            f"Conductor {num}", sid, backend,
                                            "ended" if ended else "open", T0 - 1200,
                                            T0 - 1100 if ended else None,
                                            "ended" if ended else None, "backfill"))
                index.put_leg(tx, {"socket": self.sockets[number], "program": handle, "line": "Build", "leg": 1,
                                   "title": "Fixture socket", "status": "running" if state == "running" else "landed",
                                   "dispatched_at": T0 - 1000, "started_at": T0 - 1000,
                                   "worker": current, "read_at": T0, "noted": T0})
            index.put_sessions(tx, session_rows)
            # The fixture seeds canonical card/1 rows, so old-format backfills have no work.
            index.set_cursor(tx, "sessions.lifecycle6", "done", now=T0)
            index.set_cursor(tx, "sessions.lifecycle_a1_fix1", "done", now=T0)
        if tenure_rows:
            with self.store.write("seats") as tx:
                tx.executemany(
                    "INSERT INTO seats_tenures(scope,role,number,sub_ordinal,title,session,backend,state,"
                    "started_at,ended_at,ending,source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", tenure_rows)
        # Unrelated owner commits are intentional input noise, not another change signal.
        self.store.schema("desk.w4e_fixture", ((
            "CREATE TABLE IF NOT EXISTS desk_w4e_idle(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)",
        ),))
        self.mark_owner = next((name for name in ("mark", "marks") if name in store_module.MODULES), None)
        if self.mark_owner:
            self.store.schema(f"{self.mark_owner}.w4e_fixture", ((
                f"CREATE TABLE IF NOT EXISTS {self.mark_owner}_w4e_idle(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)",
            ),))
        self.beat()
        self.meta = Meta(self.store, self.seats, feeds=self.feeds, clock=self.clock,
                         watched=lambda: set(), snapshot=lambda: ("fixture", []))
        self.room = self.read_room()
        self.reader = self.room.store

    def beat(self):
        with self.store.write("engine") as tx:
            tx.execute("INSERT OR REPLACE INTO engine_heartbeat(id,pass,started_at,ended_at) VALUES (1,1,?,?)",
                       (self.clock(), self.clock()))
        with self.store.write("meta") as tx:
            for name in ("claude", "opencode", "antigravity", "workflowy"):
                prior = index.cursors(self.store).get(name) or {}
                value = prior.get("cursor")
                if value is None:
                    value = "memory:0" if name == "workflowy" else "0"
                index.set_cursor(tx, name, value, now=self.clock())
            index.set_cursor(tx, "opencode.history", "0", now=self.clock())
        with self.store.write("desk") as tx:
            tx.execute("INSERT OR REPLACE INTO desk_w4e_idle(id,value) VALUES (1,?)", (int(self.clock()),))
        if self.mark_owner:
            with self.store.write(self.mark_owner) as tx:
                tx.execute(f"INSERT OR REPLACE INTO {self.mark_owner}_w4e_idle(id,value) VALUES (1,?)",
                           (int(self.clock()),))

    def read_room(self):
        reader = Store.reader(self.path)
        seats = Seats(reader)
        meta = Meta(reader, seats, feeds=self.feeds, clock=self.clock,
                    watched=lambda: set(), snapshot=lambda: ("fixture", []))
        return Room.over(reader, meta=meta, seats=seats, clock=self.clock)

    def step(self):
        return self.meta.step(self.clock())

    def event(self, kind, program=None, **fields):
        with self.store.write(store_module.WRITERS[kind][0]) as tx:
            tx.event(kind, at=self.clock(), program=program, **fields)

    def patch_program(self, handle, **fields):
        row = index.program(self.store, handle)
        assert row is not None
        with self.store.write("meta") as tx:
            index.put_program(tx, {**row, **fields, "updated_at": self.clock()})

    def close(self):
        if self.room is not None:
            self.room.store.close()
            self.room = None
        self.store.close()


def require_core():
    """Assert contract-owned surfaces before building fixtures on the intentionally old base."""
    assert "handles" in inspect.signature(Room.programs).parameters, "W4-E Room.programs(handles=) is unbuilt"
    assert "include_work_facts" in inspect.signature(Meta.programs).parameters
    import engine.meta as meta_module
    assert callable(getattr(meta_module, "semantic_coverage_fingerprint", None))
    assert room_module.PROGRAM_CARD_EVENT_KINDS == PROGRAM_KINDS
    assert room_module.SESSION_EVENT_KINDS == SESSION_KINDS
    assert isinstance(room_module.PROGRAM_CARD_EVENT_KINDS, tuple)
    assert isinstance(room_module.SESSION_EVENT_KINDS, tuple)


@contextmanager
def traced(store):
    statements = []
    store.db.set_trace_callback(statements.append)
    try:
        yield statements
    finally:
        store.db.set_trace_callback(None)


def assert_read_only(statements):
    writes = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP")
    assert not [sql for sql in statements if sql.lstrip().upper().startswith(writes)]
    assert not [sql for sql in statements if
                "meta_program_summaries" in sql.lower() and "json_extract" in sql.lower()]


def drain_programs(room, **filters):
    rows, cursor, seen = [], None, set()
    while True:
        answer = room.programs(limit=137, cursor=cursor, include_sealed=True, **filters)
        assert set(answer) == ENVELOPE and answer["ok"] and answer["error"] is None, answer
        rows.extend(answer["items"])
        if not answer["has_more"]:
            assert answer["next_cursor"] is None
            return rows
        cursor = answer["next_cursor"]
        assert cursor and cursor not in seen
        seen.add(cursor)


def canonical_programs(world, **filters):
    views = world.room.meta.programs(include_work_facts=False)
    rows = [room_module._program_data(view) for view in views]
    rows = [row for row in rows if
            (not filters.get("running") or row["status"] == "running") and
            (filters.get("status") is None or row["status"] == filters["status"]) and
            (filters.get("kind") is None or row["kind"] == filters["kind"])]
    return sorted(rows, key=lambda row: (row["status"] != "running", row["program"]))


def summary_rows(world):
    return {row["handle"]: dict(row) for row in world.store.read("SELECT * FROM meta_program_summaries ORDER BY handle")}


def changed_events(world, since=0):
    return [dict(row) for row in world.store.read(
        "SELECT * FROM engine_events WHERE kind='program.changed' AND id>? ORDER BY id", (since,))]


def event_head(world):
    return int(world.store.read("SELECT MAX(id) FROM engine_events")[0][0] or 0)


def set_scheduled_wait(world, handle, due, *, wait_id="sw-1234abcd"):
    """Plant the locked W4-B durable wait shape, without starting a Mail worker."""
    assert world.prog is not None, "The locked W4-B producer is required at integration"
    body = {"id": wait_id, "wait_kind": "scheduled_event", "decision": None, "source": "typed",
            "ref": None, "reason": "Wait for the fixture event", "words": "Wait for the fixture event",
            "since": world.clock(), "due_at": due, "wake_key": f"prog-wait:{handle}:{wait_id}",
            "anchor": None, "ended": None, "from": None, "by": "dan"}
    with world.store.write("prog") as tx:
        tx.execute(
            "INSERT INTO prog_records(program,kind,id,subkind,opened_at,ended_at,ending,due_at,body,updated_at,version) "
            "VALUES (?,'wait',?,'scheduled_event',?,NULL,NULL,?,?,?,1)",
            (handle, wait_id, world.clock(), due, json.dumps(body), world.clock()))
        tx.event("prog.wait_changed", at=world.clock(), program=handle, wait_id=wait_id)
    return body


@pytest.mark.exclusive
def test_800_program_parity_speed_and_immediate_cross_module_overlay(tmp_path, monkeypatch):
    """Full canonical parity, derived-row rebuild, keyset speed, and both dirty-set branches."""
    require_core()
    world = W4EWorld(tmp_path, monkeypatch, programs=800, members=10, phase="mixed")
    try:
        assert len(index.programs(world.store)) == 800
        assert len(index.sessions(world.store)) == 8000
        assert world.reader.read_only is True
        before = world.reader.db.total_changes
        with traced(world.reader) as sql:
            assert drain_programs(world.room) == canonical_programs(world)
        assert_read_only(sql)
        assert world.reader.db.total_changes == before == 0
        assert index.program_summary_cursor(world.store) is None
        batch_before = world.records.batch_calls
        assert world.step()["errors"] == []
        assert world.records.batch_calls == batch_before + 1, "Materialization must reuse its one seal batch"
        expected = canonical_programs(world)
        assert drain_programs(world.room) == expected
        for filters in ({"running": True}, {"kind": "quick"}, {"status": "paused"}, {"status": "done"}):
            assert drain_programs(world.room, **filters) == canonical_programs(world, **filters)
        materialized = summary_rows(world)
        assert set(materialized) == set(world.handles)
        for data in expected:
            row = materialized[data["program"]]
            encoded = json.dumps(data, sort_keys=True, separators=(",", ":"))
            assert row["summary_json"] == encoded
            assert row["summary_sha256"] == hashlib.sha256(encoded.encode()).hexdigest()
            # Rev 2 A1: promoted integers come from counts; wire fields remain lists.
            assert isinstance(data["active_sessions"], list) and isinstance(data["open_legs"], list)
            assert type(row["active_sessions"]) is int
            assert type(row["open_legs"]) is int
            assert row["active_sessions"] == data["counts"]["active_sessions"]
            assert row["open_legs"] == data["counts"]["open_legs"]
            assert row["is_running"] == int(data["status"] == "running")
            assert row["paused"] == int(data["paused"])
            assert row["turn_live"] == (None if data["turn_live"] is None else int(data["turn_live"]))
            for column in ("status", "kind", "name", "quiet_since"):
                assert row[column] == data[column]
            for suffix in ("session", "number", "status"):
                assert row[f"holder_{suffix}"] == (data["holder"] or {}).get(suffix)
        # Measure steady-state pages without fixture setup, tracing, or canonical rebuilding in the timer.
        latencies = []
        batch_before = world.records.batch_calls
        for _ in range(9):
            start = time.perf_counter()
            page = world.room.programs(limit=20, include_sealed=True)
            latencies.append(time.perf_counter() - start)
            assert page["ok"] and len(page["items"]) == 20
        assert median(latencies) < 0.010, latencies
        assert world.records.batch_calls == batch_before + 9
        wanted = world.handles[:2]
        assert {row["program"] for row in world.room.programs(handles=wanted)["items"]} == set(wanted)
        snapshots = []
        original = world.reader.read_snapshot
        @contextmanager
        def snapshot():
            snapshots.append(True)
            with original():
                yield
        with monkeypatch.context() as patch:
            patch.setattr(world.reader, "read_snapshot", snapshot)
            assert world.room.programs(limit=20)["ok"]
        assert len(snapshots) == 1

        calls = []
        original_programs = world.room.meta.programs
        def programs(**kwargs):
            calls.append(kwargs)
            return original_programs(**kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(world.room.meta, "programs", programs)
            # All three cross-module causes are durable, real event rows before the next Meta.step.
            world.prog.record_seal_entry(wanted[0], sealed_at_ms=int(world.clock() * 1000),
                                         seal_ap="[ap:SEAL01]", by="acceptance", outcome="completed")
            world.event("prog.sealed", wanted[0], seal_ap="[ap:SEAL01]")
            world.patch_program(wanted[1], name="Changed before the keeper")
            world.event("prog.record_changed", wanted[1])
            target = world.handles[4]
            tenures.bind(world.store, world.seats.roles, scope=f"program:{target}", role="conductor",
                         to=world.ids[4 * 10 + 1], now=world.clock())
            batch_before = world.records.batch_calls
            assert world.room.programs(handles=wanted, include_sealed=True)["ok"]
            assert world.records.batch_calls == batch_before + 1, "The read-only overlay must reuse its seal probe"
            saved = summary_rows(world)
            with traced(world.reader) as sql:
                immediate = drain_programs(world.room)
            assert_read_only(sql)
            assert summary_rows(world) == saved  # Room's overlay never repairs the materialized table.
            assert immediate == canonical_programs(world)
            assert next(row for row in immediate if row["program"] == wanted[0])["status"] == "sealed"
            assert any(set(call.get("handles") or ()) == {*wanted, target} and
                       call.get("include_work_facts") is False for call in calls)
            calls.clear()
            dirty = world.handles[20:85]  # 65, crossing the contract's overlay branch boundary.
            with world.store.write("prog") as tx:
                for handle in dirty:
                    tx.event("prog.record_changed", at=world.clock(), program=handle)
            with traced(world.reader) as sql:
                assert world.room.programs(limit=200, include_sealed=True)["ok"]
            assert_read_only(sql)
            assert any(call.get("handles") is None and call.get("include_work_facts") is False for call in calls)

        assert world.step()["errors"] == []
        # Derived summaries and their cursor can be discarded without losing durable facts.
        with world.store.write("meta") as tx:
            tx.execute("DELETE FROM meta_program_summaries")
            tx.execute("DELETE FROM meta_cursors WHERE feed=?", (index.PROGRAM_SUMMARIES_CURSOR,))
        with traced(world.reader) as sql:
            assert drain_programs(world.room) == canonical_programs(world)
        assert_read_only(sql)
        assert world.step()["errors"] == []
        assert len(summary_rows(world)) == 800
        current = index.program_summary_cursor(world.store)
        with world.store.write("meta") as tx:
            index.set_program_summary_cursor(
                tx, event_id=current["event_id"], schema_version=999,
                coverage_fingerprint=current["coverage_fingerprint"], now=world.clock())
        with traced(world.reader) as sql:
            assert drain_programs(world.room) == canonical_programs(world)
        assert_read_only(sql)
        assert world.step()["errors"] == []
        assert index.program_summary_cursor(world.store)["schema_version"] == index.PROGRAM_SUMMARIES_SCHEMA_VERSION
        # A retained-event floor past the summary cursor also selects the read-only rebuild branch.
        for _ in range(4):
            world.event("alloc.policy_changed")
        head = event_head(world)
        with world.store.write("engine") as tx:
            tx.execute("DELETE FROM engine_events WHERE id < ?", (head,))
        with traced(world.reader) as sql:
            assert drain_programs(world.room) == canonical_programs(world)
        assert_read_only(sql)
        assert world.step()["errors"] == []
        assert index.program_summary_cursor(world.store)["event_id"] == event_head(world)
        # A program that disappears from current source/index state leaves no orphan summary.
        orphan = world.handles[-1]
        world.records.roots.pop(orphan)
        with world.store.write("meta") as tx:
            tx.execute("DELETE FROM meta_sessions WHERE program=?", (orphan,))
            tx.execute("DELETE FROM meta_legs WHERE program=?", (orphan,))
            tx.execute("DELETE FROM meta_programs WHERE handle=?", (orphan,))
        with world.store.write("seats") as tx:
            tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{orphan}",))
        head = event_head(world)
        assert world.step()["errors"] == []
        assert orphan not in summary_rows(world)
        assert any(event["program"] == orphan and json.loads(event["body"]).get("deleted") is True
                   for event in changed_events(world, head))
    finally:
        world.close()


def test_coverage_only_invalidation_recovery_and_zero_heartbeat_churn(tmp_path, monkeypatch):
    """Semantic coverage changes invalidate immediately; healthy timestamps do no summary work."""
    require_core()
    import engine.meta as meta_module
    fingerprint = meta_module.semantic_coverage_fingerprint
    healthy = {name: {"state": "ok", "at": T0, "as_of": T0} for name in meta_module.FEEDS}
    base_fp = fingerprint(healthy)
    assert len(base_fp) == 64 and all(char in "0123456789abcdef" for char in base_fp)
    semantic = {
        "feeds": {name: {"state": "ok", "never_read": False,
                         **({"incomplete": False, "floor": None} if name == "opencode" else {})}
                  for name in meta_module.FEEDS},
        "records": "ok", "index": "ok",
    }
    assert base_fp == hashlib.sha256(json.dumps(
        semantic, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    assert fingerprint({name: {**entry, "at": T0 + 5, "since": T0 + 2,
                                "started_at": T0 + 3, "ended_at": T0 + 4, "as_of": T0 + 5}
                        for name, entry in healthy.items()}) == base_fp
    for change in ({"state": "silent"}, {"state": "stale"}, {"state": "not_offered"},
                   {"never_read": True}, {"incomplete": True}, {"floor": T0 - 100}):
        changed = {**healthy, "opencode": {**healthy["opencode"], **change}}
        assert fingerprint(changed) != base_fp
    assert fingerprint(healthy, records_state="silent") != base_fp
    assert fingerprint(healthy, index_present=False) != base_fp

    world = W4EWorld(tmp_path, monkeypatch)
    try:
        handle = world.handles[0]
        assert world.step()["errors"] == []
        healthy_data = world.room.program(handle, index_only=True)["data"]
        assert healthy_data["turn_live"] is True
        initial = summary_rows(world)
        head = event_head(world)
        batch_before = world.records.batch_calls
        with traced(world.store) as sql:
            for _ in range(20):
                world.clock.now += 5
                world.beat()
                assert world.step()["errors"] == []
        assert world.records.batch_calls == batch_before + 20
        assert summary_rows(world) == initial
        assert changed_events(world, head) == []
        assert not [statement for statement in sql if
                    "meta_program_summaries" in statement and
                    statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))]

        # Change only a source-coverage row. No session/program row and no cross-module cause is written.
        entity_rows = [dict(row) for row in world.store.read("SELECT * FROM meta_sessions ORDER BY id")]
        cross_before = world.store.read("SELECT COUNT(*) FROM engine_events WHERE kind LIKE 'prog.%' OR kind='tenure.changed'")[0][0]
        with world.store.write("meta") as tx:
            index.set_silent(tx, "opencode", "Fixture backend silence", now=world.clock())
        for before_step in (True, False):
            if not before_step:
                # Keep that feed silent during the real pass, not merely until it polls again.
                with monkeypatch.context() as patch:
                    def silent():
                        raise ConnectionError("Fixture backend silence")
                    patch.setattr(world.feeds["opencode"], "active", silent)
                    world.step()
            detail = world.room.program(handle, index_only=True)
            listing = world.room.programs(handles=[handle])
            assert listing["ok"] and len(listing["items"]) == 1
            for key in room_module._program_data(world.room.meta.program(handle, index_only=True)):
                assert listing["items"][0][key] == detail["data"][key]
            assert listing["coverage"]["opencode"] == "silent"
            assert listing["stale"]
            assert listing["items"][0]["turn_live"] is None
            assert listing["items"][0]["holder"]["turn_live"] is not True
        assert [dict(row) for row in world.store.read("SELECT * FROM meta_sessions ORDER BY id")] == entity_rows
        assert world.store.read("SELECT COUNT(*) FROM engine_events WHERE kind LIKE 'prog.%' OR kind='tenure.changed'")[0][0] == cross_before
        assert any(event["program"] == handle for event in changed_events(world, head))
        silent_fp = summary_rows(world)[handle]["coverage_fingerprint"]
        assert silent_fp != initial[handle]["coverage_fingerprint"]

        recovered_head = event_head(world)
        world.clock.now += 5
        world.beat()
        # Recovery is truthful before materialization too.
        assert world.room.programs(handles=[handle])["items"][0]["turn_live"] is True
        assert world.step()["errors"] == []
        assert world.room.programs(handles=[handle])["items"][0] == room_module._program_data(
            world.room.meta.program(handle, index_only=True))
        assert summary_rows(world)[handle]["coverage_fingerprint"] == initial[handle]["coverage_fingerprint"]
        assert any(event["program"] == handle for event in changed_events(world, recovered_head))

        # Staleness, incomplete history, and records readability have no entity-row prerequisites either.
        for degrade, expected_state in (("stale", "stale"), ("incomplete", "ok")):
            world.clock.now += 5
            world.beat()
            assert world.step()["errors"] == []
            if degrade == "stale":
                world.clock.now += 301
            elif degrade == "incomplete":
                with world.store.write("meta") as tx:
                    index.set_cursor(tx, "opencode.history", str(int(T0 * 1000)), now=world.clock())
            with traced(world.reader) as reads:
                answer = world.room.programs(handles=[handle])
            assert_read_only(reads)
            canonical = room_module._program_data(world.room.meta.program(handle, index_only=True))
            assert answer["items"][0] == canonical
            assert answer["coverage"]["opencode"] == expected_state
    finally:
        world.close()


def test_scheduled_wait_dual_boundary_and_timed_pause_overlay_and_step(tmp_path, monkeypatch):
    """No traffic is needed at either wait boundary or at an explicitly timed pause expiry."""
    require_core()
    world = W4EWorld(tmp_path, monkeypatch, programs=4, members=1, phase="done")
    try:
        handle, live_handle, terminal_handle, pause_handle = world.handles
        due = T0 + 20
        set_scheduled_wait(world, handle, due)
        set_scheduled_wait(world, live_handle, due, wait_id="sw-2345bcde")
        set_scheduled_wait(world, terminal_handle, due, wait_id="sw-3456cdef")
        # Row 4 and Row 5 outrank a wait, including at both future boundaries.
        live_row = index.session(world.store, world.ids[1])
        live_card = make_card1(world.ids[1], phase="running", program=live_handle, socket=world.sockets[1])
        with world.store.write("meta") as tx:
            index.put_sessions(tx, [{**live_row, "facts": {"card1": live_card}}])
        terminal = index.program(world.store, terminal_handle)
        world.patch_program(terminal_handle, records={**terminal["records"], "card": {"state": "done"}})
        world.clock.now = due - 1
        world.beat()
        assert world.step()["errors"] == []
        assert summary_rows(world)[handle]["next_transition_at"] == due
        last_head = event_head(world)
        for at, next_boundary, wake_due, overdue in (
            (due - 1, due, False, False), (due, due + 600, True, False),
            (due + 599, due + 600, True, False), (due + 600, None, None, True),
        ):
            world.clock.now = at
            world.beat()  # Only healthy coverage clocks move; there is no new program/session/wait event.
            saved = summary_rows(world)
            with traced(world.reader) as sql:
                answer = world.room.programs(handles=[handle])
            assert_read_only(sql)
            detail = world.room.program(handle, index_only=True)
            data = answer["items"][0]
            for key in room_module._program_data(world.room.meta.program(handle, index_only=True)):
                assert data[key] == detail["data"][key]
            wait = data["scheduled_wait"]
            if wake_due is not None:
                assert wait["wake_due"] is wake_due
            assert wait["overdue"] is overdue
            assert data["status"] == ("waiting" if not overdue else detail["data"]["status"])
            if overdue:
                assert data["status"] != "waiting"
            assert summary_rows(world) == saved
            assert world.step()["errors"] == []
            assert world.room.programs(handles=[handle])["items"][0] == data
            assert summary_rows(world)[handle]["next_transition_at"] == next_boundary
            if at in (due, due + 600):
                assert any(event["program"] == handle for event in changed_events(world, last_head))
                last_head = event_head(world)
            assert world.room.program(live_handle, index_only=True)["data"]["status"] == "running"
            assert world.room.program(terminal_handle, index_only=True)["data"]["status"] == "done"
        settled = summary_rows(world)[handle]
        world.clock.now += 5
        world.beat()
        assert world.step()["errors"] == []
        assert summary_rows(world)[handle] == settled  # No perpetually due transition.

        until = world.clock() + 10
        row = index.program(world.store, pause_handle)
        pause = {"paused_at": utc(world.clock()), "until": until, "by": "dan", "via": "acceptance",
                 "why": "Explicitly timed pause", "ref": None, "unpaused_at": None}
        world.patch_program(pause_handle, records={**row["records"], "pause": pause})
        world.event("prog.record_changed", pause_handle)
        assert world.step()["errors"] == []
        assert summary_rows(world)[pause_handle]["next_transition_at"] == until
        pause_head = event_head(world)
        world.clock.now = until
        world.beat()
        before = summary_rows(world)
        with traced(world.reader) as sql:
            expired = world.room.programs(handles=[pause_handle])["items"][0]
        assert_read_only(sql)
        assert expired["paused"] is False
        assert expired == room_module._program_data(world.room.meta.program(pause_handle, index_only=True))
        assert summary_rows(world) == before
        assert world.step()["errors"] == []
        assert summary_rows(world)[pause_handle]["next_transition_at"] is None
        assert any(event["program"] == pause_handle for event in changed_events(world, pause_head))
        # Removing until is not another timed pause policy: Dan's pause is untimed.
        pause.pop("until")
        world.patch_program(pause_handle, records={**row["records"], "pause": pause})
        world.event("prog.record_changed", pause_handle)
        world.clock.now += 10**6
        world.beat()
        assert world.room.programs(handles=[pause_handle])["items"][0]["paused"] is True
    finally:
        world.close()


def test_lg106_seals_failure_sentinel_lg104_lg105_and_program_index_only_skip(tmp_path, monkeypatch):
    """All three seal outcomes, batched tenure absence, no discarded sessions, and changes recovery."""
    import engine.meta as meta_module
    assert hasattr(meta_module, "_SEALS_FAILED"), "W4-E must distinguish a failed seals batch from no batch method"
    require_core()
    assert hasattr(store_module, "ProgNotMigrated"), "The locked W4-B exception must be preserved"
    world = W4EWorld(tmp_path, monkeypatch, programs=3, members=2)
    try:
        failed = RuntimeError("Fixture batch read failed")
        world.records.batch_error = failed
        assert world.meta._seals() is meta_module._SEALS_FAILED
        views = world.meta.programs(include_work_facts=False)
        assert all(coverage_state(view.coverage.get("records")) == "silent" for view in views)
        assert world.records.single_calls == 0
        pending = store_module.ProgNotMigrated("Fixture cutover is pending")
        world.records.batch_error = pending
        with pytest.raises(store_module.ProgNotMigrated) as caught:
            world.meta._seals()
        assert caught.value is pending
        with pytest.raises(store_module.ProgNotMigrated) as caught:
            world.meta.programs(include_work_facts=False)
        assert caught.value is pending and world.records.single_calls == 0
        not_migrated = world.room.programs()
        assert not_migrated["ok"] is False
        assert not_migrated["error"]["code"] == "prog_migration_pending"
        single = SingleRecords()
        assert getattr(type(single), "seals", None) is None  # Rev 2 A3, never instance getattr.
        with monkeypatch.context() as patch:
            patch.setitem(world.meta.feeds, "records", single)
            assert world.meta._seals() is None
            assert len(world.meta.programs(include_work_facts=False)) == 3
        assert single.single_calls == 3
        assert "seals" not in single.unknown_reads
        world.records.batch_error = None

        with monkeypatch.context() as patch:
            def forbidden(*args, **kwargs):
                pytest.fail("A lean Room listing performed unused work-fact or wait projection")
            patch.setattr(rules, "qualifying_optimizer_work", forbidden)
            patch.setattr(rules, "clock_passes", forbidden)
            patch.setattr(world.meta, "waits", forbidden)
            assert len(world.meta.programs(include_work_facts=False)) == 3
        # The empty requested set is the same early-return boundary as an empty program table.
        with monkeypatch.context() as patch:
            def forbidden(*args, **kwargs):
                pytest.fail("An empty program listing read seals, catalog, or a grouped source")
            patch.setattr(world.meta, "_seals", forbidden)
            import session_kinds
            patch.setattr(session_kinds, "catalog", forbidden)
            for name in ("legs_by_program", "sessions_by_program", "tenures_by_program"):
                if hasattr(index, name):
                    patch.setattr(index, name, forbidden)
            assert world.meta.programs(handles=[], include_work_facts=False) == []
            with world.store.write("meta") as tx:
                tx.execute("DELETE FROM meta_programs")
            assert world.meta.programs(include_work_facts=False) == []
        # Restore just the row fixtures, not any production implementation.
        for n, handle in enumerate(world.handles):
            with world.store.write("meta") as tx:
                index.put_program(tx, {"handle": handle, "kind": "full", "status": "running",
                                       "version": 1, "updated_at": T0, "records": {}})

        # LG-104: one program's member must not hide a different program's tenure reference.
        # LG-106: missing historical tenure IDs are read in chunks of at most 500.
        known_elsewhere = world.ids[2]
        with world.store.write("seats") as tx:
            tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{world.handles[0]}",))
            tx.executemany(
                "INSERT INTO seats_tenures(scope,role,number,sub_ordinal,title,session,backend,state,"
                "started_at,ended_at,ending,source) VALUES (?,'conductor',?,'',?,?,'opencode',?,?,?,?, 'backfill')",
                [(f"program:{world.handles[0]}", number + 1, f"Conductor {number + 1}",
                  f"ses_absent{number:04d}", "ended", T0 - 1200, T0 - 1100, "ended")
                 for number in range(1001)] +
                [(f"program:{world.handles[0]}", 1002, "Conductor 1002", known_elsewhere,
                  "open", T0 - 1000, None, None)])
        index_calls = []
        original_sessions = index.sessions
        def sessions(store, **kwargs):
            if kwargs.get("ids") is not None:
                index_calls.append(tuple(kwargs["ids"]))
            return original_sessions(store, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(index, "sessions", sessions)
            projected = world.meta.programs(include_work_facts=False)
        first = next(view for view in projected if view.handle == world.handles[0])
        holder = next(row for row in first.tenures if row["number"] == 1002)
        assert holder["session"] == known_elsewhere and holder["live"] is True
        assert holder["phase"] == "running" and holder["lifecycle_state"] == "open"
        assert any(known_elsewhere in ids for ids in index_calls)
        assert all(len(ids) <= 500 for ids in index_calls)
        assert len([sid for ids in index_calls for sid in ids if sid.startswith("ses_absent")]) == 1001
        index_calls.clear()
        with monkeypatch.context() as patch:
            patch.setattr(index, "sessions", sessions)
            live = world.meta._live(["ses_pruned"], rows={}, silent=set(), rows_complete=True)
            assert live("ses_pruned") is None
        assert index_calls == []

        calls = []
        original_program = world.room.meta.program
        def program(handle, **kwargs):
            calls.append(kwargs)
            return original_program(handle, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(world.room.meta, "program", program)
            answer = world.room.program(world.handles[0], sessions=True, index_only=True, limit=200)
        assert answer["ok"] and calls and all(call.get("sessions") is False for call in calls)
        assert len(answer["items"]) == 2
        # The exact canonical fork boundary is added without replacing existing session fields.
        sid = world.ids[0]
        row = index.session(world.store, sid)
        facts = {**row["facts"], "kind": "fork", "first_launched_at": T0 - 900}
        with world.store.write("meta") as tx:
            index.put_sessions(tx, [{**row, "facts": facts}])
        expected = rules.fork_boundary_epoch(facts)
        assert expected is not None
        detail = world.room.session(sid, index_only=True)["data"]
        assert detail["fork_at"] == expected
        assert set(("tenure", "conductor_n", "is_conductor", "fork_source")) <= set(detail)
        batch = world.room.sessions_by_id([sid])
        assert batch[sid]["fork_at"] == expected
        assert next(item for item in world.room.sessions(limit=200)["items"] if item["id"] == sid)["fork_at"] == expected
        assert next(item for item in world.room.program(world.handles[0], sessions=True, index_only=True,
                                                        limit=200)["items"] if item["id"] == sid)["fork_at"] == expected

        for _ in range(4):
            world.event("leg.changed", world.handles[0])
        head = event_head(world)
        with traced(world.reader) as sql:
            no_match = world.room.changes(since=0, kinds=("program.changed",), limit=100)
        assert_read_only(sql)
        assert no_match["items"] == [] and int(no_match["next_cursor"]) == head
        with world.store.write("engine") as tx:
            tx.execute("DELETE FROM engine_events WHERE id < ?", (head,))
        reset = world.room.changes(since=1, kinds=("program.changed",))
        assert reset["data"]["reset"] is True and int(reset["next_cursor"]) == head
    finally:
        world.close()


def test_concurrent_seal_and_reopen_arriving_mid_step_are_never_lost(tmp_path, monkeypatch):
    """WO-C2-1: a prog.sealed / prog.reopened committed after the pre-I/O seals probe is never cursored past.

    ``_observe_mirror_roots`` probes the seal index once, then reads roots; a transition committed inside that read
    window is invisible to the probe. Reusing it would materialize the pre-seal lifecycle and advance the summary
    cursor past the event, losing the transition until an unrelated change. The pass must re-probe once inside its
    ``Store.write("meta")`` transaction, while an idle pass (nothing after the probe) still spends exactly one probe.
    """
    require_core()
    world = W4EWorld(tmp_path, monkeypatch, programs=2, members=1)
    try:
        target, other = world.handles
        assert world.step()["errors"] == []
        assert summary_rows(world)[target]["status"] == "running"

        def mid_step(hook):
            """Patch the port's root read (after _seals(), before the meta tx) and run hook on its first call."""
            original = world.records.root
            fired = []

            def root(handle):
                if not fired:
                    fired.append(handle)
                    hook()
                return original(handle)

            return root, fired

        def transition(state=None):
            world.prog.record_seal_entry(
                target, sealed_at_ms=int(world.clock() * 1000),
                seal_ap=None if state == "reopened" else "[ap:SEAL01]",
                by="acceptance", outcome="completed", state=state)

        def assert_listing_matches():
            """The listed summary and Room.program's canonical detail agree on every published field."""
            item = world.room.programs(handles=[target], include_sealed=True)["items"][0]
            detail = world.room.program(target, index_only=True)["data"]
            assert item == room_module._program_data(world.room.meta.program(target, index_only=True))
            assert all(detail[key] == value for key, value in item.items()), item

        # A seal committed mid-step: the pre-I/O probe cannot see it; the in-tx re-probe must.
        root, fired = mid_step(transition)
        with monkeypatch.context() as patch:
            patch.setattr(world.records, "root", root)
            batch_before = world.records.batch_calls
            assert world.step()["errors"] == []
        assert fired == [target], "the hook must run inside _observe_mirror_roots"
        assert world.records.batch_calls == batch_before + 2, "one pass probe and exactly one in-tx re-probe"
        row = summary_rows(world)[target]
        assert (row["status"], row["is_running"]) == ("sealed", 0)
        assert_listing_matches()

        # The next idle pass neither repairs nor churns it: the summary already agrees with the canonical view.
        assert world.step()["errors"] == []
        assert summary_rows(world)[target] == row
        assert_listing_matches()

        # The symmetric reopen: the target is sealed now, so the hook rides ANOTHER program's root read.
        root, fired = mid_step(lambda: transition("reopened"))
        with monkeypatch.context() as patch:
            patch.setattr(world.records, "root", root)
            assert world.step()["errors"] == []
        assert fired == [other], "a sealed program is not observed; the reopen still lands mid-step"
        row = summary_rows(world)[target]
        assert (row["status"], row["is_running"]) == ("running", 1)
        assert_listing_matches()

        # Requirement 3: no transition after the probe -> exactly ONE probe per pass, 20 for 20 idle passes.
        world.clock.now += 5
        world.beat()
        assert world.step()["errors"] == []
        settled = summary_rows(world)
        batch_before = world.records.batch_calls
        for _ in range(20):
            world.clock.now += 5
            world.beat()
            assert world.step()["errors"] == []
        assert world.records.batch_calls == batch_before + 20
        assert summary_rows(world) == settled
    finally:
        world.close()
