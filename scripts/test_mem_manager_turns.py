"""The Manager-conversation reader: temporary History archives, fake transcripts and a fake host only."""
import json
import os
import re
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

from memory import manager_turns as mt

HOUR = 3600000
NOW = 1796240000000
CWD = "/mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions"


def turn(seq, role, text, *, ts=None, ident=None, origin=None, tools=False):
    value = {"seq": seq, "role": role, "ts": ts or NOW - (100 - seq) * 60000, "text": text}
    if ident:
        value["id"] = ident
    if origin:
        value["origin"] = origin
    if tools:
        value["tools"] = [{"name": "Bash", "status": "ok", "preview": "{}", "child": None}]
    return value


def conversation_turns(prefix="", base=0):
    return [
        turn(base + 0, "user", "Greetings! Please `node.read` the page"),
        turn(base + 1, "assistant", f"{prefix}Set up and ready."),
        turn(base + 2, "user", f"{prefix}Please merge it, but tell me before any restart.", ident=f"{prefix}u-1"),
        turn(base + 3, "assistant", "", tools=True),
        turn(base + 4, "assistant", f"{prefix}Merged [ap:KAGHVA]'s branch."),
        turn(base + 5, "assistant", f"{prefix}No restart yet."),
        turn(base + 6, "user", "📦 Batch B0267: 2 items"),
        turn(base + 7, "user", "<task-notification>done</task-notification>", origin="task-notification"),
        turn(base + 8, "assistant", f"{prefix}B0267.1 → [ap:31RYU5]: go ahead."),
    ]


def archive(tmp_path, sessions):
    """A History archive with the columns the readers use; sessions = [(row fields, turns)]."""
    path = tmp_path / "archive.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (key TEXT, id TEXT, role TEXT, chosen_name TEXT, title TEXT, cwd TEXT, "
               "source_json TEXT, created_at INT, last_at INT, archived_at INT)")
    db.execute("CREATE TABLE bodies (key TEXT, codec TEXT, body BLOB)")
    for row, turns in sessions:
        fields = {"role": "Manager", "title": None, "cwd": CWD, "source_json": "{}", "created_at": 0, **row}
        db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(fields[k] for k in (
            "key", "id", "role", "chosen_name", "title", "cwd", "source_json", "created_at", "last_at",
            "archived_at")))
        db.execute("INSERT INTO bodies VALUES (?,?,?)", (row["key"], "zlib", zlib.compress(json.dumps(turns).encode())))
    db.commit()
    db.close()
    return path


def row(n, *, last_at, archived_at=None, labels=None):
    sid = f"cc-0000000{n}-0000-0000-0000-000000000000"
    return {"key": "claude:" + sid, "id": sid, "chosen_name": f"Manager-Session-35{n}", "last_at": last_at,
            "archived_at": archived_at or last_at, "source_json": json.dumps({"labels": labels or {}})}


class Host:
    def __init__(self, roles, fail=False):
        self.roles, self.fail, self.calls = roles, fail, []

    def call(self, verb, execution_id, wait):
        self.calls.append(execution_id)
        if self.fail:
            raise OSError("host down")
        return {"role": self.roles.get(execution_id, "worker"), "chosen_name": "Manager-Session-353"}


def transcript(projects, sid, mtime_ms):
    folder = projects / re.sub(r"[^A-Za-z0-9]", "-", CWD)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (sid[3:] + ".jsonl")
    path.write_text("{}\n")
    os.utime(path, (mtime_ms / 1000, mtime_ms / 1000))
    return path


def test_entries_keep_text_only_join_replies_and_mark_other_messages():
    conv = mt.Conversation(key="claude:cc-x", id="cc-x", name="Manager-Session-352", last_at=NOW)
    found = mt.entries(conv, conversation_turns())
    assert [e.who for e in found] == ["other", "manager", "dan", "manager", "other", "manager"]
    dan = found[2]
    assert dan.text == "Please merge it, but tell me before any restart." and dan.ref == "h:claude:cc-x#u-1"
    assert found[3].text == "Merged [ap:KAGHVA]'s branch.\n\nNo restart yet."   # the tool-only turn is gone
    marker = found[4]
    assert marker.count == 2 and marker.senders == {"inbox batch": 1, "task notification": 1}
    assert "done" not in mt.block(marker, 4000) and "2 messages not shown" in mt.block(marker, 4000)
    assert "the opening prompt" in mt.block(found[0], 4000)


