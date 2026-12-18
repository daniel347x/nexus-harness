"""Offline checks for Perplexity embedding and the meaning search adapter."""
from contextlib import contextmanager
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from urllib.error import HTTPError

import numpy as np
import pytest

import oc_mem
from memory import embed, search, store, vectors

SENTINEL = "sk-or-SENTINEL-never-print-this-test-credential"


@pytest.fixture
def cfg(tmp_path):
    return {"cache_dir": str(tmp_path / "cache"), "state_dir": str(tmp_path / "state"),
            "index_path": str(tmp_path / "index.sqlite3"),
            "embed": {"model": embed.MODEL, "space": embed.SPACE, "dimensions": embed.DIMENSIONS,
                      "provider": "openrouter", "context_rows": True,
                      "concurrency": 4, "max_request_tokens": 60000, "max_request_pages": 200,
                      "max_page_tokens": 24000}}


@pytest.fixture
def db(cfg):
    index = store.open_index(cfg=cfg)
    yield index
    index.close()


def add(db, key="h:test#one", *, level=1, kind="turn", ts=1, texts=None):
    db.upsert_doc({"key": key, "level": level, "author": "dan" if level == 1 else "program-agent",
                  "kind": kind, "event_ts": ts, "session": "Manager-Session-351"},
                 texts or [{"text": "Opening context", "class": "context", "retrievable": 0},
                           {"text": "No shadow. Just bring it live.", "class": "said"},
                           {"text": "Another paragraph of his own words.", "class": "said"}])
    db.commit()
    return [dict(r) for r in db.execute("SELECT c.* FROM chunks c JOIN docs d USING(doc_id)"
                                       " WHERE d.key=? ORDER BY seq", (key,))]


def args(db, **extra):
    return SimpleNamespace(store=db, levels=None, kinds=None, provider=None,
                           limit=None, json=False, **extra)


def deterministic(text):
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "little")
    return np.random.default_rng(seed).normal(size=embed.DIMENSIONS + 6).tolist()


class FakeClient:
    model, binding = embed.MODEL, "OpenCode active credential · test account"
    space = embed.HOSTED

    def __init__(self):
        self.calls = []

    def embed(self, pages, *, input_type="document", mode="contextual"):
        self.calls.append((pages, mode, input_type))
        return embed.parse_vectors({"data": [{"embedding": deterministic(t)}
            for p in pages for t in p]}, [len(p) for p in pages]), {
                "tokens": sum(embed.estimated_tokens(t) for p in pages for t in p),
                "dollars": 0.0001, "tokens_estimated": True, "dollars_estimated": False}

    def close(self):
        pass


def test_numpy_is_available_under_project_runner():
    assert np.__version__ and np.ones(2).sum() == 2


