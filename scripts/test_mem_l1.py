"""L1 memory: committed Dan-door messages first, then read-only pre-C7 archival V4 rows.

Every fixture is local: a temporary index, explicit Room messages, and a temporary archive.sqlite3 built from
the real DDL. Nothing classifies a transcript from its text, nothing reads a live store, and an unpromotable
message records its provenance instead of guessing.
"""
from datetime import datetime
import json
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import zlib

import pytest

from oc_history import DDL, SESSION_COLUMNS
from memory import edges, l1_history as l1, l1_migration, refs, store

NY = ZoneInfo("America/New_York")
NOW_S = 1765000000.5
NOW_MS = 1765000000500
SESSION = {"key": "claude:cc-fixture", "id": "cc-fixture", "chosen_name": "Manager-Session-351",
           "created_at": 1000, "archived_at": 10000}
DAN_DOOR = "paired:cred-1"


def msg(**changes):
    value = {"id": 7, "sender": l1.APP_SENDER, "kind": "user", "door": DAN_DOOR,
             "author_kind": "dan_app", "carry_of": None, "original_text": "These are his own words.",
             "reply_segments_json": None, "reply_to": None, "native_id": "u-1",
             "created_at": NOW_S, "passed_to": "cc-manager", "to": "role:desk"}
    value.update(changes)
    return value


def segments(*items):
    return json.dumps([{"kind": kind, "text": text} for kind, text in items])


@pytest.mark.parametrize(("message", "promote", "status", "dan_texts", "quote_texts"), [
    (msg(), True, "dan_app", ("These are his own words.",), ()),
    (msg(original_text="   Padded words.   "), True, "dan_app", ("Padded words.",), ()),
    (msg(door="cloudflare_access:dan@example.com"), True, "dan_app", ("These are his own words.",), ()),
    (msg(reply_segments_json=segments(("dan", "First answer."), ("quote", "Quoted words."),
                                      ("dan", "Second answer."))),
     True, "dan_app", ("First answer.", "Second answer."), ("Quoted words.",)),
    (msg(reply_segments_json=segments(("dan", "An answer."), ("quote", "   "))),
     True, "dan_app", ("An answer.",), ()),
    (msg(reply_segments_json=segments(("quote", "Only a quote."))),
     False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json=segments(("dan", "   "))),
     False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json='[{"kind": "dan", "text": "Half a message", "partial": true}]'),
     False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json='[{"kind": "dan", "text": "Half a message", "incomplete": true}]'),
     False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json="{not json"), False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json=json.dumps({"kind": "dan", "text": "Not a list"})),
     False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json=json.dumps(["not a segment"])), False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json=segments(("unknown", "Some words."))),
     False, "segmentation_not_recorded", (), ()),
    (msg(reply_segments_json=json.dumps([{"kind": "dan", "text": 5}])),
     False, "segmentation_not_recorded", (), ()),
    (msg(original_text=None), False, "segmentation_not_recorded", (), ()),
    (msg(original_text=None, reply_segments_json=segments(("dan", "Segmented words."))),
     False, "segmentation_not_recorded", (), ()),
    (msg(original_text=""), False, "segmentation_not_recorded", (), ()),
    (msg(reply_to=4), False, "segmentation_not_recorded", (), ()),
    (msg(door=None), False, "author_not_recorded", (), ()),
    (msg(door="local:somewhere"), False, "author_not_recorded", (), ()),
    (msg(door="cloudflare_access:"), False, "author_not_recorded", (), ()),
    (msg(author_kind="agent"), False, "author_not_recorded", (), ()),
    (msg(author_kind=None), False, "author_not_recorded", (), ()),
    (msg(carry_of=3), False, "carry", (), ()),
    (msg(carry_of=3, author_kind=None), False, "carry", (), ()),
    (msg(sender="job:abc", author_kind=None), False, "job", (), ()),
    (msg(sender="engine", author_kind=None), False, "job", (), ()),
    (msg(sender="claude-host", author_kind="job"), False, "job", (), ()),
    (msg(sender="agent:worker", author_kind=None), False, "agent", (), ()),
    (msg(sender="someone", author_kind="agent"), False, "agent", (), ()),
    (msg(sender="", author_kind=None), False, "author_not_recorded", (), ()),
    (msg(sender=None, author_kind=None), False, "author_not_recorded", (), ()),
    (msg(kind="notice", author_kind="app_notice"), False, "app_notice", (), ()),
    (msg(kind="notice"), False, "app_notice", (), ()),
    (None, False, "author_not_recorded", (), ()),
])
def test_classify_message_promotes_only_committed_dan_door_sends(message, promote, status, dan_texts, quote_texts):
    verdict = l1.classify_message(message)
    assert (verdict.promote, verdict.status) == (promote, status)
    assert verdict.dan_texts == dan_texts and verdict.quote_texts == quote_texts


def test_is_dan_door_accepts_only_verified_doors():
    assert l1.is_dan_door("cloudflare_access:dan@example.com")
    assert l1.is_dan_door("paired:cred-1")
    assert not l1.is_dan_door("paired:") and not l1.is_dan_door("local:x")
    assert not l1.is_dan_door(None) and not l1.is_dan_door(7)


