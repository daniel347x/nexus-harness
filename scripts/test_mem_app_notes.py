"""App notes read only through Room: exact authorship admission, owned note edges, view roots."""
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace

import pytest

from memory import app_notes as notes, note_parts as parts, note_verification, quote, refs, store

SID = "cc-12345678-1234-1234-1234-123456789abc"
ITEM = "item:claude:" + SID + "@msg_source"


def envelope(body):
    return "<!-- app-note-parts:v1 sha256=" + hashlib.sha256(body.encode()).hexdigest() + " -->\n" + body


def note(text="These are my own four original words.", **kwargs):
    return notes.Note(ITEM, text, {"noted": 1796220000, "pinned_at": 1700000000}, "index.json",
                      "h:claude:" + SID + "#msg_source", **kwargs)


def labelled_note(body="I keep all of my own words.\n\n**Topic summary:**\nAn agent summary."):
    text = envelope("**Dan's words:**\n" + body)
    return note(text), {"method": "labels", "flagged": False, "spans": parts.labelled(text)}


def classified(text, spans=None, flagged=False):
    partition = {"method": "model", "flagged": flagged,
                 "spans": parts.verify(text, spans or [{"kind": "dan", "all": True}])}
    request = {"text": text, "partition": partition,
               "candidates": note_verification.candidates(text, partition)}
    decisions = {}
    for candidate in request["candidates"]:
        own = any(s["kind"] == "dan" and s["start"] <= candidate["start"] < s["end"]
                  for s in partition["spans"])
        decisions[candidate["id"]] = {"decision": "dan" if own else "agent",
            "reason": "The independent fixture confirms the expected authorship.",
            "own": [(candidate["start"], candidate["end"])] if own else []}
    return note_verification.apply(request, decisions)


class FakeRoom:
    """The Room seam these readers use: paged live notes, one view read, one program read."""

    def __init__(self, pages=(), views=None, programs=None, sessions=None, refuse=None, cursor=None):
        self.pages = [list(page) for page in pages] or [[]]
        self.views = dict(views or {})
        self.programs = dict(programs or {})
        self.sessions = dict(sessions or {})
        self.refuse = refuse
        self.cursor = cursor
        self.calls = []

    def notes(self, *, state="live", include_parts=False, limit=100, cursor=None):
        assert state == "live" and include_parts is True and limit == 100
        self.calls.append(("notes", cursor))
        if self.refuse is not None:
            return self.refuse
        index = int(cursor or 0)
        more = index + 1 < len(self.pages)
        return {"ok": True, "items": self.pages[index], "has_more": more,
                "next_cursor": self.next_cursor(index) if more else None, "error": None}

    def next_cursor(self, index):
        return self.cursor if self.cursor is not None else str(index + 1)

    def view(self, view_id):
        self.calls.append(("view", view_id))
        return {"ok": True, "data": {"view_id": view_id, "root_ref": self.views[view_id]}}

    def program(self, handle, *, live=True):
        assert live is False
        self.calls.append(("program", handle))
        return self.programs[handle]

    def session(self, sid, *, live=True):
        assert live is False
        self.calls.append(("session", sid))
        if sid in self.sessions:
            return {"ok": True, "data": self.sessions[sid]}
        return {"ok": False, "error": {"code": "not_found", "message": "session not found"}}


@pytest.fixture
def db(tmp_path):
    result = store.open_index(tmp_path / "index.sqlite3")
    yield result
    result.close()


def test_partition_is_exact_covering_and_unicode():
    text = "Overview — 📝.\n\nMy words.\nSummary."
    spans = [{"kind": "overview", "text": "Overview — 📝.\n\n"},
             {"kind": "dan", "text": "My words."}, {"kind": "summary", "text": "\nSummary."}]
    result = parts.verify(text, spans)
    assert "".join(s["text"] for s in result) == text
    assert result[1]["start"] == len(spans[0]["text"])
    assert parts.verify(text, [{"kind": "summary", "all": True}])[0]["text"] == text


@pytest.mark.parametrize("spans", [
    [], [{"kind": "agent", "all": True}], [{"kind": [], "all": True}],
    [{"kind": "dan", "all": True, "text": "rewrite"}],
    [{"kind": "dan", "text": "rewrite"}],
    [{"kind": "dan", "text": "own"}], [{"kind": "dan", "text": "own"},
                                        {"kind": "dan", "text": "own rest"}],
    [{"kind": "dan", "all": True}, {"kind": "summary", "text": " rest"}],
])
def test_bad_partition_never_has_an_admitted_prefix(spans):
    with pytest.raises(parts.PartitionError):
        parts.verify("own rest", spans)


