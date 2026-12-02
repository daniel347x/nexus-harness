"""The quotation check (§2.3, §13.2): exact words, four-word pieces, order, newest pass, no pasted pass."""
from __future__ import annotations

import pytest

from memory import quote
from memory import store as memstore

BASE = 1_796_000_000_000
FIX = "if the fix is only one reordered line, why didn't it just go and make the fix?"


@pytest.fixture()
def index(tmp_path):
    db = memstore.open_index(tmp_path / "index.sqlite3")
    yield db
    db.close()


def add_turn(index, key, *, session="Manager-Session-350", ts=BASE, paragraphs, classes=None):
    """One level-1 turn document, its paragraphs as chunks in source order."""
    chunks = []
    for i, text in enumerate(paragraphs):
        chunks.append({"text": text, "class": (classes[i] if classes else "said")})
    doc = {"key": key, "level": 1, "author": "dan", "kind": "turn", "session": session,
           "event_ts": ts, "title": None, "program": None, "ap": None, "path": None,
           "state": None, "meta_json": {}}
    assert index.upsert_doc(doc, chunks) is True
    index.commit()


def test_normalize_quotes_dashes_marks_whitespace_and_case():
    assert quote.normalize("“Hello” — ‘world’…") == '"hello" - \'world\'...'
    assert quote.normalize("a  **bold** _italic_ `code` ~~gone~~\tb") == "a bold italic code gone b"
    assert quote.normalize("> **User says:** hi\n- one\n2) two") == "user says: hi one two"
    assert quote.normalize("1234. **A numbered list item**") == "a numbered list item"
    assert quote.normalize("Dan RULES") == "dan rules"
    assert quote.normalize("ﬁx – the − line ‒ here") == "fix - the - line - here"
    assert quote.normalize("  \t\n ") == ""


def test_pieces_split_at_ellipsis_and_require_four_words():
    assert quote.pieces("if the fix is only one reordered line ... why didn't it just go and make the fix") == [
        "if the fix is only one reordered line", "why didn't it just go and make the fix"]
    assert quote.pieces("one two three four [...] five six seven eight") == [
        "one two three four", "five six seven eight"]
    assert quote.pieces("one two three four […] five six seven eight") == [
        "one two three four", "five six seven eight"]
    assert quote.pieces("   ...  ") == []
    # A three-word piece fails the whole quotation, even when both pieces occur in the source.
    source = "if the fix is only one reordered line, and then make the fix now please"
    assert quote.check("if the fix is only one reordered line ... make the fix", source) is False


def test_check_requires_every_piece_in_order():
    assert quote.check(FIX, "so: " + FIX)
    assert quote.check("if the fix is only one reordered line ... why didn't it just go and make the fix", FIX)
    assert quote.check("why didn't it just go and make the fix", FIX)
    assert not quote.check("why didn't it just go and make the fix ... if the fix is only one reordered line", FIX)
    assert not quote.check("if the fix is only one reordered line", "if the fix is only one reordered thing")
    assert not quote.check("if the fix is only one reordered line ... why didn't it just go and make the fix elsewhere", FIX)


def test_check_normalizes_both_sides():
    source = "if the fix is only one reordered line, why didn’t it just go and make the fix?"
    assert quote.check("if the fix is only one reordered line ... why didn't it just go and make the fix", source)
    assert quote.normalize("a*b remains literal text") == "a*b remains literal text"
    assert not quote.check("ab remains literal text", "a*b remains literal text")


def test_find_picks_the_newest_passing_turn(index):
    add_turn(index, "h:claude:cc-aa#old", session="Manager-Session-350", ts=BASE - 1000,
             paragraphs=["So: " + FIX])
    add_turn(index, "h:claude:cc-aa#new", session="Manager-Session-351", ts=BASE,
             paragraphs=["Again: " + FIX])
    result = quote.find(index, FIX)
    assert result.found is True
    assert result.doc == "h:claude:cc-aa#new"
    assert result.ref == "h:claude:cc-aa#new¶0"
    assert result.turn_ts == BASE
    assert result.session == "Manager-Session-351"
    assert result.class_ == "said"
    assert result.lead is None
    assert result.to_dict()["class"] == "said"


def test_pasted_paragraph_never_verifies_as_dans(index):
    add_turn(index, "h:claude:cc-bb#pasted", ts=BASE, paragraphs=["here it is: " + FIX],
             classes=["pasted"])
    result = quote.find(index, FIX)
    assert result.found is False
    assert result.class_ == "pasted"
    assert result.lead == "h:claude:cc-bb#pasted¶0"