def test_make_message_doc_builds_l1_from_the_committed_row_only():
    message = msg(original_text="# A heading\n\nThese are his own words on [ap:31RYU5], and he confirms DR-20261202-014.")
    doc = l1.make_message_doc(message, session_name="Manager-Session-351")
    assert doc["key"] == "h:room:cc-manager#M-7"
    assert (doc["level"], doc["author"], doc["kind"]) == (1, "dan", "turn")
    assert doc["session"] == "Manager-Session-351" and doc["event_ts"] == NOW_MS
    assert doc["chunks"][2]["heading"] == "A heading"
    meta = doc["meta_json"]
    assert meta["provenance"] == "messages" and meta["author_kind"] == "dan_app"
    assert (meta["door"], meta["sender"], meta["message_id"]) == (DAN_DOOR, l1.APP_SENDER, 7)
    assert (meta["to"], meta["passed_to"], meta["native_id"]) == ("role:desk", "cc-manager", "u-1")
    assert meta["conversation_link"] is None and meta["context_relation"] == "message"
    clock = datetime.fromtimestamp(NOW_MS / 1000, NY).strftime("%Y-%m-%d %H:%M %Z")
    assert doc["chunks"][0]["text"] == f"Dan, Manager-Session-351, {clock} · Dan App send:"
    assert doc["chunks"][0]["retrievable"] == 0 and doc["chunks"][1]["text"] == ""
    assert doc["chunks"][2]["text"].startswith("These are his own words on [ap:31RYU5]")
    assert len(doc["content_sha"]) == 64 and len(doc["page_sha"]) == 64
    assert any(edge["rel"] == "mentions" and edge["dst"] == "program:[ap:31RYU5]" for edge in doc["edges"])
    assert any(edge["rel"] == "confirms" for edge in doc["edges"])


def test_make_message_doc_keeps_quotes_at_l3_and_dan_segments_at_l1():
    message = msg(reply_segments_json=segments(
        ("dan", "I want the dropdown [ap:31RYU5]."),
        ("quote", "The Manager asked which model should answer."),
        ("dan", "Keep the second answer exactly.")),
        reply_to=4)
    doc = l1.make_message_doc(message, session_name="Manager-Session-351")
    assert [chunk["text"] for chunk in doc["chunks"][2:]] == [
        "I want the dropdown [ap:31RYU5].", "Keep the second answer exactly."]
    assert all(chunk["class"] == "said" for chunk in doc["chunks"][2:])
    assert "The Manager asked" in doc["chunks"][1]["text"] and doc["chunks"][1]["retrievable"] == 0
    assert doc["meta_json"]["context_relation"] == "explicit"
    assert doc["meta_json"]["reply_sections"] == 1 and doc["meta_json"]["reply_version"] == "4"
    companion, = doc["companions"]
    assert companion["key"] == "reply:room:cc-manager#M-7/1"
    assert (companion["level"], companion["kind"], companion["author"]) == (3, "reply-context", "program-agent")
    assert companion["chunks"][0]["class"] == "context" and companion["chunks"][0]["retrievable"] == 0
    assert "The Manager asked which model should answer." in "\n\n".join(c["text"] for c in companion["chunks"])
    assert companion["meta_json"]["section"] == 1 and companion["meta_json"]["reply_to"] == 4
    assert [edge for edge in doc["edges"] if edge["rel"] == "reply_context"] == [
        {"src": doc["key"], "rel": "reply_context", "dst": companion["key"], "src_level": 1, "dst_level": 3,
         "how": "mechanical", "ts": doc["event_ts"]}]
    assert [edge for edge in doc["edges"] if edge["rel"] == "reply_context"][0]["dst"] == companion["key"]


def test_make_message_doc_returns_none_for_unpromoted_or_empty_words():
    assert l1.make_message_doc(msg(original_text=None)) is None
    assert l1.make_message_doc(msg(sender="job:abc", author_kind=None)) is None
    stamp_only = "Before [desk:DR-20261202-014] agent words [/desk:DR-20261202-014] after"
    doc = l1.make_message_doc(msg(original_text=stamp_only))
    assert "agent words" not in "\n".join(chunk["text"] for chunk in doc["chunks"])
    assert doc["chunks"][2]["text"] == "Before  after"
    assert doc["edges"][0]["rel"] == "appears_in"


def test_make_message_doc_marks_a_neon_link_not_known():
    link = {"session_id": "agy-1", "engine": "antigravity", "turn_id": "t-1"}
    assert l1.make_message_doc(msg(), engine="antigravity", conversation_link=link)["meta_json"][
        "conversation_link"] == "not known"
    assert l1.make_message_doc(msg(), engine="claude", conversation_link=link)["meta_json"][
        "conversation_link"] == link


