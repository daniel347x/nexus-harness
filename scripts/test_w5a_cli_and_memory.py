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


def no_legacy_files(settings):
    for root in (Path(settings.app_marks_dir), Path(settings.item_favorites_dir)):
        assert not root.exists() or not any(p.is_file() for p in root.rglob("*")), (
            "W5-A must not read or create retired JSON/recovery/body files", root)


def test_oc_pins_sqlite_parity_and_retained_keep_zero_json(tmp_path, monkeypatch, capsys):
    path, settings = scenario(tmp_path, monkeypatch)
    from oc_pins import SessionPins, star_new_program
    pins = SessionPins(clock=lambda: T0)
    key, other = "program:W5AP01", "program:W5AP02"
    session = "session:claude:" + CC
    assert pins.set(key) is True
    no_legacy_files(settings)  # Baseline fails here: SessionPins writes session-pins.json.
    assert pins.mark(key, "keep") is True
    original = pins.get(key)
    assert original["mark"] == "keep" and original["pinned_at"] == T0
    assert pins.mark("program:ABSENT", "keep") is False
    assert pins.get("program:ABSENT") is None
    assert pins.set(key, False) is False and pins.get(key) is None
    assert pins.retained()[key] == original
    assert SessionPins().set(key) is True and SessionPins().get(key) == original
    pins.set(session)
    batch = pins.apply_batch([(other, pins._set_change(other, True)),
                              (other, pins._mark_change(other, "keep"))])
    assert batch["published"] is True and batch["entries"][other]["mark"] == "keep"
    removed = pins.remove_many([key, session])
    assert removed[key] == original and session in removed
    assert pins.restore(removed) == removed
    assert pins.all()[key] == original and pins.snapshot()["pins"] == pins.all()
    assert pins.standing()["state"] == "ok"
    star_new_program("[ap:W5AP03]")
    assert "starred" in capsys.readouterr().out
    assert SessionPins().get("program:W5AP03")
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


def _trim_fixture(tmp_path, monkeypatch, settings):
    import history_trim as trim
    import oc_history as history
    row = {"key": "opencode:ses_w5atrim", "id": "ses_w5atrim", "backend": "opencode",
           "program_core": "W5AP01", "parent_key": None, "evidence": "live",
           "role": "worker", "kind": "worker", "title": "A completed worker"}
    adapter = SimpleNamespace(
        backend="opencode", initial_inventory=True, byte_stores=(), forget_capability=None,
        can_trim_needs_health=False, inventory=lambda scope: [dict(row)],
        labels=lambda row: {}, live=lambda row: False, ended=lambda row: True,
        activity=lambda row: int((T0 - 20 * 86400) * 1000),
        socket=lambda row: None, refresh_status=lambda: None,
        can_forget=lambda caps: False)
    monkeypatch.setattr(trim, "_trim_adapters", lambda **kwargs: {"opencode": adapter})
    seal = {"W5AP01": {"sealed_at": int((T0 - 10 * 86400) * 1000), "seal": "[ap:SEAL01]"}}
    monkeypatch.setattr(trim.oc_seal_ledger, "read", lambda: seal)
    monkeypatch.setattr(trim, "_trim_program_notes", lambda *args: {
        "W5AP01": {"sealed": True, "name": "A kept program", "seal": "[ap:SEAL01]"}})
    monkeypatch.setattr(trim, "_write_plan", lambda report, cfg: str(tmp_path / "unused-trim-plan.json"))
    # A keep assertion never needs a runtime deletion or a live backend.
    host = SimpleNamespace(call=lambda *args, **kwargs: {})
    sources = SimpleNamespace(metrics=history.Metrics())
    archive = history.open_archive(settings.archive_path)
    return trim, archive, sources, host


