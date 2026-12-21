"""Neon (Antigravity) conversations: Room discovery plus the one recorded-transcript decoder.

Every transcript is a temporary ``transcript_full.jsonl`` named by the Room row; nothing globs a ``brains``
folder, reads an mtime, or falls back to History after a broken live read. Neon rows are host sessions with
their engine session id recorded, and L1 marks their conversation link ``not known`` (Neon carries no native
message id of ours).
"""
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

import agy_records
from oc_history import DDL, SESSION_COLUMNS
from memory import l1_history as l1, manager_turns as mt, store

NOW = 1796240000000
NOW_S = NOW / 1000.0
HOUR = 3600000
SID = "agy-11111111-2222-4333-8444-555555555555"
ENGINE_SID = "99999999-8888-4777-8666-555555555555"
KEY = "antigravity:" + SID
NAME = "Manager-Session-360"
DAN_DOOR = "paired:cred-1"


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def neon_transcript(path, turns):
    """turns = [(kind, text, ms)] in strict step order."""
    rows = []
    for step, (kind, text, at) in enumerate(turns):
        if kind == "user":
            rows.append({"step_index": step, "status": "DONE", "source": "USER_EXPLICIT",
                         "type": "USER_INPUT", "content": text, "created_at": iso(at)})
        else:
            rows.append({"step_index": step, "status": "DONE", "source": "MODEL",
                         "type": "PLANNER_RESPONSE", "content": text, "model": "gemini-4-neon",
                         "created_at": iso(at)})
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return path


def neon_turns():
    return [("user", "These are my Neon Manager words.", NOW - 4 * 60000),
            ("assistant", "The Neon Manager replies here.", NOW - 3 * 60000),
            ("user", "Hold every restart today, please.", NOW - 60000)]


def room_row(**changes):
    row = {"id": SID, "engine": "antigravity", "role": "manager", "label": NAME,
           "started_at": NOW_S - 600, "transcript_path": None, "engine_session_id": ENGINE_SID,
           "run_dir": None}
    row.update(changes)
    return row


def conversation(**changes):
    value = {"key": KEY, "id": SID, "name": NAME, "last_at": NOW, "copy": "live", "engine": "antigravity",
             "transcript_path": None, "engine_session_id": ENGINE_SID, "run_dir": None}
    value.update(changes)
    return mt.Conversation(**value)


class Room:
    def __init__(self, sessions=(), messages=()):
        self.sessions, self.message_rows, self.calls = list(sessions), list(messages), []

    # [ap:40QKKD] rev 5 §2.2: Room.open_sessions deleted and replaced by Room.running_sessions.
    def running_sessions(self, *, engine=None, role=None, live=True):
        self.calls.append(("running_sessions", engine, role, live))
        return {"ok": True, "items": [row for row in self.sessions if row["engine"] == engine], "has_more": False, "next_cursor": None}

    def session(self, sid, *, live=True):
        self.calls.append(("session", sid, live))
        for row in self.sessions:
            if row.get("id") == sid:
                return {"ok": True, "data": row}
        return {"ok": False, "error": {"code": "not_found", "message": "session not found"}}

    def sessions_overlapping(self, since, until, *, engine=None, role=None, limit=200, cursor=None):
        self.calls.append(("sessions_overlapping", since, until, role, cursor))
        return {"ok": True, "items": [row for row in self.sessions if row.get("role") == role
                                     and (engine is None or row.get("engine") == engine)],
                "has_more": False, "next_cursor": None}

    def messages(self, **params):
        self.calls.append(("messages", params))
        rows = []
        for row in self.message_rows:
            if "to" in params and row.get("to") != params["to"]:
                continue
            if "passed_to" in params and row.get("passed_to") != params["passed_to"]:
                continue
            if "state" in params and row.get("state", "passed") != params["state"]:
                continue
            if "sender" in params and row.get("sender") != params["sender"]:
                continue
            rows.append(row)
        return {"ok": True, "items": rows, "has_more": False, "next_cursor": None}


def dan_message(**changes):
    value = {"id": 7, "native_id": "u-1", "carry_of": None, "sender": l1.APP_SENDER, "kind": "user",
             "door": DAN_DOOR, "author_kind": "dan_app", "original_text": "These are my Neon Manager words.",
             "created_at": NOW_S, "passed_to": SID, "state": "passed"}
    value.update(changes)
    return value