def test_browser_labels_and_hash_and_fenced_labels():
    body = ("**Opening overview:**\nAn agent overview.\n\n---\n\n"
            "**Dan's words:**\nI want the whole original words kept.\n\n"
            "**Topic summary:**\nAgent details.\n\n```md\n**Dan's words:**\nNot a label.\n```\n")
    text = envelope(body)
    spans = parts.labelled(text)
    assert "".join(s["text"] for s in spans) == text
    own = "".join(s["text"] for s in spans if s["kind"] == "dan")
    assert "I want" in own and "Not a label" not in own and "Agent details" not in own
    assert parts.labelled(text.replace("original", "changed")) is None
    assert parts.labelled(body) is None
    assert parts.labelled(envelope("Unlabelled opening\n" + body)) is None


def test_labels_without_summary_do_not_index_scaffolding(db):
    n = note(envelope("**Dan's words:**\nI want the whole original words kept."))
    partition = {"method": "labels", "flagged": False, "spans": parts.labelled(n.text)}
    docs = list(notes.documents(db, n, partition))
    assert [d[0]["kind"] for d in docs] == ["note"]
    assert "app-note-parts" not in docs[0][1][1]["text"]


def test_classifier_retries_only_bad_note_and_never_rewrites():
    calls = []
    def call(system, user, **kwargs):
        payload = json.loads(user.split("\nThe previous")[0])
        calls.append([n["id"] for n in payload["notes"]])
        result = [{"id": n["id"], "spans": [{"kind": "dan", "all": True}]}
                  for n in payload["notes"]]
        if len(calls) == 1:
            result[1]["spans"] = [{"kind": "dan", "text": "invented words"}]
        return {"text": json.dumps({"notes": result}), "model": parts.MODEL, "account": "fixture",
                "seconds": 1, "usage": {"input_tokens": 5}, "route": {"apiKeySource": "none"}}
    result, receipt = parts.classify([{"id": "a", "text": "Own words."},
                                      {"id": "b", "text": "Other original words."}], call=call)
    assert calls == [["a", "b"], ["b"]]
    assert all(not p["flagged"] for p in result.values())
    assert receipt["calls"] == 2 and receipt["usage"]["input_tokens"] == 10
    assert receipt["cash_dollars"] == 0


def test_classifier_failure_is_whole_l3_and_flagged(db):
    calls = []
    def bad(*args, **kwargs):
        calls.append(1)
        return {"text": '{"notes":[{"id":"a","spans":[{"kind":"dan","text":"a"}]}]}'}
    result, receipt = parts.classify([{"id": "a", "text": "a complete note"}], call=bad)
    assert len(calls) == 2 and result["a"]["flagged"]
    docs = list(notes.documents(db, note("a complete note"), result["a"]))
    assert [d[0]["level"] for d in docs] == [3]
    assert docs[0][0]["author"] != "dan"


def test_classifier_resume_reuses_only_exact_validated_content(tmp_path):
    calls = []
    def call(system, user, **kwargs):
        batch = json.loads(user)["notes"]
        calls.append(batch)
        return {"text": json.dumps({"notes": [
            {"id": n["id"], "spans": [{"kind": "dan", "all": True}]} for n in batch]}),
            "model": parts.MODEL, "route": {"apiKeySource": "none"},
            "usage": {"input_tokens": 9, "output_tokens": 2}, "seconds": 1}
    cfg = {"state_dir": str(tmp_path)}
    batch = [{"id": "a", "text": "My own original words."}]
    first, _ = parts.classify(batch, cfg=cfg, call=call)
    second, receipt = parts.classify(batch, cfg=cfg, call=call)
    assert len(calls) == 1 and first == second and receipt["cached"] == 1
    assert receipt["calls"] == 0
    parts.classify([{"id": "a", "text": "My own changed original words."}], cfg=cfg, call=call)
    assert len(calls) == 2
    assert len((tmp_path / "app-note-parts" / "calls.jsonl").read_text().splitlines()) == 2


