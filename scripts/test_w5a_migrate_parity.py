"""Immutable W5-A acceptance, P2: local legacy cohorts, real locks, SQLite and CLI.

A1 is binding: saved view:node:ap:<CORE>, recent node:ap:<same CORE>,
recent node:hex:<8hex>, and a trail card with kind='turn' must import without
abort, with exactly one shared-CORE mark_views row whose root_kind is 'node'.
"""
from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
import fcntl
import hashlib
import io
import json
import multiprocessing
from pathlib import Path
import re
import sqlite3
import sys

import pytest

from test_w5a_mark_core import (AGY, CC, OC, T0, UUID, TABLES, dump_mark_tables,
                                production, scenario, seed_mark, seed_note, seed_view, sql_rows)

PANE = Path(__file__).resolve().parents[1] / "transcription-pane"
UNMATCHED = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"


def command(*argv):
    """Exercise the actual parser/main/dispatch, without published-source rebinding."""
    import oc_room
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = oc_room.main(list(argv))
        except SystemExit as error:
            code = error.code
    text = out.getvalue().strip()
    return code, json.loads(text) if text else None, err.getvalue()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def legacy(tmp_path, monkeypatch):
    """All eleven import cohorts, bodies and recovery, using the pin's wire shapes."""
    monkeypatch.syspath_prepend(str(PANE))
    # scenario sets every relevant path, but import tests start with no mark schema:
    # production ensure(), not the scenario DDL, owns their admission.
    path, settings = scenario(tmp_path, monkeypatch, migrated=False)
    with sqlite3.connect(path) as db:
        for table in reversed(TABLES):
            db.execute(f"DROP TABLE {table}")
    root = Path(settings.library_dir)
    marks = root / "app-marks"
    wire_session = "session:claude:" + CC
    item = "item:claude:" + CC + "@msg_1/toolu_1"
    retained = "item:opencode:" + OC + "@msg_2"
    body_text = json.dumps({"schemaVersion": 1, "key": item, "kind": "call",
                            "text": "The exact captured body — 雪."}, ensure_ascii=False) + "\n"
    other_body = json.dumps({"schemaVersion": 1, "key": retained, "kind": "message",
                             "text": "A retained captured message."}) + "\n"
    bodies = {}
    entries = {}
    for key, text, name in ((item, body_text, "one.json"), (retained, other_body, "two.json")):
        target = root / "item-favorites" / "bodies" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        digest = hashlib.sha256(text.encode()).hexdigest()
        bodies[key] = (target, text, digest)
        entries[key] = {"kind": "call" if key == item else "message", "role": "assistant",
                        "time": T0 - 5, "excerpt": "Captured words.", "availability": "full",
                        "session": "claude:" + CC if key == item else "opencode:" + OC,
                        "backend": "claude" if key == item else "opencode", "seq": 1,
                        "label": {"title": "A fixture conversation"}, "pinned_at": T0,
                        "body": {"file": "bodies/" + name, "sha256": digest, "bytes": len(text.encode())},
                        "note": "Item note." if key == item else "Retained item note.", "noted": T0}
    trail = [{"id": 1, "root": True, "kind": "turn", "how": "node",
              "handle": "[ap:W5AV01]", "name": "Shared root", "description": "Root description",
              "from": "outside"},
             {"id": 2, "handle": "[ap:W5AL02]", "how": "node", "name": "A linked node"}]
    write_json(marks / "session-pins.json", {"schemaVersion": 1,
        "pins": {"program:W5AP01": {"pinned_at": T0, "mark": "keep"}, wire_session: {"pinned_at": T0}},
        "retained": {"program:W5AP02": {"pinned_at": T0 - 10, "mark": "keep"}}})
    write_json(marks / "sidebar-showcase.json", {"schemaVersion": 1, "showcase": {"program:W5AP03": {"pinned_at": T0}}})
    write_json(marks / "program-bookmarks.json", {"schemaVersion": 1, "bookmarks": {"program:W5AP04": {"pinned_at": T0}}})
    write_json(marks / "session-notes.json", {"schemaVersion": 1, "notes": {
        wire_session: {"note": "A session's complete words.", "noted": T0, "pinned_at": T0}}})
    write_json(marks / "session-names.json", {"schemaVersion": 1, "names": {
        UUID: {"name": "Manager-Session-901", "manager_session": "901", "named_at": T0},
        AGY[4:]: {"name": "Neon fixture", "named_at": T0},
        UNMATCHED: {"name": "Historical fixture", "manager_session": "367-a", "named_at": T0}}})
    write_json(marks / "view-saved.json", {"schemaVersion": 1, "kind": "view-saved", "entries": {
        "view:node:ap:W5AV01": {"entries": trail, "cursor": 1, "note": "Saved view words.",
                               "saved": T0, "noted": T0, "device": "phone"}}})
    write_json(marks / "view-roots.json", {"schemaVersion": 1, "limit": 30, "roots": [
        {"key": "node:ap:W5AV01", "entries": trail, "cursor": 0, "note": "Recent view words.",
         "created": T0 - 1, "visited": T0, "saved": T0, "noted": T0, "device": "desktop"},
        {"key": "node:hex:3f3754e2", "entries": [
            {"id": 1, "root": True, "kind": "node", "handle": "3f3754e2", "how": "node", "name": "UUID root"}],
         "cursor": 0, "note": "", "created": T0, "visited": T0 - 1, "device": "page"}]})
    write_json(marks / "item-tags.json", {"schemaVersion": 1, "kind": "item-tags", "entries": {
        "tag:tag001": {"name": "Important", "color": "blue", "created": T0},
        item: {"tags": ["tag001"]}, "view:node:ap:W5AV01": {"tags": ["tag001"]}}})
    write_json(marks / "model-choices.json", {"schemaVersion": 1, "kind": "model-choices", "entries": {
        "model:openai/gpt-6.1-sol": {"pinned": True, "usedAt": T0, "variant": "max"}}})
    write_json(marks / "round-reads" / "since.json", {"schemaVersion": 1, "since": T0 - 50})
    for backend, sid in (("claude", CC), ("antigravity", AGY), ("opencode", OC)):
        session = backend + ":" + sid
        name = hashlib.sha256(session.encode()).hexdigest() + ".json"
        write_json(marks / "round-reads" / name, {"schemaVersion": 1, "kind": "round-reads",
            "session": session, "reads": {"item:" + session + "@msg_yes": {"read": True, "at": T0},
                                        "item:" + session + "@msg_no": {"read": False, "at": T0}}})
    write_json(root / "item-favorites" / "index.json",
               {"schemaVersion": 1, "stars": {item: entries[item]}, "retained": {retained: entries[retained]}})
    recovery = {"schemaVersion": 1, "kind": "view-saved", "entityKey": "view:node:ap:W5AV01",
                "operationId": "legacy recovery operation",
                "attempts": [{"submitted": "A submitted note.", "base": "A base note.", "displaced": "An older note."}]}
    write_json(marks / "recovery" / "view-saved" / hashlib.sha256(recovery["entityKey"].encode()).hexdigest()
               / "legacy-recovery.json", recovery)
    # Private native stores for the deterministic three-store resolver.
    host_root = Path.home() / ".local/state/opencode-companion/claude-headless"
    host_root.mkdir(parents=True, exist_ok=True)
    host_db = host_root / "host.sqlite3"
    with sqlite3.connect(host_db) as db:
        db.executescript("CREATE TABLE sessions(sid TEXT PRIMARY KEY);"
                         "CREATE TABLE agy_sessions(host_uuid TEXT PRIMARY KEY);")
        db.execute("INSERT INTO sessions VALUES (?)", (CC,))
        db.execute("INSERT INTO agy_sessions VALUES (?)", (AGY[4:],))
    from claude_headless import host
    monkeypatch.setattr(host, "STATE_ROOT", host_root)
    archive = Path(settings.archive_path)
    archive.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(archive) as db:
        db.execute("CREATE TABLE sessions(id TEXT,backend TEXT)")
    from engine.meta import index
    from engine.store import Store
    with Store.open(path) as store:
        index.ensure(store)
    return path, settings, {"item": item, "retained": retained, "bodies": bodies,
                            "host_db": host_db, "archive": archive}


