from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import app_notes as notes, note_parts as parts, note_verification, quote, refs, store

ITEM = "item:claude:cc-12345678-1234-1234-1234-123456789abc@msg_source"


def envelope(body):
    return "<!-- app-note-parts:v1 sha256=" + hashlib.sha256(body.encode()).hexdigest() + " -->\n" + body


def note(text="These are my own four original words.", **kwargs):
    return notes.Note(ITEM, text, {"noted": 1796220000, "pinned_at": 1700000000}, "index.json",
                      "h:claude:cc-12345678-1234-1234-1234-123456789abc#msg_source", **kwargs)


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


def test_frontier_adapter_reuses_the_existing_sealed_writer_at_opus_high(monkeypatch):
    import sys
    calls = []
    monkeypatch.setitem(sys.modules, "note_writer", SimpleNamespace(
        write=lambda *args, **kwargs: calls.append((args, kwargs)) or {"text": "result"}))
    assert parts.sealed_call("classify", "saved note") == {"text": "result"}
    assert calls == [(("classify", "saved note", "claude-opus-5-5", "high"), {})]


def test_route_failure_never_prints_diagnostics_or_admits_dan():
    def unavailable(*args, **kwargs):
        raise RuntimeError("private native diagnostic")
    result, receipt = parts.classify([{"id": "a", "text": "The complete original note."}], call=unavailable)
    assert receipt["calls"] == 2 and result["a"]["flagged"]
    assert result["a"]["failure"] == "RuntimeError"
    assert "private native diagnostic" not in json.dumps([result, receipt])
    assert all(s["kind"] == "summary" for s in result["a"]["spans"])


def test_mixed_admission_classes_quotation_and_note_edges(db):
    text = ("An agent overview.\n\n**My words:**\n"
            "I want the whole memory to keep my notes.\n\n"
            "> This was pasted from a different agent.\n\n"
            "**Topic:**\nThe agent's separate summary vocabulary.")
    own = text.index("I want")
    end = text.index("**Topic:**")
    p = classified(text, [{"kind": "overview", "text": text[:own]},
                          {"kind": "dan", "text": text[own:end]},
                          {"kind": "summary", "text": text[end:]}])
    for d, chunks, linked in notes.documents(db, note(text), p):
        db.upsert_doc(d, chunks, linked)
    own_ref, summary_ref = refs.note_ref(ITEM, "dan"), refs.note_ref(ITEM, "summary")
    assert db.chunk_by_ref(own_ref)["kind"] == "note"
    assert db.chunk_by_ref(summary_ref)["kind"] == "note-summary"
    assert quote.find(db, "the whole memory to keep my notes", source_ref=own_ref).found
    assert not quote.find(db, "This was pasted from a different agent", source_ref=own_ref,
                          classes=("said",)).found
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
    n = note()
    called = []
    def classify(batch, **kwargs):
        called.extend(batch)
        return {b["id"]: classified(b["text"]) for b in batch}, {"calls": 1}
    args = SimpleNamespace(store=db, full=False)
    first = notes.ingest(args, {}, notes=[n], classifier=classify)
    assert first["classified"] == 1 and first["l1_spans"] == 1
    second = notes.ingest(args, {}, notes=[n], classifier=classify)
    assert len(called) == 1 and second["unchanged"] == 1 and second["changed"] == 0
    n.text = "I changed the complete saved note today."
    third = notes.ingest(args, {}, notes=[n], classifier=classify)
    assert len(called) == 2 and third["classified"] == 1
    assert "changed" in db.doc_text(n.key)
    args.full = True
    notes.ingest(args, {}, notes=[n], classifier=classify)
    assert len(called) == 2  # Full rebuild reuses the verified content partition.
    notes.ingest(args, {}, notes=[], classifier=classify)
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


