"""Reply fixtures mirror the App's complete section and separator grammar."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import chunking, edges, l1_history as l1, quote, refs, store


SOURCE = "claude:cc-13e11ab1-9bef-431c-aa64-f564dfd66e11"
OTHER = "claude:cc-11111111-1111-4111-8111-111111111111"
SESSION = {"key": SOURCE, "id": SOURCE.split(":", 1)[1], "chosen_name": "Manager-Session-352",
           "archived_at": 10000, "created_at": 1000}
TURN = "7070630a-b748-4008-aea6-27e8878c3cc1"
MESSAGE = "msg_011ChdQMzwz13CtR4K3ivhM2"


def section(words, *, message=MESSAGE, source=SOURCE, summary="The Manager asked which model should answer.",
            call=None, mine=False):
    key = f"item:{source}@{message}" + ("/" + call if call else "")
    return (
        f"**↩ REPLY TO AN EARLIER {'TOOL CALL' if call else 'MESSAGE'}.** This "
        + ("follows up on my message" if mine else "answers your reply")
        + " in another conversation, not your latest message.\n"
        + ("Its input began" if call else "It began") + ": “An earlier opening, not Dan's reply.”\n"
        + f"Turn id: `{key}`\n\n**Summary of what I am replying to:**\n\n> {summary}\n\n"
        + "**User says:**\n\n" + words)


def user(text, ident=TURN):
    return {"id": ident, "seq": 3, "role": "user", "ts": 5000, "text": text}


def test_every_reply_prefix_is_separate_from_l1_and_has_a_companion():
    words = ["I want a model dropdown with a thinking level.",
             "I would also like to keep this earlier point.", "I want the tool input kept separate."]
    text = l1.REPLY_BREAK.join([
        section(words[0]), section(words[1], source=OTHER, message="earlier_user", mine=True),
        section(words[2], message="call_parent", call="toolu_native")])
    previous = {"id": "wrong_previous", "text": "The later memory-follow-up relay, not the named message."}
    targets = {f"h:{SOURCE}#{MESSAGE}": {"text": "Should the App boom use Claude or Sol?", "ts": 4000},
               f"h:{OTHER}#earlier_user": {"text": "Dan's older point.", "role": "user"},
               f"h:{SOURCE}#call_parent": {"text": "The parent message's prose.", "tools": [{"input": "not indexed"}]}}
    verdict = l1.classify_turn(user(text))
    assert verdict.text == "\n\n".join(words) and len(verdict.reply_sections) == 3
    doc = l1.make_doc(SESSION, user(text), previous, lookup=targets.get)
    own_text = "\n\n".join(c["text"] for c in doc["chunks"][2:])
    assert all(word in own_text for word in words)
    assert "REPLY TO" not in own_text and "Turn id" not in own_text and "It began" not in own_text
    assert "The Manager asked" not in own_text and "User says" not in own_text
    assert "wrong_previous" not in doc["chunks"][1]["text"]
    assert "Claude or Sol" in doc["chunks"][1]["text"] and f"h:{OTHER}#earlier_user" in doc["chunks"][1]["text"]
    explicit = [e for e in doc["edges"] if e["rel"] == "replies_to"]
    assert {e["dst"] for e in explicit} == set(targets)
    assert all(e["how"] == "explicit" and "#item:" not in e["dst"] for e in explicit)
    assert explicit[-1]["meta_json"]["call_id"] == "toolu_native"
    assert len(doc["companions"]) == 3
    for n, companion in enumerate(doc["companions"], 1):
        assert companion["key"] == f"reply:{SOURCE}#{TURN}/{n}"
        assert (companion["level"], companion["kind"], companion["author"]) == (3, "reply-context", "program-agent")
        prefix = "\n\n".join(c["text"] for c in companion["chunks"][1:])
        assert "REPLY TO" in prefix and "Turn id:" in prefix and "**User says:**" in prefix
        assert words[n - 1] not in prefix
        assert companion["edges"][0]["rel"] == "summarizes"
    assert len([e for e in doc["edges"] if e["rel"] == "reply_context"]) == 3
    mentioned = l1.make_doc(SESSION, user(section("My own answer.", summary="The question concerns [ap:31RYU5].")))
    assert any(e["rel"] == "mentions" and e["dst"] == "program:[ap:31RYU5]" and e["src_level"] == 3
               for e in mentioned["companions"][0]["edges"])


def test_named_7070630a_source_wins_over_the_chronological_predecessor():
    correct = {"role": "assistant", "id": MESSAGE, "seq": 0,
               "text": "Which answerer should the App boom use: Claude or Sol?"}
    wrong = {"role": "assistant", "id": "later", "seq": 2, "text": "The memory follow-up has both."}
    docs = list(l1.documents(SESSION, [correct, wrong, user(section("I want a dropdown for model and thinking level."))]))
    doc = docs[0]
    assert doc["chunks"][1]["text"] == correct["text"]
    assert doc["meta_json"]["reply_targets"][0]["ref"] == f"h:{SOURCE}#{MESSAGE}"
    assert [e["dst"] for e in doc["edges"] if e["rel"] == "replies_to"] == [f"h:{SOURCE}#{MESSAGE}"]


def test_no_reply_uses_only_mechanical_adjacency_and_missing_source_never_falls_back():
    previous = {"id": "previous", "text": "Only the message before his.", "seq": 1}
    ordinary = l1.make_doc(SESSION, user("I want to discuss a different topic."), previous)
    assert ordinary["meta_json"]["context_relation"] == "mechanical"
    assert "answering" not in ordinary["chunks"][0]["text"]
    assert [e["how"] for e in ordinary["edges"] if e["rel"] == "replies_to"] == ["mechanical"]
    explicit = l1.make_doc(SESSION, user(section("My own reply.")), previous, lookup=lambda ref: None)
    assert explicit["chunks"][1]["text"] == ""
    malformed = l1.make_doc(SESSION, user(section("No words.") .split("**User says:**")[0]), previous)
    assert not malformed["chunks"][2:] and malformed["companions"]


def test_fenced_reply_examples_are_not_new_pills():
    words = "My example follows.\n\n```text\n\n---\n\n" + section("An example, not another pill.") + "\n```\n\nMy actual ending."
    text = section(words) + l1.REPLY_BREAK + section("I want the second real pill.", message="second")
    parsed = l1.parse_replies(text)
    assert len(parsed) == 2 and parsed[0].text == words


def test_reply_separator_matches_the_app_bytes():
    app = Path(__file__).resolve().parents[1] / "transcription-pane/static/reply.js"
    assert f"BREAK = {l1.REPLY_BREAK!r}" in app.read_text(encoding="utf-8")


@pytest.mark.parametrize("order", [
    ("leading", "reply"),
    ("reply", "trailing"),
    ("reply", "between", "second"),
    ("leading", "reply", "between", "second", "trailing"),
    ("leading", "between", "reply", "trailing"),
])
def test_words_only_positions_keep_l1_words_and_real_reply_contexts(order, tmp_path, monkeypatch):
    own = {
        "leading": "I want to investigate a new topic about a reading list.",
        "reply": "Please keep my first answer exactly.",
        "between": "Separately, I have another unrelated question.",
        "second": "I also want my second answer kept.",
        "trailing": "And I want to keep this final unrelated thought.",
    }
    generated = "The Manager proposed a generated plan for the older topic."
    parts = {**own, "reply": section(own["reply"], summary=generated),
             "second": section(own["second"], message="second", summary=generated)}
    text = l1.REPLY_BREAK.join(parts[name] for name in order)
    expected = "\n\n".join(own[name] for name in order)
    actual_replies = [name for name in order if name in ("reply", "second")]
    verdict = l1.classify_turn(user(text))
    assert (verdict.kind, verdict.reason, verdict.text) == ("dan", "reply", expected)
    assert len(verdict.reply_sections) == len(actual_replies)
    assert verdict.replies_to == f"item:{SOURCE}@{MESSAGE}"
    assert all(part.prefix.startswith("**↩ REPLY") for part in verdict.reply_sections)
    targets = {f"h:{SOURCE}#{MESSAGE}": {"text": "The first original source."},
               f"h:{SOURCE}#second": {"text": "The second original source."}}
    doc = l1.make_doc(SESSION, user(text), lookup=targets.get)
    assert "\n\n".join(c["text"] for c in doc["chunks"][2:]) == expected
    assert all(c["class"] == "said" for c in doc["chunks"][2:])
    assert len(doc["companions"]) == len(actual_replies)
    for companion in doc["companions"]:
        assert (companion["level"], companion["author"]) == (3, "program-agent")
        prefix = "\n\n".join(c["text"] for c in companion["chunks"])
        assert generated in prefix
        assert not any(words in prefix for words in own.values())
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    result = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[{
        **SESSION, "turns": [
            {"role": "assistant", "id": MESSAGE, "seq": 0, "text": targets[f"h:{SOURCE}#{MESSAGE}"]["text"]},
            {"role": "assistant", "id": "second", "seq": 1, "text": targets[f"h:{SOURCE}#second"]["text"]},
            user(text),
        ],
    }])
    key = f"h:{SOURCE}#{TURN}"
    indexed = db.doc_text(key)
    assert all(words in indexed for words in own.values() if words in expected)
    assert all(marker not in indexed for marker in ("REPLY TO AN EARLIER", "Turn id:", "User says:", generated))
    assert result["reply_sections"] == len(actual_replies)
    assert db.execute("SELECT count(*) FROM docs WHERE kind='reply-context' AND level=3").fetchone()[0] == len(actual_replies)
    expected_targets = {f"h:{SOURCE}#{MESSAGE if name == 'reply' else 'second'}" for name in actual_replies}
    assert {row[0] for row in db.execute("SELECT dst FROM edges WHERE src=? AND rel='replies_to'", (key,))} == expected_targets
    assert db.execute("SELECT count(*) FROM edges WHERE src=? AND rel='reply_context'", (key,)).fetchone()[0] == len(actual_replies)
    assert db.execute("SELECT count(*) FROM edges WHERE rel='summarizes'").fetchone()[0] == len(actual_replies)
    db.close()


def test_leading_fenced_examples_are_plain_words_not_reply_context():
    example = section("Quoted example words.", message="not-a-real-target")
    plain = "My literal example follows.\n\n```text" + l1.REPLY_BREAK + example + "\n```\n\nMy own ending."
    text = plain + l1.REPLY_BREAK + section("My actual reply.")
    verdict = l1.classify_turn(user(text))
    assert verdict.reason == "reply" and verdict.text == plain + "\n\nMy actual reply."
    assert len(verdict.reply_sections) == 1
    assert verdict.replies_to == f"item:{SOURCE}@{MESSAGE}"


@pytest.mark.parametrize("text", [
    "An ordinary first part." + l1.REPLY_BREAK + "An ordinary second part.",
    "I am discussing a literal header:\n" + section("Not an App section boundary."),
    "```text" + l1.REPLY_BREAK + section("Only a quoted example.") + "\n```",
])
def test_non_reply_turns_keep_their_existing_default_classification(text):
    verdict = l1.classify_turn(user(text))
    assert (verdict.reason, verdict.text, verdict.reply_sections) == ("default", text, ())


def test_reply_version_rederives_unchanged_old_default_turn(tmp_path, monkeypatch):
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    first, answer = "I want this unrelated opening kept.", "My exact answer to the old topic."
    text = first + l1.REPLY_BREAK + section(answer)
    turn = user(text)
    with monkeypatch.context() as legacy:
        legacy.setattr(l1, "classify_turn", lambda t, *a: l1.Verdict("dan", "default", t["text"]))
        old = l1.make_doc(SESSION, turn)
    db.upsert_doc(old, old["chunks"], old["edges"])
    key = old["key"]
    assert "REPLY TO AN EARLIER" in db.doc_text(key)
    watermark = SESSION["archived_at"] + 1000
    store.set_watermark(db, "l1_history", cursor_int=watermark)
    store.update_manifest(db, l1_filter_version=l1.FILTER_VERSION, l1_reply_version="2")
    calls = []
    session = {**SESSION, "turns": [
        {"role": "assistant", "id": MESSAGE, "seq": 0, "text": "The original source."}, turn]}
    def history_rows(*, after=0, **kwargs):
        calls.append(after)
        return [session] if after == 0 else []
    monkeypatch.setattr(l1, "history_rows", history_rows)
    args = SimpleNamespace(store=db, full=False)
    # A classifier-only edit cannot revisit unchanged archived source above the old watermark.
    with monkeypatch.context() as legacy:
        legacy.setattr(l1, "REPLY_VERSION", "2")
        skipped = l1.ingest(args, {})
    assert calls[-1] == watermark and skipped["sessions"] == 0
    assert "REPLY TO AN EARLIER" in db.doc_text(key)
    repaired = l1.ingest(args, {})
    assert calls[-1] == 0 and repaired["changed"] == 1
    assert repaired["reply_sections"] == repaired["companions_changed"] == 1
    assert not repaired["migration"]["pending"]
    assert json.loads(store.get_manifest(db)["l1_reply_pending_json"]) == []
    assert all(words in db.doc_text(key) for words in (first, answer))
    assert "REPLY TO AN EARLIER" not in db.doc_text(key)
    assert db.execute("SELECT count(*) FROM docs WHERE kind='reply-context'").fetchone()[0] == 1
    assert db.execute("SELECT dst FROM edges WHERE src=? AND rel='replies_to'", (key,)).fetchone()[0] == f"h:{SOURCE}#{MESSAGE}"
    assert store.get_manifest(db)["l1_reply_version"] == l1.REPLY_VERSION != "2"
    assert session["turns"][-1]["text"] == text
    unchanged = l1.ingest(args, {})
    assert calls[-1] == watermark and unchanged["changed"] == unchanged["companions_changed"] == 0
    db.close()


def old_leaking_doc(db, text):
    key = f"h:{SOURCE}#{TURN}"
    old_text = text.split("**User says:**", 1)[1].strip()
    chunks = [{"seq": 0, "text": "Old opening", "class": "context", "retrievable": 0},
              {"seq": 1, "text": "Wrong source", "class": "context", "retrievable": 0}]
    chunks += [{"seq": n, **c} for n, c in enumerate(
        chunking.paragraphs(old_text, classify=l1.paragraph_class), 2)]
    db.upsert_doc({"key": key, "level": 1, "kind": "turn", "author": "dan", "event_ts": 5000}, chunks)
    return key, chunks


def test_ingest_migrates_quotes_copies_and_context_without_touching_history(tmp_path, monkeypatch):
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    first = "I want a dropdown with a thinking level."
    second = "I also want this precise second answer kept."
    text = section(first) + l1.REPLY_BREAK + section(second, message="second")
    key, old = old_leaking_doc(db, text)
    target = next(c for c in old if second in c["text"])
    old_ref = key + f"¶{target['seq']}"
    source = "wf:quoted-page"
    db.upsert_doc({"key": source, "level": 2, "kind": "anchor-point", "author": "manager",
                   "event_ts": 6000, "meta_json": {"quotes": {"spans": 1, "verified": 1}}},
                  [{"text": '"' + second + '"', "class": "manager"}],
                  [{"src": source + "¶0", "rel": "quotes", "dst": old_ref, "how": "verified",
                    "meta_json": {"quote": second}}])
    db.upsert_doc({"key": "wf:copy", "level": 2, "kind": "anchor-point", "author": "manager", "event_ts": 6000},
                  [{"text": target["text"], "class": "manager"}])
    edges.copy_of(db)
    result = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[{**SESSION, "turns": [
        {"role": "assistant", "id": MESSAGE, "seq": 0, "text": "The actual dropdown source."},
        {"role": "assistant", "id": "second", "seq": 1, "text": "The second source."},
        user(text)]}])
    assert not result["migration"]["pending"]
    assert result["migration"]["reverified"] == 1 and result["reply_sections"] == 2
    assert "REPLY TO" not in db.doc_text(key)
    linked = dict(db.execute("SELECT * FROM edges WHERE src=? AND rel='quotes'", (source + "¶0",)).fetchone())
    assert quote.find(db, second, source_ref=linked["dst"], classes=("said",)).found
    assert not db.execute("SELECT 1 FROM edges WHERE rel='copy_of' AND src='wf:copy¶0' AND dst LIKE ?",
                          (key + "¶%",)).fetchone()
    assert db.execute("SELECT count(*) FROM docs WHERE kind='reply-context'").fetchone()[0] == 2
    assert store.get_manifest(db)["l1_reply_version"] == l1.REPLY_VERSION
    # The second run is genuinely unchanged, including companion identities and verified targets.
    repeated = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[{**SESSION, "turns": [
        {"role": "assistant", "id": MESSAGE, "seq": 0, "text": "The actual dropdown source."},
        {"role": "assistant", "id": "second", "seq": 1, "text": "The second source."}, user(text)]}])
    assert repeated["changed"] == 0 and repeated["companions_changed"] == 0
    db.close()


def test_brittle_dependency_keeps_old_paragraphs_but_fixes_safe_parts(tmp_path, monkeypatch):
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    text = section("I want the first answer.") + l1.REPLY_BREAK + section("I want the second answer.", message="second")
    key, old = old_leaking_doc(db, text)
    wrapper = next(c for c in old[2:] if "REPLY TO" in c["text"])
    db.add_edges([{"src": "external:unknown", "rel": "custom-link", "dst": f"{key}¶{wrapper['seq']}",
                   "how": "declared"}])
    result = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[{**SESSION, "turns": [user(text)]}])
    assert result["migration"]["pending"][0]["ref"] == key
    assert "REPLY TO" in db.doc_text(key)
    assert db.execute("SELECT count(*) FROM docs WHERE kind='reply-context'").fetchone()[0] == 2
    assert all(row[0] == "explicit" for row in db.execute("SELECT how FROM edges WHERE rel='replies_to'"))
    assert json.loads(store.get_manifest(db)["l1_reply_pending_json"])
    db.close()


def test_a_quote_of_leaked_wrapper_metadata_loses_its_false_verified_edge(tmp_path, monkeypatch):
    db = store.open_index(tmp_path / "index.sqlite3")
    monkeypatch.setattr(l1, "live_turns", lambda *a, **kw: [])
    text = section("I want this first answer.") + l1.REPLY_BREAK + section(
        "I also want this second answer.", message="second")
    key, old = old_leaking_doc(db, text)
    wrapper = next(c for c in old[2:] if "REPLY TO" in c["text"])
    span = "**↩ REPLY TO AN EARLIER MESSAGE.**"
    assert quote.find(db, span, source_ref=key, classes=("said",)).found
    db.upsert_doc({"key": "wf:bad-evidence", "level": 2, "kind": "anchor-point", "author": "manager",
                   "event_ts": 6000, "meta_json": {"quotes": {"spans": 1, "verified": 1}}},
                  [{"text": '"' + span + '"', "class": "manager"}],
                  [{"src": "wf:bad-evidence¶0", "rel": "quotes", "dst": f"{key}¶{wrapper['seq']}",
                    "how": "verified", "meta_json": {"quote": span}}])
    result = l1.ingest(SimpleNamespace(store=db, full=True), {}, sessions=[{**SESSION, "turns": [user(text)]}])
    assert result["migration"]["reverified"] == 1 and result["migration"]["invalidated"] == 1
    assert not result["migration"]["pending"]
    assert not db.execute("SELECT 1 FROM edges WHERE src='wf:bad-evidence¶0' AND rel='quotes'").fetchone()
    assert db.chunk_by_ref("wf:bad-evidence")["meta"]["quotes"] == {"spans": 1, "verified": 0}
    db.close()
