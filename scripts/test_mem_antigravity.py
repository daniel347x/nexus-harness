"""Neon (Antigravity) Manager conversations in the memory readers: injected source/reducer fakes only.

The fake at the ``oc_history.Sources`` seam proves memory calls the agreed read-only interface (antigravity_list,
antigravity_session, antigravity_reduce) and never parses a native record itself; the fake at the memory seam
(conversations()/turns()) proves discovery, the Desk feed, the live window, L1 persistence, quotations and the
archived L1/L3 readers share one conversation identity.
"""
from types import SimpleNamespace
import json
import sqlite3
import time
import zlib

from memory import l1_history as l1, l3_history, manager_turns as mt, quote, store

NOW = 1796240000000
HOUR = 3600000
SID = "agy-11111111-2222-3333-4444-555555555555"
KEY = "antigravity:" + SID
NAME = "Manager-Session-360"


def turn(seq, role, text, *, ts=None, ident=None, origin=None, tools=False):
    value = {"seq": seq, "role": role, "ts": NOW - (100 - seq) * 60000 if ts is None else ts, "text": text}
    if ident:
        value["id"] = ident
    if origin:
        value["origin"] = origin
    if tools:
        value["tools"] = [{"name": "Bash", "status": "ok", "preview": "{}", "child": None}]
    return value


def neon_turns():
    return [
        turn(0, "user", "These are my Neon Manager words.", ident="u-1"),
        turn(1, "assistant", "The Neon Manager replies here.", ident="a-1"),
        turn(2, "assistant", "", ident="a-tools", tools=True),
        turn(3, "user", "<task-notification>done</task-notification>", ident="u-synthetic", origin="synthetic"),
        turn(4, "user", "📦 Batch B0267: 2 items", ident="u-batch"),
        turn(5, "user", "Hold every restart today, please.", ident="u-2"),
    ]


def conversation(last_at=NOW, *, source="live", record=None):
    return mt.Conversation(KEY, SID, NAME, last_at, source=source, backend="antigravity",
                           record={"id": SID} if record is None else record)


class Neon:
    """Memory's live-source contract: conversations() and turns(conversation)."""

    def __init__(self, conversations, turns):
        self._conversations, self._turns = conversations, turns

    def conversations(self):
        return list(self._conversations)

    def turns(self, conversation):
        return list(self._turns[conversation.id])


def session_row(*, sid=SID, last_at=NOW, role="Manager", labels=None, archived_at=0):
    return {"key": "antigravity:" + sid, "id": sid, "role": role, "chosen_name": NAME, "title": None,
            "cwd": None,
            "backend": "antigravity", "created_at": NOW - 2 * HOUR, "last_at": last_at,
            "archived_at": archived_at,
            "source_json": json.dumps({"backend": "antigravity", "labels": labels or {}})}


class FakeSources:
    """The agreed oc_history.Sources interface: records in, History-shaped rows and one Reduced out."""

    def __init__(self, rows, turns):
        self.rows, self.turns, self.calls = rows, turns, []

    def antigravity_list(self, role=None):
        self.calls.append(("list", role))
        return [{"id": row["id"], "role": row["role"]} for row in self.rows]

    def antigravity_session(self, record):
        self.calls.append(("session", record["id"]))
        return dict(next(row for row in self.rows if row["id"] == record["id"]))

    def antigravity_reduce(self, record):
        self.calls.append(("reduce", record["id"]))
        return SimpleNamespace(turns=list(self.turns[record["id"]]))

    def sessions(self, **params):
        self.calls.append(("sessions", params))
        assert params == {"backend": "antigravity", "kind": "manager", "limit": 200, "cursor": None}
        return {"items": [{"id": row["id"], "role": row["role"]} for row in self.rows], "more": False}


def archive(tmp_path, sessions):
    path = tmp_path / "archive.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (key TEXT, id TEXT, role TEXT, chosen_name TEXT, title TEXT, cwd TEXT, "
               "source_json TEXT, created_at INT, last_at INT, archived_at INT)")
    db.execute("CREATE TABLE bodies (key TEXT, codec TEXT, body BLOB)")
    for row, turns in sessions:
        db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", (
            row["key"], row["id"], row["role"], row["chosen_name"], row["title"], row["cwd"],
            row["source_json"], row["created_at"], row["last_at"], row["archived_at"]))
        db.execute("INSERT INTO bodies VALUES (?,?,?)",
                   (row["key"], "zlib", zlib.compress(json.dumps(turns).encode())))
    db.commit()
    db.close()
    return path


