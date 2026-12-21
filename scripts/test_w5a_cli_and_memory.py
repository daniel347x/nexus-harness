"""Immutable W5-A acceptance, P3. A4 observes Room calls, not just absent JSON.

History and carry-forward fixtures replace native inventory/Workflowy only.
The mark store, Room, trim policy, carry planner and memory index are real.
"""
from __future__ import annotations

import ast
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
import sqlite3
import sys
import textwrap
from types import SimpleNamespace

import pytest

from test_w5a_mark_core import (CC, T0, UUID, scenario, seed_mark, seed_note, seed_view, sql_rows)

PANE = Path(__file__).resolve().parents[1] / "transcription-pane"
CALLER = "ses_w5acaller01"
TRIM_UUID = "22222222-3333-4444-8555-666666666666"
TRIM_SID = "cc-" + TRIM_UUID
TRIM_KEY = "claude:" + TRIM_SID


def _seed_program(path, handle, *, kind="full", lifecycle="sealed"):
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT OR REPLACE INTO programs(id, kind, title, lifecycle, export_opt_out) VALUES (?,?,?,?,?)",
            (handle, kind, "W5-A fixture program", lifecycle, 0),
        )


def _seed_session(path, sid, *, engine, program=None, program_kind="freestanding",
                  role="worker", live_state="running", last_activity_at=None, stop_kind=None,
                  pid=None, pid_start=None, boot_id=None):
    with sqlite3.connect(path) as db:
        # [ap:40QKKD] rev 5 §2.1/§6.1: live_state/last_activity_at replace retired close_requested_at.
        db.execute(
            "INSERT OR REPLACE INTO sessions("
            "id, engine, program, program_kind, role, holds_seat, covered_seq, "
            "live_state, last_activity_at, stop_kind, close_on_done, pid, pid_start, boot_id"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, engine, program, program_kind, role, 0, 0, live_state, last_activity_at,
             stop_kind, 0, pid, pid_start, boot_id),
        )


def _attest_opencode_caller(path, monkeypatch, sid=CALLER):
    _seed_session(path, sid, engine="opencode")
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.setenv("OPENCODE_SESSION_ID", sid)


def no_legacy_files(settings):
    lib = Path(settings.library_dir)
    for root in (lib / "app-marks", lib / "item-favorites"):
        assert not root.exists() or not any(p.is_file() for p in root.rglob("*")), (
            "W5-A must not read or create retired JSON/recovery/body files", root)
    assert not (lib / "session-pins.json").exists(), "W5-A must not create session-pins.json"


def test_oc_pins_sqlite_parity_and_retained_keep_zero_json(tmp_path, monkeypatch):
    path, settings = scenario(tmp_path, monkeypatch)
    _attest_opencode_caller(path, monkeypatch)
    _seed_session(path, CC, engine="claude")
    from oc_pins import SessionPins
    pins = SessionPins(clock=lambda: T0)
    key, other = "program:W5AP01", "program:W5AP02"
    session = "session:claude:" + CC
    assert pins.set(key) is True
    no_legacy_files(settings)
    assert pins.mark(key, "keep") is True
    original = pins.get(key)
    assert original["mark"] == "keep" and original["pinned_at"] == T0
    assert pins.mark("program:ABSENT", "keep") is False
    assert pins.get("program:ABSENT") is None
    assert pins.set(key, False) is False and pins.get(key) is None
    assert SessionPins().set(key) is True and SessionPins().get(key) == original
    pins.set(session)
    batch = pins.apply_batch([(other, pins._set_change(other, True)),
                              (other, pins._mark_change(other, "keep"))])
    assert batch["published"] is True and batch["entries"][other]["mark"] == "keep"
    removed = pins.remove_many([key, session])
    assert removed[key] == original and session in removed
    assert pins.restore(removed) == removed
    assert pins.all()[key] == original and pins.all()[session]["pinned_at"] == T0
    rows = sql_rows(path, "SELECT * FROM mark_marks WHERE cleared_at IS NULL")
    assert {r["kind"] for r in rows} == {"star", "keep"}
    assert {r["subject"] for r in rows} >= {"program:[ap:W5AP01]", "session:" + CC}
    no_legacy_files(settings)


def _room_spies(monkeypatch):
    from engine.room import Room
    calls, owner = [], {"name": ""}
    for name in ("marks", "notes", "view"):
        original = getattr(Room, name, None)
        def spy(self, *args, _method=name, _original=original, **kwargs):
            calls.append((owner["name"], _method, args, dict(kwargs)))
            assert _original is not None, "The W5-A Room read method is missing"
            return _original(self, *args, **kwargs)
        monkeypatch.setattr(Room, name, spy, raising=False)
    return calls, owner