def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): every App note source is read only from the marks.
    Fixture admission records migrated_at through the engine's own test hook; production still admits only
    the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def mark_snapshot():
    """The exact mark rows a read-only App-note read must leave untouched."""
    import sqlite3
    from engine.store import default_path
    with sqlite3.connect(default_path()) as db:
        db.row_factory = sqlite3.Row
        return {table: [dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('mark_marks', 'mark_tag_defs', 'mark_notes', 'mark_note_parts',
                              'mark_views', 'mark_history')}


def test_source_reader_all_four_stores_and_keeps_independent_view_copies():
    from engine.mark import MarkStore
    from engine.store import Store
    seed_mark_store()
    sid = "cc-12345678-1234-1234-1234-123456789abc"
    with Store.open() as engine:
        MarkStore(engine, clock=lambda: 12).put_note(          # one retained turn note, noted at 12 s
            "turn", f"{sid}@msg_source", text="My retained note.")
        marks = MarkStore(engine, clock=lambda: 0)
        marks.put_note("session", sid, text="Session note.")
        spec = {"kind": "node", "ref": "[ap:ABCD]"}
        saved = marks.save_view(root_kind="node", root_ref="[ap:ABCD]", render_spec=spec)
        marks.put_note("view_saved", saved.view_id, text="Saved note.")
        recent = marks.open_view(root_kind="node", root_ref="[ap:ABCD]", render_spec=spec)
        marks.put_note("view_recent", recent.view_id, text="Recent note.")
    before = mark_snapshot()
    found = notes.read_sources()
    assert len(found) == 4 and len({n.key for n in found}) == 4
    assert found[0].target.endswith("#msg_source")
    assert {n.date for n in found} == {0, 12000}
    assert {n.path for n in found} == {"engine:mark_notes"}
    assert {n.root_handle for n in found if n.root_handle} == {"[ap:ABCD]"}
    assert mark_snapshot() == before


def test_view_resolver_is_cache_only_and_session_target_stays_opaque(db):
    n = notes.Note("view:node:ap:ABCD", "View note.", {}, "view.json", None, root_handle="[ap:ABCD]")
    calls = []
    async def resolver(handle):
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
    assert result["levels_changed"] == [1]
    docs = db.execute("SELECT key,meta_json FROM docs ORDER BY key").fetchall()
    assert len(docs) == 2 and saved.key != recent.key
    assert len(db.execute("SELECT * FROM edges WHERE rel='annotates' AND dst='wf:root'").fetchall()) == 2
    metadata = [json.loads(d["meta_json"]) for d in docs]
    assert {m["store_path"] for m in metadata} == {"view-saved.json", "view-roots.json"}
    assert {m["root_key"] for m in metadata} == {"node:ap:ABCD"}


def test_cli_registers_notes_inside_ingest_lock(db, tmp_path, monkeypatch):
    import oc_mem
    calls = []
    from memory import l1_history
    monkeypatch.setattr(l1_history, "ingest", lambda *a: {"kept": 0})
    monkeypatch.setattr(oc_mem, "lazy", lambda module, name: (
        lambda args, cfg: calls.append(module) or {"notes": 0}) if module == "app_notes" else None)
    args = SimpleNamespace(store=db, levels=[1], l6_dock=[], no_embed=True)
    assert oc_mem.cmd_ingest(args, {"state_dir": str(tmp_path / "state")}) == 0
    assert calls == ["app_notes"]
    receipt = json.loads((tmp_path / "state" / "ingest.log").read_text().splitlines()[0])
    assert receipt["app_notes"] == {"notes": 0}


@pytest.mark.parametrize(("note_levels", "companions"), [([1, 3], False), ([1], True)])
def test_explicit_one_level_ingest_embeds_both_changed_note_levels(db, tmp_path, monkeypatch, note_levels, companions):
    import oc_mem
    from memory import l1_history
    calls = []
    monkeypatch.setattr(l1_history, "ingest", lambda *a: {"kept": 0, "companions_changed": int(companions)})
    def lazy(module, name):
        if module == "app_notes":
            return lambda *a: {"notes": 1, "levels_changed": note_levels}
        if module == "embed":
            return lambda args, cfg: calls.append(args.levels) or {"tokens": 0, "dollars": 0}
    monkeypatch.setattr(oc_mem, "lazy", lazy)
    args = SimpleNamespace(store=db, levels=[1], l6_dock=[], no_embed=False)
    assert oc_mem.cmd_ingest(args, {"state_dir": str(tmp_path / "state")}) == 0
    assert calls == [[1, 3]]
