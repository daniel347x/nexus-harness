"""The Manager-conversation reader: Room discovery, a chosen live/historical copy and committed sender links.

Everything here runs on an injected Room collaborator, a temporary pre-C7 archive, or an injected transcript
reader: no live store, no live archive and no text classification. A broken live transcript must raise; the
source copy is chosen up front from recorded facts and never from a caught exception.
"""
import json
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

from memory import manager_turns as mt

HOUR = 3600000
NOW = 1796240000000
SID = "cc-0000000a-0000-4000-8000-000000000001"
KEY = "claude:" + SID
NEON = "agy-11111111-2222-4333-8444-555555555555"


def turn(seq, role, text, *, ts=None, ident=None, origin=None):
    value = {"seq": seq, "role": role, "ts": NOW - (100 - seq) * 60000 if ts is None else ts, "text": text}
    if ident:
        value["id"] = ident
    if origin:
        value["origin"] = origin
    return value


def conversation_turns(prefix=""):
    return [
        turn(0, "user", f"{prefix}Greetings! Please node.read the page", ident="u-0"),
        turn(1, "assistant", f"{prefix}Set up and ready."),
        turn(2, "user", f"{prefix}Please merge it, but tell me before any restart.", ident="u-1"),
        turn(3, "assistant", ""),
        turn(4, "assistant", f"{prefix}Merged [ap:KAGHVA]'s branch."),
        turn(5, "assistant", f"{prefix}No restart yet."),
        turn(6, "user", "📦 Batch B0267: 2 items", ident="u-batch"),
        turn(7, "user", "<task-notification>done</task-notification>", ident="u-note",
             origin="task-notification"),
        turn(8, "assistant", f"{prefix}B0267.1 → [ap:31RYU5]: go ahead."),
    ]


def dan_message(**changes):
    value = {"id": 7, "native_id": "u-1", "carry_of": None, "sender": "app:oc-manager-app",
             "kind": "user", "door": "paired:cred-1", "author_kind": "dan_app",
             "original_text": "Please merge it, but tell me before any restart."}
    value.update(changes)
    return value


class Room:
    """Injected Room collaborator: running_sessions discovery ([ap:40QKKD] rev 5 §2.2) and passed_to message pages."""

    def __init__(self, sessions=(), messages=None, fail=None, pages=None):
        self.sessions = list(sessions)
        self.messages_by_state = dict(messages or {})
        self.pages = pages
        self.fail = fail
        self.calls = []

    def running_sessions(self, *, engine=None, role=None, live=True):
        # [ap:40QKKD] rev 5 §2.2: Room.running_sessions replaces deleted Room.open_sessions.
        self.calls.append(("running_sessions", engine, role, live))
        if self.fail is not None:
            raise self.fail
        return {"ok": True, "items": [s for s in self.sessions if s.get("engine") == engine], "has_more": False, "next_cursor": None}

    def messages(self, **params):
        self.calls.append(("messages", params))
        if self.pages is not None:
            return self.pages(params)
        state = params.get("state")
        rows = self.messages_by_state.get(state, [])
        passed_to = params.get("passed_to")
        if passed_to is not None:
            rows = [m for m in rows if m.get("passed_to", passed_to) == passed_to]
        return {"ok": True, "items": list(rows), "has_more": False, "next_cursor": None}


def archive(tmp_path, sessions):
    """A reduced pre-C7 History archive: sessions = [(row fields, turns)]."""
    path = tmp_path / "archive.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (key TEXT, id TEXT, role TEXT, chosen_name TEXT, title TEXT, cwd TEXT, "
               "source_json TEXT, created_at INT, last_at INT, archived_at INT)")
    db.execute("CREATE TABLE bodies (key TEXT, codec TEXT, body BLOB)")
    for row, turns in sessions:
        fields = {"role": "manager", "chosen_name": row["id"], "title": None, "cwd": None,
                  "source_json": "{}", "created_at": 0}
        fields.update(row)
        db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(fields[k] for k in (
            "key", "id", "role", "chosen_name", "title", "cwd", "source_json", "created_at", "last_at",
            "archived_at")))
        db.execute("INSERT INTO bodies VALUES (?,?,?)",
                   (row["key"], "zlib", zlib.compress(json.dumps(turns).encode())))
    db.commit()
    db.close()
    return path


