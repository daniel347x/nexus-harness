import hashlib
import json
from types import SimpleNamespace

import pytest

from memory import app_notes, l1_migration, note_parts, note_verification as check, store


def partition(text, spans=None, method="model"):
    return {"method": method, "flagged": False,
            "spans": note_parts.verify(text, spans or [{"kind": "dan", "all": True}])}


def request(text="I want my original words kept.", spans=None, **kwargs):
    return {"id": "fixture", "text": text, "partition": partition(text, spans),
            "source_ref": "h:fixture#source", "source_excerpt": "The annotated assistant message.", **kwargs}


def answer(payload, *, decision="dan", reason="The wording is Dan's own commentary."):
    return {"text": json.dumps({"notes": [{"id": row["id"], "candidates": [
        {"id": c["id"], "decision": decision, "reason": reason} for c in row["candidates"]]}
        for row in payload["notes"]]}), "model": note_parts.MODEL, "account": "fixture",
        "route": {"apiKeySource": "none", "tools": [], "mcp_servers": []},
        "usage": {"input_tokens": 11, "output_tokens": 7}, "seconds": 0.5}


def run(req, decision="dan", **kwargs):
    def call(system, user, **options):
        assert "Independently" in system
        return answer(json.loads(user), decision=decision)
    return check.verify([req], call=call, **kwargs)


def test_all_typed_own_words_require_an_independent_exact_confirmation():
    req = request()
    with pytest.raises(note_parts.PartitionError):
        check.admitted(req["text"], req["partition"])
    result, receipt = run(req)
    spans = check.admitted(req["text"], result["fixture"])
    assert spans[0]["authorship"]["decision"] == "confirmed"
    assert spans[0]["authorship"]["reason"] == "The wording is Dan's own commentary."
    assert receipt["calls"] == 1 and receipt["usage"]["input_tokens"] == 11
    assert receipt["cash_dollars"] == 0


@pytest.mark.parametrize("decision", ["agent", "uncertain"])
def test_unconfirmed_own_words_stay_exactly_at_l3(decision):
    req = request()
    result, _ = run(req, decision)
    spans = result["fixture"]["spans"]
    assert "".join(s["text"] for s in spans) == req["text"]
    assert all(s["kind"] == "summary" and s["typed_kind"] == "dan" for s in spans)
    assert spans[0]["authorship"]["decision"] == decision


def test_boundary_asides_and_embedded_first_person_quotes_are_candidates():
    text = ("### Heading\n\n**Very important, not to be ignored anymore.** Agent explanation.\n\n"
            "The writer describes the event. Very critical note to save, for this one message only.\n\n"
            'The writer quotes "I want the original source kept." inside a longer account. More agent prose.')
    req = request(text, [{"kind": "summary", "all": True}])
    candidates = check.candidates(text, req["partition"])
    assert any("Very important" in c["text"] for c in candidates)
    assert any("Very critical note to save" in c["text"] for c in candidates)
    assert any("I want the original source kept." in c["text"] for c in candidates)
    assert all(text[c["start"]:c["end"]] == c["text"] for c in candidates)


def test_independent_check_corrects_attribution_and_promotes_the_real_opener():
    own = "The three new ideas. **MUST PURSUE:** these really do overlap risk."
    text = own + "\n\n---\n\nThe writer says **Dan: must pursue, these really overlap risk.**"
    start = text.index("must pursue")
    end = text.index(".**", start) + 1
    req = request(text, [{"kind": "overview", "text": text[:start]},
                         {"kind": "dan", "text": text[start:end]},
                         {"kind": "summary", "text": text[end:]}])
    def call(system, user, **kwargs):
        payload = json.loads(user)
        assert payload["notes"][0]["text"] == text
        assert payload["notes"][0]["source_excerpt"] == req["source_excerpt"]
        assert "partition" not in payload["notes"][0]
        candidates = payload["notes"][0]["candidates"]
        decisions = []
        for candidate in candidates:
            value = candidate["text"]
            is_own = "The three new ideas." in value or "**MUST PURSUE:**" in value
            decisions.append({"id": candidate["id"], "decision": "dan" if is_own else "agent",
                              "reason": "The opening preserves his words; the attribution is the writer's."})
        return {"text": json.dumps({"notes": [{"id": "fixture", "candidates": decisions}]})}
    result, _ = check.verify([req], call=call)
    spans = result["fixture"]["spans"]
    assert "".join(s["text"] for s in spans) == text
    assert own in "".join(s["text"] for s in spans if s["kind"] == "dan")
    assert "must pursue, these really overlap risk." not in "".join(
        s["text"] for s in spans if s["kind"] == "dan")
    assert any(s["typed_kind"] == "overview" and s["kind"] == "dan" for s in spans)
    assert any(s["typed_kind"] == "dan" and s["kind"] == "summary" for s in spans)


