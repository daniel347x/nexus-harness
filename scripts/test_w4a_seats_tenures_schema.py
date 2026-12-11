"""Immutable W4-A acceptance, P1: the tenure authority and its transactional writes.

Contract: [ap:97I8G7] rev 2, sections 6.1, 6.4, 7.2 and 9.1.
The remaining four acceptance files reuse only the offline ports below. Missing
W4-A surfaces are assertions in test bodies, never collection-time import errors.
No production module is replaced with a synthetic module.
"""
from __future__ import annotations

import ast
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import importlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading

import pytest
import yaml

from engine.meta import Meta, _lifecycle, index, rules
from engine.msg import Mail
from engine.room import Room
from engine.seats import Seats, load
from engine.seats import tenures
from engine.store import FILE_NAME, Store
from fixtures.w1_fixtures import make_card1, plant_heartbeat


SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
P = "[ap:W4AP01]"
SCOPE = f"program:{P}"
AUTH = "[ap:AUTH01]"
BRIEFS = ["[ap:BRIEF1]", "[ap:BRIEF2]"]
REPORT = "[ap:TE5SN4]"
C = "cc-11111111-1111-4111-8111-111111111111"
O = "ses_w4a_acceptance_0002"
N = "agy-33333333-3333-4333-8333-333333333333"
ADMIN = "cc-44444444-4444-4444-8444-444444444444"
NOW = 1_900_000_000.0
ENVELOPE = {"ok", "as_of", "coverage", "stale", "data", "items",
            "has_more", "next_cursor", "error"}
RETIRED = {
    "read_registry", "live_registry", "registry_from_note", "registry_rows",
    "cached_registry", "move_closed_rows", "close_part", "archive_parts",
    "history_rows", "merged_registry", "merge_rows", "registry_in_inventory",
    "archive_record", "archive_rows",
}
ACCEPTANCE = (
    "test_w4a_seats_tenures_schema.py",
    "test_w4a_backfill_mirror.py",
    "test_w4a_address_meta_room.py",
    "test_w4a_launch_bookkeeping_callers.py",
    "test_w4a_view_archive_callers.py",
)


def required(owner, name):
    value = getattr(owner, name, None)
    assert value is not None, f"W4-A missing: {owner.__name__}.{name}"
    return value


def production_module(name):
    assert importlib.util.find_spec(name) is not None, f"W4-A missing production module: {name}"
    return importlib.import_module(name)