def test_antigravity_live_uses_the_agreed_history_interface_and_typed_managers_only():
    rows = [session_row(),
            session_row(sid="agy-worker", role="worker"),
            session_row(sid="agy-desk", labels={"kind": "desk"})]
    sources = FakeSources(rows, {SID: neon_turns()})
    live = mt.AntigravityLive(sources, room=sources)
    found = live.conversations()
    assert sources.calls[0][0] == "sessions"  # Room owns discovery; no host role selector remains.
    assert len(found) == 1 and found[0].key == KEY and found[0].id == SID
    assert found[0].source == "live" and found[0].backend == "antigravity"
    assert found[0].name == NAME and found[0].last_at == NOW
    assert ("session", SID) in sources.calls
    assert live.turns(found[0]) == neon_turns()
    assert ("reduce", SID) in sources.calls


def test_conversations_and_select_read_live_neon_turns_through_the_shared_source(tmp_path):
    neon = Neon([conversation()], {SID: neon_turns()})
    convs, info = mt.conversations(rows=[], live=True, projects=tmp_path, agy=neon, host=object())
    assert [c.key for c in convs] == [KEY] and convs[0].source == "live" and convs[0].backend == "antigravity"
    assert info == {"live": "on", "agy": {"live": "on"}}
    reduced = mt.turns(convs[0], agy=neon)
    assert [t.get("id") for t in reduced] == [t.get("id") for t in neon_turns()]
    found = mt.entries(convs[0], reduced)
    assert [e.who for e in found] == ["dan", "manager", "other", "dan"]
    assert found[0].ref == f"h:{KEY}#u-1" and found[1].ref == f"h:{KEY}#a-1"
    assert found[2].senders == {"inbox batch": 1, "notice": 1}
    selection = mt.select(rows=[], live=True, projects=tmp_path, agy=neon, host=object())
    text = mt.render(selection)
    assert "These are my Neon Manager words." in text and "The Neon Manager replies here." in text
    assert "📦 Batch" not in text


def test_conversations_prefer_the_live_neon_session_and_merge_it_with_its_archived_row(tmp_path):
    archived = session_row(last_at=NOW - 2 * HOUR, archived_at=NOW - HOUR)
    fresh = mt.conversations(rows=[archived], live=True, projects=tmp_path, agy=Neon([conversation()],
                                                                                     {SID: neon_turns()}),
                             host=object())
    convs, info = fresh
    assert len(convs) == 1 and convs[0].source == "live" and convs[0].last_at == NOW
    assert convs[0].record == {"id": SID} and info["agy"] == {"live": "on"}
    stale = mt.conversations(rows=[archived], live=True, projects=tmp_path,
                             agy=Neon([conversation(NOW - 3 * HOUR)], {SID: neon_turns()}), host=object())
    assert stale[0][0].source == "history" and stale[0][0].record is None
    assert stale[0][0].last_at == NOW - 2 * HOUR


