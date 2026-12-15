"""Structured reply segmentation at the message door, and persisted archival Reply sections.

The App's ``reply_segments_json`` is the only live reply grammar: ``kind == "dan"`` enters L1, ``kind ==
"quote"`` stays at L3 as companion context, and absent, partial or malformed segmentation is recorded as
``segmentation_not_recorded`` and never promoted. Pre-C7 ``archive.sqlite3`` V4 rows keep their persisted
``reply_prefix``/``reply_user`` offset segments, projected without reclassifying a byte of text.
"""
import json
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

from memory import chunking, edges, l1_history as l1, refs, store

SOURCE = "claude:cc-13e11ab1-9bef-431c-aa64-f564dfd66e11"
OTHER = "claude:cc-11111111-1111-4111-8111-111111111111"
SESSION = {"key": SOURCE, "id": SOURCE.split(":", 1)[1], "chosen_name": "Manager-Session-352",
           "archived_at": 10000, "created_at": 1000}
TURN = "7070630a-b748-4008-aea6-27e8878c3cc1"
MESSAGE = 7


def quoted(**changes):
    value = {"id": MESSAGE, "sender": l1.APP_SENDER, "kind": "user", "door": "paired:cred-1",
             "author_kind": "dan_app", "carry_of": None, "original_text": "The whole raw message.",
             "reply_segments_json": json.dumps([
                 {"kind": "dan", "text": "I want a model dropdown with a thinking level."},
                 {"kind": "quote", "text": "The Manager asked which model should answer."},
                 {"kind": "dan", "text": "I would also like to keep this earlier point."},
             ]), "reply_to": None, "native_id": "u-1", "created_at": 1765000000.5,
             "passed_to": "cc-manager", "to": "role:desk"}
    value.update(changes)
    return value


def segments(*items, **extra):
    return json.dumps([{"kind": kind, "text": text, **extra} for kind, text in items])


def test_structured_segments_promote_dan_words_and_keep_quotes_as_l3_companions():
    doc = l1.make_message_doc(quoted(), session_name="Manager-Session-352")
    assert [chunk["text"] for chunk in doc["chunks"][2:]] == [
        "I want a model dropdown with a thinking level.",
        "I would also like to keep this earlier point."]
    assert "The Manager asked which model should answer." not in "\n\n".join(
        chunk["text"] for chunk in doc["chunks"][2:])
    assert doc["meta_json"]["context_relation"] == "explicit"
    assert doc["meta_json"]["reply_sections"] == 1 and doc["meta_json"]["reply_version"] == l1.REPLY_VERSION
    companion, = doc["companions"]
    assert companion["key"] == f"reply:room:cc-manager#M-{MESSAGE}/1"
    assert (companion["level"], companion["kind"], companion["author"]) == (3, "reply-context", "program-agent")
    assert companion["chunks"][0]["text"] == (
        "Reply quote context, not Dan · Manager-Session-352 · source unknown")
    assert companion["chunks"][0]["class"] == "context" and companion["chunks"][0]["retrievable"] == 0
    assert "The Manager asked which model should answer." in companion["chunks"][1]["text"]
    assert [edge["dst"] for edge in doc["edges"] if edge["rel"] == "reply_context"] == [companion["key"]]


def test_a_reply_to_the_named_message_is_kept_in_the_companion_metadata():
    doc = l1.make_message_doc(quoted(reply_to=41))
    companion, = doc["companions"]
    assert companion["meta_json"]["reply_to"] == 41
    assert companion["chunks"][0]["text"].endswith("source unknown")
    assert not [edge for edge in companion["edges"] if edge["rel"] == "summarizes"]


def test_a_quote_segments_mentions_become_l3_edges_and_long_quotes_are_cut():
    long_quote = "The Manager asked about [ap:31RYU5]. " + "more words " * 400
    doc = l1.make_message_doc(quoted(reply_segments_json=segments(
        ("dan", "My one answer."), ("quote", long_quote))))
    companion, = doc["companions"]
    assert any(edge["rel"] == "mentions" and edge["dst"] == "program:[ap:31RYU5]" and edge["src_level"] == 3
               for edge in companion["edges"])
    assert doc["chunks"][1]["text"] == long_quote.strip()[-2400:] and len(doc["chunks"][1]["text"]) == 2400