def run(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


def raw_interface(note):
    """Parse the fixture's raw block without the production compatibility reader."""
    for body in re.findall(r"```(?:yaml|yml)\s*\n(.*?)```", note, re.S):
        value = yaml.safe_load(body)
        if isinstance(value, dict) and "program_interface" in value:
            return value["program_interface"]
    value = yaml.safe_load(note)
    return value.get("program_interface", {}) if isinstance(value, dict) else {}


def root_note(rows=(), *, archive=None, extra=""):
    value = {
        "schema_version": 1,
        "seed": {"kind": "job", "skyview": "[ap:SKY001]"},
        "state": None,
        "seal": None,
        "sessions": list(rows),
    }
    if archive is not None:
        value.update(sessions_archive=archive, sessions_archive_version=2)
    return ("Unrelated prose stays whole.\n```yaml\n"
            + yaml.safe_dump({"program_interface": value}, sort_keys=False)
            + "```\n" + extra)


def legacy_row(number, session, *, state="running", **changes):
    backend = rules.backend_of(session) if session else None
    row = {"number": number, "entry_action": "resume", "human_present": False,
           "authority": AUTH, "briefs": BRIEFS[:], "report": None, "state": state}
    if session:
        row["execution"] = {"backend": backend, "id": session,
                            "model": "openai/gpt-6.1-sol", "variant": "high"}
    else:
        row["opencode_session_id"] = None
    return {**row, **changes}


class Workflowy:
    """An exact-edit external port, with frozen history and recorded I/O."""

    def __init__(self, note=None):
        self.notes = {P: root_note() if note is None else note}
        self.names = {P: f"{P} PROGRAM · W4-A acceptance"}
        self.frozen = set()
        self.reads = []
        self.writes = []
        self.fail_edits = 0
        self.allow_archive_reads = False
        self.before_write = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        self.reads.append(handle)
        assert handle not in self.frozen or self.allow_archive_reads, (
            f"An operational caller read frozen registry history: {handle}")
        return self.names.get(handle, str(handle)), self.notes[handle]

    async def read_note_text(self, handle):
        name, note = await self.read_note(handle)
        return name + "\n" + note

    async def children(self, handle):
        return [{"uuid": h, "name": self.names.get(h, str(h)), "note": ""}
                for h in self.frozen] if handle == P else []

    async def call(self, family, verb, params):
        if verb in ("read", "scry"):
            handle = params.get("node_handle", params.get("root_handle"))
            if params.get("size_only"):
                return (f"{self.names.get(handle, handle)}\n"
                        f"[note: 1 lines, {len(self.notes[handle].encode('utf-8'))} bytes]")
            return await self.read_note_text(handle)
        if verb == "resolve":
            handle = params["node_handle"]
            return json.dumps({"uuid": handle, "ap_id": handle})
        if verb in ("peek", "dock.peek"):
            return json.dumps({"children": await self.children(params.get("dock_handle"))})
        assert verb == "edit", f"Unexpected Workflowy mutation: {family}.{verb}"
        handle = params["node_handle"]
        assert handle not in self.frozen, f"A frozen archive was edited: {handle}"
        assert handle == P, f"Only the program root mirror may change, not {handle}"
        if self.before_write:
            self.before_write()
        if self.fail_edits:
            self.fail_edits -= 1
            raise OSError("The fixture mirror edit failed before the write")
        before = self.notes[handle]
        if "note" in params:
            after = params["note"]
        else:
            search, replacement = params["note_search"], params["note_replace"]
            assert before.count(search) == 1, "The mirror edit must use its exact live source"
            after = before.replace(search, replacement, 1)
        self.notes[handle] = after
        self.writes.append((family, verb, copy.deepcopy(params)))
        return json.dumps({"success": True})


class World:
    """Real SQLite, Seats, Meta, Mail and Room; only external I/O is synthetic."""

    def __init__(self, tmp_path, monkeypatch, *, schema=True):
        assert not str(tmp_path).startswith("/mnt/"), "Use the runner's private ext4 tmp_path"
        self.path = tmp_path / "store" / FILE_NAME
        monkeypatch.setenv("OC_ENGINE_DIR", str(self.path.parent))
        monkeypatch.setenv("OC_ENGINE_SENDS", "off")
        self.store = Store.open(self.path)
        self.roles = load()
        if schema:
            tenures.ensure(self.store)
        index.ensure(self.store)
        Mail.ensure(self.store)
        # W2-B adds this real table after the pinned W2-A base. Its live pair is
        # fixture state in this private Store, never a live activation or a fake
        # replacement for an absent production module.
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_counters'"):
            with self.store.write("msg") as tx:
                tx.execute("UPDATE msg_counters SET value=1, text_value='live', updated_at=? "
                           "WHERE key='cutover_state'", (NOW,))
        plant_heartbeat(self.store, at=NOW)
        self.seats = Seats(self.store, self.roles)
        self.meta = Meta(self.store, feeds={}, clock=lambda: NOW)
        self.room = Room.over(self.store, meta=self.meta, seats=self.seats, clock=lambda: NOW)
        self.mail = Mail(self.store, self.seats, meta=self.meta, clock=lambda: NOW)
        self.wf = Workflowy()
        import oc_common
        monkeypatch.setattr(oc_common, "Workflowy", lambda *args, **kwargs: self.wf)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda *args, **kwargs: self.wf)
        self.room_reads = []
        with self.store.write("meta") as tx:
            for backend in ("claude", "opencode", "antigravity", "workflowy", "history", "opencode.history"):
                index.set_cursor(tx, backend, "0", now=NOW)
            index.put_program(tx, {"handle": P, "core": "W4AP01", "name": "W4-A acceptance",
                                   "kind": "full", "status": "running", "registry": [],
                                   "records": {}, "read_at": NOW, "updated_at": NOW, "version": 1})

    def close(self):
        self.store.close()

    def session(self, sid, *, state="open", program=P, socket=None, kind="conductor", **changes):
        card = make_card1(
            sid, program=program, socket=socket, role="conductor" if kind == "conductor" else "worker",
            lifetime_class="conductor" if kind == "conductor" else "job",
            phase="starting" if state == "starting" else "unknown" if state == "unknown" else "done",
            owner_gone=state == "closed", forgotten=state == "ended", updated_at=NOW,
            labels={"kind": kind, "accounting_owner": program} if program else {"kind": kind},
        )
        row = _lifecycle({
            "id": sid, "backend": rules.backend_of(sid), "program": program, "socket": socket,
            "kind": kind, "role": "conductor" if kind == "conductor" else "worker",
            "place": "CONDUCTOR" if kind == "conductor" else "WORKER", "title": "A misleading display title",
            "created": NOW - 100, "recency": NOW, "updated_at": NOW, "busy": 0,
            "tracked": 1, "archived": 0, "facts": {"card1": card}, **changes,
        }, now=NOW)
        with self.store.write("meta") as tx:
            index.put_sessions(tx, [row])
        return row

    def bind(self, sid=C, **kwargs):
        return required(tenures, "bind")(
            self.store, self.roles, scope=SCOPE, role="conductor", to=sid,
            **{"authority": AUTH, "briefs": BRIEFS, "entry_action": "resume",
               "human_present": False, "model": "openai/gpt-6.1-sol", "variant": "high",
               "now": NOW, **kwargs})

    def rows(self):
        return [dict(r) for r in self.store.read(
            "SELECT * FROM seats_tenures ORDER BY scope, role, number, sub_ordinal")]

    def install_room(self, monkeypatch):
        """Keep real queries, including paging, when a caller opens its own Room."""
        original_tenures = Room.tenures

        def observe(room, scope, **kwargs):
            self.room_reads.append((scope, dict(kwargs)))
            return original_tenures(room, scope, **kwargs)

        def opened(cls, path=None):
            reader = Store.reader(self.path if path is None else path)
            return cls.over(reader, meta=Meta(reader, feeds={}, clock=lambda: NOW), clock=lambda: NOW)

        def commands(cls, path=None):
            writable = Store.open(self.path if path is None else path)
            return cls.over(writable, meta=Meta(writable, feeds={}, clock=lambda: NOW), clock=lambda: NOW)

        monkeypatch.setattr(Room, "tenures", observe)
        monkeypatch.setattr(Room, "open", classmethod(opened))
        monkeypatch.setattr(Room, "open_commands", classmethod(commands))
        import oc_meta
        monkeypatch.setattr(oc_meta, "open_meta", lambda **_: self.meta)
        return self.room


