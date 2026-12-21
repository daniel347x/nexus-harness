"""Large private histories must not enter a request that consumes only selected rows."""
from __future__ import annotations

import importlib

import pytest

from test_manager_v2 import (
    CLAUDE_SID,
    _claude_records,
    _claude_session,
    _engine_path,
    _ensure_store,
    _room,
    _transcript,
    marks_bridge,
    private_engine,
    reader,
)

from engine.store import Store


PROGRAM = "[ap:BOUND1]"
MEMBER = "ses_selected_member"


@pytest.fixture
def large_world(tmp_path):
    """Real SQL and projections, with native reads confined to one private transcript."""
    _ensure_store(cards=True)
    transcript = _transcript(tmp_path / "selected.jsonl", _claude_records())
    _claude_session(transcript)
    with Store.open(_engine_path()) as store:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, title) VALUES (?, 'full', 'open', 'Selected program')",
                (PROGRAM,),
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program, program_kind, holds_seat, covered_seq, "
                "close_on_done, live_state, started_at, last_activity_at) "
                "VALUES (?, 'opencode', 'worker', ?, 'program', 0, 0, 0, 'running', 10, 10)",
                (MEMBER, PROGRAM),
            )
            for number in range(5000):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
                    "close_on_done, live_state, started_at, last_activity_at) "
                    "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'stopped', 1, ?)",
                    (f"unrelated-{number:05}", float(number)),
                )
                tx.execute(
                    'INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, '
                    "passed_to, native_id, claims, passed_seq, author_kind) "
                    "VALUES (?, 'steer', 'job:fixture', ?, 'now', 'steer', 1, 'passed', ?, ?, 1, ?, 'job')",
                    (f"old-{number}", CLAUDE_SID, CLAUDE_SID, f"old-native-{number}", number + 1),
                )
            tx.execute(
                'INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, '
                "passed_to, native_id, claims, passed_seq, author_kind) "
                "VALUES ('selected-input', 'steer', 'job:fixture', ?, 'now', 'steer', 2, "
                "'passed', ?, 'u-1', 1, 5001, 'job')",
                (CLAUDE_SID, CLAUDE_SID),
            )
        with store.write("mark") as tx:
            for number in range(5000):
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', 'Unselected', 1)",
                    (f"session:unrelated-{number:05}",),
                )
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1)",
                    (f"program:[ap:N{number:05}]",),
                )
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 1)",
                    (f"turn:cc-unrelated@turn-{number}",),
                )
                tx.execute(
                    "INSERT INTO mark_notes(subject, subject_kind, subject_id, text, created_at, updated_at) "
                    "VALUES (?, 'turn', ?, 'Unselected note', 1, 1)",
                    (f"turn:cc-unrelated@turn-{number}", f"cc-unrelated@turn-{number}"),
                )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, set_at) VALUES (?, 'name', 'Selected Manager', 2)",
                (f"session:{CLAUDE_SID}",),
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 2)",
                (f"program:{PROGRAM}",),
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, 'star', 2)",
                (f"turn:{CLAUDE_SID}@msg_1",),
            )
    return transcript


def _record_mark_projection(room, monkeypatch):
    observed = []
    original = room._mark_item

    def project(row):
        observed.append(row["subject"])
        return original(row)

    monkeypatch.setattr(room, "_mark_item", project)
    return observed


@pytest.mark.parametrize("surface", ["programs", "program_sessions", "managers"])
def test_selected_payload_does_not_drain_global_marks(large_world, monkeypatch, surface):
    """A09: each real payload hydrates only its selected program/session mark subjects."""
    with _room() as room:
        observed = _record_mark_projection(room, monkeypatch)
        if surface == "programs":
            payload = reader.programs_payload(room, view="24h")
            allowed = {f"program:{PROGRAM}", f"session:{CLAUDE_SID}", f"session:{MEMBER}"}
            assert [row["handle"] for row in payload["programs"]] == [PROGRAM]
        elif surface == "program_sessions":
            payload = reader.program_sessions_payload(room, PROGRAM, scope="open")
            allowed = {f"session:{MEMBER}"}
            assert [row["id"] for row in payload["sessions"]] == [MEMBER]
        else:
            payload = reader.managers_payload(room)
            allowed = {f"session:{CLAUDE_SID}"}
            assert [row["id"] for row in payload["managers"]] == [CLAUDE_SID]
        assert set(observed) <= allowed
        assert len(observed) <= len(allowed)


