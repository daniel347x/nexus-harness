"""Offline cadence, keyword freshness, legacy migration and contextual reuse checks."""
import json
import sqlite3

import numpy as np
import pytest

import oc_mem
from memory import codec, embed, search, store, vectors
from test_mem_embed import cfg, db, add, args, FakeClient


@pytest.fixture
def clock(monkeypatch):
    value = [1_800_000_000_000]
    monkeypatch.setattr(embed.time, "time", lambda: value[0] / 1000)
    return value


@pytest.fixture
def client(monkeypatch):
    value = FakeClient()
    monkeypatch.setattr(embed, "make_client", lambda *a: value)
    return value


def rewrite(db, word, *, level=3, key="nx:active", context="Opening context"):
    return add(db, key=key, level=level, kind="result", texts=[
        {"text": context, "class": "context"},
        {"text": "Unchanged exact source words.", "class": "program"},
        {"text": word, "class": "program"}])


def run(db, cfg, *, ingest=True):
    result = embed.embed_pending(args(db, ingest=ingest), cfg)
    if ingest:
        embed.observe_documents(db, args(db))
    return result


@pytest.mark.parametrize("level", [3, 4, 5, 6])
def test_new_document_is_immediate_then_busy_changes_wait_for_interval(db, cfg, clock, client, level):
    rewrite(db, "First version.", level=level)
    assert run(db, cfg)["chunks"] == 2
    for minute in (15, 30, 45):
        clock[0] += 15 * 60_000
        rewrite(db, f"Version at minute {minute}.", level=level)
        result = run(db, cfg)
        assert result["chunks"] == 0 and result["deferred_documents"] == 1
        assert result["deferred_chunks"] == 1
    clock[0] += 15 * 60_000
    rewrite(db, "Version at minute 60.", level=level)
    result = run(db, cfg)
    assert result["chunks"] == 1
    assert result["documents"][0]["decision"] == "interval elapsed"
    assert len(client.calls) == 4  # A probe and one request per paid run.


@pytest.mark.parametrize("level", [3, 4, 5, 6])
def test_settled_page_still_waits_for_interval(db, cfg, clock, client, level):
    rewrite(db, "First version.", level=level)
    run(db, cfg)
    clock[0] += 15 * 60_000
    rewrite(db, "Settled new vocabulary.", level=level)
    assert run(db, cfg)["deferred_documents"] == 1
    clock[0] += 15 * 60_000
    result = run(db, cfg)
    assert result["chunks"] == 0 and result["deferred_documents"] == 1
    assert result["documents"][0]["decision"] == "deferred until interval"
    clock[0] += 30 * 60_000
    result = run(db, cfg)
    assert result["chunks"] == 1
    assert result["documents"][0]["decision"] == "interval elapsed"
    assert run(db, cfg)["selected"] == 0


@pytest.mark.parametrize("level", [1, 2])
def test_priority_levels_stay_immediate(db, cfg, clock, client, level):
    rewrite(db, "First version.", level=level)
    assert run(db, cfg)["chunks"] == 2
    clock[0] += 1_000
    rewrite(db, "New words at once.", level=level)
    result = run(db, cfg)
    assert result["chunks"] == 2 and result["deferred_documents"] == 0
    assert result["documents"][0]["decision"] == "immediate level"


@pytest.mark.parametrize("level", [3, 4, 5, 6])
def test_keyword_changes_and_old_meaning_only_for_exact_unchanged_text(db, cfg, clock, client, monkeypatch, level):
    old = rewrite(db, "Obsolete vocabulary.", level=level)
    run(db, cfg)
    original = bytes(db.execute("SELECT v FROM vec WHERE chunk_id=?", (old[1]["chunk_id"],)).fetchone()[0])
    clock[0] += 15 * 60_000
    current = rewrite(db, "Instantly findable quasar.", level=level, context="Updated context")
    result = run(db, cfg)
    assert result["deferred_chunks"] == 1
    kept = db.execute("SELECT * FROM vec WHERE chunk_id=?", (current[1]["chunk_id"],)).fetchone()
    assert bytes(kept["v"]) == original
    assert not db.execute("SELECT 1 FROM vec WHERE chunk_id=?", (current[2]["chunk_id"],)).fetchone()
    assert not db.execute(f"SELECT 1 FROM fts_l{level} WHERE fts_l{level} MATCH 'Obsolete'").fetchone()
    answer = search.search(db, search.Query("quasar", levels=[level], no_vectors=True, history=True), cfg)
    hit = answer["levels"][str(level)][0]
    assert hit["level"] == level and hit["author"] == "program-agent" and hit["kind"] == "result"
    assert hit["event_ts"] == 1 and "quasar" in hit["text"]
    q = codec.decode(original, embed.DIMENSIONS).astype("<f2")[None]
    monkeypatch.setattr(embed, "query_vectors", lambda *a, **kw: {
        "vectors": q, "space": embed.SPACE, "mode": "contextual", "model": "fixture"})
    meaning = vectors.source(db, ["different vocabulary"], [level], cfg=cfg)["lists"][level][0]
    assert [cid for cid, score in meaning] == [current[1]["chunk_id"]]