def _carry_fixture(tmp_path, monkeypatch):
    import oc_carry_forward as cf
    import program_cards
    note = ("```yaml\nprogram_interface:\n  schema_version: 1\n  seed:\n    kind: full\n"
            "  seal: null\n  sessions:\n    - number: 1\n      opencode_session_id: ses_w5atrim\n"
            "      report: null\n```\n")
    records = [
        {"id": "old", "name": "Manager-Session-100 #wfy-ns--local", "note": "", "parent_id": "archive", "modifiedAt": 1},
        {"id": "kept", "name": "[ap:W5AP01] A kept program #prog-root", "note": note, "parent_id": "old", "modifiedAt": 1}]
    async def read_root(wf, handle):
        return {"id": handle, "name": "Manager-Session-999" if handle == "new" else "Manager-Session-100",
                "note": "", "parent_id": "archive", "error": None, "archived": False}
    async def ancestors(*args, **kwargs):
        return [cf.MANAGER_SESSIONS_DOCK]
    async def primary():
        return "999", "new", []
    async def export(*args):
        return records, {"node_count": len(records)}
    async def checkpoint(*args):
        return None
    async def sealed_now(*args):
        return "open", "The fixture is not sealed"
    async def quiet(*args):
        return []
    monkeypatch.setattr(cf.status, "read_root", read_root)
    monkeypatch.setattr(cf.status, "ancestors_of", ancestors)
    monkeypatch.setattr(cf, "primary_dock", primary)
    monkeypatch.setattr(cf, "export_records", export)
    monkeypatch.setattr(cf, "outside_checkpoint", checkpoint)
    monkeypatch.setattr(cf.status, "sealed_now", sealed_now)
    monkeypatch.setattr(cf, "live_blockers", quiet)
    monkeypatch.setattr(cf.status, "program_cores", lambda **kwargs: asyncio.sleep(0, result={"W5AP01"}))
    monkeypatch.setattr(cf, "red_flags", lambda plan: [])
    monkeypatch.setattr(cf, "seal_all_busy", lambda: [])
    monkeypatch.setattr(cf, "window_problem", lambda *args: None)
    monkeypatch.setattr(cf, "slot_state", lambda: {})
    monkeypatch.setattr(cf, "service_active", lambda: False)
    monkeypatch.setattr(cf, "lock_paths", lambda: [])
    monkeypatch.setattr(program_cards, "ProgramCards", lambda: SimpleNamespace(all=lambda cores: {
        "W5AP01": {"purpose": {"text": "The fixture purpose"},
                   "result": {"state": "done", "at": T0, "text": "Finished work"},
                   "owed": {"items": [], "at": T0}}}))
    class Workflowy:
        async def read_note(self, handle):
            return "An empty fixture page", ""
        async def call(self, *args):
            raise AssertionError("This local dry plan must not write Workflowy")
    def run():
        return asyncio.run(cf.carry(SimpleNamespace(source="old", to="new", forward=[], apply=False),
                                   Workflowy(), datetime.fromtimestamp(T0, timezone.utc), {}, out=lambda text: None))
    return cf, run


def _pending(call):
    try:
        result = call()
    except Exception as error:
        assert (type(error).__name__ == "MarkMigrationPendingError"
                or getattr(error, "code", None) == 75
                or "mark_migration_pending" in str(error)), repr(error)
        return
    pytest.fail("An unmigrated mark read must not return empty or usable state: " + repr(result))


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
    trim, archive, sources, host = _trim_fixture(tmp_path, monkeypatch, settings)
    try:
        owner["name"] = "history_trim.plan"
        plan = trim.plan(T0 * 1000, con=archive, settings=settings, sources=sources, host=host)
        assert plan["eligible"] == []
        assert plan["programs"][0]["exclusion"]["reason"] == "program is kept"
        assert {c[3].get("kind") for c in calls if c[0] == owner["name"] and c[1] == "marks"} >= {"star", "keep"}
        owner["name"] = "history_trim.trim_one"
        result = trim.trim_one(key="opencode:ses_w5atrim", con=archive, settings=settings,
                               sources=sources, host=host, dry_run=True, print_report=False)
        assert not result["deleted"] and result["plan"]["programs"][0]["exclusion"]["reason"] == "program is kept"
        assert {c[3].get("kind") for c in calls if c[0] == owner["name"] and c[1] == "marks"} >= {"star", "keep"}
        cf, carry = _carry_fixture(tmp_path, monkeypatch)
        owner["name"] = "oc_carry_forward"
        code, report = carry()
        assert code == 0
        assert any(row["core"] == "W5AP01" and "a Keep mark" in row["reasons"]
                   for row in report["plan"]["forward"])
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
            def host_list(self, **kwargs):
                return []
            def opencode_sessions(self):
                return []
            def antigravity_list(self, *args, **kwargs):
                return []
        telemetry = SimpleNamespace(session=lambda sid: {}, program=lambda core: {}, close=lambda: None)
        captured = history.capture(archive, sources=Sources(transcript.parent.parent),
                                   telemetry=telemetry, settings=settings)
        assert not captured["failed"], captured
        assert archive.execute("SELECT chosen_name FROM sessions WHERE native_uuid=?", (UUID,)).fetchone()[0] == "A SQLite display name"
        no_legacy_files(settings)
        with sqlite3.connect(path) as db:
            db.execute("DELETE FROM mark_meta WHERE key='migrated_at'")
        for label, call in (
            ("app_notes.read_sources", app_notes.read_sources),
            ("history_trim.plan", lambda: trim.plan(T0 * 1000, con=archive, settings=settings, sources=sources, host=host)),
            ("history_trim.trim_one", lambda: trim.trim_one(key="opencode:ses_w5atrim", con=archive,
                settings=settings, sources=sources, host=host, dry_run=True, print_report=False)),
            ("oc_carry_forward", carry)):
            owner["name"] = label
            _pending(call)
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