def test_parse_both_answer_shapes_and_count_mismatch():
    vectors = [deterministic(str(i)) for i in range(4)]
    flat = embed.parse_vectors({"data": [{"embedding": v, "index": i}
                                         for i, v in enumerate(vectors)]}, [2, 2])
    shaped = embed.parse_vectors({"data": [
        {"document_index": i // 2, "chunk_index": i % 2, "embedding": vectors[i]}
        for i in (3, 1, 2, 0)]}, [2, 2])
    assert np.array_equal(flat, shaped) and flat.dtype == np.dtype("<f2")
    # OpenRouter's live route supplies document_index and a global index, but no
    # chunk_index: §2.7's "otherwise" branch is still the flat sent order.
    document_only = embed.parse_vectors({"data": [
        {"document_index": i // 2, "index": i, "embedding": vector}
        for i, vector in enumerate(vectors)]}, [2, 2])
    assert np.array_equal(flat, document_only)
    assert flat.shape == (4, 2048)
    assert np.allclose(np.linalg.norm(flat.astype(np.float32), axis=1), 1, atol=0.001)
    with pytest.raises(embed.EmbeddingError, match="count mismatch"):
        embed.parse_vectors({"data": []}, [2])
    with pytest.raises(embed.EmbeddingError, match="indices"):
        embed.parse_vectors({"data": [{"document_index": 0, "chunk_index": 0, "embedding": vectors[0]}] * 2}, [2])


def test_batching_page_cut_repeats_context_and_limits(db):
    chunks = [{"text": "The opening context line", "class": "context", "retrievable": 0}]
    chunks += [{"text": chr(65 + i % 26) * 1100, "class": "said"} for i in range(170)]
    rows = add(db, texts=chunks)
    documents = {rows[0]["doc_id"]: {r["chunk_id"] for r in rows if r["retrievable"]}}
    pages = list(embed.document_pages(db, rows[0]["doc_id"], documents[rows[0]["doc_id"]], {}, "contextual"))
    assert len(pages) == 3
    assert all(p.texts[0] == chunks[0]["text"] and p.tokens <= 24000 for p in pages)
    assert [t.chunk_id for p in pages for t in p.targets if t] == [
        r["chunk_id"] for r in rows if r["retrievable"]]
    packed = list(embed.batches(db, documents, {}, "contextual"))
    assert all(sum(p.tokens for p in b) <= 60000 and len(b) <= 200 for b in packed)
    for i in range(205):
        add(db, key=f"h:small#{i}")
    packed = list(embed.batches(db, embed.pending_documents(db, args(db)), {}, "contextual"))
    assert len(packed) >= 2 and all(len(b) <= 200 for b in packed)


def test_fenced_block_cut_only_on_wire_and_aggregated(db, cfg, monkeypatch):
    text = "```python\n" + "code\n" * 2000 + "```"
    rows = add(db, texts=[{"text": "Opening", "class": "context"}, {"text": text, "class": "said"}])
    client = FakeClient()
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    record = embed.embed_pending(args(db), cfg)
    assert record["chunks"] == 1
    sent = client.calls[1][0][0]
    assert all(len(t) <= 4000 for t in sent) and "".join(sent[1:]) == text
    assert db.execute("SELECT text FROM chunks WHERE chunk_id=?", (rows[1]["chunk_id"],)).fetchone()[0] == text
    assert len(db.execute("SELECT v FROM vec").fetchone()[0]) == 1024


def test_probe_switches_to_flat(db):
    class Flat(FakeClient):
        def embed(self, pages, **kwargs):
            if kwargs["mode"] == "contextual":
                raise embed.EmbeddingError("400", status=400, input_rejected=True)
            return super().embed(pages, **kwargs)
    result = embed.probe_client(db, Flat())
    assert result["mode"] == store.get_manifest(db)["embed_mode"] == "flat"
    assert result["dimensions"] == 2048 and "400" in result["reason"]
    rows = add(db)
    pages = list(embed.document_pages(db, rows[0]["doc_id"], {rows[1]["chunk_id"]}, {}, "flat"))
    assert pages[0].texts[0].startswith("Opening context\nOpening context\n")
    assert pages[0].texts[1].startswith("Opening context\nNo shadow. Just bring it live.\n")


@pytest.mark.parametrize("context_rows", [True, False])
def test_context_sent_not_stored_and_resumable(db, cfg, monkeypatch, context_rows):
    rows = add(db)
    # L5-style non-load-bearing note is sent too, but never stored.
    db.execute("UPDATE chunks SET retrievable=0 WHERE chunk_id=?", (rows[-1]["chunk_id"],))
    client = FakeClient()
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    cfg["embed"]["context_rows"] = context_rows
    result = embed.embed_pending(args(db), cfg)
    assert result["chunks"] == 1 and result["remaining_selected"] == 0
    assert ("Opening context" in client.calls[1][0][0]) == context_rows
    assert [r[0] for r in db.execute("SELECT chunk_id FROM vec")] == [rows[1]["chunk_id"]]
    assert int(store.get_manifest(db)["vec_generation"]) == 1
    assert json.loads(store.get_manifest(db)["last_embed_json"])["chunks"] == 1
    again = embed.embed_pending(args(db), cfg)
    assert again["chunks"] == 0 and again["selected"] == 0 and len(client.calls) == 2


def test_levels_kinds_limit_newest_first(db, cfg, monkeypatch):
    add(db, key="h:old#one", ts=1)
    newest = add(db, key="h:new#one", ts=10)
    add(db, key="wf:result", level=3, kind="result", ts=100)
    add(db, key="wf:card", level=3, kind="card", ts=101)
    client = FakeClient()
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    selected = args(db)
    selected.levels, selected.kinds, selected.limit = [1], ["turn"], 1
    result = embed.embed_pending(selected, cfg)
    assert result["selected"] == result["chunks"] == 1
    assert db.execute("SELECT chunk_id FROM vec").fetchone()[0] == newest[1]["chunk_id"]
    selected.levels, selected.kinds, selected.limit = [3], ["card"], None
    assert embed.embed_pending(selected, cfg)["chunks"] == 2
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 3


def http_client(opener):
    return embed.HostedClient({}, key_getter=lambda integration: (
        SENTINEL, {"binding": "OpenCode active credential · fixture"}), opener=opener)


def test_hosted_request_key_and_usage():
    captured = []
    @contextmanager
    def opener(req):
        captured.append(json.loads(req.data))
        assert req.get_header("Authorization") == "Bearer " + SENTINEL
        yield io.BytesIO(json.dumps({"data": [{"embedding": deterministic("a")}],
                                    "usage": {"prompt_tokens": 37, "cost": 0.0012}}).encode())
    matrix, usage = http_client(opener).embed([["a"]])
    assert captured[0]["input"] == [["a"]] and captured[0]["dimensions"] == 2048
    assert matrix.shape == (1, 2048) and usage["tokens"] == 37 and usage["dollars"] == 0.0012
    assert not usage["tokens_estimated"] and not usage["dollars_estimated"]


def test_http_429_fails_once_and_leaves_the_request_pending(db, cfg, monkeypatch, capsys):
    add(db)
    attempts = []
    def fail(req):
        attempts.append(req)
        raise HTTPError(embed.URL, 429, SENTINEL, {}, io.BytesIO(SENTINEL.encode()))
    client = http_client(fail)
    with pytest.raises(embed.EmbeddingError) as caught:
        client.embed([["a"]])
    assert str(caught.value) == "429" and SENTINEL not in str(caught.value)
    assert len(attempts) == 1  # no sleep-retry loop: the scheduled ingest tick retries
    # Let the synthetic probe through, then fail the single real request.
    fake = FakeClient()
    call_original = client.embed
    class ProbeThenFail(FakeClient):
        def embed(self, pages, **kwargs):
            return fake.embed(pages, **kwargs) if pages[0][0].startswith("A synthetic") else call_original(pages, **kwargs)
    monkeypatch.setattr(embed, "make_client", lambda *a: ProbeThenFail())
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    assert oc_mem.main(["embed"]) == 1
    output = capsys.readouterr()
    log = (Path(cfg["state_dir"]) / "ingest.log").read_text()
    assert SENTINEL not in output.out + output.err + log + str(caught.value)
    result = json.loads(store.get_manifest(db)["last_embed_json"])
    assert result["failed_requests"] == 1 and result["remaining_selected"] == 2
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 0
    assert SENTINEL not in json.dumps(result) + str(list(db.execute("SELECT * FROM index_manifest")))


@pytest.mark.parametrize("status", [400, 500, 503])
def test_http_errors_are_sanitized_and_input_400_detected(status):
    attempts = []
    def fail(req):
        attempts.append(req)
        raise HTTPError(embed.URL, status, SENTINEL, {}, io.BytesIO(
            json.dumps({"error": {"code": "invalid_input", "param": "input", "message": SENTINEL}}).encode()))
    with pytest.raises(embed.EmbeddingError) as caught:
        http_client(fail).embed([["a"]])
    assert str(caught.value) == str(status)
    assert caught.value.input_rejected == (status == 400)
    assert len(attempts) == 1


def test_token_limit_error_is_classified_without_exposing_provider_body():
    def fail(req):
        raise HTTPError(embed.URL, 400, SENTINEL, {}, io.BytesIO(
            json.dumps({"error": {"code": "context_length_exceeded", "message": SENTINEL}}).encode()))
    with pytest.raises(embed.EmbeddingError) as caught:
        http_client(fail).embed([["a"]])
    assert caught.value.request_too_large and not caught.value.input_rejected
    assert str(caught.value) == "400" and SENTINEL not in str(caught.value)
    # Prose alone without a structured error.code/param never sets input_rejected or request_too_large.
    def prose_only(req):
        raise HTTPError(embed.URL, 400, SENTINEL, {}, io.BytesIO(
            json.dumps({"error": {"message": "maximum input token count exceeded"}}).encode()))
    with pytest.raises(embed.EmbeddingError) as plain:
        http_client(prose_only).embed([["a"]])
    assert not plain.value.request_too_large and not plain.value.input_rejected


def test_perplexity_openrouter_document_limit_body_is_split_without_exposing_it():
    # Captured from the live route on 2026-12-18. OpenRouter truncates the nested
    # provider JSON, so decoding a second error envelope cannot classify it.
    body = (
        '{"error":{"message":"HTTP 400: failed to get embeddings: POST /v1/embeddings: '
        '400 Bad Request: {\\"error\\":{\\"message\\":\\"Document 0 has too many tokens: '
        'got 45300, maximum is 32768.\\",\\"type\\":\\"invalid_request\\",'
        '\\"code\\":\\"400\\",\\"model\\":\\"pplx-…","code":400}}'
    ).encode()
    def fail(req):
        raise HTTPError(embed.URL, 400, SENTINEL, {}, io.BytesIO(body))
    with pytest.raises(embed.EmbeddingError) as caught:
        http_client(fail).embed([["a"]])
    assert caught.value.request_too_large
    assert not caught.value.input_rejected
    assert str(caught.value) == "400"


def test_token_limit_repacking_keeps_context_order_targets_and_usage(db, cfg, monkeypatch):
    first = add(db, key="h:first")
    second = add(db, key="h:second", ts=2)
    class Limited(FakeClient):
        def embed(self, pages, **kwargs):
            if pages[0][0].startswith("A synthetic"):
                return super().embed(pages, **kwargs)
            if len(pages) > 1 or any(len(p) > 2 for p in pages):
                raise embed.EmbeddingError("400", status=400, request_too_large=True)
            return super().embed(pages, **kwargs)
    client = Limited()
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    result = embed.embed_pending(args(db), cfg)
    assert result["exit_code"] == 0 and result["failed_requests"] == 0
    assert result["chunks"] == 4 and result["remaining_selected"] == 0
    assert result["split_requests"] == 3
    assert all(page[0] == "Opening context" for call in client.calls[1:] for page in call[0])
    sent = [text for call in client.calls[1:] for page in call[0] for text in page
            if text != "Opening context"]
    assert sent == [r["text"] for rows in (second, first) for r in rows if r["retrievable"]]
    assert result["tokens"] == sum(embed.estimated_tokens(t)
        for call in client.calls for page in call[0] for t in page)
    assert result["dollars"] == pytest.approx(len(client.calls) * 0.0001)


def test_unsplittable_token_limit_stays_pending(db, cfg, monkeypatch):
    add(db, texts=[{"text": "One source item", "class": "said"}])
    class Limited(FakeClient):
        def embed(self, pages, **kwargs):
            if pages[0][0].startswith("A synthetic"):
                return super().embed(pages, **kwargs)
            raise embed.EmbeddingError("400", status=400, request_too_large=True)
    monkeypatch.setattr(embed, "make_client", lambda *a: Limited())
    result = embed.embed_pending(args(db), cfg)
    assert result["exit_code"] == 1 and result["remaining_selected"] == 1
    assert result["failed_requests"] == 1


def test_arbitrary_exception_and_missing_credential_are_sanitized():
    def fail(*a, **k):
        raise RuntimeError(SENTINEL)
    with pytest.raises(embed.EmbeddingError) as caught:
        http_client(fail).embed([["a"]])
    assert str(caught.value) == "RuntimeError"
    with pytest.raises(embed.EmbeddingError) as caught:
        embed.HostedClient({}, key_getter=fail)
    assert str(caught.value) == "OpenRouter credential unavailable: RuntimeError"


def test_cost_estimate_is_labelled():
    usage = embed.usage_counts({}, ["a" * 360])
    assert usage["tokens"] == 100 and usage["dollars"] == pytest.approx(0.000012)
    assert usage["tokens_estimated"] and usage["dollars_estimated"]


def put(db, cid, axis=0, model=embed.MODEL):
    vector = np.zeros(embed.DIMENSIONS, dtype="<f2")
    vector[axis] = 1
    db.execute("INSERT OR REPLACE INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)",
               (cid, embed.SPACE, model, vector.tobytes()))
    store.bump_vec_generation(db)
    db.commit()
    return vector


def test_source_shape_rebuild_and_meaning_header(db, cfg, monkeypatch):
    rows = add(db)
    query_vector = put(db, rows[1]["chunk_id"])
    put(db, rows[2]["chunk_id"], axis=1)
    monkeypatch.setattr(embed, "query_vectors", lambda texts, **kw: {
        "vectors": np.stack([query_vector for _ in texts]), "model": "fixture · contextual",
        "space": embed.SPACE, "mode": "contextual", "reason": None})
    first = vectors.source(db, ["other wording", "a second phrasing"], [1, 2], cfg=cfg)
    assert set(first["lists"]) == {1} and len(first["lists"][1]) == 2
    assert first["lists"][1][0][0] == (rows[1]["chunk_id"], 1)
    matrix, ids = vectors.level_matrix(db, 1, cfg)
    assert isinstance(matrix, np.memmap) and isinstance(ids, np.memmap)
    metadata_path = vectors.cache_paths(cfg, 1)[2]
    generation = json.loads(metadata_path.read_text())["generation"]
    put(db, rows[2]["chunk_id"], axis=0)
    second = vectors.source(db, ["other wording"], [1], cfg=cfg)
    assert len(second["lists"][1][0]) == 2
    assert json.loads(metadata_path.read_text())["generation"] != generation
    answer = search.search(db, search.Query("completely unrelated vocabulary", levels=[1]), cfg)
    assert answer["levels"]["1"] and answer["levels"]["1"][0]["ranks"]["meaning"] == 1
    assert "meaning ✓ fixture · contextual" in search.render_text(answer)


def test_up_to_200_per_phrasing(db, cfg, monkeypatch):
    rows = add(db, texts=[{"text": f"Paragraph number {i}", "class": "said"} for i in range(230)])
    for row in rows:
        put(db, row["chunk_id"])
    monkeypatch.setattr(embed, "query_vectors", lambda texts, **kw: {
        "vectors": np.ones((len(texts), embed.DIMENSIONS), dtype="<f2"),
        "space": embed.SPACE, "model": "fixture", "mode": "flat"})
    result = vectors.source(db, ["one", "two"], [1], cfg=cfg)
    assert [len(ranked) for ranked in result["lists"][1]] == [200, 200]


def test_bad_cache_rebuild_and_bad_stored_vector_fail_open(db, cfg, monkeypatch):
    rows = add(db)
    q = put(db, rows[1]["chunk_id"])
    monkeypatch.setattr(embed, "query_vectors", lambda *a, **kw: {
        "vectors": q[None], "space": embed.SPACE, "model": "fixture", "mode": "contextual"})
    assert vectors.source(db, ["shadow"], [1], cfg=cfg)["lists"]
    vectors.cache_paths(cfg, 1)[0].write_bytes(b"broken")
    assert vectors.source(db, ["shadow"], [1], cfg=cfg)["lists"]
    db.execute("UPDATE vec SET v=?", (b"broken",))
    store.update_manifest(db, vec_generation=10)
    db.commit()
    result = vectors.source(db, ["shadow"], [1], cfg=cfg)
    assert not result["lists"] and "meaning vectors unavailable" in result["reason"]
    answer = search.search(db, search.Query("shadow", levels=[1]), cfg)
    assert answer["levels"]["1"] and "keyword only" in search.render_text(answer)


def test_missing_numpy_and_empty_vectors_never_call_provider(db, cfg, monkeypatch):
    add(db)
    def never(*a, **k):
        raise AssertionError("the provider must not be called")
    monkeypatch.setattr(embed, "query_vectors", never)
    result = vectors.source(db, ["shadow"], [1], cfg=cfg)
    assert not result["lists"] and "no vectors yet" in result["reason"]
    def missing():
        raise embed.EmbeddingError("numpy is not installed")
    monkeypatch.setattr(embed, "numpy_module", missing)
    answer = search.search(db, search.Query("shadow", levels=[1]), cfg)
    assert answer["levels"]["1"] and "numpy is not installed" in search.render_text(answer)


@pytest.mark.parametrize("status", [429, 500, None])
def test_query_failure_keyword_only_footer_contains_no_key(db, cfg, monkeypatch, capsys, status):
    rows = add(db)
    put(db, rows[1]["chunk_id"])
    def fail(req):
        if status:
            raise HTTPError(embed.URL, status, SENTINEL, {}, io.BytesIO(SENTINEL.encode()))
        raise RuntimeError(SENTINEL)
    client = http_client(fail)
    original = embed.make_client
    monkeypatch.setattr(embed, "make_client", lambda cfg, provider=None: (
        client if provider != "local" else original(cfg, "local")))
    answer = search.search(db, search.Query("shadow", levels=[1]), cfg)
    text, wire = search.render_text(answer), search.render_json(answer)
    assert answer["levels"]["1"] and "keyword only" in text
    assert str(status or "RuntimeError") in answer["footer"]["meaning_reason"]
    assert SENTINEL not in text + wire + str(list(db.execute("SELECT * FROM index_manifest")))
    assert SENTINEL not in capsys.readouterr().out


def test_no_key_search_survives(db, cfg, monkeypatch):
    rows = add(db)
    put(db, rows[1]["chunk_id"])
    def no_key(*a, **kw):
        raise embed.EmbeddingError("OpenRouter credential unavailable: AuthNeededError")
    monkeypatch.setattr(embed, "make_client", no_key)
    answer = search.search(db, search.Query("shadow", levels=[1]), cfg)
    assert answer["levels"]["1"] and "AuthNeededError" in answer["footer"]["meaning_reason"]


def test_hosted_failure_never_calls_local_for_queries_or_documents(db, cfg, monkeypatch):
    rows = add(db)
    put(db, rows[1]["chunk_id"])
    calls = []
    def local_never(*a, **kw):
        raise AssertionError("the standalone local model must not be called")
    monkeypatch.setattr(embed, "LocalClient", local_never)
    def hosted_fails(cfg, provider=None):
        calls.append(provider)
        assert provider != "local"
        raise embed.EmbeddingError("429", status=429)
    monkeypatch.setattr(embed, "make_client", hosted_fails)
    answer = search.search(db, search.Query("shadow", levels=[1]), cfg)
    assert answer["levels"]["1"] and "keyword only" in search.render_text(answer)
    assert calls == [None]
    result = embed.embed_pending(args(db), cfg)
    assert result["exit_code"] == 1 and result["selected"] == 1
    assert calls == [None, None]
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 1


def test_local_subprocess_protocol_fake_runner(tmp_path, cfg):
    runner = tmp_path / "runner.py"
    runner.write_text("import sys,json\nfor line in sys.stdin:\n"
        " r=json.loads(line)\n"
        " pages=r['input'] if r['input_type']=='document' else [r['input']]\n"
        " data=[{'document_index':d,'chunk_index':c,'embedding':[1.0]+[0.0]*1023}"
        " for d,p in enumerate(pages) for c,t in enumerate(p)]\n"
        " print(json.dumps({'data':data,'space':'pplx-local-ctx-1024',"
        "'model':r['model'],'dimensions':1024}),flush=True)\n")
    client = embed.LocalClient(cfg, runner=[sys.executable, "-u", str(runner)])
    try:
        one, usage = client.embed([["a", "b"], ["c"]])
        pid = client._process.pid
        two, _ = client.embed([["a", "b"]], input_type="query", mode="flat")
        assert one.shape == (3, 1024) and two.shape == (2, 1024)
        assert client._process.pid == pid and usage["dollars"] == 0
    finally:
        client.close()
    assert client._process is None


def test_split_chunk_failure_keeps_it_pending_and_completed_requests_commit(db, cfg, monkeypatch):
    text = "```text\n" + "x" * 10000 + "\n```"
    rows = add(db, texts=[{"text": "Opening", "class": "context"},
                         {"text": "s" * 2000, "class": "said"},
                         {"text": text, "class": "said"}])
    cfg["embed"].update(max_page_tokens=1500, max_request_tokens=1500, max_request_pages=1, concurrency=1)
    class FailPart(FakeClient):
        def embed(self, pages, **kwargs):
            if pages[0][0].startswith("Opening") and any("```" in t for p in pages for t in p):
                raise embed.EmbeddingError("503", status=503)
            return super().embed(pages, **kwargs)
    monkeypatch.setattr(embed, "make_client", lambda *a: FailPart())
    result = embed.embed_pending(args(db), cfg)
    assert result["chunks"] == 1 and result["remaining_selected"] == 1
    assert [r[0] for r in db.execute("SELECT chunk_id FROM vec")] == [rows[1]["chunk_id"]]
    monkeypatch.setattr(embed, "make_client", lambda *a: FakeClient())
    assert embed.embed_pending(args(db), cfg)["chunks"] == 1
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 2


def test_four_requests_in_flight_and_sqlite_only_on_main_thread(db, cfg, monkeypatch):
    add(db, texts=[{"text": f"Paragraph {i}", "class": "said"} for i in range(8)])
    for i in range(7):
        add(db, key=f"h:other#{i}")
    cfg["embed"]["max_request_pages"] = 1
    active, peak = 0, 0
    lock = threading.Lock()
    class Concurrent(FakeClient):
        def embed(self, pages, **kwargs):
            nonlocal active, peak
            if not pages[0][0].startswith("A synthetic"):
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.02)
                with lock:
                    active -= 1
            return super().embed(pages, **kwargs)
    monkeypatch.setattr(embed, "make_client", lambda *a: Concurrent())
    record = embed.embed_pending(args(db), cfg)
    assert record["chunks"] == 22 and peak == 4


def test_changed_page_witness_does_not_store_stale_vectors(db):
    rows = add(db)
    wanted = {r["chunk_id"] for r in rows if r["retrievable"]}
    pages = list(embed.document_pages(db, rows[0]["doc_id"], wanted, {}, "contextual"))
    matrix, _ = FakeClient().embed([p.texts for p in pages])
    db.execute("UPDATE docs SET page_sha='changed'")
    assert embed.save_vectors(db, pages, matrix, embed.MODEL) == 0
    assert not db.execute("SELECT 1 FROM vec").fetchone()


def test_wire_chunk_count_limit_even_with_tiny_chunks(db):
    rows = add(db, texts=[{"text": "x", "class": "said"} for _ in range(16001)])
    documents = {rows[0]["doc_id"]: {row["chunk_id"] for row in rows}}
    packed = list(embed.batches(db, documents, {}, "contextual"))
    assert len(packed) == 2
    assert all(sum(len(page.texts) for page in batch) <= 16000 for batch in packed)


def test_empty_context_wire_label_preserves_source(db, cfg, monkeypatch):
    rows = add(db, texts=[{"text": "Opening", "class": "context"},
                         {"text": "", "class": "context"},
                         {"text": "Original words", "class": "said"}])
    client = FakeClient()
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    assert embed.embed_pending(args(db), cfg)["chunks"] == 1
    assert client.calls[1][0][0] == ["Opening", "[Empty context row.]", "Original words"]
    assert db.execute("SELECT text FROM chunks WHERE chunk_id=?", (rows[1]["chunk_id"],)).fetchone()[0] == ""
    assert [r[0] for r in db.execute("SELECT chunk_id FROM vec")] == [rows[2]["chunk_id"]]


def test_local_runner_serves_json_lines_and_sanitizes_all_output():
    from memory import embed_local
    class Model:
        config = SimpleNamespace(document_prefix="document: ", boundary_marker="\n",
                                 query_prefix="query: ", embedding_dim=1024)
        tokenizer = staticmethod(lambda text, **kw: {"input_ids": list(text)})
        def encode(self, pages, **kw):
            if pages[0][0] == "fail":
                raise RuntimeError(SENTINEL)
            return [np.array([[1.0] + [0.0] * 1023 for _ in page]) for page in pages]
        def encode_queries(self, pages, **kw):
            return self.encode(pages, **kw)
    requests = [
        {"input_type": "document", "input": [["first", "second"], ["third"]]},
        {"input_type": "query", "input": ["one query", "another query"]},
        {"input_type": "document", "input": [["fail"]]},
        {"input_type": "query", "input": ["still works"]}]
    stream = io.StringIO("\n".join(json.dumps(req) for req in requests) + "\n")
    out, log = io.StringIO(), io.StringIO()
    embed_local.serve(stream, out, model=Model(), model_name=embed.LOCAL_MODEL, log=log)
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(responses) == 4
    assert [(r["document_index"], r["chunk_index"]) for r in responses[0]["data"]] == [
        (0, 0), (0, 1), (1, 0)]
    assert [r["index"] for r in responses[1]["data"]] == [0, 1]
    assert responses[2] == {"error": {"type": "RuntimeError"}} and responses[3]["data"]
    assert SENTINEL not in out.getvalue() + log.getvalue()
    assert all(len(row["embedding"]) == 1024 for row in responses[0]["data"])


def test_local_runner_internal_batches_preserve_query_order():
    from memory import embed_local
    assert embed_local._plan_batches([100, 200, 300], max_tokens=350) == [[0], [1], [2]]
    assert embed_local._plan_batches([1] * 40) == [list(range(32)), list(range(32, 40))]


def test_named_space_controls_width_and_old_vectors_remain_pending(db, cfg, monkeypatch):
    from memory.spaces import configured_space
    # A stale dimensions scalar cannot shrink a named native-width space.
    cfg["embed"]["dimensions"] = 1024
    assert configured_space(cfg).dimensions == 2048
    rows = add(db)
    old = np.ones(1024, dtype="<f2").tobytes()
    db.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)",
               (rows[1]["chunk_id"], "pplx-ctx-1024", embed.MODEL, old))
    # Even a mislabeled short row is pending, never accepted as a native vector.
    db.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)",
               (rows[2]["chunk_id"], embed.SPACE, embed.MODEL, old))
    db.commit()
    assert sum(map(len, embed.pending_documents(db, args(db)).values())) == 2
    monkeypatch.setattr(embed, "make_client", lambda *a: FakeClient())
    result = embed.embed_pending(args(db), cfg)
    assert result["chunks"] == 2 and result["space"] == "pplx-ctx-2048"
    assert result["dimensions"] == 2048 and not result["remaining_selected"]
    assert [tuple(r) for r in db.execute("SELECT DISTINCT space,length(v) FROM vec")] == [
        ("pplx-ctx-2048", 1024)]
    with pytest.raises(embed.EmbeddingError, match="invalid embedding values"):
        embed.parse_vectors({"data": [{"embedding": [1.0] * 1024}]}, [1])
    monkeypatch.undo()
    with pytest.raises(embed.EmbeddingError, match="provider does not serve"):
        embed.make_client(cfg, "local")


