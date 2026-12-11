"""M1: compact derived storage and an explicit, copy-proved conversion."""
import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import oc_mem
from memory import embed, search, store, vectors


NOW = 1796623200000


def settings(root):
    return {"index_path": str(root / "index.sqlite3"), "cache_dir": str(root / "cache"),
            "state_dir": str(root / "state"), "nexus_data": str(root / "absent"),
            "embed": {"space": embed.SPACE, "provider": "openrouter"}}


def add(db, key="h:old#words", level=1, text="No shadow. Just bring it live.", **extra):
    db.upsert_doc({"key": key, "level": level, "author": "dan" if level == 1 else "manager",
                   "kind": "turn" if level == 1 else "anchor-point", "event_ts": NOW,
                   "title": "A searchable heading title", **extra},
                  [{"text": "The Manager's context", "class": "context", "retrievable": 0},
                   {"text": text, "heading": "Original heading",
                    "class": "said" if level == 1 else "manager"}])
    return db.chunk_by_ref(key + "¶1")


def legacy(path):
    """A pre-M1 file: schema v3 metadata, but unconverted reclaim, plain FTS and f16 vectors."""
    db = sqlite3.connect(path)
    db.executescript(store.SCHEMA)
    db.execute(store.EMBED_SCHEMA)
    for level in range(1, 7):
        db.execute(f"""CREATE VIRTUAL TABLE fts_l{level} USING fts5(
            text, heading, title, tokenize='unicode61 remove_diacritics 2')""")
    db.execute("INSERT INTO index_manifest(id,schema_version,vector_encoding,vec_generation,"
               "embed_mode,updated_ts) VALUES(1,3,'f16',0,'not built yet',0)")
    db.execute("PRAGMA user_version=3")
    db.commit()
    db.close()
    return store.open_index(path)


def l1(db):
    return search.search(db, search.Query("shadow", levels=[1], no_vectors=True, live=False,
                                         history=True, now_ms=NOW))["levels"]


def test_fresh_schema_is_incremental_and_keeps_text_only_in_chunks(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    for level in range(1, 7):
        hit = add(db, key=f"nx:level-{level}", level=level)
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (f"fts_l{level}",)).fetchone()[0]
        assert "content=" in sql and "content_rowid=" in sql
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (
            f"fts_l{level}_content",)).fetchone()
        assert [r[0] for r in db.execute(
            f"SELECT rowid FROM fts_l{level} WHERE fts_l{level} MATCH '\"just bring\"'")] == [hit["chunk_id"]]
        # Title and heading still contribute; neither is a second stored FTS body.
        assert db.execute(f"SELECT rowid FROM fts_l{level} WHERE fts_l{level} MATCH 'title:searchable'").fetchone()
        assert db.execute(f"SELECT count(*) FROM fts_l{level}").fetchone()[0] == 1
    db.close()


def test_external_fts_replace_delete_and_rollback(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    add(db)
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='fts_l1_content'").fetchone()
    before = l1(db)
    with pytest.raises(sqlite3.IntegrityError):
        add(db, level=7, text="A failed correction.")
    assert l1(db) == before
    add(db, level=2, text="Replacement words without the old term.")
    assert not db.execute("SELECT rowid FROM fts_l1 WHERE fts_l1 MATCH 'shadow'").fetchall()
    assert db.execute("SELECT rowid FROM fts_l2 WHERE fts_l2 MATCH 'replacement'").fetchall()
    store.delete_doc(db, "h:old#words")
    assert not db.execute("SELECT rowid FROM fts_l2 WHERE fts_l2 MATCH 'replacement'").fetchall()
    db.commit()
    db.close()


def test_legacy_open_and_ingest_do_not_launch_a_conversion(tmp_path):
    path = tmp_path / "index.sqlite3"
    db = legacy(path)
    hit = add(db)
    vector = np.zeros(embed.DIMENSIONS, dtype="<f2")
    vector[0] = 1
    db.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)",
               (hit["chunk_id"], embed.SPACE, embed.MODEL, vector.tobytes()))
    db.commit()
    db.close()
    db = store.open_index(path)
    assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
    assert db.execute("SELECT length(v) FROM vec").fetchone()[0] == 4096
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='fts_l1_content'").fetchone()
    assert db.execute("PRAGMA user_version").fetchone()[0] == 3
    assert store.get_manifest(db)["vector_encoding"] == "f16"
    assert l1(db)["1"]
    assert oc_mem.status_data(db, settings(tmp_path))["levels"]["1"]["vectors"] == 1
    # The explicit conversion entry exists, but ordinary open never calls it.
    assert oc_mem.build_parser().parse_args(["compact"]).command == "compact"
    db.close()


