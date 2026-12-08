import pytest

from memory import edges, labels, quote, refs, store


SESSION = "claude:cc-13e11ab1-9bef-431c-aa64-f564dfd66e11"
NOW = 1796238000000


@pytest.mark.parametrize("kind,level,author", [
    ("note", 1, "dan"), ("assistant-turn", 3, "manager"),
    ("note-summary", 3, "program-agent"), ("reply-context", 3, "program-agent"),
])
def test_locked_kinds_and_printed_authors(kind, level, author):
    assert kind in labels.KINDS[level]
    assert author in labels.AUTHOR_VALUES
    hit = {"level": level, "kind": kind, "class": "said" if level == 1 else "program",
           "event_ts": NOW, "text": "Words with their own source identity."}
    wire = labels.hit_json(hit, now_ms=NOW)
    header = labels.hit_header(hit, now_ms=NOW)
    assert wire["author"] == author and wire["kind"] == kind
    assert "EST" in header and f"author {author}" not in header
    if kind == "note":
        assert "[L1·note·said]" in header
    else:
        assert f"[L3·{kind}" in header
    if kind in ("note-summary", "reply-context"):
        assert "agent-written, not Dan" in wire["label"]
        assert "agent-written, not Dan" in header
    if kind == "assistant-turn":
        assert "the Manager, not Dan" in header and wire["effective_level"] == 3
    non_default = labels.hit_header({**hit, "author": "desk"}, now_ms=NOW)
    assert "author desk" in non_default


def test_canonical_item_target_keeps_source_and_call():
    item = f"item:{SESSION}@msg_original/toolu_call"
    assert refs.item_target(item) == {
        "ref": f"h:{SESSION}#msg_original", "history_key": SESSION,
        "message_id": "msg_original", "call_id": "toolu_call", "item_key": item}
    assert refs.history_parts(f"h:{SESSION}#msg_original¶3") == (SESSION, "msg_original")
    assert refs.note_ref(f"item:{SESSION}@msg_original", "dan").startswith("app-note:item:")
    assert refs.note_ref("view:root", "summary") == "app-note:view:root#summary"
    assert refs.note_ref("session:key", "dan") == "app-note:session:key#dan"
    assert refs.reply_ref(SESSION, "turn", 2) == f"reply:{SESSION}#turn/2"


def test_all_locked_refs_resolve_without_prefix_restrictions(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    for key, kind, level, author in [
        (refs.history_ref(SESSION, "msg_original"), "assistant-turn", 3, "manager"),
        (refs.note_ref(f"item:{SESSION}@msg_original", "dan"), "note", 1, "dan"),
        (refs.note_ref("view:root", "summary"), "note-summary", 3, "program-agent"),
        (refs.reply_ref(SESSION, "turn", 1), "reply-context", 3, "program-agent"),
    ]:
        db.upsert_doc({"key": key, "kind": kind, "level": level, "author": author, "event_ts": NOW},
                      [{"text": "Exact words from a dated source.", "class": "said" if level == 1 else "program"}])
        assert db.chunk_by_ref(key)["kind"] == kind
        assert refs.split_chunk(key + "¶0") == (key, 0)
        if level == 1:
            assert quote.find(db, "Exact words from a dated source.", source_ref=key, classes=("said",)).found
    db.close()


def test_locked_edges_and_explicit_replacement(tmp_path):
    assert {"annotates", "note_summary", "summarizes", "reply_context", "replies_to"} <= edges.RELATIONS
    assert {"explicit", "mechanical"} <= edges.HOW_VALUES
    key = f"h:{SESSION}#turn"
    assert edges.replies_to(key, "old")[0]["how"] == "mechanical"
    assert edges.replies_to(key, "old", how="explicit")[0]["how"] == "explicit"
    assert edges.relation_label("replies_to", "mechanical") == "the message before his"
    db = store.open_index(tmp_path / "index.sqlite3")
    doc = {"key": key, "kind": "turn", "level": 1, "author": "dan", "event_ts": NOW}
    db.upsert_doc(doc, [{"text": "First words.", "class": "said"}],
                  edges.replies_to(key, "old", how="explicit"))
    db.upsert_doc(doc, [{"text": "Changed words.", "class": "said"}],
                  edges.replies_to(key, "new", how="explicit"))
    assert [r[0] for r in db.execute("SELECT dst FROM edges")] == ["new"]
    db.close()
