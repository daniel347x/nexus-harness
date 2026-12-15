import json

import pytest

from memory import config, store


def doc(key="h:test#turn", text="One original paragraph with searchable words."):
    return {"key": key, "level": 1, "author": "dan", "kind": "turn", "event_ts": 1000}, [
        {"class": "context", "text": "Not Dan, the Manager's context"},
        {"class": "said", "text": text}]


def test_schema_and_context(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    assert {"index_manifest", "ingest_watermarks", "source_watermarks", "docs", "chunks", "vec",
            "edges", *(f"fts_l{i}" for i in range(1, 7))} <= tables
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    d, chunks = doc()
    assert db.upsert_doc(d, chunks)
    assert db.execute("SELECT count(*) FROM fts_l1").fetchone()[0] == 1
    hit = db.chunk_by_ref("h:test#turn¶1")
    assert hit["ref"] == "h:test#turn¶1" and hit["class"] == "said" and hit["meta"] == {}
    assert db.doc_text("h:test#turn¶1") == chunks[1]["text"]
    db.close()


def test_unchanged_writes_nothing_and_changed_replaces(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    d, chunks = doc()
    edge = {"src": d["key"] + "¶1", "rel": "mentions", "dst": "topic:original"}
    assert store.upsert_doc(db, d, chunks, [edge])
    hit = db.chunk_by_ref(edge["src"])
    db.execute("INSERT INTO vec(chunk_id,space,model,v) VALUES(?,?,?,?)",
               (hit["chunk_id"], "space", "model", b"vector"))
    changed_before = db.total_changes
    assert not db.upsert_doc(d, chunks, [edge])
    assert db.total_changes == changed_before
    d, chunks = doc(text="Replacement paragraph about a different question.")
    assert db.upsert_doc(d, chunks)
    assert db.execute("SELECT count(*) FROM vec").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM edges").fetchone()[0] == 0
    assert not db.execute("SELECT rowid FROM fts_l1 WHERE fts_l1 MATCH 'original'").fetchall()
    assert db.execute("SELECT rowid FROM fts_l1 WHERE fts_l1 MATCH 'Replacement'").fetchall()
    db.close()


def test_rollback_preserves_document(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    d, chunks = doc()
    db.upsert_doc(d, chunks)
    import pytest
    with pytest.raises(KeyError):
        db.upsert_doc(d, [{"class": "said"}])
    assert db.doc_text(d["key"]) == chunks[1]["text"]
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        db.upsert_doc({**d, "level": 7}, [{"text": "Invalid replacement.", "class": "said"}])
    assert db.doc_text(d["key"]) == chunks[1]["text"]
    assert db.execute("SELECT rowid FROM fts_l1 WHERE fts_l1 MATCH 'original'").fetchall()
    db.close()


def test_config_recursive_overlay_and_paths(tmp_path, monkeypatch):
    base = tmp_path / "base.json"
    user = tmp_path / "user.json"
    base.write_text(json.dumps({"nexus_data": "~/nexus", "state_dir": "~/memory",
                               "embed": {"dimensions": 1024, "provider": "openrouter"}}))
    user.write_text(json.dumps({"embed": {"provider": "local"}}))
    cfg = config.load(base, user_path=user)
    assert cfg.embed == {"dimensions": 1024, "provider": "local"}
    assert cfg.state_dir.endswith("/memory") and not cfg.state_dir.startswith("~")


def test_declared_schema_version_is_checked_and_a_mismatch_is_named(tmp_path):
    path = tmp_path / "index.sqlite3"
    db = store.open_index(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION == 3
    db.close()
    import sqlite3
    with sqlite3.connect(path) as raw:
        raw.execute("PRAGMA user_version=2")
    with pytest.raises(store.MemorySchemaMismatch, match="memory_schema_mismatch"):
        store.open_index(path)
    with pytest.raises(store.MemorySchemaMismatch, match="memory_schema_mismatch"):
        store.open_reader(path=path)
    # A non-empty file without the declared stamp is refused, never probed table by table.
    unstamped = tmp_path / "unstamped.sqlite3"
    with sqlite3.connect(unstamped) as raw:
        raw.execute("CREATE TABLE legacy(x)")
        raw.commit()
    with pytest.raises(store.MemorySchemaMismatch, match="memory_schema_mismatch"):
        store.open_index(unstamped)