def test_ingest_promotes_messages_and_records_every_unpromotable_provenance(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    good = msg(id=7)
    unpromotable = msg(id=8, original_text=None)
    args = SimpleNamespace(store=db, full=True)
    counts = l1.ingest(args, {}, messages=[good, unpromotable], sessions=[])
    assert counts["messages_seen"] == 2 and counts["messages_promoted"] == 1
    assert counts["segmentation_not_recorded"] == 1 and counts["kept"] == 1
    assert counts["dropped"] == {"segmentation_not_recorded": 1}
    doc = db.chunk_by_ref("h:room:cc-manager#M-7")
    assert doc["author"] == "dan" and doc["level"] == 1
    assert store.get_watermark(db, "l1_history")["cursor_text"] == "8"
    provenance = store.get_source_watermark(db, "l1_message_provenance", "M-8")
    assert provenance["signature"] == "segmentation_not_recorded"
    assert json.loads(provenance["payload_json"])["message_id"] == 8
    second = l1.ingest(args, {}, messages=[good, unpromotable], sessions=[])
    assert second["messages_promoted"] == 1 and second["messages_changed"] == 0
    assert db.execute("SELECT count(*) FROM docs WHERE level=1").fetchone()[0] == 1
    db.close()


def v4_session(*turns, meta=None, key=None, archived_at=10000, version=4, name="Manager-Session-380"):
    return {"key": key or SESSION["key"], "id": (key or SESSION["key"]).split(":", 1)[1],
            "chosen_name": name, "created_at": 1000, "archived_at": archived_at,
            "archive_version": version, "role": "manager", "source_json": "{}",
            "turns": list(turns), "_session_turns": meta or {}}


def said_meta(text, author_kind="dan", seq=0, **extra):
    return {seq: {"author_kind": author_kind,
                  "segments_json": json.dumps([{"kind": "said", "start": 0, "end": len(text)}]), **extra}}


def test_ingest_archives_only_persisted_v4_authorship_and_reports_drops(tmp_path):
    dan = "These are his dated archival words."
    agent = "An agent wrote this turn."
    session = v4_session({"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": dan},
                         {"seq": 1, "id": "t-1", "role": "user", "ts": 3000, "text": agent},
                         meta={**said_meta(dan), **said_meta(agent, author_kind="agent", seq=1)})
    db = store.open_index(tmp_path / "index.sqlite3")
    counts = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[session], messages=[])
    assert counts["sessions"] == 1 and counts["user_turns"] == 2 and counts["kept"] == 1
    assert counts["dropped"] == {"author:agent": 1}
    doc = db.chunk_by_ref("h:claude:cc-fixture#t-0")
    assert doc["author"] == "dan" and doc["meta"]["provenance"] == "archival-legacy"
    assert doc["meta"]["archival_legacy"] is True and doc["meta"]["verdict"] == "dan"
    assert db.chunk_by_ref("h:claude:cc-fixture#t-1") is None
    dropped = l1.ingest(SimpleNamespace(store=db, full=True), {},
                        sessions=[v4_session({"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": dan},
                                             meta=said_meta(dan, author_kind="agent"))], messages=[])
    assert dropped["deleted"] == 1
    assert dropped["removed_turns"] == [{"ref": "h:claude:cc-fixture#t-0", "reason": "author:agent"}]
    assert db.chunk_by_ref("h:claude:cc-fixture#t-0") is None
    db.close()


def test_non_v4_or_unattributed_archival_rows_never_become_dans_words(tmp_path):
    text = "These words have no persisted V4 authorship."
    turn = {"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": text}
    db = store.open_index(tmp_path / "index.sqlite3")
    old = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[v4_session(turn, version=3)], messages=[])
    assert old["kept"] == 0 and old["dropped"] == {"author_not_recorded": 1}
    fallback = l1.ingest(SimpleNamespace(store=db, full=True), {},
                         sessions=[v4_session({**turn, "author_kind": "dan",
                                               "segments": [{"kind": "said", "start": 0, "end": len(text)}]})],
                         messages=[])
    assert fallback["kept"] == 1
    assert db.chunk_by_ref("h:claude:cc-fixture#t-0")["meta"]["provenance"] == "archival-legacy"
    db.close()


def test_make_doc_projects_persisted_segment_classes_without_text_guessing():
    text = "First a said paragraph.\n\nThen a relayed one.\n\nAnd a pasted block."
    starts = [0, text.index("Then"), text.index("And")]
    metadata = {"author_kind": "relayed_dan", "segments_json": json.dumps([
        {"kind": "said", "start": 0, "end": len("First a said paragraph.")},
        {"kind": "relayed", "start": starts[1], "end": starts[2] - 2},
        {"kind": "pasted", "start": starts[2], "end": len(text)},
    ])}
    session = {**SESSION, "turns": [{"seq": 0, "id": "turn-1", "role": "user", "ts": 5000, "text": text}]}
    doc = l1.make_doc(session, session["turns"][0], None, metadata=metadata)
    assert doc["key"] == "h:claude:cc-fixture#turn-1"
    assert doc["meta_json"]["provenance"] == "archival-legacy" and doc["meta_json"]["verdict"] == "relayed"
    assert doc["meta_json"]["history_key"] == SESSION["key"] and doc["meta_json"]["turn_seq"] == 0
    assert [chunk["class"] for chunk in doc["chunks"][2:]] == ["said", "relayed", "pasted"]
    assert "First a said paragraph." in doc["chunks"][2]["text"]
    assert doc["chunks"][0]["text"].endswith("· the message before his:")
    assert l1.make_doc(session, session["turns"][0], None, metadata={"author_kind": "agent"}) is None
    assert l1.make_doc(session, session["turns"][0], None, metadata=None) is None


