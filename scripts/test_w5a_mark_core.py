"""Immutable W5-A acceptance, P1: the real SQLite owner, not a replacement mark implementation.

Contract: [ap:P91EIJ] rev 2, sections 5, 6.1 and 9.1. Imports of the new package
are deliberately inside tests: the unchanged baseline must collect, then fail.
The shared scenario database below is fixture data for independent reader/App
tests. Only the P1 tests exercise and judge the production schema initializer.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
T0 = 1_796_911_200.0
UUID = "11111111-2222-4333-8444-555555555555"
CC = "cc-" + UUID
AGY = "agy-66666666-7777-4888-8999-aaaaaaaaaaaa"
OC = "ses_w5afixture"
PROGRAM = "program:[ap:W5AP01]"
TABLES = ("mark_meta", "mark_marks", "mark_tag_defs", "mark_notes",
          "mark_note_parts", "mark_views", "mark_history")

# An independent, literal scenario schema, never used by the schema acceptance
# test. It lets old JSON readers run against the same committed SQLite scenario
# and fail at their actual missing cutover rather than at fixture imports.
SCENARIO_DDL = """
CREATE TABLE mark_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated_at REAL NOT NULL);
CREATE TABLE mark_marks(
 id INTEGER PRIMARY KEY AUTOINCREMENT,subject TEXT NOT NULL CHECK(length(subject)>0),
 kind TEXT NOT NULL CHECK(kind IN ('star','keep','showcase','bookmark','tag','read','name','model')),
 value TEXT NOT NULL DEFAULT '',meta_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(meta_json)),
 set_at REAL NOT NULL,cleared_at REAL,version INTEGER NOT NULL DEFAULT 1 CHECK(version>=1));
CREATE UNIQUE INDEX mark_marks_single ON mark_marks(subject,kind) WHERE kind!='tag';
CREATE UNIQUE INDEX mark_marks_tag ON mark_marks(subject,kind,value) WHERE kind='tag';
CREATE INDEX mark_marks_kind_active ON mark_marks(kind,cleared_at,subject);
CREATE INDEX mark_marks_subject ON mark_marks(subject,kind);
CREATE TABLE mark_tag_defs(
 tag_id TEXT PRIMARY KEY CHECK(length(tag_id) BETWEEN 4 AND 24 AND tag_id NOT GLOB '*[^a-z0-9]*'),
 name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 32),
 color TEXT NOT NULL CHECK(color IN ('gray','blue','green','amber','red','purple','teal','pink')),
 created_at REAL NOT NULL,updated_at REAL NOT NULL,cleared_at REAL,
 version INTEGER NOT NULL DEFAULT 1 CHECK(version>=1));
CREATE TABLE mark_notes(
 id INTEGER PRIMARY KEY AUTOINCREMENT,subject TEXT NOT NULL CHECK(length(subject)>0),
 subject_kind TEXT NOT NULL CHECK(subject_kind IN ('turn','session','view_saved','view_recent','program')),
 subject_id TEXT NOT NULL CHECK(length(subject_id)>0),text TEXT NOT NULL DEFAULT '',
 captured TEXT,captured_sha256 TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL,noted_at REAL,
 state TEXT NOT NULL DEFAULT 'live' CHECK(state IN ('live','deleted')),
 version INTEGER NOT NULL DEFAULT 1 CHECK(version>=1),UNIQUE(subject_kind,subject_id));
CREATE INDEX mark_notes_subject ON mark_notes(subject,state);
CREATE INDEX mark_notes_kind_state ON mark_notes(subject_kind,state,updated_at DESC);
CREATE TABLE mark_note_parts(
 note_id INTEGER NOT NULL REFERENCES mark_notes(id) ON DELETE CASCADE,
 seq INTEGER NOT NULL CHECK(seq>=0),kind TEXT NOT NULL CHECK(kind IN ('dan','summary','overview')),
 authorship_source TEXT NOT NULL CHECK(authorship_source IN ('human_typed','writer_structured','model_verified')),
 text TEXT NOT NULL,source_refs_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(source_refs_json)),
 PRIMARY KEY(note_id,seq));