@pytest.mark.parametrize("surface", ["session", "turns", "capture"])
def test_metadata_and_turn_reads_do_not_hydrate_turn_marks(large_world, monkeypatch, surface):
    """A10: these callers use the session entry, not a complete turn-mark map."""
    with _room() as room:
        observed = _record_mark_projection(room, monkeypatch)
        if surface == "session":
            payload = reader.session_payload(room, CLAUDE_SID)
            assert payload["session"]["display_name"] == "Selected Manager"
        elif surface == "turns":
            payload = reader.turns_payload(room, CLAUDE_SID)
            assert payload["turns"][0]["sender"] == "job:fixture"
        else:
            payload = reader.turn_capture(room, f"turn:{CLAUDE_SID}@msg_1")
            assert payload is not None
        assert observed == [f"session:{CLAUDE_SID}"]


def test_conversation_rounds_select_mark_and_note_scope_before_hydration(large_world, monkeypatch):
    """A33: the conversation mode never consumes another conversation's marks or notes."""
    with _room() as room:
        observed = _record_mark_projection(room, monkeypatch)
        notes = []
        original_notes = room.notes

        def read_notes(**kwargs):
            answer = original_notes(**kwargs)
            notes.extend(row["subject"] for row in answer.get("items", []))
            return answer

        monkeypatch.setattr(room, "notes", read_notes)
        payload = reader.rounds_payload(room, scope="conversation", session_id=CLAUDE_SID)
        assert payload["scope"] == "conversation"
        assert any(row["starred"] for row in payload["items"])
        assert all(subject == f"session:{CLAUDE_SID}" or
                   subject.startswith(f"turn:{CLAUDE_SID}@") for subject in observed)
        assert notes == []


def test_global_turn_items_select_only_names_of_actual_items(large_world, monkeypatch):
    """A11: every real turn item stays, but unrelated session names are not projected."""
    with Store.open(_engine_path()) as store:
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, set_at) "
                "VALUES ('session:cc-unrelated', 'name', 'Legacy name', 2)",
            )
    with _room() as room:
        observed = _record_mark_projection(room, monkeypatch)
        payload = marks_bridge.read_turn_items(room=room)
        assert len(payload["items"]) == 5001
        assert payload["session_names"][CLAUDE_SID]["name"] == "Selected Manager"
        assert payload["session_names"]["cc-unrelated"]["name"] == "Legacy name"
        names = [subject for subject in observed if subject.startswith("session:")]
        assert set(names) == {f"session:{CLAUDE_SID}", "session:cc-unrelated"}


@pytest.mark.parametrize("position, expected", [(None, ["u-1"]), ("a-3", [])])
def test_turn_sender_join_selects_only_native_ids_in_returned_slice(large_world, monkeypatch, position, expected):
    """A24: a no-new-turn poll cannot re-project thousands of older Mail rows."""
    room_module = importlib.import_module("engine.room")
    observed = []
    original = room_module._project_message

    def project(row):
        observed.append(row["native_id"])
        return original(row)

    monkeypatch.setattr(room_module, "_project_message", project)
    with _room() as room:
        payload = reader.turns_payload(room, CLAUDE_SID, position=position)
    assert observed == expected
    if position is None:
        assert payload["turns"][0]["sender"] == "job:fixture"
        assert payload["turns"][0]["author_kind"] == "job"
    else:
        assert payload["changed"] is False and payload["turns"] == []


def test_room_selected_sets_preserve_empty_defaults_and_filtered_keysets(large_world):
    """Exact sets compose with existing predicates and do not become a total-result cap."""
    wanted_subjects = [f"session:unrelated-{number:05}" for number in range(5000)]
    with _room() as room:
        empty = room.marks(subjects=[], include_tag_defs=True)
        assert empty["ok"] and empty["items"] == [] and empty["has_more"] is False
        assert empty["data"]["tag_defs"] == []
        assert len(room.marks(limit=3)["items"]) == 3
        subjects, cursor = [], None
        while True:
            page = room.marks(kind="name", subjects=wanted_subjects, limit=127, cursor=cursor)
            assert page["ok"], page
            subjects.extend(row["subject"] for row in page["items"])
            if not page["has_more"]:
                break
            assert page["next_cursor"] and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert subjects == wanted_subjects

        assert room.messages(passed_to=CLAUDE_SID, state="passed", native_ids=[], limit=2)["items"] == []
        wanted_native = ["old-native-1", "old-native-4999", "u-1"]
        observed, cursor = [], None
        while True:
            page = room.messages(
                passed_to=CLAUDE_SID, state="passed", native_ids=wanted_native,
                native_id_required="nonempty", is_carry=False, limit=1, cursor=cursor,
            )
            assert page["ok"], page
            observed.extend(row["native_id"] for row in page["items"])
            if not page["has_more"]:
                break
            assert page["next_cursor"] and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert observed == wanted_native