def _trim_fixture(path, tmp_path, settings):
    import history_trim as trim
    import oc_history as history
    _seed_program(path, "[ap:W5AP01]", kind="full", lifecycle="sealed")
    _seed_session(
        path,
        TRIM_SID,
        engine="claude",
        program="[ap:W5AP01]",
        program_kind="program",
        role="worker",
        # [ap:40QKKD] rev 5 §2.1/§6.1: history_trim.plan Fact 1 requires live_state='stopped'.
        live_state="stopped",
        last_activity_at=T0 - 3600,
        stop_kind="done",
        pid=1,
        pid_start=1,
        boot_id="00000000-0000-0000-0000-000000000000",
    )
    archive = history.open_archive(settings.archive_path)
    turns = [{"seq": 0, "role": "user", "ts": int(T0 * 1000), "text": "Finished worker turn."}]
    reduced = history.Reduced(
        turns=turns,
        witness=json.dumps({"kind": "fixture", "id": TRIM_SID}),
        raw_bytes=64,
    )
    row = {
        "key": TRIM_KEY,
        "unit_key": "program:W5AP01",
        "backend": "claude",
        "id": TRIM_SID,
        "native_uuid": TRIM_UUID,
        "program_core": "W5AP01",
        "parent_key": None,
        "kind": "session",
        "role": "worker",
        "title": "A completed worker",
        "created_at": int((T0 - 20 * 86400) * 1000),
        "last_at": int((T0 - 20 * 86400) * 1000),
        "source_json": "{}",
    }
    assert history.write_session(archive, row, reduced, settings=settings) is True
    empty_projects = tmp_path / "empty-projects"
    empty_projects.mkdir(exist_ok=True)
    sources = history.Sources(empty_projects)
    return trim, archive, sources


def _carry_fixture(tmp_path, monkeypatch):
    import oc_carry_forward as cf
    nodes = {
        "old": {"id": "old", "name": "Manager-Session-100 #wfy-ns--local", "note": "", "parent_id": "archive"},
        "new": {"id": "new", "name": "Manager-Session-999 #wfy-ns--local", "note": "", "parent_id": "archive"},
        "[ap:W5AP01]": {"id": "kept-uuid", "name": "[ap:W5AP01] A kept program #prog-root", "note": "", "parent_id": "old"},
    }
    chains = {
        "old": [{"id": "archive", "name": "Archive"}, {"id": "old", "name": nodes["old"]["name"]}],
        "new": [{"id": "archive", "name": "Archive"}, {"id": "new", "name": nodes["new"]["name"]}],
        "[ap:W5AP01]": [
            {"id": "archive", "name": "Archive"},
            {"id": "old", "name": nodes["old"]["name"]},
            {"id": "kept-uuid", "name": nodes["[ap:W5AP01]"]["name"]},
        ],
    }

    async def read_root(wf, handle):
        node = nodes.get(handle)
        if node is None:
            return {"id": None, "name": "", "note": "", "parent_id": None, "error": "unreadable", "archived": False}
        return {**node, "error": None, "archived": False}

    async def ancestors_via_verb(wf, handle):
        return chains[handle]

    monkeypatch.setattr(cf.status, "read_root", read_root)
    monkeypatch.setattr(cf.status, "ancestors_via_verb", ancestors_via_verb)

    class Workflowy:
        async def call(self, family, verb, params=None):
            if (family, verb) == ("system", "cache.refresh"):
                return json.dumps({"success": True})
            if (family, verb) == ("node", "freeze.status"):
                return json.dumps({
                    "success": True,
                    "register": {"readable": True},
                    "enclosing_frozen_roots": [],
                    "registered_without_mark": [],
                    "frozen_roots": [],
                })
            raise AssertionError(f"This local dry plan must not call {family}.{verb}")

    def run():
        return asyncio.run(cf.carry(
            Workflowy(),
            source="old",
            to="new",
            apply=False,
            actor="session:" + CALLER,
            carry_dir=tmp_path / "carry",
            now_fn=lambda: T0,
            out=lambda text: None,
        ))
    return cf, run