CREATE TABLE mark_views(
 view_id TEXT PRIMARY KEY CHECK(view_id GLOB 'vw_[0-9a-f]*' AND length(view_id) BETWEEN 11 AND 40),
 root_kind TEXT NOT NULL CHECK(root_kind IN ('node','subtree','dock','group','parcel','estate')),
 root_ref TEXT NOT NULL CHECK(length(root_ref)>0),render_spec_json TEXT NOT NULL CHECK(json_valid(render_spec_json)),
 root_title TEXT,root_description TEXT,saved INTEGER NOT NULL DEFAULT 0 CHECK(saved IN (0,1)),
 saved_at REAL,saved_device TEXT CHECK(saved_device IS NULL OR saved_device IN ('phone','desktop','page','framed')),
 last_opened_at REAL,last_device TEXT CHECK(last_device IS NULL OR last_device IN ('phone','desktop','page','framed')),
 created_at REAL NOT NULL,updated_at REAL NOT NULL,cleared_at REAL,
 version INTEGER NOT NULL DEFAULT 1 CHECK(version>=1),UNIQUE(root_kind,root_ref));
CREATE INDEX mark_views_saved ON mark_views(saved,cleared_at,saved_at DESC);
CREATE INDEX mark_views_recent ON mark_views(cleared_at,last_opened_at DESC) WHERE last_opened_at IS NOT NULL;
CREATE TABLE mark_history(
 id INTEGER PRIMARY KEY AUTOINCREMENT,entity_kind TEXT NOT NULL CHECK(entity_kind IN ('mark','tag_def','note','view')),
 entity_id TEXT NOT NULL CHECK(length(entity_id)>0),
 action TEXT NOT NULL CHECK(action IN ('set','clear','put','delete','save','forget','merge','displaced','retry','import')),
 version INTEGER NOT NULL CHECK(version>=0),operation_id TEXT,
 payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),recorded_at REAL NOT NULL);