def test_make_doc_resolves_reply_segments_into_explicit_targets_and_l3_companions():
    own = "First his own paragraph."
    prefix = "Earlier: “the quoted opening”"
    reply = "The reply words that answer it."
    text = own + "\n" + prefix + "\n" + reply
    start_prefix = len(own) + 1
    start_reply = start_prefix + len(prefix) + 1
    metadata = {"author_kind": "dan", "segments": [
        {"kind": "said", "start": 0, "end": len(own)},
        {"kind": "reply_prefix", "start": start_prefix, "end": start_prefix + len(prefix),
         "item_key": "h:claude:cc-other#m9"},
        {"kind": "reply_user", "start": start_reply, "end": len(text)},
    ]}
    session = {**SESSION, "turns": [{"seq": 0, "id": "turn-2", "role": "user", "ts": 6000, "text": text}]}
    lookup = {"h:claude:cc-other#m9": {"text": "The Manager asked which model should answer.",
                                       "role": "assistant", "ts": 4000}}
    doc = l1.make_doc(session, session["turns"][0], None, metadata=metadata, lookup=lookup.get)
    body = "\n\n".join(chunk["text"] for chunk in doc["chunks"][2:])
    assert own in body and reply in body and prefix not in body
    target = {"ref": "h:claude:cc-other#m9", "history_key": "claude:cc-other", "message_id": "m9",
              "call_id": None}
    assert doc["meta_json"]["reply_targets"] == [target]
    assert doc["meta_json"]["reply_sections"] == 1 and doc["meta_json"]["context_relation"] == "explicit"
    assert "The Manager asked which model should answer." in doc["chunks"][1]["text"]
    explicit = [edge for edge in doc["edges"] if edge["rel"] == "replies_to"]
    assert [(edge["dst"], edge["how"]) for edge in explicit] == [("h:claude:cc-other#m9", "explicit")]
    assert explicit[0]["meta_json"] == target
    companion, = doc["companions"]
    assert companion["key"] == "reply:claude:cc-fixture#turn-2/1"
    assert companion["meta_json"]["source_ts"] == 4000 and companion["meta_json"]["source_role"] == "assistant"
    assert "Earlier: “the quoted opening”" in "\n\n".join(chunk["text"] for chunk in companion["chunks"])
    assert companion["edges"][0]["rel"] == "summarizes" and companion["edges"][0]["dst"] == \
        "h:claude:cc-other#m9"


def test_make_doc_previous_fallback_and_mechanical_adjacency():
    previous = {"id": "assistant-id", "seq": 1, "role": "assistant", "text": "The Manager's prior words.",
                "ts": 1000}
    target = refs.history_ref(SESSION["key"], previous["id"])
    text = "Prefix words.\n" + "His actual reply."
    start = len(text) - len("His actual reply.")
    metadata = {"author_kind": "dan", "segments": [
        {"kind": "reply_prefix", "start": 0, "end": len("Prefix words."), "item_key": target},
        {"kind": "reply_user", "start": start, "end": len(text)},
    ]}
    turn = {"seq": 2, "id": "turn-3", "role": "user", "ts": 2000, "text": text}
    doc = l1.make_doc(SESSION, turn, previous, metadata=metadata)
    assert doc["chunks"][1]["text"] == "The Manager's prior words."
    assert [edge["how"] for edge in doc["edges"] if edge["rel"] == "replies_to"] == ["explicit"]
    plain = l1.make_doc(SESSION, {"seq": 2, "id": "turn-4", "role": "user", "ts": 2000,
                                  "text": "Just his words."}, previous,
                        metadata={"author_kind": "dan", "segments": [
                            {"kind": "said", "start": 0, "end": len("Just his words.")}]})
    assert plain["chunks"][1]["text"] == "The Manager's prior words."
    assert [(edge["dst"], edge["how"]) for edge in plain["edges"] if edge["rel"] == "replies_to"] == [
        (target, "mechanical")]
    alone = l1.make_doc(SESSION, {"seq": 2, "id": "turn-5", "role": "user", "ts": 2000,
                                  "text": "His opening words."}, None,
                        metadata={"author_kind": "dan", "segments": [
                            {"kind": "said", "start": 0, "end": len("His opening words.")}]})
    assert alone["chunks"][1]["text"] == ""
    assert not [edge for edge in alone["edges"] if edge["rel"] == "replies_to"]