def initialize(path):
    from engine.mark import schema
    from engine.store import Store
    with Store.open(path) as store:
        schema.ensure(store)


def imported(settings, *extra):
    return command("mark", "import-legacy", "--library-dir", settings.library_dir,
                   "--lock-dir", settings.lock_dir, *extra, "--json")


def bytes_under(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def fenced_import(settings):
    """Bound the fixture process, not the product's API, if a broken flock blocks."""
    context = multiprocessing.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    def run():
        receiver.close()
        try:
            sender.send(imported(settings))
        finally:
            sender.close()
    child = context.Process(target=run)
    child.start()
    sender.close()
    try:
        assert receiver.poll(15), "A non-blocking import lock fence must return while the legacy lock is held"
        result = receiver.recv()
        child.join(timeout=5)
        assert not child.is_alive() and child.exitcode == 0
        return result
    finally:
        receiver.close()
        if child.is_alive():
            child.terminate()
            child.join(timeout=5)
        child.close()


def test_import_legacy_single_tx_idempotent_crash_rollback_and_lock_fence(tmp_path, monkeypatch):
    path, settings, data = legacy(tmp_path, monkeypatch)
    from engine.mark import MarkMigrationPendingError, MarkParityError
    assert issubclass(MarkMigrationPendingError, Exception) and issubclass(MarkParityError, Exception)
    initialize(path)
    original = bytes_under(Path(settings.library_dir))
    locks = [Path(settings.mark_lock(name)) for name in (
        "stars", "showcase", "bookmarks", "session_notes", "names",
        "view_roots", "view_saved", "model_choices", "item_tags")]
    locks += [Path(settings.item_favorites_lock), Path(settings.lock_dir) / "round-reads/since.json.lock"]
    locks += [Path(settings.lock_dir) / "round-reads" / (p.stem + ".lock")
              for p in (Path(settings.app_marks_dir) / "round-reads").glob("*.json") if p.name != "since.json"]
    for lock in locks:
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.touch()
    for lock in locks:
        with lock.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, reply, err = fenced_import(settings)
            assert code == 75, (lock, reply, err)
        assert not sql_rows(path, "SELECT * FROM mark_meta WHERE key='migrated_at'")
        assert all(not sql_rows(path, f"SELECT * FROM {t}") for t in TABLES)
    assert bytes_under(Path(settings.library_dir)) == original
    body, text, _ = data["bodies"][data["item"]]
    body.write_text("A body whose checksum does not match.", encoding="utf-8")
    damaged = bytes_under(Path(settings.library_dir))
    code, reply, err = imported(settings)
    assert code != 0 and "parity" in (json.dumps(reply) + err).lower()
    assert all(not sql_rows(path, f"SELECT * FROM {t}") for t in TABLES)
    assert bytes_under(Path(settings.library_dir)) == damaged
    body.write_text(text, encoding="utf-8")
    # Observe real Store transactions while the real CLI dispatch runs.
    from engine.store import Store
    opened, statements, commit_locks = Store.open.__func__, [], []
    def trace(statement):
        statements.append(statement)
        if statement.strip().upper() == "COMMIT" and any(
                s.lstrip().upper().startswith("INSERT INTO MARK_") for s in statements):
            witness = []
            for lock in locks:
                with lock.open("a") as probe:
                    try:
                        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        witness.append(True)
                    else:
                        witness.append(False)
            commit_locks.append(witness)
    def traced(cls, path=None):
        store = opened(cls, path)
        store.db.set_trace_callback(trace)
        return store
    monkeypatch.setattr(Store, "open", classmethod(traced))
    code, reply, err = imported(settings)
    assert code == 0, (reply, err)
    segments, current = [], []
    for statement in statements:
        current.append(statement)
        if statement.strip().upper() in ("COMMIT", "ROLLBACK"):
            segments.append(current)
            current = []
    mutations = [segment for segment in segments if any(
        s.lstrip().upper().startswith(("INSERT INTO MARK_", "UPDATE MARK_", "INSERT OR REPLACE INTO MARK_"))
        for s in segment)]
    assert len(mutations) == 1 and mutations[0][-1].strip().upper() == "COMMIT"
    assert any(s.strip().upper() == "BEGIN IMMEDIATE" for s in mutations[0])
    assert commit_locks and all(commit_locks[0]), "All legacy locks must remain held through COMMIT"
    assert sql_rows(path, "SELECT value FROM mark_meta WHERE key='migrated_at'")[0]["value"]
    for table in ("mark_marks", "mark_tag_defs", "mark_notes", "mark_views"):
        assert all(r["version"] == 1 for r in sql_rows(path, f"SELECT version FROM {table}"))
    with Store.reader(path) as reader:
        before = dump_mark_tables(reader)
    code, reply, err = imported(settings)
    assert code == 0 and "already_migrated" in json.dumps(reply), (reply, err)
    # Find the named field without pinning the CLI's otherwise unspecified summary envelope.
    def fields(value, name):
        if isinstance(value, dict):
            return ([value[name]] if name in value else []) + [
                x for v in value.values() for x in fields(v, name)]
        return []
    assert True in fields(reply, "already_migrated")
    with Store.reader(path) as reader:
        assert dump_mark_tables(reader) == before
    assert bytes_under(Path(settings.library_dir)) == original


def test_session_names_bare_uuid_prefix_resolution_claude_and_neon(tmp_path, monkeypatch):
    path, settings, data = legacy(tmp_path, monkeypatch)
    from engine.mark import MarkParityError
    assert MarkParityError
    initialize(path)
    meta_uuid = "cccccccc-1111-4222-8333-444444444444"
    archive_uuid = "dddddddd-1111-4222-8333-444444444444"
    names_path = Path(settings.mark_path("names"))
    names = json.loads(names_path.read_text())
    names["names"][meta_uuid] = {"name": "Meta-only Neon name", "named_at": T0}
    names["names"][archive_uuid] = {"name": "Archive-only Claude name", "named_at": T0}
    write_json(names_path, names)
    from engine.meta import index
    from engine.store import Store
    with Store.open(path) as store, store.write("meta") as tx:
        index.put_sessions(tx, [{"id": "agy-" + meta_uuid, "backend": "antigravity",
                                 "facts": {}, "created": T0, "recency": T0, "updated_at": T0}])
    with sqlite3.connect(data["archive"]) as db:
        db.execute("INSERT INTO sessions VALUES (?,?)", ("cc-" + archive_uuid, "claude"))
    # A real dual-backend collision, then a repair and successful rerun.
    with sqlite3.connect(data["host_db"]) as db:
        db.execute("INSERT INTO agy_sessions VALUES (?)", (UUID,))
    before = bytes_under(Path(settings.library_dir))
    code, reply, err = imported(settings)
    assert code != 0 and UUID in json.dumps(reply) + err
    assert all(not sql_rows(path, f"SELECT * FROM {t}") for t in TABLES)
    assert bytes_under(Path(settings.library_dir)) == before
    with sqlite3.connect(data["host_db"]) as db:
        db.execute("DELETE FROM agy_sessions WHERE host_uuid=?", (UUID,))
    assert imported(settings)[0] == 0
    rows = sql_rows(path, "SELECT subject,value,meta_json FROM mark_marks WHERE kind='name'")
    by_subject = {r["subject"]: r for r in rows}
    assert set(by_subject) == {"session:" + CC, "session:" + AGY, "session:cc-" + UNMATCHED,
                               "session:agy-" + meta_uuid, "session:cc-" + archive_uuid}
    assert json.loads(by_subject["session:" + CC]["meta_json"])["manager_session"] == "901"
    summary = json.loads(sql_rows(path, "SELECT value FROM mark_meta WHERE key='import_summary_json'")[0]["value"])
    assert UNMATCHED in summary["unmatched_defaulted_claude"]


def test_full_parity_zero_json_fallback(tmp_path, monkeypatch):
    path, settings, data = legacy(tmp_path, monkeypatch)
    from engine.mark import migrate
    assert callable(migrate.verify_parity)
    initialize(path)
    assert imported(settings)[0] == 0
    # A1: the four mandatory inputs are fixture facts, not optional examples.
    rows = sql_rows(path, "SELECT * FROM mark_views")
    shared = [r for r in rows if r["root_ref"] == "[ap:W5AV01]"]
    assert len(shared) == 1 and shared[0]["root_kind"] == "node", rows
    assert len(rows) == 2 and any(r["root_ref"] == "3f3754e2" for r in rows)
    view_id = shared[0]["view_id"]
    assert view_id == "vw_" + hashlib.sha256(b"node:[ap:W5AV01]").hexdigest()[:16]
    assert not any(r["root_kind"] == "turn" for r in rows)
    assignments = sql_rows(path, "SELECT * FROM mark_marks WHERE kind='tag' AND subject LIKE 'view:%'")
    assert [(r["subject"], r["value"]) for r in assignments] == [("view:" + view_id, "tag001")]
    view_notes = sql_rows(path, "SELECT subject_kind,text FROM mark_notes WHERE subject_id=?", (view_id,))
    assert {(r["subject_kind"], r["text"]) for r in view_notes} == {
        ("view_saved", "Saved view words."), ("view_recent", "Recent view words.")}
    for key, (_, text, sha) in data["bodies"].items():
        ident = key.split(":", 2)[2]
        row = sql_rows(path, "SELECT * FROM mark_notes WHERE subject_kind='turn' AND subject_id=?", (ident,))[0]
        assert (row["captured"], row["captured_sha256"]) == (text, sha)
    assert {(r["subject"], r["value"]) for r in sql_rows(path, "SELECT * FROM mark_marks WHERE kind='read'")} == {
        ("turn:" + sid + "@" + msg, value) for sid in (CC, AGY, OC)
        for msg, value in (("msg_yes", "1"), ("msg_no", "0"))}
    assert sql_rows(path, "SELECT value FROM mark_meta WHERE key='round_reads_since'")[0]["value"] == str(T0 - 50)
    history = sql_rows(path, "SELECT * FROM mark_history WHERE action='import'")
    assert any(r["entity_kind"] == "view" and r["entity_id"] == view_id
               and "entries" in r["payload_json"] for r in history)
    assert any(r["operation_id"] == "legacy recovery operation" for r in history)
    assert len([r for r in history if r["operation_id"] == "legacy recovery operation"]) == 1
    # Independent cohort witnesses: importer and verifier cannot agree on the
    # same omission and accidentally make this test green.
    marks = sql_rows(path, "SELECT * FROM mark_marks")
    assert len(marks) == 21
    memberships = {(r["subject"], r["kind"], r["cleared_at"] is None) for r in marks}
    assert {(subject, kind, active) for subject, kind, active in (
        ("program:[ap:W5AP01]", "star", True), ("program:[ap:W5AP01]", "keep", True),
        ("program:[ap:W5AP02]", "star", False), ("program:[ap:W5AP02]", "keep", False),
        ("session:" + CC, "star", True), ("program:[ap:W5AP03]", "showcase", True),
        ("program:[ap:W5AP04]", "bookmark", True),
        ("turn:" + CC + "@msg_1/toolu_1", "star", True),
        ("turn:" + OC + "@msg_2", "star", False))} <= memberships
    assert sql_rows(path, "SELECT tag_id,name,color FROM mark_tag_defs") == [
        {"tag_id": "tag001", "name": "Important", "color": "blue"}]
    model = next(r for r in marks if r["kind"] == "model")
    assert model["subject"] == "model:openai/gpt-6.1-sol" and model["value"] == "max"
    assert json.loads(model["meta_json"]) == {"pinned": True, "used_at": T0, "variant": "max"}
    notes = sql_rows(path, "SELECT * FROM mark_notes")
    assert len(notes) == 5
    assert {(r["subject_kind"], r["subject_id"], r["text"]) for r in notes} >= {
        ("session", CC, "A session's complete words."),
        ("turn", CC + "@msg_1/toolu_1", "Item note."),
        ("turn", OC + "@msg_2", "Retained item note.")}
    parts = sql_rows(path, "SELECT p.*,n.text AS note_text FROM mark_note_parts p JOIN mark_notes n ON n.id=p.note_id")
    assert len(parts) == 5 and all(p["kind"] == "dan" and p["text"] == p["note_text"] for p in parts)
    assert sql_rows(path, "SELECT value FROM mark_meta WHERE key='view_roots_limit'")[0]["value"] == "30"
    code, report, err = command("mark", "parity", "--library-dir", settings.library_dir, "--json")
    assert code == 0 and report is not None, (report, err)
    assert '"ok": true' in json.dumps(report)
    for table in ("mark_marks", "mark_notes"):
        subjects = [r["subject"] for r in sql_rows(path, f"SELECT subject FROM {table}")]
        assert not any(s.startswith(("session:" + UUID, "turn:" + UUID)) for s in subjects)
    # The verifier must actually compare values, not merely claim equal counts.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE mark_notes SET text='A parity mismatch.' WHERE subject_kind='session'")
    code, report, err = command("mark", "parity", "--library-dir", settings.library_dir, "--json")
    assert code == 1 and "mismatch" in (json.dumps(report) + err).lower()
    # A1's parse failure is atomic too, including a doubled prefix (strip at most one).
    fresh = tmp_path / "bad-view"
    fresh.mkdir()
    bad_path, bad_settings, _ = legacy(fresh, monkeypatch)
    initialize(bad_path)
    saved = Path(bad_settings.mark_path("view_saved"))
    doc = json.loads(saved.read_text())
    entry = doc["entries"].pop("view:node:ap:W5AV01")
    doc["entries"]["view:view:node:ap:W5AV01"] = entry
    write_json(saved, doc)
    assert imported(bad_settings)[0] != 0
    assert all(not sql_rows(bad_path, f"SELECT * FROM {t}") for t in TABLES)


def test_archive_legacy_excludes_w4b_and_first_messages(tmp_path, monkeypatch):
    path, settings, _ = legacy(tmp_path, monkeypatch)
    from engine.mark import migrate
    assert callable(migrate.archive_legacy)
    initialize(path)
    root, marks = Path(settings.library_dir), Path(settings.app_marks_dir)
    outsiders = ("program-cards/ABC123.json", "program-seals.jsonl", "seal-queue.json", "first-messages.json")
    for name in outsiders:
        target = marks / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(("Not W5-A data: " + name + "\n").encode())
    witnesses = {name: (marks / name).read_bytes() for name in outsiders}
    assert imported(settings)[0] == 0
    # Post-parity archival, through its stable CLI rather than a guessed function signature.
    assert command("mark", "parity", "--library-dir", settings.library_dir, "--json")[0] == 0
    originals = {name: (marks / name).read_bytes() for name in
                 ("session-pins.json", "sidebar-showcase.json", "program-bookmarks.json", "session-notes.json",
                  "session-names.json", "item-tags.json", "model-choices.json", "view-saved.json", "view-roots.json")}
    assert imported(settings, "--archive-legacy")[0] == 0
    archive = root / "app-marks-pre-w5a-archive"
    assert archive.is_dir()
    for name, content in originals.items():
        assert not (marks / name).exists()
        assert any(p.read_bytes() == content for p in archive.rglob(name))
    for name in ("round-reads", "recovery"):
        assert not (marks / name).exists() and list(archive.rglob(name))
    assert not (root / "item-favorites").exists() and list(archive.rglob("item-favorites"))
    assert {name: (marks / name).read_bytes() for name in outsiders} == witnesses
    assert imported(settings, "--archive-legacy")[0] == 0


def test_room_marks_narrow_default_and_cursor_paging(tmp_path, monkeypatch):
    from engine.room import Room
    assert callable(Room.marks)  # Baseline: AttributeError, not a fixture import failure.
    path, _ = scenario(tmp_path, monkeypatch)
    captured = '{"text":"A deliberately heavy captured body."}'
    for n in range(45):
        sid = f"ses_w5apage{n:03d}"
        seed_mark(path, "session:" + sid, "star")
        seed_note(path, "session", sid, f"Note number {n}.", captured=captured)
        seed_view(path, ref=f"[ap:PAGE{n:03d}]", view_id=f"vw_{n:016x}")
    room = Room.open()
    try:
        assert room.store.read_only is True
        statements = []
        room.store.db.set_trace_callback(statements.append)
        def pages(method, identity):
            first = method()
            assert first["ok"] and "as_of" in first and "coverage" in first
            assert len(first["items"]) == 20 and first["has_more"] and first["next_cursor"]
            second = method(cursor=first["next_cursor"])
            third = method(cursor=second["next_cursor"])
            assert [len(p["items"]) for p in (first, second, third)] == [20, 20, 5]
            assert not third["has_more"]
            rows = first["items"] + second["items"] + third["items"]
            assert len({identity(row) for row in rows}) == 45
            assert method()["items"] == first["items"]
            return rows
        pages(room.marks, lambda r: r["subject"])
        notes = pages(room.notes, lambda r: (r["subject_kind"], r["subject_id"]))
        pages(room.views, lambda r: r["view_id"])
        assert all("captured" not in row for row in notes)
        result = room.note("session", "ses_w5apage000", include_captured=True)
        assert result["data"]["captured"] == captured
        assert "captured" not in room.note("session", "ses_w5apage000")["data"]
        assert room.view("vw_0000000000000000")["data"]["root_ref"] == "[ap:PAGE000]"
        assert room.mark_history()["items"] == []
        assert not any(s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "BEGIN IMMEDIATE"))
                       for s in statements)
        assert not any(re.search(r"\bjson_extract\s*\(", s, re.I) for s in statements)
    finally:
        room.store.close()