def test_a_said_turn_wins_over_a_newer_pasted_copy(index):
    add_turn(index, "h:claude:cc-bb#said", ts=BASE - 5000, paragraphs=[FIX])
    add_turn(index, "h:claude:cc-bb#later", ts=BASE, paragraphs=["copy: " + FIX],
             classes=["pasted"])
    result = quote.find(index, FIX)
    assert result.found is True
    assert result.doc == "h:claude:cc-bb#said"
    assert result.class_ == "said"


def test_pieces_match_across_paragraphs(index):
    add_turn(index, "h:claude:cc-cc#split", ts=BASE,
             paragraphs=["if the fix is only one reordered line",
                         "why didn't it just go and make the fix"])
    result = quote.find(index, "if the fix is only one reordered line ... why didn't it just go and make the fix")
    assert result.found is True
    assert result.ref == "h:claude:cc-cc#split¶0"
    assert result.class_ == "said"


def test_source_ref_tests_that_one_turn(index):
    add_turn(index, "h:claude:cc-dd#old", ts=BASE - 1000, paragraphs=["old: " + FIX])
    add_turn(index, "h:claude:cc-dd#new", ts=BASE, paragraphs=["new: " + FIX])
    result = quote.find(index, FIX, source_ref="h:claude:cc-dd#old")
    assert result.found is True
    assert result.doc == "h:claude:cc-dd#old"
    assert result.ref == "h:claude:cc-dd#old¶0"
    assert result.turn_ts == BASE - 1000
    # A chunk ref names the same turn as its document key.
    assert quote.find(index, FIX, source_ref="h:claude:cc-dd#old¶0").doc == "h:claude:cc-dd#old"
    add_turn(index, "h:claude:cc-dd#other", ts=BASE + 1000,
             paragraphs=["nothing to see here at all today"])
    miss = quote.find(index, FIX, source_ref="h:claude:cc-dd#other")
    assert miss.found is False
    assert miss.lead == "h:claude:cc-dd#other"


def test_session_searches_that_session_first(index):
    add_turn(index, "h:claude:cc-ee#350", session="Manager-Session-350", ts=BASE - 1000,
             paragraphs=[FIX])
    add_turn(index, "h:claude:cc-ee#351", session="Manager-Session-351", ts=BASE,
             paragraphs=[FIX])
    result = quote.find(index, FIX, session="Manager-Session-350")
    assert result.found is True
    assert result.session == "Manager-Session-350"
    assert result.turn_ts == BASE - 1000
    # A session that holds nothing falls back to all of L1.
    wider = quote.find(index, FIX, session="Manager-Session-352")
    assert wider.found is True
    assert wider.session == "Manager-Session-351"


def test_short_piece_fails_the_whole_quotation_with_no_lead(index):
    add_turn(index, "h:claude:cc-ff#short", ts=BASE,
             paragraphs=["if the fix is only one reordered line make the fix"])
    result = quote.find(index, "if the fix is only one reordered line ... make the fix")
    assert result.found is False
    assert result.lead is None


def test_context_rows_never_verify_and_never_lead(index):
    doc = {"key": "h:claude:cc-gg#context", "level": 1, "author": "dan", "kind": "turn",
           "session": "Manager-Session-350", "event_ts": BASE, "meta_json": {}}
    assert index.upsert_doc(doc, [{"text": FIX, "class": "context"},
                                  {"text": "an ordinary paragraph of the turn", "class": "said"}]) is True
    index.commit()
    result = quote.find(index, FIX)
    assert result.found is False
    assert result.lead is None
    assert quote.find(index, FIX, source_ref="h:claude:cc-gg#context").found is False


def test_only_allowed_classes_verify(index):
    add_turn(index, "h:claude:cc-hh#relayed", ts=BASE, paragraphs=["Dan rules: " + FIX],
             classes=["relayed"])
    assert quote.find(index, FIX).found is True
    assert quote.find(index, FIX, classes=("said",)).found is False


def test_said_then_pasted_ellipsis_never_verifies(index):
    own = "These are truly Dan's original words."
    pasted = "This copied passage was written by an agent."
    key = "h:claude:cc-mixed#turn"
    add_turn(index, key, paragraphs=[own, pasted], classes=["said", "pasted"])
    quotation = own + " ... " + pasted
    # Bare text has no author metadata; find supplies the mandatory class check.
    assert quote.check(quotation, index.doc_text(key))
    result = quote.find(index, quotation)
    assert not result.found and result.lead == key + "¶1"
    assert result.class_ == "said"  # The wire field still describes the first piece.
    assert not quote.find(index, quotation, source_ref=key).found
    assert not quote.find(index, own + " " + pasted, source_ref=key).found
    assert not quote.find(index, pasted, source_ref=key, classes=("pasted",)).found