def test_persisted_segments_outside_the_raw_turn_are_ignored():
    text = "His one paragraph."
    metadata = {"author_kind": "dan", "segments": [
        {"kind": "said", "start": -1, "end": 3},
        {"kind": "said", "start": 0, "end": len(text) + 5},
        {"kind": "said", "start": "0", "end": 3},
        {"kind": "said", "start": 0, "end": len(text)},
    ]}
    turn = {"seq": 0, "id": "turn-6", "role": "user", "ts": 2000, "text": text}
    doc = l1.make_doc(SESSION, turn, None, metadata=metadata)
    assert [chunk["text"] for chunk in doc["chunks"][2:]] == [text]


def test_documents_requires_persisted_v4_metadata(tmp_path):
    session = v4_session({"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": "His words."},
                         meta=said_meta("His words."))
    docs = list(l1.documents(session, session["turns"]))
    assert [doc["key"] for doc in docs] == ["h:claude:cc-fixture#t-0"]
    old = v4_session({"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": "His words."}, version=3)
    assert list(l1.documents(old, old["turns"])) == []
    fallback = v4_session({"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": "His words.",
                           "author_kind": "dan",
                           "segments": [{"kind": "said", "start": 0, "end": len("His words.")}]})
    assert len(list(l1.documents(fallback, fallback["turns"]))) == 1


def archive(tmp_path, rows, bodies=True):
    """A pre-C7 archive.sqlite3 from the real DDL: rows = [(session fields, turns)]."""
    path = tmp_path / f"archive-{len(list(tmp_path.glob('archive-*.sqlite3')))}.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(DDL)
    for index, (fields, turns) in enumerate(rows):
        row = dict.fromkeys(SESSION_COLUMNS)
        row.update(key=f"k{index}", unit_key="unit", backend="claude", id=f"cc-{index}",
                   native_uuid=f"cc-{index}", kind="manager-session", role="manager", created_at=1000,
                   last_at=2000, models_json="[]", levels_json="[]", turns=0, turn_facts_json="{}",
                   source_json="{}", raw_bytes=0, witness="w", body_sha256="s", body_bytes=0,
                   archived_at=5, archive_version=4, is_subagent=0)
        row.update(fields)
        db.execute("INSERT INTO sessions VALUES(" + ",".join("?" for _ in SESSION_COLUMNS) + ")",
                   [row[name] for name in SESSION_COLUMNS])
        if bodies:
            db.execute("INSERT INTO bodies VALUES(?,?,?)",
                       (row["key"], "zlib-json", zlib.compress(json.dumps(turns).encode())))
    db.commit()
    db.close()
    return path


def test_history_rows_is_read_only_and_excludes_non_manager_feeds(tmp_path):
    path = archive(tmp_path, [
        ({"key": "a", "source_json": "{}"}, []),
        ({"key": "b", "source_json": json.dumps({"labels": {"kind": "proxy"}})}, []),
        ({"key": "c", "source_json": "{}", "role": "worker"}, []),
        ({"key": "d", "source_json": json.dumps({"labels": {"kind": "desk"}})}, []),
    ])
    before = path.read_bytes()
    rows = l1.history_rows(archive_path=path)
    assert [row["key"] for row in rows] == ["a"] and l1.decode_turns(rows[0]) == []
    assert rows[0]["_session_turns"] == {}
    assert path.read_bytes() == before
    bare = l1.history_rows(archive_path=path, bodies=False)
    assert bare[0]["key"] == "a" and "body" not in bare[0] and "_session_turns" not in bare[0]


def test_history_rows_attaches_persisted_session_turns_by_seq(tmp_path):
    turn = {"seq": 0, "id": "t-0", "role": "user", "ts": 2000, "text": "His words."}
    path = archive(tmp_path, [({"key": "a", "archive_version": 4}, [turn])])
    db = sqlite3.connect(path)
    db.execute("INSERT INTO session_turns VALUES(?,?,?,?,?,?,?,?)",
               ("a", 0, "t-0", "user", 2000, None, "dan",
                json.dumps([{"kind": "said", "start": 0, "end": len("His words."), "item_key": None}])))
    db.commit()
    db.close()
    row = l1.history_rows(archive_path=path)[0]
    assert row["_session_turns"][0]["author_kind"] == "dan"
    assert json.loads(row["_session_turns"][0]["segments_json"])[0]["kind"] == "said"
    old = archive(tmp_path, [({"key": "b", "archive_version": 3}, [turn])])
    assert l1.history_rows(archive_path=old)[0]["_session_turns"] == {}


def test_session_turns_prefers_a_fixture_list_over_the_history_count():
    turn = {"seq": 0, "role": "user", "text": "These are his dated words."}
    row = {"turns": 1, "codec": "zlib-json", "body": zlib.compress(json.dumps([turn]).encode())}
    assert l1.session_turns(row) == [turn]


class Room:
    """Injected Room collaborator for live_turns: keyed session reads and sender-bounded message reads."""

    def __init__(self, sessions, messages):
        self.sessions = {row["id"]: row for row in sessions}
        self.message_rows, self.calls = list(messages), []

    def session(self, session_id, *, live=False):
        self.calls.append(("session", session_id, live))
        row = self.sessions.get(session_id)
        if row is None:
            return {"ok": False, "code": "not_found", "error": {"code": "not_found", "message": f"session not found: {session_id}"}}
        return {"ok": True, "data": row}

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
            if "after_id" in params and int(row.get("id", 0)) <= int(params["after_id"]):
                continue
            if "created_after" in params and float(row.get("created_at") or 0) <= float(params["created_after"]):
                continue
            rows.append(row)
        return {"ok": True, "items": rows, "has_more": False, "next_cursor": None}


