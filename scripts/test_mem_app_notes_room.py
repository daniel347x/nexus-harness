"""Unit 9 real-Room tests for memory/app_notes.py Room-sourced engine resolution.

Exercises ONLY Store.memory(), Room.over(store), and private tmp_path memory indexes;
never opens live engine.sqlite3, live memory indexes, or legacy JSON mark files.
"""
from __future__ import annotations

from contextlib import closing
import json
from types import SimpleNamespace

import pytest

from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from memory import app_notes, note_parts, note_verification, store as memory_store

T0 = 1_796_911_200.0
CC_SID = "cc-11111111-2222-4333-8444-555555555555"
AGY_SID = "agy-66666666-7777-4888-8999-aaaaaaaaaaaa"
OC_SID = "ses_opencode001"


def _open_real_store(*, with_state: bool = True) -> Store:
    st = Store.memory()
    if with_state:
        state_schema.ensure(st)
        # [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state via a PK read on purges.
        purge_schema.ensure(st)
    mark_schema.ensure(st)
    with st.write("mark") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO mark_meta (key, value, updated_at) VALUES ('migrated_at', ?, ?)",
            (str(T0), T0),
        )
    return st


def _seed_session(st: Store, sid: str, engine: str) -> None:
    with st.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
            "VALUES (?, ?, 'worker', 0, 0, 0)",
            (sid, engine),
        )


def _seed_note(st: Store, subject_kind: str, subject_id: str, text: str, *, parts: list[dict] | None = None) -> int:
    subject = f"{subject_kind}:{subject_id}"
    with st.write("mark") as tx:
        cur = tx.execute(
            "INSERT INTO mark_notes (subject, subject_kind, subject_id, text, created_at, updated_at, noted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (subject, subject_kind, subject_id, text, T0, T0, T0),
        )
        note_id = int(cur.lastrowid)
        for seq, part in enumerate(parts or ()):
            tx.execute(
                "INSERT INTO mark_note_parts (note_id, seq, kind, authorship_source, text, source_refs_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    note_id,
                    seq,
                    part["kind"],
                    part["authorship_source"],
                    part["text"],
                    json.dumps(part.get("source_refs") or []),
                ),
            )
    return note_id


def test_turn_notes_resolve_engine_from_room_session_for_all_engines_and_ingest_parts(tmp_path, monkeypatch):
    st = _open_real_store()
    try:
        _seed_session(st, CC_SID, "claude")
        _seed_session(st, AGY_SID, "antigravity")
        _seed_session(st, OC_SID, "opencode")

        parts = [
            {"kind": "dan", "authorship_source": "human_typed", "text": "Keep Dan's exact words.\n", "source_refs": []},
            {"kind": "summary", "authorship_source": "writer_structured", "text": "Agent summary.\n", "source_refs": []},
            {"kind": "overview", "authorship_source": "model_verified", "text": "Overview sentence.", "source_refs": []},
        ]
        full_text = "".join(p["text"] for p in parts)

        _seed_note(st, "turn", f"{CC_SID}@msg_claude1", full_text, parts=parts)
        _seed_note(st, "turn", f"{CC_SID}@msg_claude2/toolu_99", "Second note same claude session.")
        _seed_note(st, "turn", f"{AGY_SID}@msg_agy1", "Antigravity turn note.")
        _seed_note(st, "turn", f"{OC_SID}@msg_oc1", "OpenCode turn note.")

        room = Room.over(st)
        session_lookups: list[tuple[str, bool]] = []
        orig_session = room.session

        def tracked_session(sid: str, *, tx=None, live: bool = True):
            session_lookups.append((sid, live))
            return orig_session(sid, tx=tx, live=live)

        monkeypatch.setattr(room, "session", tracked_session)
        notes = app_notes.read_sources(room=room)
        assert len(notes) == 4

        by_source = {n.source: n for n in notes}
        assert set(by_source) == {
            f"item:claude:{CC_SID}@msg_claude1",
            f"item:claude:{CC_SID}@msg_claude2/toolu_99",
            f"item:antigravity:{AGY_SID}@msg_agy1",
            f"item:opencode:{OC_SID}@msg_oc1",
        }
        assert by_source[f"item:claude:{CC_SID}@msg_claude1"].target == f"h:claude:{CC_SID}#msg_claude1"
        assert by_source[f"item:claude:{CC_SID}@msg_claude1"].session == f"claude:{CC_SID}"
        assert by_source[f"item:claude:{CC_SID}@msg_claude2/toolu_99"].target == f"h:claude:{CC_SID}#msg_claude2"
        assert by_source[f"item:antigravity:{AGY_SID}@msg_agy1"].target == f"h:antigravity:{AGY_SID}#msg_agy1"
        assert by_source[f"item:antigravity:{AGY_SID}@msg_agy1"].session == f"antigravity:{AGY_SID}"
        assert by_source[f"item:opencode:{OC_SID}@msg_oc1"].target == f"h:opencode:{OC_SID}#msg_oc1"
        assert by_source[f"item:opencode:{OC_SID}@msg_oc1"].session == f"opencode:{OC_SID}"

        # Each distinct session id is looked up once with live=False.
        assert session_lookups == [(CC_SID, False), (AGY_SID, False), (OC_SID, False)]

        # Structured parts on the resolved turn note ingest into L1 (dan) and L3 (summary, overview).
        def no_fallback(*args, **kwargs):
            raise AssertionError("structured mark_note_parts must bypass label scraping and model classify/verify")

        monkeypatch.setattr(note_parts, "labelled", no_fallback)
        monkeypatch.setattr(note_parts, "classify", no_fallback)
        monkeypatch.setattr(note_verification, "verify", no_fallback)

        structured = by_source[f"item:claude:{CC_SID}@msg_claude1"]
        assert [p["kind"] for p in structured.parts] == ["dan", "summary", "overview"]
        with closing(memory_store.open_index(tmp_path / "memory.sqlite3")) as db:
            report = app_notes.ingest(
                SimpleNamespace(store=db, now_ms=int(T0 * 1000)),
                {},
                notes=[structured],
                classifier=no_fallback,
                verifier=no_fallback,
            )
            assert report["notes"] == 1
            l1 = [
                r["text"]
                for r in db.execute(
                    "SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=1 AND c.retrievable=1"
                )
            ]
            l3 = [
                r["text"]
                for r in db.execute(
                    "SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=3 AND c.retrievable=1"
                )
            ]
            assert "\n".join(l1).strip() == "Keep Dan's exact words."
            assert "Agent summary." in "\n".join(l3)
            assert "Overview sentence." in "\n".join(l3)
            assert "Agent summary." not in "\n".join(l1)
    finally:
        st.close()