@pytest.mark.parametrize(("message", "status"), [
    (quoted(reply_segments_json=None, original_text=None), "segmentation_not_recorded"),
    (quoted(reply_segments_json=None, reply_to=41), "segmentation_not_recorded"),
    (quoted(reply_segments_json='[{"kind": "dan", "text": "Half.", "partial": true}]'),
     "segmentation_not_recorded"),
    (quoted(reply_segments_json='[{"kind": "dan", "text": "Half.", "incomplete": true}]'),
     "segmentation_not_recorded"),
    (quoted(reply_segments_json="{not json"), "segmentation_not_recorded"),
    (quoted(reply_segments_json=json.dumps([{"kind": "aside", "text": "Who?"}])),
     "segmentation_not_recorded"),
    (quoted(reply_segments_json=json.dumps([{"kind": "dan", "text": 7}])), "segmentation_not_recorded"),
    (quoted(reply_segments_json=segments(("quote", "Only a quote."))), "segmentation_not_recorded"),
    (quoted(reply_segments_json=segments(("dan", "   "))), "segmentation_not_recorded"),
])
def test_absent_partial_or_malformed_segmentation_is_recorded_and_never_promoted(message, status):
    verdict = l1.classify_message(message)
    assert (verdict.promote, verdict.status) == (False, status)
    assert l1.make_message_doc(message) is None


def test_ingest_counts_each_unpromotable_segmentation_without_writing_a_document(tmp_path):
    messages = [quoted(id=1, reply_segments_json='[{"kind": "dan", "text": "Half.", "partial": true}]'),
                quoted(id=2, reply_segments_json="{not json"),
                quoted(id=3, reply_segments_json=None, original_text=None)]
    db = store.open_index(tmp_path / "index.sqlite3")
    counts = l1.ingest(SimpleNamespace(store=db, full=True), {}, messages=messages, sessions=[])
    assert counts["messages_seen"] == 3 and counts["messages_promoted"] == 0
    assert counts["segmentation_not_recorded"] == 3 and counts["kept"] == 0
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    for mid in (1, 2, 3):
        receipt = store.get_source_watermark(db, "l1_message_provenance", f"M-{mid}")
        assert receipt["signature"] == "segmentation_not_recorded"
    db.close()


def test_reply_source_names_the_source_session_never_the_destination():
    assert l1.reply_source(None, SOURCE) == {}
    item = f"item:{SOURCE}@{MESSAGE}"
    assert l1.reply_source(item, "claude:cc-destination") == {
        "ref": f"h:{SOURCE}#{MESSAGE}", "history_key": SOURCE, "message_id": str(MESSAGE), "call_id": None,
        "item_key": item}
    called = f"item:{OTHER}@call_parent/toolu_native"
    assert l1.reply_source(called, SOURCE)["call_id"] == "toolu_native"
    history = f"h:{OTHER}#earlier_user"
    assert l1.reply_source(history, SOURCE) == {
        "ref": history, "history_key": OTHER, "message_id": "earlier_user", "call_id": None}
    assert l1.reply_source("plain-message", SOURCE) == {
        "ref": f"h:{SOURCE}#plain-message", "history_key": SOURCE, "message_id": "plain-message",
        "call_id": None}
    assert l1.reply_source("item:not a key", SOURCE) == {"item_key": "item:not a key"}


def test_reply_document_renders_one_l3_companion_from_its_prefix():
    source = {"ref": f"h:{OTHER}#earlier", "history_key": OTHER, "message_id": "earlier", "call_id": None}
    section = l1.ReplySection("**↩ REPLY.**\nTurn id: `msg-1`\n\n**User says:**", "", None)
    turn = {"id": TURN, "seq": 3, "ts": 5000, "role": "user", "text": "raw"}
    doc = l1.reply_document(SESSION, turn, section, 2, source, {"ts": 4000, "role": "assistant"})
    assert doc["key"] == f"reply:{SOURCE}#{TURN}/2"
    assert (doc["level"], doc["kind"], doc["author"], doc["event_ts"]) == (3, "reply-context", "program-agent", 5000)
    assert doc["title"] == f"Reply context · turn {TURN[:8]} · section 2"
    assert doc["chunks"][0]["text"] == (
        f"Reply quote context, not Dan · Manager-Session-352 · source {source['ref']}")
    assert all(chunk["seq"] == number for number, chunk in enumerate(doc["chunks"]))
    # The quoted source session wins the metadata's history_key; the companion's own session is its `session`.
    assert doc["meta_json"] == {**source, "history_key": OTHER, "turn_id": TURN, "section": 2,
                                "source_ts": 4000, "source_role": "assistant"}
    assert doc["edges"][0]["rel"] == "summarizes" and doc["edges"][0]["dst"] == source["ref"]
    assert doc["edges"][0]["meta_json"] == source
    bare = l1.reply_document(SESSION, turn, section, 1, {}, None)
    assert not bare["edges"] and bare["chunks"][0]["text"].endswith("source unknown")