def archived_row(n, *, last_at, archived_at=None, labels=None):
    sid = f"cc-0000000{n}-0000-4000-8000-000000000000"
    return {"key": "claude:" + sid, "id": sid, "chosen_name": f"Manager-Session-35{n}", "last_at": last_at,
            "archived_at": archived_at or last_at, "source_json": json.dumps({"labels": labels or {}})}


def room_row(sid, *, engine="claude", label="Manager-Session-353", started_at=NOW - 60000,
             transcript_path=None, purged=False, engine_session_id=None, run_dir=None):
    row = {"id": sid, "engine": engine, "role": "manager", "label": label, "started_at": started_at / 1000,
           "transcript_path": transcript_path, "engine_session_id": engine_session_id, "run_dir": run_dir}
    if purged:
        row["purge_state"] = "purged"
    return row


def live(sid=SID, **changes):
    return mt.Conversation(KEY, sid, "Manager-Session-352", NOW, copy="live", engine="claude", **changes)


def test_choose_copy_is_decided_up_front_from_recorded_facts():
    assert mt.choose_copy(None) == "historical"
    assert mt.choose_copy({}) == "historical"
    assert mt.choose_copy({"transcript_path": None}) == "historical"
    assert mt.choose_copy({"transcript_path": "   "}) == "historical"
    assert mt.choose_copy({"transcript_path": "/t.jsonl"}) == "live"
    assert mt.choose_copy({"transcript_path": "/t.jsonl", "purged": True}) == "historical"
    assert mt.choose_copy({"transcript_path": "/t.jsonl", "purge_state": "purged"}) == "historical"
    with pytest.raises(ValueError, match="copy must be"):
        mt.Conversation(KEY, SID, "Manager-Session-352", NOW, copy="guess")


def test_conversations_list_room_managers_and_merge_the_archived_row(tmp_path):
    archived = archived_row(1, last_at=NOW - 2 * HOUR, archived_at=NOW - HOUR)
    path = archive(tmp_path, [(archived, conversation_turns("arch "))])
    historical = room_row(archived["id"], started_at=NOW - 2 * HOUR)
    live_row = room_row(SID, transcript_path="/t.jsonl", started_at=NOW - 60000)
    purged = room_row("cc-00000003-0000-4000-8000-000000000000", transcript_path="/gone.jsonl", purged=True,
                      started_at=NOW - 3 * HOUR)
    neon = room_row(NEON, engine="antigravity", label="Neon", transcript_path="/neon.jsonl",
                    engine_session_id="agy-engine", run_dir="/run", started_at=NOW - 4 * HOUR)
    room = Room([live_row, historical, purged, neon])
    convs, info = mt.conversations(now_ms=NOW, archive_path=path, room=room)
    assert info == {"live": "on", "room_sessions": 4}
    assert [c.id for c in convs] == [SID, archived["id"], purged["id"], NEON]
    assert convs[0].copy == convs[0].source == "live" and convs[0].engine == "claude"
    assert convs[0].name == "Manager-Session-353" and convs[0].last_at == NOW - 60000
    assert convs[1].copy == "historical" and convs[1].archived_at == NOW - HOUR
    assert convs[2].copy == "historical"                       # purged: never a live read
    assert convs[3].copy == "live" and convs[3].engine == "antigravity"
    # [ap:40QKKD] rev 5 §2.2: Room.running_sessions replaces deleted Room.open_sessions.
    assert ("running_sessions", "claude", "manager", False) in room.calls