class ClaudeRecords:
    def __init__(self, items):
        self.items, self.calls = items, []

    def read_records(self, path):
        self.calls.append(("read_records", str(path)))
        return [{"uuid": "record-1"}]

    def merge_answer(self, records, **kwargs):
        self.calls.append(("merge_answer", len(records)))
        return self.items


class AgyRecords:
    def __init__(self):
        self.calls = []

    def read_conversation(self, path, *, engine_session_id, host_session_id, retained):
        self.calls.append((str(path), engine_session_id, host_session_id, retained))
        return {"rows": []}


def live_session(sid, *, engine="claude", transcript="/t.jsonl", engine_session_id=None, run_dir=None,
                 label="Manager-Session-353"):
    return {"id": sid, "engine": engine, "role": "manager", "label": label, "transcript_path": transcript,
            "engine_session_id": engine_session_id, "run_dir": run_dir}


def test_live_turns_reads_recorded_transcripts_and_links_by_exact_native_id(tmp_path):
    claude = live_session("cc-m")
    neon = live_session("agy-m", engine="antigravity", transcript="/neon.jsonl",
                        engine_session_id="agy-engine", run_dir="/run", label="Neon")
    message = {"id": 7, "sender": l1.APP_SENDER, "kind": "user", "door": DAN_DOOR, "author_kind": "dan_app",
               "carry_of": None, "original_text": "These are his live words.", "native_id": "u-1",
               "created_at": NOW_S, "passed_to": "cc-m", "state": "passed"}
    room = Room([claude, neon], [message])
    claude_records = ClaudeRecords([{"kind": "user", "id": "u-1", "source_uuid": None,
                                     "timestamp": "2026-12-06T03:00:00Z", "queued": False}])
    agy_records = AgyRecords()
    db = store.open_index(tmp_path / "index.sqlite3")
    docs = l1.live_turns(db, room=room, now_ms=NOW_MS, claude_records_mod=claude_records,
                         agy_records_mod=agy_records)
    assert [doc["key"] for doc in docs] == ["h:room:cc-m#M-7"] and docs[0]["live"] is True
    assert docs[0]["session"] == "Manager-Session-353"
    assert docs[0]["meta_json"]["conversation_link"]["session_id"] == "cc-m"
    assert docs[0]["meta_json"]["conversation_link"]["turn_id"] == "u-1"
    assert claude_records.calls == [("read_records", "/t.jsonl"), ("merge_answer", 1)]
    assert agy_records.calls == []
    assert db.live_info == {"on": True, "turns": 1, "sessions": ["Manager-Session-353"]}
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0     # live search stays transient
    l1.ingest(SimpleNamespace(store=db, full=True), {}, messages=[message], sessions=[])
    assert l1.live_turns(db, room=room, now_ms=NOW_MS, claude_records_mod=claude_records,
                         agy_records_mod=agy_records) == []               # already indexed
    db.close()


def test_live_turns_fails_loudly_on_a_neon_session_without_engine_session_id(tmp_path):
    message = {"id": 8, "sender": l1.APP_SENDER, "kind": "steer", "door": DAN_DOOR, "author_kind": "dan_app",
               "carry_of": None, "original_text": "Neon live turn.", "created_at": NOW_S,
               "passed_to": "agy-m", "state": "passed"}
    room = Room([live_session("agy-m", engine="antigravity", transcript="/neon.jsonl")], [message])
    db = store.open_index(tmp_path / "index.sqlite3")
    with pytest.raises(RuntimeError, match="antigravity_engine_session_id_missing"):
        l1.live_turns(db, room=room, now_ms=NOW_MS, agy_records_mod=AgyRecords())
    db.close()


def test_live_turns_never_swallows_a_transcript_read_failure(tmp_path):
    class Broken:
        def read_records(self, path):
            raise RuntimeError("read_failed: a broken transcript")

    message = {"id": 8, "sender": l1.APP_SENDER, "kind": "steer", "door": DAN_DOOR, "author_kind": "dan_app",
               "carry_of": None, "original_text": "Claude live turn.", "created_at": NOW_S,
               "passed_to": "cc-m", "state": "passed"}
    room = Room([live_session("cc-m")], [message])
    db = store.open_index(tmp_path / "index.sqlite3")
    with pytest.raises(RuntimeError, match="read_failed"):
        l1.live_turns(db, room=room, now_ms=NOW_MS, claude_records_mod=Broken())
    assert db.live_info["on"] is False
    db.close()