def test_session_notes_use_room_recorded_engine_never_id_prefix():
    st = _open_real_store()
    try:
        # Deliberately pair ses_ prefix with engine='antigravity' in Room to prove zero prefix guessing.
        _seed_session(st, OC_SID, "antigravity")
        _seed_session(st, CC_SID, "claude")
        _seed_note(st, "session", OC_SID, "Session note with Room-recorded engine.")
        _seed_note(st, "session", CC_SID, "Claude session note.")
        _seed_note(st, "session", AGY_SID, "Archived session note with no sessions row.")

        notes = app_notes.read_sources(room=Room.over(st))
        by_source = {n.source: n for n in notes}

        assert f"session:antigravity:{OC_SID}" in by_source
        assert by_source[f"session:antigravity:{OC_SID}"].target == f"session:antigravity:{OC_SID}"
        assert by_source[f"session:antigravity:{OC_SID}"].session == f"antigravity:{OC_SID}"

        assert f"session:claude:{CC_SID}" in by_source
        assert by_source[f"session:claude:{CC_SID}"].session == f"claude:{CC_SID}"

        # Absent session row (not_found) stays honest engine-free instead of guessing from agy- prefix.
        assert f"session:{AGY_SID}" in by_source
        assert by_source[f"session:{AGY_SID}"].target == f"session:{AGY_SID}"
        assert by_source[f"session:{AGY_SID}"].session == AGY_SID
    finally:
        st.close()