def test_sealed_writer_adapter_targets_the_app_writer_at_opus_high():
    """The one sealed call seam stays the App's own writer at the locked model and effort."""
    import inspect
    source = inspect.getsource(parts.sealed_call)
    assert "transcription-pane" in source
    assert "note_writer.write(system, user, MODEL, EFFORT)" in source
    assert (parts.MODEL, parts.EFFORT) == ("openai/gpt-6.1-sol", "high")


def test_route_failure_never_prints_diagnostics_or_admits_dan():
    def unavailable(*args, **kwargs):
        raise RuntimeError("private native diagnostic")
    result, receipt = parts.classify([{"id": "a", "text": "The complete original note."}], call=unavailable)
    assert receipt["calls"] == 2 and result["a"]["flagged"]
    assert result["a"]["failure"] == "RuntimeError"
    assert "private native diagnostic" not in json.dumps([result, receipt])
    assert all(s["kind"] == "summary" for s in result["a"]["spans"])


def test_labelled_admission_classes_quotation_and_note_edges(db):
    text = envelope("**Opening overview:**\nAn agent overview.\n\n"
                    "**Dan's words:**\nI want the whole memory to keep my notes.\n\n"
                    "**Topic summary:**\nThe agent's separate summary vocabulary.")
    n = note(text)
    partition = {"method": "labels", "flagged": False, "spans": parts.labelled(text)}
    for d, chunks, linked in notes.documents(db, n, partition):
        db.upsert_doc(d, chunks, linked)
    own_ref, summary_ref = refs.note_ref(ITEM, "dan"), refs.note_ref(ITEM, "summary")
    assert db.chunk_by_ref(own_ref)["kind"] == "note"
    assert db.chunk_by_ref(summary_ref)["kind"] == "note-summary"
    assert quote.find(db, "the whole memory to keep my notes", source_ref=own_ref).found
    assert not quote.find(db, "The agent's separate summary vocabulary", source_ref=own_ref).found
    relations = {(r["src"], r["rel"], r["dst"]) for r in db.execute("SELECT * FROM edges")}
    assert (own_ref, "annotates", note().target) in relations
    assert (own_ref, "note_summary", summary_ref) in relations
    assert (summary_ref, "summarizes", note().target) in relations
    assert not db.execute("SELECT rowid FROM fts_l1 WHERE fts_l1 MATCH 'vocabulary'").fetchall()
    assert db.execute("SELECT rowid FROM fts_l3 WHERE fts_l3 MATCH 'vocabulary'").fetchall()


def test_missing_noted_never_uses_star_or_source_time(db):
    n = note()
    n.entry = {"pinned_at": 1700000000, "time": 1710000000}
    docs = list(notes.documents(db, n, classified(n.text)))
    assert docs[0][0]["event_ts"] == 0
    assert docs[0][0]["meta_json"]["date_unknown"] is True
    assert "date unknown" in docs[0][1][0]["text"]


def test_new_changed_removed_and_retained_coverage(db):
    n, _ = labelled_note()
    def unexpected(*args, **kwargs):
        pytest.fail("an unchanged labelled note never calls the model")
    args = SimpleNamespace(store=db, full=False)
    first = notes.ingest(args, {}, notes=[n], classifier=unexpected)
    assert first["labelled"] == 1 and first["l1_spans"] == 1
    second = notes.ingest(args, {}, notes=[n], classifier=unexpected)
    assert second["unchanged"] == 1 and second["changed"] == 0
    n.text = envelope("**Dan's words:**\nI changed my own complete saved words today.")
    third = notes.ingest(args, {}, notes=[n], classifier=unexpected)
    assert third["labelled"] == 1 and third["changed"] >= 1
    assert "I changed my own" in db.doc_text(n.key)
    args.full = True
    notes.ingest(args, {}, notes=[n], classifier=unexpected)
    notes.ingest(args, {}, notes=[], classifier=unexpected)
    assert not db.execute("SELECT key FROM docs").fetchall()


def test_labelled_ingest_skips_model_but_an_edit_calls_it(db):
    n = note(envelope("**Dan's words:**\nI keep all of my own words.\n\n**Topic summary:**\nAn agent summary."))
    def unexpected(*args, **kwargs):
        pytest.fail("an unchanged labelled note must not call the model")
    result = notes.ingest(SimpleNamespace(store=db), {}, notes=[n], classifier=unexpected)
    assert result["labelled"] == 1 and result["classified"] == 0
    n.text = n.text.replace("An agent summary", "A changed agent summary")
    called = []
    def classify(batch, **kwargs):
        called.extend(batch)
        return {b["id"]: classified(b["text"], [{"kind": "summary", "all": True}]) for b in batch}, {}
    notes.ingest(SimpleNamespace(store=db), {}, notes=[n], classifier=classify)
    assert len(called) == 1 and db.chunk_by_ref(n.key) is None