def test_live_turns_names_neon_sessions_and_keeps_their_link_not_known(tmp_path):
    neon = live_session("agy-m", engine="antigravity", transcript="/neon.jsonl",
                        engine_session_id="agy-engine", run_dir="/run", label="Neon")
    message = {"id": 9, "sender": l1.APP_SENDER, "kind": "user", "door": DAN_DOOR, "author_kind": "dan_app",
               "carry_of": None, "original_text": "His Neon words.", "native_id": "u-9",
               "created_at": NOW_S, "passed_to": "agy-m", "state": "passed"}
    room = Room([neon], [message])
    agy_records = AgyRecords()
    db = store.open_index(tmp_path / "index.sqlite3")
    docs = l1.live_turns(db, room=room, now_ms=NOW_MS, agy_records_mod=agy_records)
    assert docs[0]["session"] == "Neon"
    assert docs[0]["meta_json"]["conversation_link"] == "not known"
    assert agy_records.calls == [("/neon.jsonl", "agy-engine", "agy-m", "/run")]
    db.close()


def day_ms(day, hour=12):
    at = datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=NY)
    return int(at.timestamp() * 1000)


def test_day_check_reports_messages_and_archival_rows_for_one_new_york_day():
    day = "2026-12-06"
    good = msg(id=1, created_at=day_ms(day, 9) / 1000, original_text="His words that day.")
    bad = msg(id=2, created_at=day_ms(day, 10) / 1000, original_text=None)
    other_day = msg(id=3, created_at=day_ms("2026-12-07", 9) / 1000)
    dan = "His archived words that day."
    agent = "An agent's archived turn."
    session = v4_session({"seq": 0, "id": "t-0", "role": "user", "ts": day_ms(day, 11), "text": dan},
                         {"seq": 1, "id": "t-1", "role": "user", "ts": day_ms(day, 13), "text": agent},
                         meta={**said_meta(dan), **said_meta(agent, author_kind="agent", seq=1)})
    report = l1.day_check(day, messages=[good, bad, other_day], sessions=[session])
    assert report["day"] == day and report["user_turns"] == 4 and report["kept"] == 2
    assert report["dropped"] == {"segmentation_not_recorded": 1, "author:agent": 1}
    assert report["heads"][0] == "M-1 · dan_app · His words that day."
    assert "Manager-Session-380 · t-0 · archival-legacy · His archived words that day." in report["heads"]
    assert report["passed"] is True and report["failures"] == []


def test_stamps_and_context_edges_come_from_the_committed_message(tmp_path):
    text = ("I confirm DR-20261202-014 for [ap:31RYU5].\n\n"
            "[desk:DR-20261202-014] Agent text is never his words. [/desk:DR-20261202-014]\n\n"
            "And carry on with the job.")
    doc = l1.make_message_doc(msg(original_text=text))
    assert [chunk["retrievable"] for chunk in doc["chunks"][:2]] == [0, 0]
    assert "Agent text" not in "\n".join(chunk["text"] for chunk in doc["chunks"])
    assert any(edge["rel"] == "appears_in" for edge in doc["edges"])
    assert any(edge["rel"] == "confirms" for edge in doc["edges"])


def test_missing_stamp_close_stops_at_paragraph_end():
    text, found = edges.cut_stamps("Before [desk:DR-20261202-001] copied text\n\nAfter.", "wf:page", 3)
    assert text == "Before \n\nAfter." and found[0]["rel"] == "appears_in"


def test_each_ruling_in_a_batch_notice_is_its_own_stamped_span():
    """A notice carries every ruling whole inside its own matching stamps, so the memory cuts each one."""
    from memory import desk_records
    card = {"id": "DR-20261202-001", "outcome": "to-dan", "state": "active", "title": "First card",
            "question": "Which way?", "ruling": "The Desk's first ruling text.", "recommend": "This way.",
            "item": {"program": "[ap:31RYU5]"}}
    done = {"id": "DR-20261202-002", "outcome": "decided", "state": "overruled", "title": "Second ruling",
            "question": "Settled?", "ruling": "The Desk's second ruling text.", "item": {"program": "[ap:31RYU5]"}}
    notice = desk_records.card_notice({"desk": "Desk-014", "batch": "B0231"}, [card], 1, [done])
    clean, found = edges.cut_stamps(notice, "h:claude:cc-fixture#turn", 1)
    assert "The Desk's first ruling text." not in clean and "First card" not in clean
    assert "The Desk's second ruling text." not in clean and "Second ruling" not in clean
    assert [(edge["src"], edge["dst_level"]) for edge in found] == [
        ("ruling:DR-20261202-001", 1), ("ruling:DR-20261202-002", 1)]
    assert "🃏 From Desk-014, batch B0231" in clean


@pytest.mark.parametrize(("text", "expected"), [
    ("```python\nprint('hello')\n```", "pasted"), ("> an agent wrote these words", "pasted"),
    ('{"an": "object"}', "pasted"), ("[1, 2, 3]", "pasted"),
    ("$ echo hello\n$ echo world", "pasted"), ("Traceback\nValueError: bad input", "pasted"),
    ("| a | b |\n| c | d |", "unsure"), ("[ap:AAAA] [ap:BBBB] [ap:CCCC]", "unsure"),
    ("I want [ap:AAAA] [ap:BBBB] [ap:CCCC] done.", "said"),
    ("No shadow. Just bring it live.", "said"),
])
def test_paragraph_classes(text, expected):
    assert l1.paragraph_class(text) == expected