CREATE INDEX mark_history_entity ON mark_history(entity_kind,entity_id,id DESC);
CREATE INDEX mark_history_op ON mark_history(entity_kind,entity_id,operation_id) WHERE operation_id IS NOT NULL;
"""


def scenario(tmp_path, monkeypatch, *, migrated=True):
    """Private ext4 database and settings; no live host, Library, or runtime."""
    from engine.store import Store
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    engine_dir = tmp_path / "engine"
    config = tmp_path / "history-settings.json"
    values = {k: str(tmp_path / v) for k, v in (
        ("library_dir", "library"), ("lock_dir", "locks"),
        ("archive_path", "history/archive.sqlite3"), ("export_dir", "exports"))}
    config.write_text(json.dumps(values), encoding="utf-8")
    for key, value in {
        "HOME": home, "XDG_STATE_HOME": tmp_path / "state",
        "OC_ENGINE_DIR": engine_dir, "OC_SESSION_HISTORY_CONFIG": config,
        "OC_CLAUDE_HOST_SOCKET": tmp_path / "absent-host.sock",
        "OC_ENGINE_SENDS": "off", "OC_MEMORY_STATE_DIR": tmp_path / "memory-state",
    }.items():
        monkeypatch.setenv(key, str(value))
    path = engine_dir / "engine.sqlite3"
    with Store.open(path, create=True):
        pass
    with sqlite3.connect(path) as db:
        db.executescript(SCENARIO_DDL)
        if migrated:
            db.execute("INSERT INTO mark_meta VALUES ('migrated_at',?,?)", (str(T0), T0))
        db.execute("INSERT INTO mark_meta VALUES ('view_roots_limit','30',?)", (T0,))
    import oc_history_settings
    return path, oc_history_settings.load()


def seed_mark(path, subject, kind, *, value="", meta=None, cleared_at=None):
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO mark_marks(subject,kind,value,meta_json,set_at,cleared_at) VALUES (?,?,?,?,?,?)",
                   (subject, kind, value, json.dumps(meta or {}), T0, cleared_at))


def seed_note(path, kind, ident, text, *, parts=None, captured=None):
    subject = ("view:" if kind.startswith("view_") else kind + ":") + ident
    with sqlite3.connect(path) as db:
        note_id = db.execute(
            "INSERT INTO mark_notes(subject,subject_kind,subject_id,text,captured,captured_sha256,"
            "created_at,updated_at,noted_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (subject, kind, ident, text, captured,
             hashlib.sha256(captured.encode()).hexdigest() if captured is not None else None,
             T0, T0, T0)).lastrowid
        for seq, part in enumerate(parts or ([{"kind": "dan", "authorship_source": "human_typed", "text": text}]
                                             if text else [])):
            db.execute("INSERT INTO mark_note_parts VALUES (?,?,?,?,?,?)",
                       (note_id, seq, part["kind"], part["authorship_source"], part["text"],
                        json.dumps(part.get("source_refs", []))))
    return note_id


def seed_view(path, *, ref="[ap:9VKC60]", view_id="vw_0123456789abcdef", saved=True):
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO mark_views(view_id,root_kind,root_ref,render_spec_json,root_title,root_description,"
            "saved,saved_at,last_opened_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (view_id, "node", ref, json.dumps({"node": ref}), "A useful view", "The root description",
             int(saved), T0 if saved else None, T0, T0, T0))
    return view_id


def sql_rows(path, sql, args=()):
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(sql, args)]


@contextmanager
def production(tmp_path, *, migrated=True):
    from engine.mark import MarkStore
    from engine.mark import schema
    from engine.store import Store
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        schema.ensure(store)
        marks = MarkStore(store, clock=lambda: T0)
        if migrated:
            # This is explicit fixture admission, not a production bypass.
            with store.write("mark") as tx:
                tx.execute("INSERT INTO mark_meta(key,value,updated_at) VALUES ('migrated_at',?,?) "
                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(T0), T0))
        yield store, marks


def dump_mark_tables(store):
    return {table: [dict(row) for row in store.read(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in TABLES}


def test_schema_tables_constraints_and_authorizer(tmp_path):
    from engine.mark import schema
    from engine.store import MODULES, WriteRefused
    import test_engine_guards
    with production(tmp_path) as (store, marks):
        assert "mark" in MODULES and test_engine_guards.OWNERS["mark"] == "mark"
        assert set(TABLES) <= {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
        assert schema.SCHEMA_NAME == "mark"
        assert not {"root", "title", "trail"} & {
            r["name"] for r in store.read("PRAGMA table_info(mark_views)")}
        assert any(r["table"] == "mark_notes" and r["from"] == "note_id"
                   for r in store.read("PRAGMA foreign_key_list(mark_note_parts)"))
        marks.set_mark(PROGRAM, "star")
        note, _ = marks.put_note("program", "[ap:W5AP01]", text="Exact words.")
        view = marks.open_view("node", "[ap:9VKC60]", render_spec={"node": "[ap:9VKC60]"})
        marks.put_tag_def("tag001", name="A tag", color="blue")
        invalid = [
            ("UPDATE mark_marks SET kind='invented'", ()),
            ("UPDATE mark_marks SET version=0", ()),
            ("UPDATE mark_marks SET meta_json='not JSON'", ()),
            ("UPDATE mark_tag_defs SET color='invented'", ()),
            ("UPDATE mark_tag_defs SET name=''", ()),
            ("UPDATE mark_notes SET state='invented'", ()),
            ("UPDATE mark_notes SET subject_kind='invented'", ()),
            ("UPDATE mark_note_parts SET kind='invented' WHERE note_id=?", (note.id,)),
            ("UPDATE mark_note_parts SET authorship_source='invented'", ()),
            ("UPDATE mark_note_parts SET source_refs_json='not JSON'", ()),
            ("UPDATE mark_views SET root_kind='turn' WHERE view_id=?", (view.view_id,)),
            ("UPDATE mark_views SET saved=2", ()),
            ("UPDATE mark_views SET render_spec_json='not JSON'", ()),
            ("UPDATE mark_history SET action='invented'", ()),
            ("UPDATE mark_history SET payload_json='not JSON'", ()),
        ]
        for statement, args in invalid:
            with pytest.raises(sqlite3.IntegrityError), store.write("mark") as tx:
                tx.execute(statement, args)
        # Real foreign module tables, admitted by their own owner.
        store.schema("meta.w5a_probe", ("CREATE TABLE IF NOT EXISTS meta_sessions(id TEXT PRIMARY KEY)",))
        store.schema("seats.w5a_probe", ("CREATE TABLE seats_w5a_probe(id TEXT PRIMARY KEY)",))
        for table in ("meta_sessions", "seats_w5a_probe"):
            with pytest.raises(WriteRefused), store.write("mark") as tx:
                tx.execute(f"INSERT INTO {table}(id) VALUES ('forbidden')")
        assert not store.read("SELECT * FROM seats_w5a_probe")
        assert not store.read("SELECT * FROM meta_sessions")


def test_marks_cas_keep_tag_cascade_views_and_zero_bare_uuids(tmp_path):
    from engine.mark import (MarkAddressError, MarkConflictError, MarkMigrationPendingError,
                             MarkNotFoundError)
    from engine.mark.addresses import to_canonical, to_wire, round_reads_range
    with production(tmp_path, migrated=False) as (store, marks):
        with pytest.raises(MarkMigrationPendingError):
            marks.set_mark(PROGRAM, "star")
        with pytest.raises(MarkMigrationPendingError):
            marks.require_migrated()
        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta VALUES ('migrated_at',?,?)", (str(T0), T0))
        for subject in ("session:" + UUID, "turn:" + UUID + "@msg_1"):
            with pytest.raises(MarkAddressError):
                marks.set_mark(subject, "star")
        with pytest.raises(MarkNotFoundError):
            marks.set_mark(PROGRAM, "keep")
        star = marks.set_mark(PROGRAM, "star")
        before = dump_mark_tables(store)
        with pytest.raises(MarkConflictError):
            marks.set_mark(PROGRAM, "star", expected_version=star.version + 1)
        assert dump_mark_tables(store) == before
        marks.set_mark(PROGRAM, "keep")
        marks.clear_mark(PROGRAM, "star")
        assert not store.read("SELECT * FROM mark_marks WHERE kind='keep' AND cleared_at IS NULL")
        gone = store.read("SELECT * FROM mark_marks WHERE subject=? AND kind='star'", (PROGRAM,))[0]
        assert gone["cleared_at"] is not None and json.loads(gone["meta_json"])["retained_keep"] is True
        marks.set_mark(PROGRAM, "star")
        assert {r["kind"] for r in store.read(
            "SELECT kind FROM mark_marks WHERE subject=? AND cleared_at IS NULL", (PROGRAM,))} == {"star", "keep"}
        marks.put_tag_def("tag001", name="Shared tag", color="teal")
        for subject in (PROGRAM, "session:" + CC, "turn:" + OC + "@msg_2"):
            marks.set_mark(subject, "tag", value="tag001")
        before = dump_mark_tables(store)
        # A failing child clear proves the definition and assignments share one transaction.
        with store.write("mark") as tx:
            tx.execute("CREATE TRIGGER mark_tag_abort BEFORE UPDATE ON mark_marks "
                       "WHEN OLD.kind='tag' BEGIN SELECT RAISE(ABORT,'fixture cascade failure'); END")
        with pytest.raises(sqlite3.IntegrityError, match="fixture cascade failure"):
            marks.delete_tag_def("tag001")
        assert dump_mark_tables(store) == before
        with store.write("mark") as tx:
            tx.execute("DROP TRIGGER mark_tag_abort")
        marks.delete_tag_def("tag001")
        assert not store.read("SELECT * FROM mark_marks WHERE kind='tag' AND value='tag001' AND cleared_at IS NULL")
        assert store.read("SELECT cleared_at FROM mark_tag_defs WHERE tag_id='tag001'")[0][0] is not None
        view = marks.open_view("node", "[ap:9VKC60]", render_spec={"node": "[ap:9VKC60]"})
        assert re.fullmatch(r"vw_[0-9a-f]{16}", view.view_id)
        saved = marks.save_view(view_id=view.view_id, device="phone", expected_version=view.version)
        assert saved.view_id == view.view_id
        before = dump_mark_tables(store)
        with pytest.raises(MarkConflictError):
            marks.save_view(view_id=view.view_id, expected_version=view.version)
        assert dump_mark_tables(store) == before
        assert marks.open_view("node", "[ap:9VKC60]", render_spec={"node": "[ap:9VKC60]"}).view_id == view.view_id
        assert len(store.read("SELECT * FROM mark_views")) == 1
        for wire in ("program:W5AP01", "session:claude:" + CC, "session:antigravity:" + AGY,
                     "session:opencode:" + OC, "session:claude:" + CC + "/agent-a1bc_2",
                     "item:claude:" + CC + "@msg_1/toolu_1", "item:antigravity:" + AGY + "@msg_2",
                     "item:opencode:" + OC + "@msg_3/call_1",
                     "view:" + view.view_id, "model:openai/gpt-6.1-sol"):
            assert to_wire(to_canonical(wire)) == wire
        assert round_reads_range(CC) == ("turn:" + CC + "@", "turn:" + CC + "A")


def test_turn_subject_addressing_and_captured_body_no_turn_table(tmp_path):
    with production(tmp_path) as (store, marks):
        subject = "turn:" + CC + "@msg_1/toolu_1"
        body = '{"text":"An exact captured tool body — 雪.","input":{"path":"one"}}\n'
        digest = hashlib.sha256(body.encode()).hexdigest()
        marks.set_mark(subject, "star")
        marks.put_note("turn", CC + "@msg_1/toolu_1", text="Keep these words.",
                       captured=body, captured_sha256=digest)
        row = store.read("SELECT * FROM mark_notes")[0]
        assert (row["subject"], row["captured"], row["captured_sha256"]) == (subject, body, digest)
        names = {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not any(re.search(r"(?:^|_)turns?(?:_|$)", name) for name in names)


def test_view_ref_preserves_workflowy_handles_without_wf_writes(tmp_path, monkeypatch):
    import socket
    def no_network(*args, **kwargs):
        raise AssertionError("MarkStore must not contact Workflowy")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    with production(tmp_path) as (store, marks):
        for ref in ("[ap:9VKC60]", "3f3754e2", "3f3754e2-1111-4222-8333-444455556666"):
            view = marks.open_view("node", ref, render_spec={"node": ref})
            marks.save_view(view_id=view.view_id)
            row = store.read("SELECT root_ref,render_spec_json FROM mark_views WHERE view_id=?", (view.view_id,))[0]
            assert row["root_ref"] == ref and json.loads(row["render_spec_json"]) == {"node": ref}


def test_notes_all_subject_kinds_and_atomic_parts(tmp_path):
    parts = [{"kind": k, "authorship_source": "writer_structured", "text": t, "source_refs": []}
             for k, t in (("dan", "My complete original words.\n"), ("summary", "An agent summary.\n"),
                          ("overview", "An opening overview."))]
    with production(tmp_path) as (store, marks):
        view = marks.open_view("node", "[ap:9VKC60]", render_spec={"node": "[ap:9VKC60]"})
        for kind, ident in (("turn", CC + "@msg_1"), ("session", CC),
                            ("view_saved", view.view_id), ("view_recent", view.view_id),
                            ("program", "[ap:W5AP01]")):
            text = kind + " note."
            marks.put_note(kind, ident, text=text)
        assert len(store.read("SELECT * FROM mark_notes")) == 5
        assert {r["text"] for r in store.read("SELECT text FROM mark_notes WHERE subject_id=?", (view.view_id,))} == {
            "view_saved note.", "view_recent note."}
        note, _ = marks.put_note("session", CC, text="".join(p["text"] for p in parts),
                                 parts=parts, base="session note.")
        actual = store.read("SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq", (note.id,))
        assert [(r["kind"], r["authorship_source"], r["text"], json.loads(r["source_refs_json"])) for r in actual] == [
            (p["kind"], p["authorship_source"], p["text"], []) for p in parts]
        before = dump_mark_tables(store)
        with store.write("mark") as tx:
            tx.execute("CREATE TRIGGER mark_parts_abort BEFORE INSERT ON mark_note_parts "
                       "WHEN NEW.kind='overview' BEGIN SELECT RAISE(ABORT,'fixture parts failure'); END")
        changed = [{**p, "text": p["text"] + " Changed."} for p in parts]
        with pytest.raises(sqlite3.IntegrityError, match="fixture parts failure"):
            marks.put_note("session", CC, text="".join(p["text"] for p in changed), parts=changed,
                           base=note.text, expected_version=note.version)
        assert dump_mark_tables(store) == before


def test_note_lifecycle_live_edit_delete_preserves_history_and_captured(tmp_path):
    from engine.mark import MarkConflictError
    with production(tmp_path) as (store, marks):
        ident, body = CC + "@msg_1", '{"text":"The captured source stays."}'
        sha = hashlib.sha256(body.encode()).hexdigest()
        first, _ = marks.put_note("turn", ident, text="First words.", captured=body, captured_sha256=sha)
        assert first.version == 1 and first.state == "live"
        second, _ = marks.put_note("turn", ident, text="Edited words.", base=first.text, expected_version=1)
        assert second.version == 2
        before = dump_mark_tables(store)
        with pytest.raises(MarkConflictError):
            marks.put_note("turn", ident, text="A stale candidate.", expected_version=1)
        assert dump_mark_tables(store) == before
        deleted = marks.delete_note("turn", ident, expected_version=2)
        assert (deleted.state, deleted.text, deleted.version) == ("deleted", "", 3)
        assert (deleted.captured, deleted.captured_sha256) == (body, sha)
        assert not store.read("SELECT * FROM mark_note_parts WHERE note_id=?", (first.id,))
        history = "\n".join(r["payload_json"] for r in store.read("SELECT * FROM mark_history"))
        assert first.text in history and second.text in history
        assert len(store.read("SELECT * FROM mark_notes")) == 1


def test_note_c8_merge_displacement_and_versions_in_mark_history(tmp_path):
    with production(tmp_path) as (store, marks):
        base, left, right = "First line.\nMiddle line.\nLast line.\n", "Left edit.\nMiddle line.\nLast line.\n", "First line.\nMiddle line.\nRight edit.\n"
        marks.put_note("session", CC, text=base)
        marks.put_note("session", CC, text=left, base=base)
        merged, outcome = marks.put_note("session", CC, text=right, base=base, operation_id="merge operation")
        assert outcome.outcome == "merged"
        assert merged.text == "Left edit.\nMiddle line.\nRight edit.\n"
        conflict = "Another first line.\nMiddle line.\nLast line.\n"
        _, outcome = marks.put_note("session", CC, text=conflict, base=base, operation_id="conflicting operation")
        assert outcome.outcome == "displaced"
        versions = marks.note_versions("session", CC)
        assert versions["schemaVersion"] == 1 and "snapshotRevision" in versions
        texts = {v["text"] for v in versions["versions"]}
        assert {base, left, right, merged.text, conflict} <= texts
        rows = store.read("SELECT * FROM mark_history WHERE operation_id=?", ("conflicting operation",))
        assert rows and any(r["action"] == "displaced" for r in rows)
        evidence = "\n".join(r["payload_json"] for r in rows)
        assert conflict in json.loads(json.dumps(evidence)).replace("\\n", "\n")
        assert not list(tmp_path.rglob("recovery"))