def test_clip_keeps_head_and_tail_and_counts_the_cut():
    text = "a" * 3000 + "b" * 2000 + "c" * 1000
    clipped = mt.clip(text, 4000)
    assert clipped.startswith("a" * 3000) and clipped.endswith("c" * 1000)
    assert "[… 2,000 characters not shown …]" in clipped
    assert mt.clip(text, 0) == text and mt.clip("short", 4000) == "short"


def test_recent_walks_back_across_conversations_within_the_budget(tmp_path):
    older = mt.Conversation(key="claude:cc-a", id="cc-a", name="Manager-Session-351", last_at=NOW - 5 * HOUR)
    newer = mt.Conversation(key="claude:cc-b", id="cc-b", name="Manager-Session-352", last_at=NOW)
    data = {"cc-a": mt.entries(older, conversation_turns("old ")),
            "cc-b": mt.entries(newer, conversation_turns("new "))}
    read = lambda conv: data[conv.id]
    sizes = [len(mt.block(e, 4000)) + 2 for e in data["cc-b"]]
    whole_newer = sum(sizes)
    picked = mt.recent([newer, older], read, chars=whole_newer + len(mt.block(data["cc-a"][-1], 4000)) + 2,
                       sessions=2, per_turn=4000)
    assert [c.id for c, _, _ in picked] == ["cc-a", "cc-b"]          # oldest conversation first
    assert picked[1][2] is True and picked[0][2] is False             # the newer whole, the older's tail only
    assert picked[0][1] == data["cc-a"][-1:]
    only_newest = mt.recent([newer, older], read, chars=sizes[-1] + 2, sessions=2, per_turn=4000)
    assert only_newest[0][1] == data["cc-b"][-1:]                     # never skips a turn to fit a smaller one
    tiny = mt.recent([newer], read, chars=1, sessions=2, per_turn=4000)
    assert tiny[0][1] == data["cc-b"][-1:]                            # the newest turn is always shown
    assert mt.recent([newer, older], read, chars=10 ** 6, sessions=1, per_turn=4000)[0][0].id == "cc-b"


def test_about_finds_the_handle_with_neighbours_skips_shown_and_keeps_its_budget():
    conv = mt.Conversation(key="claude:cc-b", id="cc-b", name="Manager-Session-352", last_at=NOW)
    found = mt.entries(conv, conversation_turns())
    read = lambda c: found
    windows, above = mt.about([conv], read, "31RYU5", chars=10 ** 6, sessions=8, per_turn=4000)
    assert len(windows) == 1 and [e.who for e in windows[0][1]] == ["other", "manager"]   # the hit and before it
    windows, _ = mt.about([conv], read, "KAGHVA", chars=10 ** 6, sessions=8, per_turn=4000)
    assert [e.who for e in windows[0][1]] == ["dan", "manager", "other"]
    assert mt.about([conv], read, "KAGHVAX", chars=10 ** 6, sessions=8, per_turn=4000) == ([], 0)
    skip = {(e.sid, e.seq) for e in found}
    assert mt.about([conv], read, "KAGHVA", chars=10 ** 6, sessions=8, per_turn=4000, skip=skip) == ([], 1)
    assert mt.about([conv], read, "KAGHVA", chars=5, sessions=8, per_turn=4000) == ([], 0)


def test_conversations_prefer_a_newer_live_transcript_and_admit_a_new_manager(tmp_path):
    projects = tmp_path / "projects"
    one, two = row(1, last_at=NOW - 10 * HOUR), row(2, last_at=NOW - 2 * 60000)
    seat = row(3, last_at=NOW - 60000, labels={"kind": "desk"})       # a memory seat is never a Manager feed
    path = archive(tmp_path, [(one, conversation_turns("one ")), (two, conversation_turns("two ")),
                              (seat, conversation_turns("desk "))])
    transcript(projects, two["id"], NOW - 60000)                       # newer than History's copy
    transcript(projects, one["id"], NOW - 11 * HOUR)                   # older: History has it all
    fresh = "cc-00000009-0000-0000-0000-000000000000"
    fork = "cc-00000008-0000-0000-0000-000000000000"
    stale = "cc-00000007-0000-0000-0000-000000000000"
    transcript(projects, fresh, NOW - 30000)
    transcript(projects, fork, NOW - 30000)
    transcript(projects, stale, NOW - 30 * HOUR)
    host = Host({fresh: "Manager", fork: "worker"})
    convs, info = mt.conversations(now_ms=NOW, archive_path=path, host=host, projects=projects, agy=False)
    assert info == {"live": "on"}
    assert [c.id for c in convs] == [fresh, two["id"], one["id"]]
    assert convs[0].source == "live" and convs[0].name == "Manager-Session-353"
    assert convs[1].source == "live" and convs[2].source == "history"
    assert sorted(host.calls) == sorted([fresh, fork])                 # the stale unknown file is never asked about
    failing = Host({}, fail=True)
    convs, info = mt.conversations(now_ms=NOW, archive_path=path, host=failing, projects=projects, agy=False)
    assert info["live"] == "off" and "host down" in info["reason"]
    assert one["id"] in [c.id for c in convs]                          # History's rows remain