def archive(tmp_path, *, version=4, turns=None, session_turns=None, purged_path=None):
    """A full pre-C7 archive.sqlite3 row for the Neon Manager, built from the real DDL."""
    path = tmp_path / "archive.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(DDL)
    row = dict.fromkeys(SESSION_COLUMNS)
    row.update(key=KEY, unit_key="unit", backend="antigravity", id=SID, native_uuid=ENGINE_SID,
               kind="manager-session", role="manager", chosen_name=NAME, created_at=NOW - 2 * HOUR,
               last_at=NOW - HOUR, models_json="[]", levels_json="[]", turns=0, turn_facts_json="{}",
               source_json=json.dumps({"backend": "antigravity", "labels": {}}), raw_bytes=0,
               witness="w", body_sha256="s", body_bytes=0, archived_at=NOW - HOUR,
               archive_version=version, is_subagent=0)
    db.execute("INSERT INTO sessions VALUES(" + ",".join("?" for _ in SESSION_COLUMNS) + ")",
               [row[name] for name in SESSION_COLUMNS])
    body = turns or [{"seq": 0, "id": "u-1", "role": "user", "text": "His archived Neon words.", "ts": NOW - 2 * HOUR},
                     {"seq": 1, "id": "a-1", "role": "assistant", "text": "The archived answer.",
                      "ts": NOW - 2 * HOUR + 60000}]
    db.execute("INSERT INTO bodies VALUES(?,?,?)", (KEY, "zlib-json", zlib.compress(json.dumps(body).encode())))
    for seq, metadata in (session_turns or {}).items():
        db.execute("INSERT INTO session_turns VALUES(?,?,?,?,?,?,?,?)",
                   (KEY, seq, body[seq].get("id"), "user", body[seq].get("ts"), None,
                    metadata["author_kind"], json.dumps(metadata.get("segments") or [])))
    db.commit()
    db.close()
    return path


def test_live_neon_conversations_are_discovered_by_room_and_read_from_the_recorded_transcript(tmp_path):
    path = neon_transcript(tmp_path / "transcript_full.jsonl", neon_turns())
    room = Room([room_row(transcript_path=str(path), run_dir=str(tmp_path))])
    convs, info = mt.conversations(now_ms=NOW, rows=[], room=room)
    assert info == {"live": "on", "room_sessions": 1}
    conv, = convs
    assert (conv.key, conv.id, conv.copy, conv.engine) == (KEY, SID, "live", "antigravity")
    assert conv.name == NAME and conv.transcript_path == str(path)
    reduced = mt.turns(conv)
    assert [(t["role"], t["text"]) for t in reduced] == [
        ("user", "These are my Neon Manager words."),
        ("assistant", "The Neon Manager replies here."),
        ("user", "Hold every restart today, please.")]
    assert all(len(t["id"]) == 36 for t in reduced)                      # deterministic UUIDv5 row identities
    found = mt.entries(conv, reduced)
    assert [e.who for e in found] == ["other", "manager", "other"]       # Neon carries no native id of ours
    assert found[0].senders == {"not recorded": 1} and found[1].text == "The Neon Manager replies here."
    # [ap:40QKKD] rev 5 §2.2: Room.open_sessions replaced by Room.running_sessions.
    assert ("running_sessions", "antigravity", "manager", False) in room.calls


def test_live_neon_l1_words_are_promoted_and_their_conversation_link_is_not_known(tmp_path):
    path = neon_transcript(tmp_path / "transcript_full.jsonl", neon_turns())
    room = Room([room_row(transcript_path=str(path), run_dir=str(tmp_path))], [dan_message()])
    db = store.open_index(tmp_path / "index.sqlite3")
    docs = l1.live_turns(db, room=room, now_ms=NOW)
    doc, = docs
    assert doc["key"] == f"h:room:{SID}#M-7"
    assert doc["session"] == NAME and doc["meta_json"]["conversation_link"] == "not known"
    assert doc["meta_json"]["passed_to"] == SID
    assert db.live_info == {"on": True, "turns": 1, "sessions": [NAME]}
    db.close()