@pytest.mark.parametrize("dimensions", [1024, 2048])
def test_compact_codec_size_cosine_and_sparse_coordinates(dimensions):
    from memory import codec
    rng = np.random.default_rng(461)
    matrix = rng.normal(size=(40, dimensions)).astype(np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    for vector in matrix:
        blob = codec.encode(vector)
        decoded = codec.decode(blob, dimensions)
        assert len(blob) <= dimensions * 2 // 4
        assert decoded.shape == (dimensions,) and np.isfinite(decoded).all()
        assert np.linalg.norm(decoded) == pytest.approx(1, abs=0.001)
        assert np.dot(vector, decoded) > 0.97
    for sign in (-1, 1):
        axis = np.zeros(dimensions, dtype=np.float32)
        axis[17] = sign
        assert np.array_equal(codec.decode(codec.encode(axis), dimensions), axis)


def test_embed_cadence_retention_and_status_accept_compact_rows(tmp_path):
    from memory import codec
    from test_mem_embed import FakeClient
    cfg = settings(tmp_path)
    db = store.open_index(cfg=cfg)
    hit = add(db, key="wf:page", level=3)
    wanted = {hit["chunk_id"]}
    pages = list(embed.document_pages(db, hit["doc_id"], wanted, {}, "contextual"))
    matrix, _ = FakeClient().embed([p.texts for p in pages])
    assert embed.save_vectors(db, pages, matrix, embed.MODEL) == 1
    blob = db.execute("SELECT v FROM vec").fetchone()[0]
    assert len(blob) == codec.byte_width(embed.DIMENSIONS)
    args = SimpleNamespace(levels=None, kinds=None, limit=None)
    assert not embed.pending_documents(db, args)
    embed.observe_documents(db, args)
    assert db.execute("SELECT embedded_ts FROM embedding_docs").fetchone()[0] is not None
    assert oc_mem.status_data(db, cfg)["levels"]["3"]["vectors"] == 1
    add(db, key="wf:page", level=3, content_sha="changed", modified_ts=NOW)
    assert db.execute("SELECT v FROM vec").fetchone()[0] == blob
    assert not embed.pending_documents(db, args)
    db.close()


def test_matrix_cache_is_packed_and_scores_in_the_same_named_space(tmp_path, monkeypatch):
    from memory import codec
    cfg = settings(tmp_path)
    db = store.open_index(cfg=cfg)
    hits = [add(db, key=f"h:{i}#words", text=f"Paragraph {i}") for i in range(4)]
    query = np.zeros(embed.DIMENSIONS, dtype="<f2")
    query[0] = 1
    for i, hit in enumerate(hits):
        vector = np.zeros(embed.DIMENSIONS, dtype="<f2")
        vector[i] = 1
        db.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)", (
            hit["chunk_id"], embed.SPACE, embed.MODEL, codec.encode(vector)))
    db.commit()
    monkeypatch.setattr(embed, "query_vectors", lambda texts, **kw: {
        "vectors": np.stack([query for _ in texts]), "space": embed.SPACE, "mode": "contextual"})
    result = vectors.source(db, ["different words"], [1], cfg=cfg)
    assert result["lists"][1][0][0] == (hits[0]["chunk_id"], 1.0)
    matrix, ids = vectors.level_matrix(db, 1, cfg)
    assert isinstance(matrix, np.memmap) and matrix.dtype == np.dtype("uint8")
    assert matrix.shape == (4, codec.byte_width(embed.DIMENSIONS))
    assert matrix.nbytes <= 4 * embed.DIMENSIONS * 2 // 4
    metadata = json.loads(vectors.cache_paths(cfg, 1)[2].read_text())
    assert metadata["encoding"] == codec.ENCODING and metadata["space"] == embed.SPACE
    db.close()