def test_select_reads_live_or_history_and_renders_the_feed(tmp_path):
    projects = tmp_path / "projects"
    one, two = row(1, last_at=NOW - 10 * HOUR), row(2, last_at=NOW - 2 * 60000)
    path = archive(tmp_path, [(one, conversation_turns("one ")), (two, conversation_turns("two "))])
    live = transcript(projects, two["id"], NOW - 60000)
    reduced = conversation_turns("live ") + [turn(9, "user", "Hold every restart today, please.", ident="u-9")]
    reducer = lambda p: SimpleNamespace(turns=reduced) if str(p) == str(live) else pytest.fail("wrong path")
    text = mt.desk_feed(["[ap:KAGHVA]", "[ap:KAGHVA]", "role:allocator", None], now_ms=NOW, archive_path=path,
                        host=Host({}), projects=projects, reducer=reducer, agy=False)
    assert text.startswith("## Dan's recent conversation with the Manager")
    assert "Hold every restart today, please." in text and "live Merged" in text      # the live transcript
    assert "one Merged" in text                                                      # the older one, from History
    assert text.count("## The Manager's recent turns about [ap:KAGHVA]") == 1
    assert "already shown above" in text
    selection = mt.select(["[ap:31RYU5]"], include_recent=False, now_ms=NOW, archive_path=path, host=Host({}),
                          projects=projects, reducer=reducer, program_sessions=1, agy=False)
    rendered = mt.render(selection)
    assert "Dan's recent conversation" not in rendered and "live B0267.1 → [ap:31RYU5]" in rendered
    rows = mt.as_json(selection)["programs"]["31RYU5"]["rows"]
    assert [r["who"] for r in rows] == ["other", "manager", "dan"] and "text" not in rows[0]


def test_desk_feed_never_raises_and_a_failed_program_stays_its_own(tmp_path):
    text = mt.desk_feed(["[ap:31RYU5]"], archive_path=tmp_path / "missing" / "archive.sqlite3",
                        host=Host({}), projects=tmp_path, agy=False)
    assert text.startswith("Dan's recent conversation with the Manager could not be read")
    path = archive(tmp_path, [(row(1, last_at=NOW), conversation_turns())])
    calls = []

    def read(conv):
        calls.append(conv.id)
        if len(calls) == 1:
            raise RuntimeError("body unreadable")
        return conversation_turns()
    selection = mt.select(["[ap:31RYU5]", "[ap:KAGHVA]"], now_ms=NOW, archive_path=path, host=Host({}),
                          projects=tmp_path, read=read, recent_sessions=0, agy=False)
    assert "body unreadable" in selection["programs"][0]["error"]
    assert selection["programs"][1]["error"] is None and selection["programs"][1]["windows"]
    assert "Could not be read: RuntimeError: body unreadable" in mt.render(selection)
    assert mt.settings({"desk_feed": {"recent_chars": 5}}, per_turn=None, recent_sessions=3) == {
        **mt.DEFAULTS, "recent_chars": 5, "recent_sessions": 3}
    assert mt.core_of("[ap:31RYU5]") == "31RYU5" and mt.core_of("role:allocator") is None


def test_sender_of_reads_typed_verdict_sender_regardless_of_reason_prefix():
    from memory.l1_history import Verdict, classify_turn
    v = classify_turn({"role": "user", "text": "Inbox-054 writes: hello"})
    assert v.sender == "Inbox-054" and mt.sender_of(v) == "Inbox-054"
    reworded = Verdict("drop", "reworded-reason", "", sender="Inbox-054")
    assert mt.sender_of(reworded) == "Inbox-054"