def archival_turn(*parts, **changes):
    text = "\n".join(parts)
    start, sections = 0, []
    for index, part in enumerate(parts):
        kind = "reply_prefix" if part.startswith("Earlier:") else "reply_user" if index == len(parts) - 1 else "said"
        section = {"kind": kind, "start": start, "end": start + len(part)}
        if kind == "reply_prefix":
            section["item_key"] = f"h:{OTHER}#m9"
        sections.append(section)
        start += len(part) + 1
    metadata = {"author_kind": "dan", "segments": sections}
    turn = {"seq": 0, "id": "turn-2", "role": "user", "ts": 6000, "text": text, **changes}
    return turn, metadata


def test_archival_reply_prefix_and_reply_user_build_an_explicit_quote_context():
    own = "First his own paragraph."
    prefix = "Earlier: “the quoted opening”"
    reply = "The reply words that answer it."
    turn, metadata = archival_turn(own, prefix, reply)
    lookup = {f"h:{OTHER}#m9": {"text": "The Manager asked which model should answer.",
                                "role": "assistant", "ts": 4000}}
    doc = l1.make_doc(SESSION, turn, None, metadata=metadata, lookup=lookup.get)
    body = "\n\n".join(chunk["text"] for chunk in doc["chunks"][2:])
    assert own in body and reply in body and prefix not in body
    target = {"ref": f"h:{OTHER}#m9", "history_key": OTHER, "message_id": "m9", "call_id": None}
    assert doc["meta_json"]["reply_targets"] == [target]
    assert doc["meta_json"]["reply_sections"] == 1 and doc["meta_json"]["context_relation"] == "explicit"
    assert "The Manager asked which model should answer." in doc["chunks"][1]["text"]
    [explicit] = [edge for edge in doc["edges"] if edge["rel"] == "replies_to"]
    assert (explicit["dst"], explicit["how"], explicit["meta_json"]) == (target["ref"], "explicit", target)
    companion, = doc["companions"]
    assert companion["key"] == f"reply:{SOURCE}#turn-2/1"
    assert "Earlier: “the quoted opening”" in "\n\n".join(chunk["text"] for chunk in companion["chunks"])
    assert companion["meta_json"]["source_ts"] == 4000 and companion["meta_json"]["source_role"] == "assistant"
    assert [edge["dst"] for edge in doc["edges"] if edge["rel"] == "reply_context"] == [companion["key"]]


def test_archival_sections_without_a_named_source_stay_unknown_and_keep_previous_adjacency():
    own = "First his own paragraph."
    prefix = "Earlier: “something”"
    reply = "The reply words."
    turn, metadata = archival_turn(own, prefix, reply)
    metadata["segments"][1].pop("item_key")
    doc = l1.make_doc(SESSION, turn, None, metadata=metadata, lookup=lambda ref: None)
    assert doc["chunks"][1]["text"] == ""
    assert not [edge for edge in doc["edges"] if edge["rel"] == "replies_to"
                and edge["how"] == "explicit"]
    companion, = doc["companions"]
    assert companion["chunks"][0]["text"].endswith("source unknown")
    previous = {"id": "assistant-id", "seq": 1, "text": "The Manager's prior words."}
    plain = l1.make_doc(SESSION, {"seq": 2, "id": "turn-3", "role": "user", "ts": 7000,
                                  "text": "Just his words."},
                        previous, metadata={"author_kind": "dan", "segments": [
                            {"kind": "said", "start": 0, "end": len("Just his words.")}]})
    assert plain["chunks"][1]["text"] == "The Manager's prior words."
    assert [(edge["how"], edge["dst"]) for edge in plain["edges"] if edge["rel"] == "replies_to"] == [
        ("mechanical", f"h:{SOURCE}#assistant-id")]


def archival_session(*turns, metadata):
    return {**SESSION, "archive_version": 4, "role": "manager", "source_json": "{}",
            "turns": list(turns), "_session_turns": metadata}