def test_changed_summary_never_verifies_against_removed_own_words(db):
    n = note()
    def own(batch, **kwargs):
        return {b["id"]: classified(b["text"]) for b in batch}, {}
    def summary(batch, **kwargs):
        return {b["id"]: classified(b["text"], [{"kind": "summary", "all": True}]) for b in batch}, {}
    args = SimpleNamespace(store=db)
    notes.ingest(args, {}, notes=[n], classifier=own)
    n.text = 'The writer quotes "These are my own four original words."'
    notes.ingest(args, {}, notes=[n], classifier=summary)
    assert db.chunk_by_ref(n.key) is None
    summary_hit = db.chunk_by_ref(refs.note_ref(ITEM, "summary"))
    assert summary_hit["meta"]["quotes"]["verified"] == 0
    assert not db.execute("SELECT * FROM edges WHERE rel='quotes'").fetchall()


def test_no_model_classified_or_verified_span_is_ever_promoted_to_l1(db):
    text = "An agent overview. My own words stay at level three until the writer labels them."
    partition = classified(text)
    assert partition["method"] == "model"
    assert partition["verification"]["version"] == note_verification.VERSION
    docs = list(notes.documents(db, note(text), partition))
    assert [d[0]["level"] for d in docs] == [3]
    assert docs[0][0]["kind"] == "note-summary" and docs[0][0]["author"] == "program-agent"
    for d, chunks, linked in docs:
        db.upsert_doc(d, chunks, linked)
    assert db.chunk_by_ref(refs.note_ref(ITEM, "dan")) is None
    assert db.execute("SELECT count(*) FROM docs WHERE level=1").fetchone()[0] == 0
    assert not db.execute("SELECT rowid FROM fts_l1 WHERE fts_l1 MATCH 'writer'").fetchall()
    assert db.execute("SELECT rowid FROM fts_l3 WHERE fts_l3 MATCH 'writer'").fetchall()


def test_labels_partition_admits_only_the_dan_spans_it_marks(db):
    own = "I keep all of my own words. Not one word is the agent's."
    text = envelope("**Opening overview:**\nAn agent overview.\n\n**Dan's words:**\n" + own +
                    "\n\n**Topic summary:**\nThe agent summary.")
    labelled = parts.labelled(text)
    index = next(number for number, span in enumerate(labelled)
                 if span["text"].startswith("I keep"))
    block = labelled[index]["text"]
    cut = block.index("Not one word")
    # A finer partition inside the writer's Dan block: only the Dan-marked piece is admitted to L1.
    spans = [dict(span) for span in labelled]
    spans[index:index + 1] = [{"kind": "dan", "text": block[:cut]},
                              {"kind": "summary", "text": block[cut:]}]
    docs = list(notes.documents(db, note(text),
                                {"method": "labels", "flagged": False, "spans": spans}))
    assert sorted(d[0]["level"] for d in docs) == [1, 3]
    own_text = " ".join(chunk["text"] for chunk in
                        next(d for d in docs if d[0]["level"] == 1)[1])
    assert "I keep all of my own words." in own_text and "Not one word" not in own_text
    assert "app-note-parts" not in own_text
    summary_text = " ".join(chunk["text"] for chunk in
                            next(d for d in docs if d[0]["level"] == 3)[1])
    assert "Not one word is the agent's." in summary_text
    assert "An agent overview." in summary_text and "The agent summary." in summary_text


def test_structured_mark_note_parts_feed_l1_only_from_confirmed_dan_parts(db):
    n = note("My own typed words.\n\nA writer summary.", parts=[
        {"seq": 0, "kind": "dan", "authorship_source": "human_typed",
         "text": "My own typed words.\n\n", "source_refs": []},
        {"seq": 1, "kind": "summary", "authorship_source": "writer_structured",
         "text": "A writer summary.", "source_refs": []}])
    def unexpected(*args, **kwargs):
        pytest.fail("structured mark_note_parts never need a model classification")
    result = notes.ingest(SimpleNamespace(store=db), {}, notes=[n], classifier=unexpected)
    assert result["l1_spans"] == 1 and result["after"]["l1_docs"] == 1
    own_text = db.doc_text(refs.note_ref(ITEM, "dan"))
    assert "My own typed words." in own_text and "A writer summary." not in own_text
    summary_text = db.doc_text(refs.note_ref(ITEM, "summary"))
    assert "A writer summary." in summary_text
    assert json.loads(db.execute("SELECT meta_json FROM docs WHERE key=?",
                                 (refs.note_ref(ITEM, "dan"),)).fetchone()[0])[
        "classification"] == "structured_parts"