def test_room_marks_notes_views_cli_and_pagination(tmp_path, monkeypatch):
    path, settings = scenario(tmp_path, monkeypatch, migrated=False)
    for argv in (("marks",), ("notes",), ("views",),
                 ("mark", "set", "program:[ap:W5AP01]", "--kind", "star")):
        code, reply, err = command(*argv, "--json")
        assert code == 75, (argv, code, reply, err)  # Baseline: unknown verbs return 2.
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO mark_meta VALUES ('migrated_at',?,?)", (str(T0), T0))
    subject = "session:" + CC
    for n in range(25):
        code, reply, err = command("mark", "set", f"session:ses_cli{n:03d}", "--kind", "star", "--json")
        assert code == 0, (reply, err)
    first = command("marks", "--kind", "star", "--json")[1]
    assert len(first["items"]) == 20 and first["has_more"]
    second = command("marks", "--kind", "star", "--cursor", first["next_cursor"], "--json")[1]
    assert len(second["items"]) == 5 and not second["has_more"]
    assert command("mark", "set", subject, "--kind", "star", "--json")[0] == 0
    assert command("mark", "clear", subject, "--kind", "star", "--json")[0] == 0
    assert not sql_rows(path, "SELECT * FROM mark_marks WHERE subject=? AND cleared_at IS NULL", (subject,))
    text = tmp_path / "note.txt"
    text.write_text("The CLI keeps exact note words — 雪.", encoding="utf-8")
    assert command("note", "put", subject, "--kind", "session", "--file", str(text), "--json")[0] == 0
    assert command("notes", subject, "--parts", "--body", "--json")[0] == 0
    assert sql_rows(path, "SELECT text FROM mark_notes WHERE subject_id=?", (CC,))[0]["text"] == text.read_text()
    assert command("note", "delete", subject, "--kind", "session", "--json")[0] == 0
    assert command("notes", "--state", "deleted", "--json")[1]["items"]
    spec = tmp_path / "render-spec.json"
    write_json(spec, {"node": "[ap:9VKC60]"})
    assert command("view", "save", "--root-kind", "node", "--root-ref", "[ap:9VKC60]",
                   "--spec-file", str(spec), "--title", "A CLI view", "--json")[0] == 0
    views = command("views", "--saved", "--json")[1]["items"]
    view_id = next(v["view_id"] for v in views if v["root_ref"] == "[ap:9VKC60]")
    assert command("view", "forget", view_id, "--remove-recent", "--json")[0] == 0
    # The parity verb has its own intact legacy scenario, not unrelated CLI edits.
    parity_home = tmp_path / "parity-case"
    parity_home.mkdir()
    _, cfg, _ = legacy(parity_home, monkeypatch)
    initialize(Path(str(parity_home / "engine/engine.sqlite3")))
    assert imported(cfg)[0] == 0
    assert command("mark", "parity", "--library-dir", cfg.library_dir, "--json")[0] == 0
