"""Offline checks for Perplexity embedding and the meaning search adapter."""
from contextlib import contextmanager
import hashlib
import io
import json
import math
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import numpy as np
import pytest

import oc_mem
from memory import embed, search, store

SENTINEL = "sk-or-SENTINEL-never-print-this-test-credential"


@pytest.fixture
def cfg(tmp_path):
    return {"cache_dir": str(tmp_path / "cache"), "state_dir": str(tmp_path / "state"),
            "index_path": str(tmp_path / "index.sqlite3"),
            "embed": {"model": embed.MODEL, "provider": "openrouter", "context_rows": True,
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
    return np.random.default_rng(seed).normal(size=1030).tolist()


class FakeClient:
    model, binding = embed.MODEL, "OpenCode active credential · test account"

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
    assert flat.shape == (4, 1024)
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
    assert len(db.execute("SELECT v FROM vec").fetchone()[0]) == 2048


def test_probe_switches_to_flat(db):
    class Flat(FakeClient):
        def embed(self, pages, **kwargs):
            if kwargs["mode"] == "contextual":
                raise embed.EmbeddingError("400", status=400, input_rejected=True)
            return super().embed(pages, **kwargs)
    result = embed.probe_client(db, Flat())
    assert result["mode"] == store.get_meta(db, "embed_mode") == "flat"
    assert result["dimensions"] == 1024 and "400" in result["reason"]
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
    assert int(store.get_meta(db, "vec_generation")) == 1
    assert json.loads(store.get_meta(db, "last_embed"))["chunks"] == 1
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


def http_client(opener, delays=None):
    return embed.HostedClient({}, key_getter=lambda integration: (
        SENTINEL, {"binding": "OpenCode active credential · fixture"}), opener=opener,
        sleep=(delays.append if delays is not None else lambda _: None))


def test_hosted_request_key_and_usage():
    captured = []
    @contextmanager
    def opener(req, timeout):
        captured.append(json.loads(req.data))
        assert req.get_header("Authorization") == "Bearer " + SENTINEL
        assert timeout == 60
        yield io.BytesIO(json.dumps({"data": [{"embedding": deterministic("a")}],
                                    "usage": {"prompt_tokens": 37, "cost": 0.0012}}).encode())
    matrix, usage = http_client(opener).embed([["a"]])
    assert captured[0]["input"] == [["a"]] and captured[0]["dimensions"] == 1024
    assert matrix.shape == (1, 1024) and usage["tokens"] == 37 and usage["dollars"] == 0.0012
    assert not usage["tokens_estimated"] and not usage["dollars_estimated"]


def test_retries_then_pending_and_no_key_anywhere(db, cfg, monkeypatch, capsys):
    add(db)
    delays = []
    def fail(req, timeout):
        raise HTTPError(embed.URL, 429, SENTINEL, {}, io.BytesIO(SENTINEL.encode()))
    client = http_client(fail, delays)
    with pytest.raises(embed.EmbeddingError) as caught:
        client.embed([["a"]])
    assert str(caught.value) == "429" and SENTINEL not in str(caught.value)
    assert delays == [5, 20, 60]
    # Let the synthetic probe through, then exhaust the real request retries.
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
    result = json.loads(store.get_meta(db, "last_embed"))
    assert result["failed_requests"] == 1 and result["remaining_selected"] == 2
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 0
    assert SENTINEL not in json.dumps(result) + str(list(db.execute("SELECT * FROM meta")))


@pytest.mark.parametrize("status", [400, 500, 503])
def test_http_errors_are_sanitized_and_input_400_detected(status):
    delays = []
    def fail(req, timeout):
        raise HTTPError(embed.URL, status, SENTINEL, {}, io.BytesIO(
            json.dumps({"error": "input " + SENTINEL}).encode()))
    with pytest.raises(embed.EmbeddingError) as caught:
        http_client(fail, delays).embed([["a"]])
    assert str(caught.value) == str(status)
    assert caught.value.input_rejected == (status == 400)
    assert delays == ([] if status == 400 else [5, 20, 60])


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