def test_conversations_raise_on_room_failure_without_a_history_fallback(tmp_path):
    path = archive(tmp_path, [(archived_row(1, last_at=NOW), conversation_turns())])
    with pytest.raises(RuntimeError, match="host down"):
        mt.conversations(now_ms=NOW, archive_path=path, room=Room(fail=RuntimeError("host down")))


def test_conversations_archive_only_read_reports_its_copy(tmp_path):
    path = archive(tmp_path, [(archived_row(1, last_at=NOW), conversation_turns())])
    convs, info = mt.conversations(live=False, archive_path=path)
    assert info == {"live": "off", "copy": "historical", "reason": "archive-only read"}
    assert [c.id for c in convs] == [archived_row(1, last_at=NOW)["id"]] and convs[0].copy == "historical"


def test_conversations_from_supplied_rows_never_read_the_archive():
    rows = [{"key": KEY, "id": SID, "chosen_name": "Manager-Session-352", "last_at": NOW,
             "archived_at": NOW, "backend": "claude", "archive_version": 4,
             "_session_turns": {2: {"author_kind": "dan"}}}]
    convs, info = mt.conversations(live=False, rows=rows)
    assert info["reason"] == "archive-only read" and convs[0].archived_at == NOW
    assert convs[0].persisted_turns == {2: {"author_kind": "dan"}}


def test_entries_link_senders_by_exact_native_id_and_join_replies():
    conv = live()
    found = mt.entries(conv, conversation_turns(), messages_by_native_id={"u-1": dan_message()})
    assert [e.who for e in found] == ["other", "manager", "dan", "manager", "other", "manager"]
    dan = found[2]
    assert dan.text == "Please merge it, but tell me before any restart."
    assert dan.ref == f"h:room:{SID}#M-7"
    assert found[3].text == "Merged [ap:KAGHVA]'s branch.\n\nNo restart yet."   # empty turn skipped, joined
    marker = found[4]
    assert marker.count == 2 and marker.senders == {"not recorded": 2}
    assert "2 messages not shown: not recorded ×2" in mt.block(marker, 4000)
    assert "2 messages not shown" in mt.block(marker, 4000)
    assert "1 message not shown: not recorded" in mt.block(found[0], 4000)


def test_entries_display_the_committed_author_kind_or_sender_for_other_messages():
    turns = [
        turn(0, "user", "A job notice.", ident="u-2"),
        turn(1, "user", "An agent's note.", ident="u-3"),
        turn(2, "user", "The app's own notice.", ident="u-4"),
        turn(3, "user", "A carried Dan message.", ident="u-5"),
    ]
    messages = {
        "u-2": {"id": 8, "native_id": "u-2", "carry_of": None, "sender": "job:abc", "kind": "user",
                "author_kind": None},
        "u-3": {"id": 9, "native_id": "u-3", "carry_of": None, "sender": "agent:worker", "kind": "user",
                "author_kind": "agent"},
        "u-4": {"id": 10, "native_id": "u-4", "carry_of": None, "sender": "app:oc-manager-app",
                "kind": "notice", "author_kind": "app_notice"},
        "u-5": {"id": 11, "native_id": "u-5", "carry_of": 7, "sender": "app:oc-manager-app", "kind": "user",
                "author_kind": "dan_app"},
    }
    found = mt.entries(live(), turns, messages_by_native_id=messages)
    assert [e.who for e in found] == ["other"]
    assert found[0].senders == {"job:abc": 1, "agent": 1, "app_notice": 1, "dan_app": 1}
    assert "job:abc, agent, app_notice, dan_app" in mt.block(found[0], 4000)