def test_a_missing_engine_session_id_or_a_corrupt_transcript_fails_loudly(tmp_path):
    transcript = neon_transcript(tmp_path / "transcript_full.jsonl", neon_turns())
    with pytest.raises(ValueError, match="no engine_session_id"):
        mt.turns(conversation(transcript_path=str(transcript), engine_session_id=None))
    db = store.open_index(tmp_path / "index.sqlite3")
    room = Room([room_row(transcript_path=str(transcript), engine_session_id=None)], [dan_message()])
    with pytest.raises(RuntimeError, match="antigravity_engine_session_id_missing"):
        l1.live_turns(db, room=room, now_ms=NOW)
    db.close()
    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_text("{not json\n", encoding="utf-8")
    with pytest.raises(agy_records.AgyReadError, match="read_failed"):
        mt.turns(conversation(transcript_path=str(corrupt)))
    unordered = tmp_path / "unordered.jsonl"
    unordered.write_text("\n".join(json.dumps(row) for row in [
        {"step_index": 1, "status": "DONE", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "one"},
        {"step_index": 1, "status": "DONE", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "two"},
    ]), encoding="utf-8")
    with pytest.raises(agy_records.AgyReadError, match="step_order_invalid"):
        mt.turns(conversation(transcript_path=str(unordered)))
    with pytest.raises(agy_records.CopyUnavailableError, match="copy_unavailable"):
        mt.turns(conversation(transcript_path=str(tmp_path / "gone.jsonl")))


def test_a_historical_neon_copy_is_chosen_up_front_and_a_live_copy_never_falls_back(tmp_path):
    path = archive(tmp_path)
    purged = room_row(transcript_path="/gone/transcript.jsonl", purge_state="purged",
                      started_at=NOW_S - 3 * HOUR)
    convs, _ = mt.conversations(now_ms=NOW, archive_path=path, room=Room([purged]))
    conv, = convs
    assert conv.copy == "historical" and conv.archived_at == NOW - HOUR
    reduced = mt.turns(conv, archive_path=path)
    assert [t["id"] for t in reduced] == ["u-1", "a-1"]                  # read from archive.sqlite3
    live = room_row(transcript_path="/gone/transcript.jsonl", started_at=NOW_S - 3 * HOUR)
    convs, _ = mt.conversations(now_ms=NOW, archive_path=path, room=Room([live]))
    assert convs[0].copy == "live"
    with pytest.raises(agy_records.CopyUnavailableError, match="copy_unavailable"):
        mt.turns(convs[0], archive_path=path)                            # never silently the History copy


def test_archived_neon_rows_keep_their_persisted_v4_authorship(tmp_path):
    text = "His archived Neon words."
    path = archive(tmp_path, session_turns={
        0: {"author_kind": "dan", "segments": [{"kind": "said", "start": 0, "end": len(text)}]},
        1: {"author_kind": "assistant", "segments": []},
    })
    rows = l1.history_rows(archive_path=path)
    assert len(rows) == 1 and rows[0]["key"] == KEY and rows[0]["_session_turns"][0]["author_kind"] == "dan"
    db = store.open_index(tmp_path / "index.sqlite3")
    counts = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=rows, messages=[])
    assert counts["kept"] == 1 and counts["dropped"] == {} and counts["user_turns"] == 1
    doc = db.chunk_by_ref(f"h:{KEY}#u-1")
    assert doc["author"] == "dan" and doc["meta"]["provenance"] == "archival-legacy"
    assert doc["meta"]["history_key"] == KEY
    db.close()


def test_archival_neon_conversations_render_persisted_dan_turns_without_text_guessing(tmp_path):
    text = "His archived Neon words."
    path = archive(tmp_path, session_turns={
        0: {"author_kind": "dan", "segments": [{"kind": "said", "start": 0, "end": len(text)}]},
    })
    rows = l1.history_rows(archive_path=path)
    convs, info = mt.conversations(live=False, rows=rows)
    conv, = convs
    assert info["reason"] == "archive-only read" and conv.key == KEY and conv.engine == "antigravity"
    assert conv.persisted_turns[0]["author_kind"] == "dan"
    found = mt.entries(conv, mt.turns(conv, archive_path=path))
    assert [(e.who, e.text, e.label) for e in found if e.who != "manager"] == [
        ("dan", text, "archival-legacy")]
    assert found[0].ref == f"h:{KEY}#u-1"
    assert "The archived answer." in mt.render(mt.select(rows=rows, live=False, archive_path=path))