@contextmanager
def world(tmp_path, monkeypatch, **kwargs):
    value = World(tmp_path, monkeypatch, **kwargs)
    try:
        yield value
    finally:
        value.close()


def no_legacy(paths, *, skip_classifier=True):
    """Negative postconditions from sections 6.5 and 14, over executable AST."""
    hits = []
    for relative in paths:
        path = REPO / relative
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

        def exempt(node):
            while node in parents:
                node = parents[node]
                if (skip_classifier and relative == "scripts/oc_view_story.py"
                        and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name == "_registry_fixture"):
                    return True
            return False

        for node in ast.walk(tree):
            if exempt(node):
                continue
            word = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
                    else node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    else None)
            if word in RETIRED:
                hits.append(f"{relative}:{node.lineno} {word}")
            if isinstance(node, ast.ImportFrom):
                hits.extend(f"{relative}:{node.lineno} imports {a.name}"
                            for a in node.names if a.name in RETIRED)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in (
                    "sessions_archive", "sessions_archive_version"):
                hits.append(f"{relative}:{node.lineno} archive authority key")
    assert not hits, "W4-A retired operational readers remain:\n" + "\n".join(hits)


def all_rows(room, scope=P, *, limit=2):
    rows, cursor, seen = [], None, set()
    while True:
        answer = room.tenures(scope, limit=limit, cursor=cursor, index_only=True)
        assert set(answer) == ENVELOPE and answer["ok"], answer
        rows.extend(answer["items"] or [])
        if not answer["has_more"]:
            return rows
        cursor = answer["next_cursor"]
        assert cursor and cursor not in seen, "Tenure pagination must make progress"
        seen.add(cursor)