def test_historical_entries_use_persisted_author_kind_and_never_guess_from_text():
    words = ["The first persisted paragraph of his.", "The relayed paragraph."]
    meta = {
        2: {"author_kind": "dan", "segments": [{"kind": "said", "start": 0, "end": len(words[0])}]},
        3: {"author_kind": "relayed_dan",
            "segments": [{"kind": "relayed", "start": 0, "end": len(words[1])}]},
        4: {"author_kind": "agent", "segments": [{"kind": "said", "start": 0, "end": 12}]},
    }
    conv = mt.Conversation(KEY, SID, "Manager-Session-352", NOW, copy="historical", persisted_turns=meta)
    reduced = [turn(2, "user", words[0], ident="t-2"), turn(3, "user", words[1], ident="t-3"),
               turn(4, "user", "An agent wrote this.", ident="t-4")]
    found = mt.entries(conv, reduced)
    assert [(e.who, e.text, e.label) for e in found] == [
        ("dan", words[0], "archival-legacy"), ("dan", words[1], "relayed"), ("other", "", "agent")]
    assert found[0].ref == f"h:{KEY}#t-2"
    live_conv = live()
    live_conv.persisted_turns = meta
    assert [e.who for e in mt.entries(live_conv, reduced)] == ["other"]


def test_reader_reads_each_conversation_once_and_loads_its_messages_once():
    conv = live()
    room = Room(messages={"waiting": [], "passing": [],
                          "passed": [dan_message(passed_to=SID)], "returned": []})
    calls = []

    def read(conversation):
        calls.append(conversation.id)
        return conversation_turns()

    reader = mt.Reader(room=room, read=read)
    first, second = reader(conv), reader(conv)
    assert calls == [SID] and first is second
    assert [e.who for e in first].count("dan") == 1
    message_calls = [call for call in room.calls if call[0] == "messages"]
    assert len(message_calls) == len(mt.l1_history.MESSAGE_STATES)


def test_session_messages_by_native_id_pages_and_ignores_carries_and_missing_ids():
    pages = {"passed": [
        {"ok": True, "items": [{"id": 1, "native_id": "n1"}, {"id": 2, "native_id": "n2", "carry_of": 7}],
         "has_more": True, "next_cursor": "c2"},
        {"ok": True, "items": [{"id": 3, "native_id": "n1"}, {"id": 4, "native_id": None}], "has_more": False, "next_cursor": None},
    ]}

    def page(params):
        found = pages.get(params.get("state")) or []
        index = 0 if params.get("cursor") is None else 1
        return found[index] if index < len(found) else {"ok": True, "items": [], "has_more": False, "next_cursor": None}

    room = Room(pages=page)
    assert mt.session_messages_by_native_id(room, SID) == {"n1": {"id": 3, "native_id": "n1"}}
    cursors = [call[1].get("cursor") for call in room.calls if call[0] == "messages"]
    assert None in cursors and "c2" in cursors


def test_session_messages_by_native_id_refuses_a_stalled_cursor():
    room = Room(pages=lambda params: {"ok": True, "items": [{"id": 1, "native_id": "n1"}],
                                      "has_more": True, "next_cursor": "stuck"})
    with pytest.raises(RuntimeError, match="cursor_stalled"):
        mt.session_messages_by_native_id(room, SID)


def write_claude_transcript(path):
    records = [
        {"type": "user", "uuid": "u-native", "timestamp": "2026-12-05T06:00:00Z",
         "message": {"role": "user", "content": "These are Dan's live words."}},
        {"type": "assistant", "uuid": "a-native", "timestamp": "2026-12-05T06:01:00Z",
         "message": {"id": "msg_native", "role": "assistant", "content": [{"type": "text", "text": "Live answer."}]}},
    ]
    path.write_text("\n".join(json.dumps(record) for record in records), encoding="utf-8")
    return path