LONG_FIRST = ("This first paragraph of his own words is deliberately long enough that the paragraph chunker "
              "keeps it as a chunk of its own, because a paragraph shorter than two hundred characters "
              "joins the next paragraph of the same class and heading, and this fixture needs the first "
              "paragraph to keep its separate identity when the turn is re-read after the correction.")
LONG_SECOND = ("This second paragraph is also deliberately long enough to stand alone in the paragraph "
               "chunker, and it ends with the exact sentence that the Desk ruling quotes as its basis.")
QUOTED = "Just bring the whole thing live today."


def paragraph_meta(*parts):
    """A V4 segment per persisted paragraph, in source order."""
    metadata, start = {"author_kind": "dan", "segments": []}, 0
    for part in parts:
        metadata["segments"].append({"kind": "said", "start": start, "end": start + len(part)})
        start += len(part) + 2
    return metadata


def migration_session(*parts):
    return v4_session({"seq": 0, "id": "turn", "role": "user", "ts": 2000, "text": "\n\n".join(parts)},
                      meta={0: paragraph_meta(*parts)}, key=SESSION["key"])


def test_ingest_remaps_an_external_verified_quote_when_his_paragraphs_move(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    args = SimpleNamespace(store=db, full=True)
    old_parts = (LONG_FIRST, LONG_SECOND + QUOTED)
    l1.ingest(args, {}, sessions=[migration_session(*old_parts)], messages=[])
    key = "h:claude:cc-fixture#turn"
    db.add_edges([{"src": "wf:quoted¶0", "rel": "quotes", "dst": key + "¶3", "how": "verified",
                   "meta_json": {"quote": QUOTED}}])
    db.commit()
    result = l1.ingest(args, {}, sessions=[migration_session(LONG_SECOND + QUOTED, LONG_FIRST)], messages=[])
    assert result["migration"]["reverified"] == 1 and result["migration"]["remapped"] == 1
    remapped = db.execute("SELECT dst,how FROM edges WHERE src='wf:quoted¶0' AND rel='quotes'").fetchone()
    assert (remapped["dst"], remapped["how"]) == (key + "¶2", "verified")
    assert json.loads(store.get_manifest(db)["l1_reply_pending_json"]) == []
    again = l1.ingest(args, {}, sessions=[migration_session(*old_parts)], messages=[])
    assert again["migration"]["remapped"] == 1
    assert db.execute("SELECT dst FROM edges WHERE src='wf:quoted¶0' AND rel='quotes'").fetchone()[0] == key + "¶3"
    db.close()


def test_an_unmappable_reference_keeps_the_old_paragraphs_and_reports_pending(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    args = SimpleNamespace(store=db, full=True)
    l1.ingest(args, {}, sessions=[migration_session(LONG_FIRST, LONG_SECOND)], messages=[])
    key = "h:claude:cc-fixture#turn"
    db.add_edges([{"src": "external:unknown", "rel": "custom-link", "dst": key + "¶2", "how": "declared"}])
    db.commit()
    changed = "A completely different paragraph that replaces the first one entirely."
    result = l1.ingest(args, {}, sessions=[migration_session(changed, LONG_SECOND)], messages=[])
    assert result["migration"]["pending"][0]["ref"] == key
    assert json.loads(store.get_manifest(db)["l1_reply_pending_json"])
    assert LONG_FIRST in db.doc_text(key)
    db.close()


def test_migration_edge_queries_plan_as_indexed_searches(tmp_path):
    """The migration edge reads use indexed ranges, never substr scans, even for a direct key."""
    db = store.open_index(tmp_path / "index.sqlite3")
    key = "h:claude:cc-fixture#turn"
    db.upsert_doc({"key": key, "level": 1, "author": "dan", "kind": "turn", "event_ts": 1000},
                  [{"seq": 0, "text": "His one exact kept paragraph.", "class": "said"}])
    db.add_edges([{"src": "wf:incoming¶3", "rel": "mentions", "dst": key + "¶0"},
                  {"src": "wf:incoming¶4", "rel": "mentions", "dst": key},
                  {"src": key + "¶0", "rel": "mentions", "dst": "wf:other"}])
    captured = []
    db.set_trace_callback(captured.append)
    try:
        l1_migration.replace_doc(db, {"key": key, "level": 1, "author": "dan", "kind": "turn",
                                      "event_ts": 1000, "chunks": [{"seq": 0, "class": "said",
                                      "text": "His one exact kept paragraph."}], "edges": []})
        l1_migration.remove_doc(db, key)
    finally:
        db.set_trace_callback(None)
    queries = {sql for sql in captured
               if sql.lstrip().upper().startswith("SELECT") and " from edges" in sql.lower()}
    assert len(queries) >= 3
    for sql in queries:
        assert "substr" not in sql.lower()
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
        assert any("SEARCH" in detail for detail in plan), (sql, plan)
        assert not any("SCAN" in detail for detail in plan), (sql, plan)
    db.close()