def test_delete_returns_pages_without_a_whole_file_vacuum(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    rng = np.random.default_rng(8)
    words = rng.integers(0, 16, 600_000, dtype=np.uint8).tobytes().hex()
    add(db, text=words)
    db.commit()
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    before_bytes = (tmp_path / "index.sqlite3").stat().st_size
    before = db.execute("PRAGMA page_count").fetchone()[0]
    store.delete_doc(db, "h:old#words")
    trace = []
    db.set_trace_callback(trace.append)
    db.commit()
    assert db.execute("PRAGMA page_count").fetchone()[0] < before
    assert any("incremental_vacuum" in sql.lower() for sql in trace)
    assert not any(sql.strip().upper() == "VACUUM" for sql in trace)
    db.close()
    assert (tmp_path / "index.sqlite3").stat().st_size < before_bytes


def old_fixture(path):
    db = legacy(path)
    for level in range(1, 7):
        hit = add(db, key=f"nx:level-{level}", level=level)
        vector = np.zeros(embed.DIMENSIONS, dtype="<f2")
        vector[level] = 1
        db.execute("INSERT INTO vec(chunk_id,space,model,v,page_sha) VALUES(?,?,?,?,?)",
                   (hit["chunk_id"], embed.SPACE, embed.MODEL, vector.tobytes(), hit["page_sha"]))
    db.commit()
    db.close()


def test_copy_conversion_preserves_every_level_and_fixed_l1_answers(tmp_path):
    from memory import compact
    source, destination = tmp_path / "before.sqlite3", tmp_path / "after.sqlite3"
    old_fixture(source)
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()
    cfg = settings(tmp_path)
    result = compact.build_copy(source, destination, cfg, now_ms=NOW)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == fingerprint
    assert result["quick_check"] == ["ok"] and result["window"] == {
        "1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None}
    assert result["level_1_searches"] and all(r["before"] == r["after"] for r in result["level_1_searches"])
    db = store.open_index(destination)
    assert db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 6
    assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 12
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 6
    for level in range(1, 7):
        assert db.execute(f"SELECT rowid FROM fts_l{level} WHERE fts_l{level} MATCH 'shadow'").fetchone()
    assert max(r[0] for r in db.execute("SELECT length(v) FROM vec")) <= 1024
    db.close()


def test_operator_conversion_stops_both_timers_and_keeps_old_file(tmp_path, monkeypatch, capsys):
    from memory import compact, units
    cfg = settings(tmp_path)
    index = Path(cfg["index_path"])
    old_fixture(index)
    calls = []
    monkeypatch.setattr(units, "_sudo", lambda *args: calls.append(args))
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    assert oc_mem.main(["compact", "--json"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["post_swap_integrity_check"] == ["ok"]
    assert calls == [("systemctl", "stop", *units.TIMERS), ("systemctl", "start", *units.TIMERS)]
    old = list(tmp_path.glob("index.sqlite3.pre-compact-*"))
    assert len(old) == 1 and old[0].is_file()
    with sqlite3.connect(f"file:{old[0]}?mode=ro", uri=True) as db:
        assert db.execute("SELECT max(length(v)) FROM vec").fetchone()[0] == 4096
    with sqlite3.connect(index) as db:
        assert db.execute("SELECT max(length(v)) FROM vec").fetchone()[0] <= 1024
    assert not list(tmp_path.glob("*.compact-*.tmp*"))


def test_failed_conversion_leaves_original_and_restarts_both_timers(tmp_path, monkeypatch):
    from memory import compact, units
    cfg = settings(tmp_path)
    index = Path(cfg["index_path"])
    old_fixture(index)
    fingerprint = hashlib.sha256(index.read_bytes()).hexdigest()
    calls = []
    monkeypatch.setattr(units, "_sudo", lambda *args: calls.append(args))
    def fail(*args, **kwargs):
        raise ValueError("fixed level 1 search changed")
    monkeypatch.setattr(compact, "build_copy", fail)
    with pytest.raises(ValueError, match="fixed level 1 search changed"):
        compact.run(SimpleNamespace(copy=None, output=None), cfg)
    assert hashlib.sha256(index.read_bytes()).hexdigest() == fingerprint
    assert calls[-1] == ("systemctl", "start", *units.TIMERS)
    assert not list(tmp_path.glob("*.compact-*.tmp*"))


def test_copy_command_does_not_touch_timers_or_open_configured_index(tmp_path, monkeypatch):
    from memory import units
    cfg = settings(tmp_path)
    source, destination = tmp_path / "before.sqlite3", tmp_path / "after.sqlite3"
    old_fixture(source)
    monkeypatch.setattr(oc_mem.config, "load", lambda: cfg)
    def never(*args):
        raise AssertionError("a copy proof never acts on the live timers")
    monkeypatch.setattr(units, "_sudo", never)
    assert oc_mem.main(["compact", "--copy", str(source), "--output", str(destination), "--json"]) == 0
    assert not Path(cfg["index_path"]).exists()
    assert destination.exists()