def test_turn_notes_without_session_row_emit_engine_free_and_ingest_parts_cleanly(tmp_path, monkeypatch):
    """Mirrors archived/purged sessions and T2's mark_notes-only fixture: zero crash and zero prefix guessing."""
    st = _open_real_store()
    try:
        parts = [
            {"kind": "dan", "authorship_source": "human_typed", "text": "Original human words.\n", "source_refs": []},
            {"kind": "summary", "authorship_source": "writer_structured", "text": "Summary words.\n", "source_refs": []},
            {"kind": "overview", "authorship_source": "model_verified", "text": "Overview words.", "source_refs": []},
        ]
        full_text = "".join(p["text"] for p in parts)
        _seed_note(st, "turn", f"{CC_SID}@msg_original", full_text, parts=parts)
        _seed_note(st, "turn", f"{AGY_SID}@msg_agy", "Orphan agy note.")
        _seed_note(st, "turn", f"{OC_SID}@msg_oc", "Orphan opencode note.")

        notes = app_notes.read_sources(room=Room.over(st))
        assert [n.source for n in notes] == [
            f"item:{CC_SID}@msg_original",
            f"item:{AGY_SID}@msg_agy",
            f"item:{OC_SID}@msg_oc",
        ]
        assert all(n.target is None and n.session is None for n in notes)
        assert [p["kind"] for p in notes[0].parts] == ["dan", "summary", "overview"]

        def no_fallback(*args, **kwargs):
            raise AssertionError("structured mark_note_parts must bypass label scraping and model classify/verify")

        monkeypatch.setattr(note_parts, "labelled", no_fallback)
        monkeypatch.setattr(note_parts, "classify", no_fallback)
        monkeypatch.setattr(note_verification, "verify", no_fallback)

        with closing(memory_store.open_index(tmp_path / "memory.sqlite3")) as db:
            report = app_notes.ingest(
                SimpleNamespace(store=db, now_ms=int(T0 * 1000)),
                {},
                notes=[notes[0]],
                classifier=no_fallback,
                verifier=no_fallback,
            )
            assert report["notes"] == 1
            l1 = [
                r["text"]
                for r in db.execute(
                    "SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=1 AND c.retrievable=1"
                )
            ]
            l3 = [
                r["text"]
                for r in db.execute(
                    "SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=3 AND c.retrievable=1"
                )
            ]
            assert "\n".join(l1).strip() == "Original human words."
            assert "Summary words." in "\n".join(l3)
            assert "Overview words." in "\n".join(l3)
    finally:
        st.close()


def test_room_session_errors_fail_loudly():
    # Missing sessions table -> real Room.session returns unknown_coverage -> must raise loudly.
    st = _open_real_store(with_state=False)
    try:
        _seed_note(st, "turn", f"{CC_SID}@msg_err", "Note on store without sessions table.")
        with pytest.raises(RuntimeError, match="unknown_coverage"):
            app_notes.read_sources(room=Room.over(st))
    finally:
        st.close()

    # Non-not_found error envelope from Room.session -> must raise loudly.
    class _ErrorRoom:
        def notes(self, **_kw):
            return {
                "ok": True,
                "items": [{
                    "id": 1,
                    "subject": f"turn:{CC_SID}@msg_1",
                    "subject_kind": "turn",
                    "subject_id": f"{CC_SID}@msg_1",
                    "text": "A note.",
                    "noted_at": T0,
                }],
                "has_more": False,
                "next_cursor": None,
            }

        def session(self, sid, *, live=True):
            return {"ok": False, "code": "read_failed", "message": "store busy"}

    with pytest.raises(RuntimeError, match="read_failed"):
        app_notes.read_sources(room=_ErrorRoom())

    # Invalid non-None engine value from Room.session -> must raise loudly.
    class _BadEngineRoom(_ErrorRoom):
        def session(self, sid, *, live=True):
            return {"ok": True, "data": {"id": sid, "engine": "bogus-engine"}}

    with pytest.raises(RuntimeError, match="unknown engine"):
        app_notes.read_sources(room=_BadEngineRoom())


def test_model_verified_dan_part_never_promotes_to_l1(tmp_path, monkeypatch):
    """9e invariant: model_verified parts stay strictly at L3 even if marked kind='dan'."""
    st = _open_real_store()
    try:
        parts = [
            {"kind": "dan", "authorship_source": "model_verified", "text": "Model-claimed Dan line.", "source_refs": []},
        ]
        _seed_note(st, "turn", f"{CC_SID}@msg_mv", parts[0]["text"], parts=parts)
        notes = app_notes.read_sources(room=Room.over(st))
        assert len(notes) == 1

        def no_fallback(*args, **kwargs):
            raise AssertionError("structured mark_note_parts must not fall back to label scraping or model calls")

        monkeypatch.setattr(note_parts, "labelled", no_fallback)
        monkeypatch.setattr(note_parts, "classify", no_fallback)
        monkeypatch.setattr(note_verification, "verify", no_fallback)

        with closing(memory_store.open_index(tmp_path / "memory.sqlite3")) as db:
            report = app_notes.ingest(
                SimpleNamespace(store=db, now_ms=int(T0 * 1000)),
                {},
                notes=notes,
                classifier=no_fallback,
                verifier=no_fallback,
            )
            assert report["notes"] == 1
            l1 = [r["text"] for r in db.execute("SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=1")]
            l3 = [r["text"] for r in db.execute("SELECT c.text FROM chunks c JOIN docs d ON d.doc_id=c.doc_id WHERE d.level=3 AND c.retrievable=1")]
            assert l1 == []
            assert "Model-claimed Dan line." in "\n".join(l3)
    finally:
        st.close()