def test_manual_embedding_calls_do_not_fake_a_settled_ingest(db, cfg, clock, client):
    rewrite(db, "First version.")
    run(db, cfg)
    clock[0] += 15 * 60_000
    rewrite(db, "Still changing.")
    for _ in range(3):
        assert run(db, cfg, ingest=False)["deferred_documents"] == 1
    assert len(client.calls) == 2


def test_interval_is_configurable_and_state_survives_reopen(db, cfg, clock, client):
    cfg["embed"]["reembed_interval_minutes"] = 30
    rewrite(db, "First version.")
    run(db, cfg)
    clock[0] += 29 * 60_000
    rewrite(db, "Busy version.")
    assert run(db, cfg)["deferred_documents"] == 1
    other = store.open_index(cfg=cfg)
    try:
        clock[0] += 60_000
        rewrite(other, "Another busy version.")
        assert run(other, cfg)["chunks"] == 1
    finally:
        other.close()


def test_partial_failure_retries_missing_vectors_without_losing_previous_meaning(db, cfg, clock, client, monkeypatch):
    rewrite(db, "First version.")
    run(db, cfg)
    clock[0] += 61 * 60_000
    rewrite(db, "Changed source after the interval.")
    class Fails(FakeClient):
        def embed(self, pages, **kwargs):
            if not pages[0][0].startswith("A synthetic"):
                raise embed.EmbeddingError("503", status=503)
            return super().embed(pages, **kwargs)
    monkeypatch.setattr(embed, "make_client", lambda *a: Fails())
    failed = run(db, cfg)
    assert failed["exit_code"] == 1 and failed["remaining_selected"] == 1
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 1
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    resumed = run(db, cfg, ingest=False)
    assert resumed["chunks"] == 1 and resumed["documents"][0]["decision"] == "resume current page"


@pytest.mark.parametrize("level", [3, 4, 5, 6])
def test_failed_first_refresh_resumes_same_page_but_newer_page_waits(db, cfg, clock, client, monkeypatch, level):
    class Fails(FakeClient):
        def embed(self, pages, **kwargs):
            if not pages[0][0].startswith("A synthetic"):
                raise embed.EmbeddingError("503", status=503)
            return super().embed(pages, **kwargs)
    rewrite(db, "First version.", level=level)
    monkeypatch.setattr(embed, "make_client", lambda *a: Fails())
    assert run(db, cfg)["exit_code"] == 1
    clock[0] += 15 * 60_000
    retry = run(db, cfg)
    assert retry["documents"][0]["decision"] == "resume current page"
    rewrite(db, "A different page after the failed first attempt.", level=level)
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    deferred = run(db, cfg)
    assert deferred["chunks"] == 0 and deferred["deferred_documents"] == 1
    clock[0] += 45 * 60_000
    assert run(db, cfg)["chunks"] == 2


def test_document_intervals_are_independent_and_settling_never_resets_them(db, cfg, clock, client):
    rewrite(db, "First A.", key="nx:a")
    run(db, cfg)
    clock[0] += 15 * 60_000
    rewrite(db, "First B.", key="nx:b")
    rewrite(db, "Changed A.", key="nx:a")
    result = run(db, cfg)
    assert result["chunks"] == 2 and result["deferred_documents"] == 1
    clock[0] += 15 * 60_000
    rewrite(db, "Changed B.", key="nx:b")
    assert run(db, cfg)["chunks"] == 0
    clock[0] += 30 * 60_000
    result = run(db, cfg)
    assert result["chunks"] == 1 and result["deferred_documents"] == 1
    assert next(p for p in result["documents"] if p["key"] == "nx:a")["decision"] == "interval elapsed"
    clock[0] += 15 * 60_000
    result = run(db, cfg)
    assert result["chunks"] == 1 and result["deferred_documents"] == 0