def test_turns_reads_a_live_claude_transcript_and_its_historical_copy_alike(tmp_path):
    path = write_claude_transcript(tmp_path / "transcript.jsonl")
    live_conv = live(transcript_path=str(path))
    reduced = mt.turns(live_conv)
    assert [(t["id"], t["role"], t["text"]) for t in reduced] == [
        ("u-native", "user", "These are Dan's live words."), ("msg_native", "assistant", "Live answer.")]
    body = [{"seq": 0, "id": "u-native", "role": "user", "text": "These are Dan's live words.", "ts": 1},
            {"seq": 1, "id": "msg_native", "role": "assistant", "text": "Live answer.", "ts": 2}]
    archived = archive(tmp_path, [({"key": KEY, "id": SID, "last_at": NOW, "archived_at": NOW}, body)])
    historical = mt.Conversation(KEY, SID, "Manager-Session-352", NOW)
    assert [t["id"] for t in mt.turns(historical, archive_path=archived)] == ["u-native", "msg_native"]
    assert mt.history_turns(KEY, archive_path=archived) == body
    assert mt.history_turns("claude:cc-missing", archive_path=archived) == []


def test_a_broken_live_transcript_raises_and_never_falls_back_to_history(tmp_path):
    path = archive(tmp_path, [({"key": KEY, "id": SID, "last_at": NOW, "archived_at": NOW},
                               conversation_turns())])
    missing = live(transcript_path=str(tmp_path / "gone.jsonl"))
    with pytest.raises(Exception, match="copy_unavailable"):
        mt.turns(missing, archive_path=path)
    no_path = live(transcript_path=None)
    with pytest.raises(ValueError, match="no transcript_path"):
        mt.turns(no_path, archive_path=path)
    neon = mt.Conversation("antigravity:" + NEON, NEON, "Neon", NOW, copy="live", engine="antigravity",
                           transcript_path=str(tmp_path / "neon.jsonl"), engine_session_id=None)
    with pytest.raises(ValueError, match="no engine_session_id"):
        mt.turns(neon)


def test_recent_walks_back_across_conversations_within_the_budget():
    older = mt.Conversation("claude:cc-a", "cc-a", "Manager-Session-351", NOW - 5 * HOUR)
    newer = live()
    data = {"cc-a": mt.entries(older, conversation_turns("old ")),
            SID: mt.entries(newer, conversation_turns("new "), messages_by_native_id={"u-1": dan_message()})}
    read = lambda conv: data[conv.id]
    sizes = [len(mt.block(e, 4000)) + 2 for e in data[SID]]
    whole_newer = sum(sizes)
    picked = mt.recent([newer, older], read, chars=whole_newer + len(mt.block(data["cc-a"][-1], 4000)) + 2,
                       sessions=2, per_turn=4000)
    assert [c.id for c, _, _ in picked] == ["cc-a", SID]              # oldest conversation first
    assert picked[1][2] is True and picked[0][2] is False             # the newer whole, the older's tail only
    assert picked[0][1] == data["cc-a"][-1:]
    only_newest = mt.recent([newer, older], read, chars=sizes[-1] + 2, sessions=2, per_turn=4000)
    assert only_newest[0][1] == data[SID][-1:]                        # never skips a turn to fit a smaller one
    tiny = mt.recent([newer], read, chars=1, sessions=2, per_turn=4000)
    assert tiny[0][1] == data[SID][-1:]                               # the newest turn is always shown
    assert mt.recent([newer, older], read, chars=10 ** 6, sessions=1, per_turn=4000)[0][0].id == SID


def test_about_finds_the_handle_with_neighbours_skips_shown_and_keeps_its_budget():
    conv = live()
    found = mt.entries(conv, conversation_turns(), messages_by_native_id={"u-1": dan_message()})
    read = lambda c: found
    windows, above = mt.about([conv], read, "31RYU5", chars=10 ** 6, sessions=8, per_turn=4000)
    assert len(windows) == 1 and [e.who for e in windows[0][1]] == ["other", "manager"]
    windows, _ = mt.about([conv], read, "KAGHVA", chars=10 ** 6, sessions=8, per_turn=4000)
    assert [e.who for e in windows[0][1]] == ["dan", "manager", "other"]
    assert mt.about([conv], read, "KAGHVAX", chars=10 ** 6, sessions=8, per_turn=4000) == ([], 0)
    skip = {(e.sid, e.seq) for e in found}
    assert mt.about([conv], read, "KAGHVA", chars=10 ** 6, sessions=8, per_turn=4000, skip=skip) == ([], 1)
    assert mt.about([conv], read, "KAGHVA", chars=5, sessions=8, per_turn=4000) == ([], 0)