def test_mixed_candidate_admits_only_the_exact_confirmed_substring():
    text = "The writer introduces him: I want these original words kept. The writer closes."
    req = request(text)
    def call(system, user, **kwargs):
        return {"text": json.dumps({"notes": [{"id": "fixture", "candidates": [
            {"id": "0", "decision": "mixed", "reason": "Only the middle sentence is his.",
             "own": [{"text": "I want these original words kept."}]}]}]})}
    result, _ = check.verify([req], call=call)
    spans = check.admitted(text, result["fixture"])
    assert "".join(s["text"] for s in spans) == text
    assert [s["text"] for s in spans if s["kind"] == "dan"] == ["I want these original words kept."]
    assert all(s["authorship"]["reason"] for s in spans)


@pytest.mark.parametrize("rows", [
    [], [{"id": "0", "decision": "dan"}],
    [{"id": "wrong", "decision": "dan", "reason": "His words."}],
    [{"id": "0", "decision": "mixed", "reason": "His words.", "own": [{"text": "Rewritten words."}]}],
    [{"id": "0", "decision": "agent", "reason": "Agent text.", "own": [{"text": "I want"}]}],
])
def test_invalid_verification_has_one_call_and_never_admits_a_prefix(rows):
    calls = []
    def call(system, user, **kwargs):
        calls.append(1)
        return {"text": json.dumps({"notes": [{"id": "fixture", "candidates": rows}]})}
    result, receipt = check.verify([request()], call=call)
    assert len(calls) == 1 and receipt["failures"]
    assert all(s["kind"] != "dan" for s in result["fixture"]["spans"])
    assert result["fixture"]["verification"]["failure"] == "PartitionError"


def test_verification_is_separate_from_typing_and_cached_by_exact_revision(tmp_path):
    calls = []
    def call(system, user, **kwargs):
        payload = json.loads(user)
        calls.append(payload)
        return answer(payload)
    cfg = {"state_dir": str(tmp_path)}
    first, receipt = check.verify([request()], cfg=cfg, call=call)
    second, reused = check.verify([request()], cfg=cfg, call=call)
    assert first == second and reused["cached"] == 1 and reused["calls"] == 0
    check.verify([request("I changed my saved words today.")], cfg=cfg, call=call)
    check.verify([request(source_excerpt="A changed annotated message excerpt.")], cfg=cfg, call=call)
    assert len(calls) == 3
    assert len((tmp_path / "app-note-verification" / "calls.jsonl").read_text().splitlines()) == 3
    assert receipt["routes"][0]["route"]["apiKeySource"] == "none"


def test_unchanged_writer_labelled_words_skip_both_model_passes_but_edit_does_not():
    body = "**Dan's words:**\nI want all my own original words.\n"
    text = "<!-- app-note-parts:v1 sha256=" + hashlib.sha256(body.encode()).hexdigest() + " -->\n" + body
    req = request(text)
    req["partition"] = {"method": "labels", "flagged": False, "spans": note_parts.labelled(text)}
    def unexpected(*args, **kwargs):
        pytest.fail("unchanged writer-labelled own words do not need another model call")
    result, receipt = check.verify([req], call=unexpected)
    assert receipt["calls"] == 0 and check.admitted(text, result["fixture"])
    edited = text.replace("original", "changed")
    assert note_parts.labelled(edited) is None
    changed = request(edited)
    assert check.candidates(edited, changed["partition"])


def test_route_failure_is_secret_free_and_preserves_the_whole_note_at_l3():
    def unavailable(*args, **kwargs):
        raise RuntimeError("Private native diagnostic.")
    req = request()
    result, receipt = check.verify([req], call=unavailable)
    assert receipt["calls"] == 1
    assert "Private native diagnostic." not in json.dumps([result, receipt])
    assert "".join(s["text"] for s in result["fixture"]["spans"]) == req["text"]
    assert all(s["kind"] == "summary" for s in result["fixture"]["spans"])


@pytest.fixture
def db(tmp_path):
    result = store.open_index(tmp_path / "index.sqlite3")
    yield result
    result.close()


def test_ingest_checks_new_and_changed_notes_automatically_and_reuses_unchanged(db):
    n = app_notes.Note("item:fixture@message", "I want all my original words.", {"excerpt": "Source excerpt."},
                       "read-only.json", "h:fixture#message")
    typing_calls, checking_calls = [], []
    def classify(batch, **kwargs):
        typing_calls.extend(batch)
        return {row["id"]: partition(row["text"]) for row in batch}, {"calls": 1}
    def verify(batch, **kwargs):
        checking_calls.extend(batch)
        def call(system, user, **kwargs):
            return answer(json.loads(user))
        return check.verify(batch, call=call)
    args = SimpleNamespace(store=db)
    first = app_notes.ingest(args, {}, notes=[n], classifier=classify, verifier=verify)
    assert first["verified"] == 1 and first["after"]["l1_docs"] == 1
    assert checking_calls[0]["source_excerpt"] == "Source excerpt."
    unchanged = app_notes.ingest(args, {}, notes=[n], classifier=classify, verifier=verify)
    assert unchanged["unchanged"] == 1 and len(checking_calls) == len(typing_calls) == 1
    n.text = "I changed all my original words."
    changed = app_notes.ingest(args, {}, notes=[n], classifier=classify, verifier=verify)
    assert changed["verified"] == 1 and len(checking_calls) == len(typing_calls) == 2
    hit = db.chunk_by_ref(n.key)
    assert all(s["authorship"]["reason"] for s in hit["meta"]["spans"])