def test_history_trim_carry_forward_and_app_notes_read_room_zero_json(tmp_path, monkeypatch):
    path, settings = scenario(tmp_path, monkeypatch)
    monkeypatch.syspath_prepend(str(PANE))
    from memory import app_notes
    calls, owner = _room_spies(monkeypatch)
    seed_mark(path, "program:[ap:W5AP01]", "star")
    seed_mark(path, "program:[ap:W5AP01]", "keep")
    for n in range(26):
        seed_note(path, "session", f"ses_w5anote{n:03d}", f"Complete note number {n}.")
    view_id = seed_view(path)
    seed_note(path, "view_saved", view_id, "The saved view note.")
    owner["name"] = "app_notes.read_sources"
    found = app_notes.read_sources()
    assert len(found) == 27, "read_sources must read SQLite notes, not absent legacy JSON"
    assert [c for c in calls if c[0] == owner["name"] and c[1] == "notes"]
    assert all(c[3].get("state") == "live" and c[3].get("include_parts") is True
               for c in calls if c[1] == "notes")
    assert any(c[1] == "view" and c[2] == (view_id,) for c in calls)
    assert next(n for n in found if n.text == "The saved view note.").root_handle == "[ap:9VKC60]"
    trim, archive, sources = _trim_fixture(path, tmp_path, settings)
    try:
        owner["name"] = "history_trim.plan"
        plan = trim.plan(con=archive, settings=settings, sources=sources, opencode_sessions=[])
        assert plan["eligible"] == []
        assert plan["sessions"][0]["rule"] == "marked"
        assert "starred and kept" in plan["sessions"][0]["reason"]
        assert {c[3].get("kind") for c in calls if c[0] == owner["name"] and c[1] == "marks"} >= {"star", "keep"}
        owner["name"] = "history_trim.trim_one"
        result = trim.trim_one(
            key=TRIM_KEY,
            con=archive,
            settings=settings,
            sources=sources,
            dry_run=True,
            print_report=False,
            opencode_sessions=[],
        )
        assert not result["deleted"]
        assert result["plan"]["sessions"][0]["rule"] == "marked"
        assert {c[3].get("kind") for c in calls if c[0] == owner["name"] and c[1] == "marks"} >= {"star", "keep"}
        cf, carry = _carry_fixture(tmp_path, monkeypatch)
        owner["name"] = "oc_carry_forward"
        report = carry()
        assert report["outcome"] == "planned"
        assert any(
            row["handle"] == "[ap:W5AP01]" and "Room.marks(keep)" in row["reasons"]
            for row in report["maximal"]
        )
        assert any(c[0] == owner["name"] and c[1] == "marks" and c[3].get("kind") == "keep" for c in calls)
        # A4: a direct MarkStore substitution cannot pass by coincidentally producing the same data.
        for function in (trim.plan, trim.trim_one, cf.carry, app_notes.read_sources):
            tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
            assert not any(isinstance(node, ast.Name) and node.id == "MarkStore" for node in ast.walk(tree))
            assert not any(isinstance(node, ast.Constant) and isinstance(node.value, str)
                           and "session-pins.json" in node.value for node in ast.walk(tree))
        # oc_history's existing native-UUID name consumer sees the same prefixed name storage.
        seed_mark(path, "session:" + CC, "name", value="A SQLite display name", meta={"manager_session": "901"})
        import oc_history as history
        transcript = tmp_path / "projects" / "project" / (UUID + ".jsonl")
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"type": "user", "uuid": "msg_w5a",
            "timestamp": "2026-12-10T12:00:00Z", "sessionId": UUID,
            "message": {"role": "user", "content": "A complete transcript message."}}) + "\n", encoding="utf-8")

        class Sources(history.Sources):
            def opencode_sessions(self):
                return []

        captured = history.capture(archive, settings=settings, sources=Sources(transcript.parent.parent))
        assert not captured["failed"], captured
        assert archive.execute("SELECT chosen_name FROM sessions WHERE native_uuid=?", (UUID,)).fetchone()[0] == "A SQLite display name"
        no_legacy_files(settings)
    finally:
        archive.close()


def test_app_notes_consumes_structured_mark_note_parts_without_divider_scraping(tmp_path, monkeypatch):
    path, settings = scenario(tmp_path, monkeypatch)
    from memory import app_notes, note_parts, note_verification, store
    parts = [{"kind": kind, "authorship_source": source, "text": text, "source_refs": []}
             for kind, source, text in (
                 ("dan", "human_typed", "I want every one of my original words kept.\n"),
                 ("summary", "writer_structured", "The agent's separate summary vocabulary.\n"),
                 ("overview", "model_verified", "An opening overview in other words."))]
    text = "".join(p["text"] for p in parts)
    assert "---" not in text and "**Dan's words:**" not in text and "app-note-parts" not in text
    seed_note(path, "turn", CC + "@msg_original", text, parts=parts)
    notes = app_notes.read_sources()
    assert len(notes) == 1, "Structured SQLite note parts must be read without JSON"
    assert [p["kind"] for p in notes[0].parts] == ["dan", "summary", "overview"]
    def no_scraping_or_model(*args, **kwargs):
        raise AssertionError("Typed mark_note_parts must bypass divider/label scraping and model attribution")
    monkeypatch.setattr(note_parts, "labelled", no_scraping_or_model)
    monkeypatch.setattr(note_parts, "classify", no_scraping_or_model)
    monkeypatch.setattr(note_verification, "verify", no_scraping_or_model)
    with closing(store.open_index(tmp_path / "memory.sqlite3")) as db:
        report = app_notes.ingest(SimpleNamespace(store=db, now_ms=int(T0 * 1000)), {},
                                  notes=notes, classifier=no_scraping_or_model, verifier=no_scraping_or_model)
        assert report["notes"] == 1
        l1 = [r["text"] for r in db.execute("SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id "
                                           "WHERE d.level=1 AND c.retrievable=1")]
        l3 = [r["text"] for r in db.execute("SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id "
                                           "WHERE d.level=3 AND c.retrievable=1")]
        assert "\n".join(l1).strip() == parts[0]["text"].strip()
        assert all(p["text"].strip() in "\n".join(l3) for p in parts[1:])
        assert parts[1]["text"].strip() not in "\n".join(l1)
        assert parts[2]["text"].strip() not in "\n".join(l1)
    no_legacy_files(settings)