def test_only_page_cuts_with_changed_targets_are_sent(db, cfg, clock, client):
    texts = [{"text": "Opening context", "class": "context"}] + [
        {"text": str(i) * 800, "class": "program"} for i in range(12)]
    rows = add(db, key="nx:large", level=3, texts=texts)
    settings = {"max_page_tokens": 1200}
    complete = list(embed.document_pages(db, rows[0]["doc_id"],
        {r["chunk_id"] for r in rows if r["retrievable"]}, settings, "contextual"))
    changed = list(embed.document_pages(db, rows[0]["doc_id"],
        {rows[-1]["chunk_id"]}, settings, "contextual"))
    assert len(complete) > len(changed) == 1
    assert changed[0].texts[0] == "Opening context"
    assert rows[-1]["text"] in changed[0].texts
    assert sum(p.tokens for p in changed) < sum(p.tokens for p in complete) / 2


def test_legacy_schema_upgrade_and_legacy_vector_reuse(tmp_path, cfg, clock, client):
    path = tmp_path / "legacy.sqlite3"
    old = sqlite3.connect(path)
    old.executescript(store.SCHEMA.replace("v BLOB NOT NULL,\n  page_sha TEXT", "v BLOB NOT NULL"))
    for level in range(1, 7):
        old.execute(f"CREATE VIRTUAL TABLE fts_l{level} USING fts5(text,heading,title)")
    old.execute("INSERT INTO index_manifest(id,schema_version,vector_encoding,vec_generation,"
                "embed_mode,updated_ts) VALUES(1,3,'f16',0,'not built yet',0)")
    old.execute("PRAGMA user_version=3")
    old.commit()
    old.close()
    migrated = store.open_index(path)
    try:
        rows = rewrite(migrated, "Legacy source.")
        vec = np.ones(embed.DIMENSIONS, dtype="<f2").tobytes()
        for row in rows[1:]:
            migrated.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)",
                (row["chunk_id"], embed.SPACE, embed.MODEL, vec))
        migrated.commit()
        clock[0] += 15 * 60_000
        rewrite(migrated, "Changed legacy source.")
        result = run(migrated, cfg)
        assert result["deferred_documents"] == 1
        assert migrated.execute("SELECT count(*) FROM vec").fetchone()[0] == 1
    finally:
        migrated.close()


def test_duplicate_text_and_class_changes_never_reuse_another_class_vector(db, cfg, clock, client):
    texts = [{"text": "Identical words", "class": "program"}] * 2
    add(db, key="nx:duplicates", level=3, texts=texts)
    run(db, cfg)
    add(db, key="nx:duplicates", level=3, texts=[
        {"text": "Identical words", "class": "program"},
        {"text": "Identical words", "class": "relayed"}])
    assert [r[0] for r in db.execute("SELECT c.class FROM vec JOIN chunks c USING(chunk_id)")] == ["program"]


def test_ingest_advances_covered_observations_even_with_embedding_disabled(db, cfg, clock, client, monkeypatch):
    from memory import l1_history
    monkeypatch.setattr(l1_history, "ingest", lambda a, c: {})
    original_lazy = oc_mem.lazy
    version = ["First version."]
    def l3_ingest(a, c):
        rewrite(a.store, version[0])
        return {"documents": 1}
    def lazy(module, name):
        if module == "l3_nexus":
            return l3_ingest
        if module in ("app_notes", "l3_history"):
            return lambda *a: {}
        return original_lazy(module, name)
    monkeypatch.setattr(oc_mem, "lazy", lazy)
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    assert oc_mem.main(["ingest", "--levels", "3"]) == 0
    clock[0] += 15 * 60_000
    version[0] = "Words from the changed source."
    assert oc_mem.main(["ingest", "--levels", "3", "--no-embed"]) == 0
    assert db.execute("SELECT observed_sha FROM embedding_docs").fetchone()[0] == (
        db.execute("SELECT page_sha FROM docs").fetchone()[0])
    clock[0] += 15 * 60_000
    assert oc_mem.main(["ingest", "--levels", "3"]) == 0
    receipt = json.loads(store.get_manifest(db)["last_ingest_json"])
    assert receipt["embed"]["chunks"] == 0
    assert receipt["embed"]["documents"][0]["decision"] == "deferred until interval"
    clock[0] += 30 * 60_000
    assert oc_mem.main(["ingest", "--levels", "3"]) == 0
    assert json.loads(store.get_manifest(db)["last_ingest_json"])["embed"]["chunks"] == 1