def test_clip_keeps_head_and_tail_and_counts_the_cut():
    text = "a" * 3000 + "b" * 2000 + "c" * 1000
    clipped = mt.clip(text, 4000)
    assert clipped.startswith("a" * 3000) and clipped.endswith("c" * 1000)
    assert "[… 2,000 characters not shown …]" in clipped
    assert mt.clip(text, 0) == text and mt.clip("short", 4000) == "short"


def test_select_and_render_read_live_or_history_by_their_chosen_copy(tmp_path):
    one, two = archived_row(1, last_at=NOW - 10 * HOUR), archived_row(2, last_at=NOW - 2 * 60000)
    path = archive(tmp_path, [(one, conversation_turns("one ")), (two, conversation_turns("two "))])
    live_conv = live()
    data = {
        two["id"]: conversation_turns("hist "),
        SID: conversation_turns("live "),
        one["id"]: conversation_turns("older "),
    }
    selection = mt.select(["[ap:KAGHVA]", "role:allocator", None], now_ms=NOW, archive_path=path,
                          room=Room([room_row(SID, transcript_path="/t.jsonl")]),
                          read=lambda conv: data[conv.id],
                          messages_by_session={SID: {"u-1": dan_message()}})
    text = mt.render(selection)
    assert text.startswith("## Dan's recent conversation with the Manager")
    assert "Please merge it, but tell me before any restart." in text          # the live copy's Dan turn
    assert "hist Merged" in text                                               # the historical copy
    assert "[historical copy]" in text
    assert text.count("## The Manager's recent turns about [ap:KAGHVA]") == 1
    payload = mt.as_json(selection)
    assert any(row["who"] == "dan" and row["text"] == "Please merge it, but tell me before any restart."
               for row in payload["recent"])
    # The live conversation's own passage was already shown above, so only the historical copy's window remains.
    rows = payload["programs"]["KAGHVA"]["rows"]
    assert [r["who"] for r in rows] == ["other", "manager", "other"] and "text" not in rows[0]
    assert "more passages naming it already shown above" in text
    assert selection["budget"] == {**mt.DEFAULTS}


def test_select_and_desk_feed_raise_loudly_on_a_broken_live_read(tmp_path):
    path = archive(tmp_path, [({"key": KEY, "id": SID, "last_at": NOW, "archived_at": NOW},
                               conversation_turns())])
    room = Room([room_row(SID, transcript_path=str(tmp_path / "gone.jsonl"))])
    with pytest.raises(Exception, match="copy_unavailable"):
        mt.select(["[ap:31RYU5]"], now_ms=NOW, archive_path=path, room=room)
    with pytest.raises(Exception, match="copy_unavailable"):
        mt.desk_feed(now_ms=NOW, archive_path=path, room=room)


def test_settings_core_of_and_program_budget_edges(tmp_path):
    assert mt.settings({"desk_feed": {"recent_chars": 5}}, per_turn=None, recent_sessions=3) == {
        **mt.DEFAULTS, "recent_chars": 5, "recent_sessions": 3}
    assert mt.core_of("[ap:31RYU5]") == "31RYU5" and mt.core_of("role:allocator") is None
    path = archive(tmp_path, [({"key": KEY, "id": SID, "last_at": NOW, "archived_at": NOW},
                               conversation_turns())])
    selection = mt.select(["[ap:31RYU5]"], include_recent=False, program_chars=0, now_ms=NOW,
                          archive_path=path, live=False)
    assert selection["programs"][0]["skipped"] is True
    rendered = mt.render(selection)
    assert "the budget for programs is spent" in rendered and "Dan's recent conversation" not in rendered