def test_structured_parts_are_rejected_when_they_do_not_cover_the_note(db):
    n = note("My own typed words and more.", parts=[
        {"seq": 0, "kind": "dan", "authorship_source": "human_typed",
         "text": "My own typed words.", "source_refs": []}])
    called = []
    def classify(batch, **kwargs):
        called.extend(batch)
        return {n.source: classified(n.text)}, {}
    notes.ingest(SimpleNamespace(store=db), {}, notes=[n], classifier=classify)
    assert [row["id"] for row in called] == [n.source]
    assert db.chunk_by_ref(refs.note_ref(ITEM, "dan")) is None


def test_a_single_human_typed_part_holding_writer_scaffold_is_not_l1(db):
    text = envelope("**Topic summary:**\nGenerated prose, not Dan's words.")
    n = note(text, parts=[
        {"seq": 0, "kind": "dan", "authorship_source": "human_typed",
         "text": text, "source_refs": []}])
    assert notes._structured_partition(n) is None
    def unexpected(*args, **kwargs):
        pytest.fail("the unchanged writer labels already partition this note")
    result = notes.ingest(SimpleNamespace(store=db), {}, notes=[n], classifier=unexpected)
    assert result["labelled"] == 1 and result["after"]["l1_docs"] == 0
    assert db.chunk_by_ref(refs.note_ref(ITEM, "dan")) is None
    assert db.chunk_by_ref(refs.note_ref(ITEM, "summary")) is not None


def test_source_reader_reads_paged_room_notes_parts_views_and_program_sources():
    pages = [[
        {"id": 1, "subject": "session:" + SID, "subject_kind": "session", "subject_id": "",
         "text": "Session note.", "noted_at": 12.0},
        {"id": 2, "subject": "view:vw_00000001", "subject_kind": "view_saved",
         "subject_id": "vw_00000001", "text": "Saved note.", "noted_at": 13.0},
        {"id": 3, "subject": "view:vw_00000002", "subject_kind": "view_recent",
         "subject_id": "vw_00000002", "text": "Recent note.", "noted_at": None},
    ], [
        {"id": 4, "subject": "program:[ap:ABCD]", "subject_kind": "program", "subject_id": "",
         "text": "Program note.", "noted_at": 14.0},
        {"id": 5, "subject": "session:" + SID, "subject_kind": "session", "subject_id": "",
         "text": "   "},
        "not-a-row",
        {"id": 6, "subject": "view:vw_00000001", "subject_kind": "view_saved",
         "subject_id": "vw_00000001", "text": "Second saved note.", "noted_at": 15.0,
         "parts": [{"seq": 0, "kind": "dan", "authorship_source": "human_typed",
                    "text": "Second saved note.", "source_refs": []}]},
    ]]
    room = FakeRoom(pages=pages, views={"vw_00000001": "[ap:VIEW1]", "vw_00000002": "[ap:RCNT2]"})
    found = notes.read_sources(room=room)
    assert [n.source for n in found] == [
        "session:" + SID, "view:vw_00000001", "view:recent:vw_00000002",
        "program:ABCD", "view:vw_00000001"]
    assert [n.date for n in found] == [12000, 13000, 0, 14000, 15000]
    assert {n.path for n in found} == {"engine:mark_notes"}
    assert found[0].target == "session:" + SID and found[0].session == SID
    assert [n.root_handle for n in found] == [None, "[ap:VIEW1]", "[ap:RCNT2]", None, "[ap:VIEW1]"]
    assert all(n.target is None for n in found if n.source.startswith(("view:", "program:")))
    assert [len(n.parts or []) for n in found] == [0, 0, 0, 0, 1]
    # One view read per distinct view id, and every page was read in order.
    assert [call for call in room.calls if call[0] == "view"] == [
        ("view", "vw_00000001"), ("view", "vw_00000002")]
    assert [call for call in room.calls if call[0] == "notes"] == [("notes", None), ("notes", "1")]