def test_live_turns_keeps_only_neon_turns_in_the_window_and_writes_nothing(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    old = turn(9, "user", "Words from yesterday.", ident="u-old", ts=NOW - 8 * HOUR)
    neon = Neon([conversation(last_at=NOW - 60000)], {SID: neon_turns() + [old]})
    docs = l1.live_turns(db, sessions=[], projects=tmp_path, agy=neon, now_ms=NOW)
    assert [d["key"] for d in docs] == [f"h:{KEY}#u-1", f"h:{KEY}#u-2"]
    assert docs[0]["live"] is True and docs[0]["meta_json"]["history_key"] == KEY
    assert docs[0]["event_ts"] == NOW - 100 * 60000
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0     # live search stays transient
    assert db.live_info["on"] is True
    assert db.live_info["agy"] == {"on": True, "turns": 2, "sessions": [NAME]}
    db.close()


def test_live_sources_fail_on_their_own(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")

    class Unavailable:
        def call(self, *a, **kw):
            raise RuntimeError("host unavailable")

    cwd = "/some_dir/manager-sessions"
    folder = tmp_path / "-some-dir-manager-sessions"
    folder.mkdir()
    (folder / "fixture.jsonl").write_text("{}\n")
    claude = {"key": "claude:cc-fixture", "id": "cc-fixture", "cwd": cwd, "source_json": "{}"}
    docs = l1.live_turns(db, sessions=[claude], host=Unavailable(), projects=tmp_path,
                         agy=Neon([conversation()], {SID: neon_turns()}), now_ms=NOW)
    assert [d["key"] for d in docs] == [f"h:{KEY}#u-1", f"h:{KEY}#u-2"]   # Neon survives Claude
    assert db.live_info["on"] is True and db.live_info["agy"]["on"] is True
    assert db.live_info["claude"]["on"] is False and "host unavailable" in db.live_info["claude"]["reason"]

    class Broken:
        def conversations(self):
            raise OSError("store unavailable")

    docs = l1.live_turns(db, sessions=[], projects=tmp_path, agy=Broken(), now_ms=NOW)
    assert docs == [] and db.live_info["on"] is True         # Claude's empty success survives a Neon failure
    assert db.live_info["agy"]["on"] is False and "store unavailable" in db.live_info["agy"]["reason"]
    convs, info = mt.conversations(rows=[], live=True, projects=tmp_path, agy=Broken(), host=object())
    assert info["live"] == "on" and info["agy"]["live"] == "off"
    assert "store unavailable" in info["agy"]["reason"]


def test_a_neon_cwd_never_pulls_a_claude_transcript_into_the_live_scan(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    cwd = "/tmp/neon-workspace"
    folder = tmp_path / "-tmp-neon-workspace"
    folder.mkdir()
    (folder / "fixture.jsonl").write_text("{}\n")
    session = {"key": KEY, "id": SID, "cwd": cwd, "source_json": "{}"}
    assert l1.live_turns(db, sessions=[session], projects=tmp_path, agy=False, now_ms=NOW) == []
    db.close()


def test_ingest_persists_recent_neon_live_words_so_quote_verifies(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    now = int(time.time() * 1000)
    conv = mt.Conversation(KEY, SID, NAME, now - 60000, source="live", backend="antigravity",
                           record={"id": SID})
    neon = Neon([conv], {SID: [turn(0, "user", "These are exactly my words.", ident="u-live",
                                    ts=now - 60000),
                               turn(1, "assistant", "The Neon Manager answers.", ident="a-live", ts=now - 30000)]})
    args = SimpleNamespace(store=db, full=True)
    counts = l1.ingest(args, {}, sessions=[], agy=neon)
    ref = f"h:{KEY}#u-live"
    assert counts["live_docs"] == 1 and counts["live_changed"] == 1
    assert db.chunk_by_ref(ref)["author"] == "dan"
    hit = quote.find(db, "These are exactly my words.", source_ref=ref)
    assert hit.found and hit.ref.split("¶", 1)[0] == ref
    second = l1.ingest(args, {}, sessions=[], agy=neon)
    assert second["live_docs"] == 0 and db.chunk_by_ref(ref) is not None   # already indexed: no duplicate
    db.close()


def test_archived_neon_l1_l3_and_live_refs_are_the_same_refs(tmp_path):
    body = neon_turns()
    row = session_row(last_at=NOW - 60000, archived_at=NOW - 30000)
    path = archive(tmp_path, [(row, body)])

    rows = l1.history_rows(archive_path=path)
    db = store.open_index(tmp_path / "index.sqlite3")
    counts = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=rows, agy=False)
    ref = f"h:{KEY}#u-1"
    assert counts["kept"] == 2 and db.chunk_by_ref(ref)["author"] == "dan"
    assert quote.find(db, "These are my Neon Manager words.", source_ref=ref).found

    convs, info = mt.conversations(archive_path=path, live=False)
    assert info["reason"] == "archive-only read" and convs[0].key == KEY and convs[0].backend == "antigravity"
    archived_entries = mt.entries(convs[0], mt.history_turns(KEY, archive_path=path))
    live_conv = conversation()
    live_entries = mt.entries(live_conv, mt.turns(live_conv, agy=Neon([live_conv], {SID: body})))
    assert [(e.who, e.ref) for e in live_entries if e.ref] == [(e.who, e.ref) for e in archived_entries
                                                               if e.ref]

    l3 = store.open_index(tmp_path / "index2.sqlite3")
    result = l3_history.ingest(SimpleNamespace(store=l3, full=True), {}, conversations=convs, archive_path=path)
    assert result["messages"] == 1 and result["changed"] == 1
    assert l3.chunk_by_ref(f"h:{KEY}#a-1")["author"] == "manager"
    assert l3.chunk_by_ref(f"h:{KEY}#a-tools") is None
    db.close()
    l3.close()