def test_schema_migration_and_report_ap_check(tmp_path, monkeypatch):
    """P1.1 / F3: upgrade the real legacy schema rather than creating only fresh tables."""
    with world(tmp_path, monkeypatch, schema=False) as w:
        w.store.schema(tenures.SCHEMA_NAME, tenures.SCHEMA[:1])
        legacy = [
            ("inbox", 1, "Inbox-001", C, "claude", "[ap:OLD001]", 10.0, 20.0,
             "handover", None, "quick-ds41go-flash", "Old inbox"),
            ("inbox", 2, "Inbox-002", O, "opencode", "[ap:OLD002]", 20.0, None,
             None, 1, None, None),
        ]
        with w.store.write("seats") as tx:
            tx.executemany("INSERT INTO seats_tenures VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", legacy)
        tenures.ensure(w.store)
        columns = {r["name"]: dict(r) for r in w.store.read("PRAGMA table_info(seats_tenures)")}
        expected = (
            "scope role number sub_ordinal title session backend page dock_ap record_dock_uuid state "
            "started_at ended_at ending successor_of agent legacy_title source version report_ap "
            "briefs_json authority entry_action human_present model variant").split()
        assert set(columns) == set(expected), "W4-A missing: widened tenure columns / Migration 2"
        assert [c for c in expected if columns[c]["pk"]] == ["scope", "role", "number", "sub_ordinal"]
        assert [columns[c]["pk"] for c in ("scope", "role", "number", "sub_ordinal")] == [1, 2, 3, 4]
        assert columns["started_at"]["notnull"] == columns["ended_at"]["notnull"] == 0
        stored = w.rows()
        for old, new in zip(legacy, stored):
            for name, value in zip(
                    ("role", "number", "title", "session", "backend", "page", "started_at",
                     "ended_at", "ending", "successor_of", "agent", "legacy_title"), old):
                assert new[name] == value
            assert (new["scope"], new["sub_ordinal"], new["version"], new["source"], new["briefs_json"]) == (
                "", "", 1, "handover", "[]")
        assert [r["state"] for r in stored] == ["ended", "open"]
        ddl = w.store.read("SELECT sql FROM sqlite_master WHERE name='seats_tenures'")[0][0].lower()
        assert "substr" in ddl and "not glob" in ddl and "json_valid" in ddl and "json_type" in ddl
        indexes = {r["name"]: r["sql"] for r in w.store.read(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='seats_tenures'")}
        assert {"seats_tenures_open", "seats_tenures_scope_role",
                "seats_tenures_session", "seats_tenures_page"} <= indexes.keys()
        assert re.search(r"where\s+state\s*=\s*'open'", indexes["seats_tenures_open"], re.I)
        for good in (None, REPORT):
            with w.store.write("seats") as tx:
                tx.execute("UPDATE seats_tenures SET report_ap=? WHERE role='inbox' AND number=1", (good,))
                tx.execute("INSERT INTO seats_tenures(scope, role, number, title, session, backend, state, report_ap) "
                           "VALUES ('program:[ap:VALID1]', 'conductor', ?, 'A valid historical tenure', "
                           "?, 'claude', 'ended', ?)", (100 if good is None else 101, C, good))
        for bad in ("a", ":", "*", "[ap:]", "[ap:BAD ID]", "TE5SN4", "[ap:TE5SN4]x"):
            with pytest.raises(sqlite3.IntegrityError):
                with w.store.write("seats") as tx:
                    tx.execute("UPDATE seats_tenures SET report_ap=? WHERE role='inbox' AND number=1", (bad,))
            with pytest.raises(sqlite3.IntegrityError):
                with w.store.write("seats") as tx:
                    tx.execute("INSERT INTO seats_tenures(scope, role, number, title, session, backend, state, report_ap) "
                               "VALUES ('program:[ap:INVALID]', 'conductor', 100, 'An invalid report', "
                               "?, 'claude', 'ended', ?)", (C, bad))
        for bad in ("{}", "null", "1", '"text"', "not JSON"):
            with pytest.raises(sqlite3.IntegrityError):
                with w.store.write("seats") as tx:
                    tx.execute("UPDATE seats_tenures SET briefs_json=? WHERE role='inbox' AND number=1", (bad,))
        with w.store.write("seats") as tx:
            tx.execute("UPDATE seats_tenures SET ended_at=NULL WHERE role='inbox' AND number=1")
        assert tenures.holder(w.store, w.roles, "inbox").number == 2, "Openness is state, not a timestamp"
        for changes in (
                {"scope": "", "role": "inbox", "number": 3, "sub_ordinal": "", "state": "open"},
                {"scope": SCOPE, "role": "conductor", "number": 0, "sub_ordinal": "", "state": "ended"},
                {"scope": SCOPE, "role": "conductor", "number": 3, "sub_ordinal": "AA", "state": "ended"},
                {"scope": SCOPE, "role": "conductor", "number": 3, "sub_ordinal": "", "state": "running"}):
            row = {"title": "A duplicate or invalid tenure", "session": N, "backend": "antigravity", **changes}
            with pytest.raises(sqlite3.IntegrityError):
                with w.store.write("seats") as tx:
                    tx.execute(f"INSERT INTO seats_tenures({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                               tuple(row.values()))
        # A distinct program is not the standing inbox's unique-index namespace.
        first = w.bind(N, number=2, sub_ordinal="a", expect=0)
        assert first.open and first.version == 1 and first.sub_ordinal == "a"
        for bad in ("a", ":", "*", "[ap:]", "[ap:BAD ID]", "TE5SN4", "[ap:TE5SN4]x"):
            before = w.rows()
            with pytest.raises(ValueError):
                tenures.set_report(w.store, SCOPE, "conductor", 2, bad, sub_ordinal="a")
            assert w.rows() == before


@pytest.mark.exclusive
def test_bind_end_set_report_cas_and_version_bump(tmp_path, monkeypatch):
    """P1.2 / F1 / F2: competing real connections, stale writes and ended-row reports."""
    bind = required(tenures, "bind")
    conflict = required(tenures, "TenureConflict")
    missing = required(tenures, "TenureNotFound")
    assert issubclass(tenures.HandoverConflict, conflict)
    with world(tmp_path, monkeypatch) as w:
        first = w.bind(expect=0, dock_ap="[ap:DOCK01]", record_dock_uuid="tenure-record-uuid")
        assert (first.number, first.version, first.state, first.briefs, first.human_present) == (
            1, 1, "open", tuple(BRIEFS), False)
        assert first.to_dict()["record_dock_uuid"] == "tenure-record-uuid"
        for expected in ({"expect": 9}, {"expect": 0}, {"expect_session": N}):
            before = w.rows()
            with pytest.raises(conflict):
                w.bind(O, **expected)
            assert w.rows() == before
        gate = threading.Barrier(2)

        def race(sid):
            with Store.open(w.path) as connection:
                gate.wait(timeout=15)
                try:
                    result = bind(connection, w.roles, scope=SCOPE, role="conductor", to=sid,
                                  expect=1, expect_session=C, now=NOW + 1)
                    return ("bound", result.number)
                except conflict:
                    return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(race, sid) for sid in (O, N)]
            results = sorted(f.result(timeout=30) for f in futures)
        assert results == [("bound", 2), ("conflict", None)]
        rows = w.rows()
        assert [(r["number"], r["state"], r["version"]) for r in rows] == [
            (1, "ended", 2), (2, "open", 1)]
        current = rows[-1]["session"]
        for expected in ({"expect": 1}, {"expect_session": C}):
            before = w.rows()
            with pytest.raises(conflict):
                tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", **expected)
            assert w.rows() == before
        ended = tenures.end(w.store, w.roles, scope=SCOPE, role="conductor",
                            expect=2, expect_session=current, ending="sealed", now=NOW + 2)
        assert (ended.state, ended.version, ended.ending, ended.open) == ("ended", 2, "sealed", False)
        with pytest.raises(conflict):
            tenures.set_report(w.store, SCOPE, "conductor", 2, REPORT)
        updated = tenures.set_report(w.store, SCOPE, "conductor", 2, REPORT, expected_version=2,
                                     expected_report_ap=None)
        assert (updated.report_ap, updated.version) == (REPORT, 3)
        again = tenures.set_report(w.store, SCOPE, "conductor", 2, REPORT, expected_version=3)
        assert again.version == 3
        for options in (
                {"expected_version": 2}, {"expected_report_ap": "[ap:OTHER1]"},
                {}, {"overwrite": True}, {"overwrite": True, "expected_version": 2}):
            before = w.rows()
            with pytest.raises(conflict):
                tenures.set_report(w.store, SCOPE, "conductor", 2, "[ap:NEWREP]", **options)
            assert w.rows() == before
        with pytest.raises(conflict):
            tenures.set_report(w.store, SCOPE, "conductor", 2, REPORT, expected_version=2)
        replaced = tenures.set_report(w.store, SCOPE, "conductor", 2, "[ap:NEWREP]",
                                      overwrite=True, expected_version=3, expected_report_ap=REPORT)
        assert (replaced.version, replaced.report_ap) == (4, "[ap:NEWREP]")
        cleared = tenures.set_report(w.store, SCOPE, "conductor", 2, None, overwrite=True, expected_version=4)
        assert (cleared.version, cleared.report_ap) == (5, None)
        with pytest.raises(missing):
            tenures.set_report(w.store, SCOPE, "conductor", 99, REPORT)
        with pytest.raises(missing):
            tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=0)
        # The optional transaction belongs to the caller, including its rollback.
        before = w.rows()
        with pytest.raises(RuntimeError, match="Abort the composed write"):
            with w.store.write("seats") as tx:
                w.bind(O, expect=0, tx=tx)
                tenures.end(w.store, w.roles, scope=SCOPE, role="conductor", expect=3, tx=tx)
                raise RuntimeError("Abort the composed write")
        assert w.rows() == before


def test_bind_atomic_handover_notice_outbox_and_rollback(tmp_path, monkeypatch):
    """P1.3 / F7 / F10: a real Mail row shares the exact tenure transaction."""
    required(tenures, "bind")
    with world(tmp_path, monkeypatch) as w:
        w.bind(expect=0)
        assert not w.store.read("SELECT 1 FROM sqlite_master WHERE name='dk_decisions'")
        ask = w.mail.send(key="w4a-open-ask", kind="ask", sender="manager", recipient=SCOPE,
                          body="An unresolved acceptance question", authority="manager",
                          sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
                          when="now", program=P)
        admission = w.mail.send(
            key="w4a-unconsumed", kind="steer", sender="manager", recipient=SCOPE,
            body="An admission inherited by the successor", authority="manager",
            sender_actor="manager", sender_class="standing_role", author_kind="agent_steer",
            when="now", program=P)
        with w.store.write("msg") as tx:
            tx.execute("UPDATE msg_messages SET state='delivered', delivered_to=?, delivered_tenure=1, "
                       "delivered_scope=?, consumed_state='not_consumed' WHERE id=?", (C, SCOPE, admission["id"]))
            tx.execute("INSERT INTO msg_handover_obligations(message, scope, owner_scope, owner_tenure, "
                       "owner_session, state, opened_at) VALUES (?,?,?,?,?,'open',?)",
                       (admission["id"], SCOPE, SCOPE, 1, C, NOW))
        notice = (
            f"Open asks: M-{ask['id']}.\nUnconsumed admissions: M-{admission['id']}.\n"
            f'Inspect current state with oc.sh room program "{P}".')
        observed = []

        def send_inside(**kwargs):
            tx = kwargs.get("tx")
            assert tx is not None, "The handover notice requires the caller's outbox transaction"
            observed.append(kwargs)
            pending = tx.execute("SELECT state, version FROM seats_tenures WHERE scope=? AND number=1",
                                 (SCOPE,)).fetchone()
            assert tuple(pending) == ("ended", 2)
            assert tx.execute("SELECT state FROM seats_tenures WHERE scope=? AND number=2",
                              (SCOPE,)).fetchone()[0] == "open"
            return w.mail.send(**kwargs)

        statements = []
        w.store.db.set_trace_callback(statements.append)
        w.bind(O, expect=1, mail_send=send_inside, handover_notice=notice)
        w.store.db.set_trace_callback(None)
        assert len(observed) == 1
        wanted = {"key": f"handover:{SCOPE}:2", "kind": "notice", "when": "now",
                  "sender": SCOPE, "recipient": SCOPE, "program": P, "authority": "system",
                  # Conductor approval [ap:D8IYW4]: align section 6.4's token
                  # with the real closed Mail vocabulary, without widening it.
                  "sender_actor": "engine", "sender_class": "system", "author_kind": "system_notice"}
        assert {k: observed[0][k] for k in wanted} == wanted
        row = dict(w.store.read("SELECT * FROM msg_messages WHERE key=?", (wanted["key"],))[0])
        assert row["body"] == notice and row["state"] == "pending"
        begins = [i for i, sql in enumerate(statements) if sql.strip().upper().startswith("BEGIN")]
        commits = [i for i, sql in enumerate(statements) if sql.strip().upper() == "COMMIT"]
        tenure_writes = [i for i, sql in enumerate(statements)
                         if re.match(r"\s*(UPDATE|INSERT).*seats_tenures", sql, re.I)]
        notice_writes = [i for i, sql in enumerate(statements)
                         if re.match(r"\s*INSERT.*msg_messages", sql, re.I)]
        assert notice_writes and tenure_writes
        assert any(b < min(tenure_writes + notice_writes) <= max(tenure_writes + notice_writes) < c
                   and not any(b < x < c for x in begins if x != b) for b in begins for c in commits)
        before = w.rows()
        messages = [dict(r) for r in w.store.read("SELECT * FROM msg_messages ORDER BY id")]

        def failing_send(**kwargs):
            w.mail.send(**kwargs)
            raise RuntimeError("The injected Mail failure follows its insert")

        with pytest.raises(RuntimeError, match="injected Mail failure"):
            w.bind(N, expect=2, mail_send=failing_send, handover_notice=notice)
        assert w.rows() == before
        assert [dict(r) for r in w.store.read("SELECT * FROM msg_messages ORDER BY id")] == messages
        w.bind(N, expect=2, mail_send=send_inside, handover_notice=None)
        assert len(observed) == 1, "An empty handover snapshot must not call Mail.send"
        assert w.store.read("SELECT COUNT(*) FROM msg_messages WHERE kind='notice'")[0][0] == 1


def test_three_runtime_conductor_tenures_and_neon_standing_refusal(tmp_path, monkeypatch):
    """P1.4 / F8: the standing-role policy must not exclude a program's Neon Conductor."""
    required(tenures, "bind")
    with world(tmp_path, monkeypatch) as w:
        for number, sid in enumerate((C, O, N), 1):
            bound = w.bind(sid, expect=number - 1)
            assert (bound.number, bound.backend, bound.scope, bound.role) == (
                number, rules.backend_of(sid), SCOPE, "conductor")
            assert tenures.holds(w.store, w.roles, "conductor", sid, scope=SCOPE).ok is True
        retired = tenures.holds(w.store, w.roles, "conductor", C, scope=SCOPE)
        assert retired.ok is False and retired.tenure.number == 1 and retired.current.number == 3
        assert retired.refusal == f"You are retired: Conductor -003 holds {P}; end your turn."
        for role in ("inbox", "allocator", "watch"):
            before = w.rows()
            with pytest.raises(ValueError, match="Neon is forbidden"):
                tenures.bind(w.store, w.roles, scope="", role=role, to=N, expect=0)
            assert w.rows() == before
        inbox = tenures.hand_over(w.store, w.roles, "inbox", to=C, expect=0)
        assert inbox.title == "Inbox-001" and inbox.scope == ""
        tenures.hand_over(w.store, w.roles, "inbox", to=O, expect=1)
        assert tenures.holds(w.store, w.roles, "inbox", C).refusal == (
            "You are retired: Inbox-002 holds the inbox; end your turn.")
        tenures.stand_down(w.store, w.roles, "inbox")
        with pytest.raises(ValueError):
            tenures.stand_down(w.store, w.roles, "inbox")
        # Dan's adopted primary Manager is not a held/background standing worker.
        primary = tenures.bind(w.store, w.roles, scope="", role="primary", to=N,
                               title="Manager-Session-381-a", number=381, sub_ordinal="a",
                               dock_ap="[ap:MGR381]", source="backfill", expect=0)
        assert primary.backend == "antigravity" and primary.sub_ordinal == "a"
        assert tenures.holder(w.store, w.roles, "conductor", scope=SCOPE).session == N
        before = w.rows()
        for fields in ({"role": "inbox"}, {"sub_ordinal": "ab"}, {"briefs": [1]}, {"briefs": [""]}):
            args = {"scope": SCOPE, "role": "conductor", "to": O, "expect": 3, **fields}
            with pytest.raises(ValueError):
                tenures.bind(w.store, w.roles, **args)
            assert w.rows() == before


def test_typed_tenure_metadata_round_trip_and_normalization(tmp_path, monkeypatch):
    """P1's stable dataclass and SQL representation preserve the complete registry payload."""
    required(tenures, "bind")
    with world(tmp_path, monkeypatch) as w:
        value = w.bind(C, expect=0, number=7, sub_ordinal="c", title="Conductor -007-c",
                       page="[ap:PAGE07]", dock_ap="dock07", record_dock_uuid="record-seven",
                       agent="quick-sol61-max", report_ap="[ap:te5sn4]", briefs=tuple(BRIEFS),
                       human_present=True, authority="Dan authorized this handover", source="launch")
        assert (value.report_ap, value.dock_ap, value.briefs, value.human_present) == (
            REPORT, "[ap:DOCK07]", tuple(BRIEFS), True)
        assert (value.scope, value.role, value.number, value.sub_ordinal, value.version) == (
            SCOPE, "conductor", 7, "c", 1)
        row = w.rows()[0]
        assert row["human_present"] == 1 and json.loads(row["briefs_json"]) == BRIEFS
        projected = value.to_dict()
        for field in ("scope", "role", "number", "sub_ordinal", "title", "session", "backend",
                      "page", "dock_ap", "record_dock_uuid", "state", "version", "report_ap",
                      "authority", "entry_action", "model", "variant"):
            assert projected[field] == getattr(value, field)
        assert tenures.get(w.store, SCOPE, "conductor", 7, sub_ordinal="c") == value
        assert list(tenures.history(w.store, SCOPE, role="conductor")) == [value]
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            value.version = 99


def test_acceptance_files_preserve_guard_three(tmp_path):
    """Preservation proof: the new acceptance bytes obey the existing Store boundary."""
    from test_engine_guards import store_file_openers
    sample = tmp_path / "guard-proof"
    sample.mkdir()
    for filename in ACCEPTANCE:
        shutil.copyfile(SCRIPTS / filename, sample / filename)
    assert store_file_openers(sample, sample / "engine") == []