@pytest.mark.parametrize(("page", "expected"), [
    ({"ok": False, "error": {"code": "mark_migration_pending", "message": "mark_migration_pending"}},
     "MarkMigrationPendingError"),
    ({"ok": False, "error": {"code": "operation_failed", "message": "The mark store is unreadable."}},
     "RuntimeError"),
])
def test_refused_mark_pages_fail_closed(page, expected):
    with pytest.raises(Exception) as raised:
        notes.read_sources(room=FakeRoom(refuse=page))
    assert type(raised.value).__name__ == expected
    if expected == "RuntimeError":
        assert "The mark store is unreadable." in str(raised.value)


def test_view_roots_resolve_through_room_program_and_stay_cached(db):
    n = notes.Note("view:vw_00000001", "View note.", {}, "engine:mark_notes", None,
                   root_handle="[ap:ABCD]")
    room = FakeRoom(programs={"[ap:ABCD]": {
        "ok": True, "data": {"root_uuid": "00000001-0000-4000-8000-000000000000"}}})
    notes.resolve_roots(db, [n], room=room, cfg={"engine_store_path": "/never/opened"})
    assert n.target == "wf:00000001-0000-4000-8000-000000000000"
    assert room.calls == [("program", "[ap:ABCD]")]
    notes.resolve_roots(db, [n], room=room, cfg={"engine_store_path": "/never/opened"})
    assert room.calls == [("program", "[ap:ABCD]")]


def test_view_root_refusals_are_loud_but_not_found_is_not(db):
    missing = notes.Note("view:vw_00000003", "View note.", {}, "engine:mark_notes", None,
                         root_handle="[ap:NONEEE]")
    room = FakeRoom(programs={"[ap:NONEEE]": {
        "ok": False, "error": {"code": "not_found", "message": "program not found"}}})
    notes.resolve_roots(db, [missing], room=room, cfg={})
    assert missing.target is None
    broken = notes.Note("view:vw_00000004", "View note.", {}, "engine:mark_notes", None,
                        root_handle="[ap:BROKEN]")
    room = FakeRoom(programs={"[ap:BROKEN]": {
        "ok": False, "error": {"code": "boom", "message": "the store is down"}}})
    with pytest.raises(RuntimeError, match=r"room_program_failed: \[ap:BROKEN\]"):
        notes.resolve_roots(db, [broken], room=room, cfg={})
    weird = notes.Note("view:vw_00000005", "View note.", {}, "engine:mark_notes", None,
                       root_handle="[ap:WEIRDX]")
    with pytest.raises(RuntimeError, match="non-dict"):
        notes.resolve_roots(db, [weird], room=FakeRoom(programs={"[ap:WEIRDX]": ["not-a-dict"]}),
                            cfg={})


def test_view_resolver_is_cache_only_and_session_target_stays_opaque(db):
    n = notes.Note("view:node:ap:ABCD", "View note.", {}, "view.json", None, root_handle="[ap:ABCD]")
    calls = []
    def resolver(handle):
        calls.append(handle)
        return {"id": "12345678-1234-1234-1234-123456789abc", "error": None}
    notes.resolve_roots(db, [n], resolver=resolver)
    assert n.target == "wf:12345678-1234-1234-1234-123456789abc"
    notes.resolve_roots(db, [n], resolver=resolver)
    assert calls == ["[ap:ABCD]"]


def test_identical_saved_and_recent_notes_remain_two_sources(db):
    saved = notes.Note("view:node:ap:ABCD", "I want both independent notes kept.",
                       {"noted": 12}, "view-saved.json", "wf:root")
    recent = replace(saved, source="view:recent:node:ap:ABCD", path="view-roots.json")
    def classify(batch, **kwargs):
        return {b["id"]: classified(b["text"]) for b in batch}, {}
    result = notes.ingest(SimpleNamespace(store=db), {}, notes=[saved, recent], classifier=classify)
    assert result["levels_changed"] == [3]
    docs = db.execute("SELECT key,meta_json FROM docs ORDER BY key").fetchall()
    assert len(docs) == 2 and saved.key != recent.key
    assert len(db.execute("SELECT * FROM edges WHERE rel='summarizes' AND dst='wf:root'").fetchall()) == 2
    metadata = [json.loads(d["meta_json"]) for d in docs]
    assert {m["store_path"] for m in metadata} == {"view-saved.json", "view-roots.json"}
    assert {m["root_key"] for m in metadata} == {"node:ap:ABCD"}