def test_ingest_persists_the_l1_words_and_their_l3_companions(tmp_path):
    first = "First a said paragraph of his."
    prefix = "Earlier: “the quoted opening”"
    reply = "The reply words that answer it."
    turn, metadata = archival_turn(first, prefix, reply)
    turn["ts"] = 6000
    session = archival_session(turn, metadata={0: metadata})
    archive = tmp_path / "archive.sqlite3"
    source_db = sqlite3.connect(archive)
    source_db.execute("CREATE TABLE bodies (key TEXT, codec TEXT, body BLOB)")
    source_db.execute("INSERT INTO bodies VALUES(?,?,?)", (
        OTHER, "zlib", zlib.compress(json.dumps([
            {"seq": 0, "id": "m9", "role": "assistant", "ts": 4000,
             "text": "The Manager asked which model should answer."}]).encode())))
    source_db.commit()
    source_db.close()
    db = store.open_index(tmp_path / "index.sqlite3")
    args = SimpleNamespace(store=db, full=True)
    counts = l1.ingest(args, {}, sessions=[session], messages=[], archive_path=archive)
    key = f"h:{SOURCE}#turn-2"
    assert counts["kept"] == 1 and counts["reply_turns"] == 1 and counts["reply_sections"] == 1
    assert counts["companions_changed"] == 1
    assert db.execute("SELECT count(*) FROM docs WHERE kind='reply-context' AND level=3").fetchone()[0] == 1
    assert reply in db.doc_text(key) and prefix not in db.doc_text(key)
    assert "The Manager asked which model should answer." in db.chunk_by_ref(key + "¶1")["text"]
    assert db.execute("SELECT dst FROM edges WHERE src=? AND rel='replies_to'", (key,)).fetchone()[0] == \
        f"h:{OTHER}#m9"
    assert db.execute("SELECT count(*) FROM edges WHERE src=? AND rel='reply_context'", (key,)).fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM edges WHERE rel='summarizes'").fetchone()[0] == 1
    repeated = l1.ingest(args, {}, sessions=[session], messages=[], archive_path=archive)
    assert repeated["changed"] == 0 and repeated["companions_changed"] == 0
    db.close()


def test_two_reply_sections_each_get_their_own_companion_and_target(tmp_path):
    own = "First his own paragraph."
    first_prefix = "Earlier: “the first original”"
    first_reply = "The first answer."
    second_prefix = "Earlier: “the second original”"
    second_reply = "The second answer."
    text = "\n".join([own, first_prefix, first_reply, second_prefix, second_reply])
    start = 0
    sections = []
    for kind, part, item in (("said", own, None), ("reply_prefix", first_prefix, f"h:{OTHER}#one"),
                             ("reply_user", first_reply, None), ("reply_prefix", second_prefix, "second"),
                             ("reply_user", second_reply, None)):
        section = {"kind": kind, "start": start, "end": start + len(part)}
        if item:
            section["item_key"] = item
        sections.append(section)
        start += len(part) + 1
    turn = {"seq": 0, "id": "turn-4", "role": "user", "ts": 6000, "text": text}
    doc = l1.make_doc(SESSION, turn, None, metadata={"author_kind": "dan", "segments": sections},
                      lookup=lambda ref: {"text": f"the source for {ref}"})
    assert [companion["key"] for companion in doc["companions"]] == [
        f"reply:{SOURCE}#turn-4/1", f"reply:{SOURCE}#turn-4/2"]
    assert [target["ref"] for target in doc["meta_json"]["reply_targets"]] == [
        f"h:{OTHER}#one", f"h:{SOURCE}#second"]
    assert len([edge for edge in doc["edges"] if edge["rel"] == "replies_to"]) == 2
    assert "the source for" in doc["chunks"][1]["text"]
    assert f"h:{OTHER}#one" in doc["chunks"][1]["text"] and f"h:{SOURCE}#second" in doc["chunks"][1]["text"]


def test_a_fenced_reply_lookalike_inside_a_said_segment_is_plain_text():
    text = "My literal example follows.\n\n```text\n**↩ REPLY TO AN EARLIER MESSAGE.**\n```\n\nMy own ending."
    turn = {"seq": 0, "id": "turn-5", "role": "user", "ts": 6000, "text": text}
    metadata = {"author_kind": "dan", "segments": [{"kind": "said", "start": 0, "end": len(text)}]}
    doc = l1.make_doc(SESSION, turn, None, metadata=metadata)
    assert not doc["companions"] and doc["meta_json"]["context_relation"] == "mechanical"
    assert "REPLY TO AN EARLIER MESSAGE" in db_text(doc)


def db_text(doc):
    return "\n\n".join(chunk["text"] for chunk in doc["chunks"][2:])


def test_reply_segment_classes_keep_their_persisted_paragraph_classes():
    text = "One said paragraph.\n\nA relayed paragraph.\n\nA pasted block."
    start = 0
    sections = []
    for kind, part in (("said", "One said paragraph."), ("relayed", "A relayed paragraph."),
                       ("pasted", "A pasted block.")):
        sections.append({"kind": kind, "start": start, "end": start + len(part)})
        start += len(part) + 2
    turn = {"seq": 0, "id": "turn-6", "role": "user", "ts": 6000, "text": text}
    doc = l1.make_doc(SESSION, turn, None, metadata={"author_kind": "relayed_dan", "segments": sections})
    assert [chunk["class"] for chunk in doc["chunks"][2:]] == ["said", "relayed", "pasted"]
    assert doc["meta_json"]["verdict"] == "relayed"
    assert doc["chunks"][2]["retrievable"] == 1