def test_equal_width_does_not_make_query_or_cache_spaces_compatible(db, cfg, monkeypatch):
    rows = add(db)
    q = put(db, rows[1]["chunk_id"])
    monkeypatch.setattr(embed, "query_vectors", lambda *a, **kw: {
        "vectors": q[None], "space": "another-model-2048", "mode": "contextual"})
    result = vectors.source(db, ["shadow"], [1], cfg=cfg)
    assert not result["lists"] and "space mismatch" in result["reason"]
    paths = vectors.cache_paths(cfg, 1)
    metadata = json.loads(paths[2].read_text())
    assert metadata["space"] == embed.SPACE and metadata["dimensions"] == 2048
    metadata["space"] = "another-model-2048"
    paths[2].write_text(json.dumps(metadata))
    assert vectors.load_matrix(paths, store.get_manifest(db)["vec_generation"],
                               vectors.database_identity(db)) is None
    assert vectors.level_matrix(db, 1, cfg)[0].shape == (1, 1024)
    assert json.loads(paths[2].read_text())["space"] == embed.SPACE
    cfg["embed"]["model"] = "another-model"
    assert not vectors.source(db, ["shadow"], [1], cfg=cfg)["lists"]


def test_query_identity_and_no_automatic_local_space(cfg, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(embed, "make_client", lambda *a: client)
    result = embed.query_vectors(["one", "two"], cfg=cfg)
    assert result["space"] == "pplx-ctx-2048" and result["vectors"].shape == (2, 2048)
    assert "pplx-ctx-2048" in result["model"]
    assert client.calls[0][2] == "query"


def test_rebuild_and_retirement_commands_preserve_sources_and_active_vectors(db, cfg, monkeypatch):
    rows = add(db)
    put(db, rows[1]["chunk_id"])
    db.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)", (
        rows[2]["chunk_id"], "pplx-ctx-1024", embed.MODEL,
        np.ones(1024, dtype="<f2").tobytes()))
    db.commit()
    root = Path(cfg["cache_dir"]) / "vectors"
    root.mkdir(parents=True)
    old = root / "pplx-ctx-1024-L1.npy"
    old.write_bytes(b"old cache bytes")
    unrelated = root / "other-space-L1.npy"
    unrelated.write_bytes(b"keep")
    def never(*a):
        raise AssertionError("maintenance must not call an embedder")
    monkeypatch.setattr(embed, "make_client", never)
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    assert oc_mem.main(["embed", "--rebuild-cache", "--json"]) == 0
    assert json.loads(store.get_manifest(db)["last_embed_json"])["matrix_rows"]["1"] == 1
    assert oc_mem.main(["embed", "--retire-space", "pplx-ctx-1024", "--json"]) == 0
    result = json.loads(store.get_manifest(db)["last_embed_json"])["retired"]
    assert result["rows"] == 1 and result["payload_bytes"] == 2048
    assert result["cache_bytes_freed"] == len(b"old cache bytes")
    assert not old.exists() and unrelated.read_bytes() == b"keep"
    assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 3
    assert db.execute("SELECT count(*) FROM vec WHERE space=?", (embed.SPACE,)).fetchone()[0] == 1
    assert vectors.level_matrix(db, 1, cfg)[0].shape == (1, 1024)
    status = oc_mem.status_data(db, cfg)
    assert status["embed_space"] == embed.SPACE and status["levels"]["1"]["vectors"] == 1