def test_legacy_notes_with_no_candidates_are_not_rewritten(db):
    n = app_notes.Note("item:fixture@message", "A plain generated topic summary.", {},
                       "read-only.json", "h:fixture#message")
    legacy = partition(n.text, [{"kind": "summary", "all": True}])
    app_notes.ingest(SimpleNamespace(store=db), {}, notes=[n],
        classifier=lambda *a, **k: ({n.source: legacy}, {}))
    coverage = json.loads(store.get_meta(db, app_notes.coverage_key(n.source)))
    coverage["partition"].pop("verification")
    store.set_meta(db, app_notes.coverage_key(n.source), store.json_text(coverage))
    before = [tuple(row) for row in db.execute("SELECT * FROM docs")]
    result = app_notes.ingest(SimpleNamespace(store=db), {}, notes=[n],
        verifier=lambda *a, **k: pytest.fail("there are no candidates to check"))
    assert result["unchanged"] == 1
    assert [tuple(row) for row in db.execute("SELECT * FROM docs")] == before


def l1_doc(key, text):
    return {"key": key, "level": 1, "author": "dan", "kind": "note", "event_ts": 0,
            "content_sha": store.digest(text), "meta_json": {},
            "chunks": [{"seq": 0, "text": text, "class": "said"}], "edges": []}


def test_strict_note_migration_revokes_unmappable_edges_without_retaining_old_words(db):
    key = "app-note:fixture#dan"
    old = l1_doc(key, "The writer's unconfirmed old attribution.")
    db.upsert_doc(old, old["chunks"])
    db.add_edges([{"src": "wf:unknown¶3", "rel": "mentions", "dst": key + "¶0",
                   "src_level": 2, "dst_level": 1}])
    new = l1_doc(key, "I want these confirmed words kept.")
    changed, counts = l1_migration.replace_doc(db, new, retain_unclear=False)
    assert changed and db.doc_text(key) == new["chunks"][0]["text"]
    assert not counts["pending"] and len(counts["revoked"]) == 1
    assert counts["revoked"][0]["source"] == "wf:unknown¶3"
    assert "no exact surviving target" in counts["revoked"][0]["why"]
    assert not db.execute("SELECT * FROM edges WHERE src='wf:unknown¶3'").fetchall()


def test_history_default_still_retains_an_unclear_reference(db):
    key = "h:fixture#message"
    old = l1_doc(key, "The previously indexed original paragraph.")
    old["chunks"][0]["seq"] = 2
    old["chunks"] = [{"seq": 0, "text": "Dan's turn.", "class": "context"},
                     {"seq": 1, "text": "Previous message.", "class": "context"}, *old["chunks"]]
    db.upsert_doc(old, old["chunks"])
    db.add_edges([{"src": "wf:unknown¶3", "rel": "mentions", "dst": key + "¶2"}])
    new = l1_doc(key, "A corrected different paragraph.")
    new["chunks"][0]["seq"] = 2
    new["chunks"] = [*old["chunks"][:2], *new["chunks"]]
    _, counts = l1_migration.replace_doc(db, new)
    assert counts["pending"]
    assert "previously indexed original" in db.doc_text(key)


def test_strict_note_migration_rechecks_surviving_and_rejected_quotation_edges(db):
    key = "app-note:fixture#dan"
    old = l1_doc(key, "I want the original confirmed words. The writer adds an attribution here.")
    db.upsert_doc(old, old["chunks"])
    db.add_edges([
        {"src": "wf:kept¶2", "rel": "quotes", "dst": key + "¶0", "how": "verified",
         "meta": {"quote": "I want the original confirmed words."}},
        {"src": "wf:rejected¶2", "rel": "quotes", "dst": key + "¶0", "how": "verified",
         "meta": {"quote": "The writer adds an attribution here."}},
        {"src": "wf:no-span¶2", "rel": "quotes", "dst": key + "¶0", "how": "verified"}])
    _, counts = l1_migration.replace_doc(db, l1_doc(key, "I want the original confirmed words."),
                                       retain_unclear=False)
    assert counts["reverified"] == 2 and counts["invalidated"] == 2
    assert len(counts["revoked"]) == 2
    assert db.execute("SELECT src FROM edges").fetchone()[0] == "wf:kept¶2"


def test_removing_failed_note_words_revokes_all_incoming_edges_with_reasons(db):
    key = "app-note:fixture#dan"
    old = l1_doc(key, "The writer's old words were not his.")
    db.upsert_doc(old, old["chunks"])
    db.add_edges([{"src": "wf:dependent¶1", "rel": "mentions", "dst": key + "¶0"}])
    counts = l1_migration.remove_doc(db, key, report_revoked=True)
    assert db.chunk_by_ref(key) is None
    assert counts["revoked"][0]["source"] == "wf:dependent¶1"
    assert not db.execute("SELECT * FROM edges").fetchall()
