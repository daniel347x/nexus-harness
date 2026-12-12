"""Immutable acceptance tests for [ap:KLD8GG] rev 2, AT-A01 through AT-A11.

The contract, not the current implementation, is the oracle. Legacy DDL below
is frozen test data, never imported from the schema being migrated. Every store,
repository, vault, lock and settings file belongs to pytest's private directory.
Missing future modules fail inside tests, not during collection. No xfail/skip.

Test-only adapters: the brief leaves ClaimsStore construction and connection
attribute names open. _claims_store binds a path or config by signature and
_connection finds its real sqlite3.Connection. _invoke binds explicitly supplied
context to unspecified helper signatures without catching implementation errors.
These adapters do not implement storage, migration, import, rendering or ingest.
Public signatures explicitly fixed by the brief are called directly.
"""
from __future__ import annotations

from argparse import Namespace
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import FrozenInstanceError, is_dataclass
from datetime import datetime, timedelta, timezone
import fnmatch
import gzip
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tomllib
from types import MappingProxyType

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
MS = int(NOW.timestamp() * 1000)
WORDS = "Make the small sure fix without asking me to approve it again."
TURN_KEY = "h:claude:cc-11111111-2222-4333-8444-555555555555#turn-one"
TURN_REF = TURN_KEY + "¶2"
CLAIM_ID = "CLM-20261211-001"
RUN_ID = "CW-20261211-120000"
PREFIXES = {
    "history": "h:", "app_note": "app-note:", "reply_context": "reply:",
    "workflowy": "wf:", "nexus_export": "nx:", "claim": "claim:", "ruling": "ruling:",
}
ENUMS = {
    "export_states": ["live", "frozen"],
    "adjudication_states": ["active", "superseded", "revoked", "answered", "wiped"],
    "claim_kinds": ["decision", "priority", "rule", "plan", "circumstance", "idea"],
    "claim_scopes": ["one-off", "time-bounded", "standing"],
    "claim_states": ["active", "superseded", "revoked"],
    "claim_run_states": ["starting", "running", "finished", "failed"],
    "chunk_classes": ["said", "relayed", "pasted", "unsure", "reply", "assistant",
                      "note", "body", "claim", "ruling", "summary"],
    "edge_hows": ["exact", "cite", "quote", "reply", "supersedes", "carries", "answers", "derived"],
    "ingest_scopes": ["l1_history", "l2_sessions", "l3_history", "l3_nexus",
                      "l4_claims", "l5_desk", "l6_docks", "app_notes"],
}
DEFAULT_DAYS = {"circumstance": 3, "priority": 7, "plan": 14, "decision": 30}
CLAIM_TABLES = {
    "mem_claims_meta", "mem_claim_topics", "mem_claims", "mem_claim_quotes",
    "mem_claim_programs", "mem_claim_supersedes", "mem_claim_runs",
    "mem_claim_run_days", "mem_s10_applied_requests",
}


def _module(name):
    """An absent promised module is an assertion failure, not a collection error."""
    path = SCRIPTS.joinpath(*name.split(".")).with_suffix(".py")
    assert path.is_file(), f"The locked contract requires {path.relative_to(ROOT)}"
    return importlib.import_module(name)


def _invoke(fn, **context):
    """Only adapt signatures the brief did not fix; never retry a raised TypeError."""
    positional, keywords = [], {}
    for parameter in inspect.signature(fn).parameters.values():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        if parameter.name not in context:
            assert parameter.default is not parameter.empty, (
                f"The test adapter needs context for {fn.__qualname__}.{parameter.name}"
            )
            continue
        if parameter.kind is parameter.POSITIONAL_ONLY:
            positional.append(context[parameter.name])
        else:
            keywords[parameter.name] = context[parameter.name]
    return fn(*positional, **keywords)


def _connection(value):
    if isinstance(value, sqlite3.Connection):
        return value
    for name in ("db", "con", "conn", "connection", "_db", "_con", "_conn"):
        candidate = getattr(value, name, None)
        if isinstance(candidate, sqlite3.Connection):
            return candidate
    for candidate in vars(value).values():
        if isinstance(candidate, sqlite3.Connection):
            return candidate
    pytest.fail("ClaimsStore must expose its real connection to this test-only adapter")


@contextmanager
def _claims_store(cfg):
    cls = _module("memory.claims_store").ClaimsStore
    path = Path(cfg["claims_db_path"])
    signature = inspect.signature(cls)
    context = dict(path=path, db_path=path, claims_db_path=path, cfg=cfg, config=cfg)
    if any(p.default is p.empty and p.name not in context
           for p in signature.parameters.values()
           if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)):
        opener = getattr(cls, "open", None)
        assert callable(opener), "The ClaimsStore adapter needs a path/config constructor or open()"
        value = _invoke(opener, **context)
    else:
        value = _invoke(cls, **context)
    try:
        yield value
    finally:
        close = getattr(value, "close", None)
        if callable(close):
            close()
        else:
            _connection(value).close()


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def _columns(db, table):
    return {r[1]: r for r in db.execute(f"PRAGMA table_info({table})")}


def _insert(db, table, values):
    names = ",".join(values)
    return db.execute(f"INSERT INTO {table}({names}) VALUES({','.join('?' for _ in values)})",
                      list(values.values()))


def _rejects(db, sql, parameters=()):
    db.execute("SAVEPOINT rejected_value")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, parameters)
    finally:
        db.execute("ROLLBACK TO rejected_value")
        db.execute("RELEASE rejected_value")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Real local Git, isolated config; no production stores or external processes."""
    repo = _module("oc_export_git").Repo(tmp_path / "nexus-data")
    repo.init()
    cfg = {
        "nexus_data": str(repo.path), "state_dir": str(tmp_path / "state"),
        "claims_db_path": str(tmp_path / "state/claims.sqlite3"),
        "index_path": str(tmp_path / "index.sqlite3"),
        "cache_dir": str(tmp_path / "cache"), "stream_roots": {}, "l6_docks": [],
        "retention_days": {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None},
        "seats": {"claim_writer": {"model": "fixture-only", "effort": "high"}},
    }
    Path(cfg["state_dir"]).mkdir()
    settings = tmp_path / "memory.json"
    settings.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("OC_MEMORY_CONFIG", str(settings))
    monkeypatch.setenv("OC_MEMORY_STATE_DIR", cfg["state_dir"])
    monkeypatch.setattr(_module("memory.config"), "load", lambda *a, **k: deepcopy(cfg))
    return Namespace(repo=repo, cfg=cfg, root=tmp_path)


def _doc(key, level=3, **fields):
    return {
        "key": key, "level": level, "author": "dan" if level == 1 else "program-agent",
        "kind": "turn" if level == 1 else "claim" if level == 4 else "spec",
        "title": "Memory acceptance fixture", "event_ts": MS, **fields,
    }


def _add_turn(db):
    db.upsert_doc(_doc(TURN_KEY, 1, session="Manager-Session-391"),
                  [{"seq": 0, "class": "said", "text": "Source introduction."},
                   {"seq": 1, "class": "said", "text": "Source context."},
                   {"seq": 2, "class": "said", "text": WORDS}])
    db.commit()


def _claim(**fields):
    return {
        "id": CLAIM_ID, "heading": "Make the small sure fix", "body": WORDS,
        "level": 4, "topic": "small-fixes", "kind": "rule", "scope": "standing",
        "state": "active", "said_at": "2026-12-11T12:00:00Z", "holds_until": None,
        "confirmed_at": None, "programs": ["[ap:TE5SN4]"],
        "quotes": [{"ref": TURN_REF, "text": WORDS, "said_at": "2026-12-11T12:00:00Z",
                    "session": "Manager-Session-391", "class": "said"}],
        "supersedes": [], "superseded_by": None, "revoked": None,
        "written": {"by": "terminal", "at": "2026-12-11T12:00:00Z", "run": RUN_ID},
        **fields,
    }


def _commit_files(repo, files, message="Acceptance fixture"):
    with repo.bulk():
        for path, text in files.items():
            repo.write(path, text.encode() if isinstance(text, str) else text)
        repo.add(sorted(files))
        return repo.commit(message + "\n")


def _legacy_claims(env, *, corrupt=None):
    """Committed Markdown and real legacy run.json, with a dirty decoy ignored."""
    formats = _module("memory.formats")
    topic = {"title": "Small fixes", "header": "> Small fixes and durable decisions.",
             "claims": [_claim()]}
    text = formats.render_topic_file(topic)
    files = {"memory/claims/small-fixes.md": text}
    if corrupt is not None:
        files["memory/claims/zz-corrupt.md"] = corrupt
    sha = _commit_files(env.repo, files)
    run = Path(env.cfg["state_dir"]) / "claims/runs" / RUN_ID / "run.json"
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({
        "run": RUN_ID, "state": "finished", "started_at": MS,
        "finished_at": MS + 1000, "session": "ses_fixture12345678",
        "counts": {"written": 1, "refused": 0, "superseded": 0, "topics": ["small-fixes"]},
        "digests": [{"day": "2026-12-11", "turns": 1, "characters": len(WORDS),
                     "path": "digest-2026-12-11.md", "company": False}],
    }), encoding="utf-8")
    (env.repo.path / "memory/claims/small-fixes.md").write_text(
        "This uncommitted file is not the import source.\n", encoding="utf-8")
    return sha, text


def _seed_claim_sql(db, *, ident=CLAIM_ID, heading="Database claim", seq=1):
    """Fixture data through the exact locked DDL; never a replacement ClaimsStore."""
    db.execute("INSERT OR IGNORE INTO mem_claim_topics VALUES(?,?,?)",
               ("small-fixes", "Small fixes", MS))
    _insert(db, "mem_claims", {
        "claim_id": ident, "topic_slug": "small-fixes", "heading": heading, "body": WORDS,
        "kind": "rule", "scope": "standing", "state": "active",
        "said_at": "2026-12-11T12:00:00Z", "updated_seq": seq,
        "created_at_ms": MS, "updated_at_ms": MS,
    })
    db.execute("INSERT INTO mem_claim_quotes VALUES(?,?,?,?)", (ident, 0, TURN_REF, WORDS))
    db.execute("INSERT INTO mem_claim_programs VALUES(?,?)", (ident, "[ap:TE5SN4]"))
    db.execute("UPDATE mem_claims_meta SET seq=?", (seq,))
    db.commit()


def _disk_rows(cfg, table):
    with closing(sqlite3.connect(cfg["claims_db_path"])) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute(f"SELECT * FROM {table}")]


def _forbid_legacy(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A live SQLite-authoritative path read legacy Markdown or Git inventory")
    claims, formats = _module("memory.claims"), _module("memory.formats")
    monkeypatch.setattr(claims, "read_topics", forbidden, raising=False)
    monkeypatch.setattr(formats, "parse_topic_file", forbidden)
    return forbidden


# AT-A01: exact vocabulary, immutable cached loader and shared document keys.
def test_at_a01_config_has_the_locked_vocabulary():
    path = ROOT / "config/memory_vocab.toml"
    assert path.is_file(), "AT-A01 requires config/memory_vocab.toml"
    value = tomllib.loads(path.read_text(encoding="utf-8"))
    assert value["vocab_version"] == 1
    assert value["source_kinds"] == PREFIXES
    assert value["enums"] == ENUMS
    assert value["claim_default_days"] == DEFAULT_DAYS


def test_at_a01_loader_is_frozen_stat_cached_and_refs_share_its_prefix_order(tmp_path):
    vocab = _module("memory.vocab")
    path = ROOT / "config/memory_vocab.toml"
    assert path.is_file()
    copied = tmp_path / "memory_vocab.toml"
    copied.write_bytes(path.read_bytes())
    first = vocab.load_vocab(copied)
    assert is_dataclass(first)
    assert vocab.load_vocab(copied) is first
    assert isinstance(first.source_kinds, MappingProxyType)
    for name, expected in ENUMS.items():
        values = getattr(first, name, None)
        if values is None:
            values = first.enums[name]
        assert isinstance(values, frozenset)
        assert values == frozenset(expected)
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        first.vocab_version = 2
    with pytest.raises(TypeError):
        first.source_kinds["history"] = "changed:"
    copied.write_text(copied.read_text().replace("decision = 30", "decision = 31") + "\n# New stat.\n")
    os.utime(copied, ns=(copied.stat().st_atime_ns, copied.stat().st_mtime_ns + 1_000_000))
    second = vocab.load_vocab(copied)
    assert second is not first
    assert second.claim_default_days["decision"] == 31
    assert tuple(_module("memory.refs").REF_PREFIXES) == tuple(vocab.load_vocab().prefix_order)


@pytest.mark.parametrize("kind,prefix", list(PREFIXES.items()))
def test_at_a01_doc_key_round_trip(kind, prefix):
    vocab = _module("memory.vocab")
    source = "source:part#turn"
    assert vocab.split_doc_key(prefix + source) == (kind, source)
    assert vocab.format_doc_key(kind, source) == prefix + source


@pytest.mark.parametrize("key", ["", "not-a-document-key", "unknown:source", "h:", "claim:"])
def test_at_a01_doc_key_rejects_unknown_prefix_and_empty_id(key):
    with pytest.raises(ValueError):
        _module("memory.vocab").split_doc_key(key)


@pytest.mark.parametrize("kind,source", [("unknown", "source"), ("history", ""), ("claim", "")])
def test_at_a01_doc_key_formatter_validates_both_fields(kind, source):
    with pytest.raises(ValueError):
        _module("memory.vocab").format_doc_key(kind, source)


def test_at_a01_validate_enum_returns_members_and_rejects_unknown_values():
    vocab = _module("memory.vocab")
    allowed = frozenset(ENUMS["claim_kinds"])
    assert vocab.validate_enum("rule", allowed, "claim kind") == "rule"
    with pytest.raises(ValueError):
        vocab.validate_enum("unknown", allowed, "claim kind")


# AT-A02: real SQLite constraints and canonical relationships.
def test_at_a02_fresh_index_and_typed_store_api(env):
    store = _module("memory.store")
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert "meta" not in _tables(db)
        assert {"index_manifest", "ingest_watermarks", "source_watermarks"} <= _tables(db)
        assert "state" not in _columns(db, "docs")
        assert {"source_kind", "source_id", "export_state", "adjudication_state"} <= _columns(db, "docs").keys()
        assert "canonical_ref" not in _columns(db, "chunks")
        assert {"canonical_doc_id", "canonical_chunk_index"} <= _columns(db, "chunks").keys()
        for name in ("canonical_doc_id", "canonical_chunk_index"):
            assert _columns(db, "chunks")[name][2].upper() == "INTEGER"
        assert not hasattr(store, "get_meta") and not hasattr(store, "set_meta")
        assert not hasattr(db, "get_meta") and not hasattr(db, "set_meta")
        manifest = store.get_manifest(db)
        assert manifest["schema_version"] == 3
        assert store.bump_vec_generation(db) == manifest["vec_generation"] + 1
        assert store.update_manifest(db, embed_mode="keyword only")["embed_mode"] == "keyword only"
        with pytest.raises(ValueError):
            store.update_manifest(db, not_a_manifest_column=1)
        store.set_watermark(db, "l4_claims", cursor_int=7, store_id="fixture-store")
        assert store.get_watermark(db, "l4_claims")["cursor_int"] == 7
        assert store.get_all_watermarks(db)["l4_claims"]["store_id"] == "fixture-store"
        store.set_source_watermark(db, "app_notes", "note-one", signature="sig", payload_json='{"ok":true}')
        assert store.get_source_watermark(db, "app_notes", "note-one")["signature"] == "sig"
        store.delete_source_watermark(db, "app_notes", "note-one")
        assert store.get_source_watermark(db, "app_notes", "note-one") is None


@pytest.mark.parametrize("column,bad", [
    ("source_kind", "unlisted"), ("source_id", ""),
    ("export_state", "archived"), ("adjudication_state", "frozen"),
])
def test_at_a02_document_check_constraints(env, column, bad):
    with closing(_module("memory.store").open_index(env.cfg["index_path"])) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        db.upsert_doc(_doc("nx:fixture"), [{"class": "body", "text": WORDS}])
        _rejects(db, f"UPDATE docs SET {column}=? WHERE key='nx:fixture'", (bad,))


@pytest.mark.parametrize("pair", [(1, None), (None, 0), (1, -1)])
def test_at_a02_partial_or_negative_canonical_pair_is_rejected(env, pair):
    with closing(_module("memory.store").open_index(env.cfg["index_path"])) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        db.upsert_doc(_doc("nx:source"), [{"class": "body", "text": WORDS}])
        _rejects(db, "UPDATE chunks SET canonical_doc_id=?,canonical_chunk_index=?", pair)


def test_at_a02_composite_canonical_fk_and_delete_doc_clear_both_integers(env):
    store = _module("memory.store")
    with closing(store.open_index(env.cfg["index_path"])) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        db.upsert_doc(_doc("nx:original"), [{"seq": 0, "class": "body", "text": WORDS}])
        original = db.execute("SELECT doc_id FROM docs WHERE key='nx:original'").fetchone()[0]
        db.upsert_doc(_doc("nx:copy"), [{"class": "body", "text": WORDS,
                      "canonical_doc_id": original, "canonical_chunk_index": 0}])
        fk = [r for r in db.execute("PRAGMA foreign_key_list(chunks)") if r[2] == "chunks"]
        assert {(r[3], r[4], r[6]) for r in fk} == {
            ("canonical_doc_id", "doc_id", "SET NULL"),
            ("canonical_chunk_index", "seq", "SET NULL"),
        }
        assert len({r[0] for r in fk}) == 1, "The relationship is one composite FK"
        _rejects(db, "UPDATE chunks SET canonical_doc_id=?,canonical_chunk_index=999 WHERE doc_id<>?",
                 (original, original))
        assert store.chunk_by_doc_seq(db, original, 0)["text"] == WORDS
        store.delete_doc(db, "nx:original", all_edges=True)
        assert tuple(db.execute("SELECT canonical_doc_id,canonical_chunk_index FROM chunks").fetchone()) == (None, None)
        db.upsert_doc(_doc("nx:same-doc"), [{"seq": 0, "class": "body", "text": WORDS}])
        same = db.execute("SELECT doc_id FROM docs WHERE key='nx:same-doc'").fetchone()[0]
        _insert(db, "chunks", {"doc_id": same, "seq": 1, "level": 3, "class": "body",
                "retrievable": 0, "text": WORDS, "norm_sha": "same",
                "canonical_doc_id": same, "canonical_chunk_index": 0})
        store.delete_doc(db, "nx:same-doc")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("legacy", ["state", "canonical_ref", "identity mismatch"])
def test_at_a02_upsert_refuses_retired_fields_and_mismatched_identity(env, legacy):
    store = _module("memory.store")
    with closing(store.open_index(env.cfg["index_path"])) as db:
        doc, chunk = _doc("nx:source"), {"class": "body", "text": WORDS}
        if legacy == "state":
            doc["state"] = "live"
        elif legacy == "canonical_ref":
            chunk["canonical_ref"] = "nx:other¶0"
        else:
            doc.update(source_kind="claim", source_id="wrong")
        with pytest.raises(ValueError):
            db.upsert_doc(doc, [chunk])


# AT-A03: frozen v2 fixture, not a v3 schema with its version flag edited.
V2_INDEX_DDL = """
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE docs(doc_id INTEGER PRIMARY KEY,key TEXT NOT NULL UNIQUE,
 level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 6),author TEXT NOT NULL,kind TEXT NOT NULL,
 title TEXT,session TEXT,program TEXT,ap TEXT,path TEXT,event_ts INTEGER NOT NULL,
 modified_ts INTEGER,ingested_ts INTEGER NOT NULL,state TEXT,content_sha TEXT NOT NULL,
 page_sha TEXT NOT NULL,meta_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX docs_level_ts ON docs(level,event_ts);
CREATE INDEX docs_program ON docs(program);
CREATE INDEX docs_session ON docs(session);
CREATE TABLE chunks(chunk_id INTEGER PRIMARY KEY,doc_id INTEGER NOT NULL REFERENCES docs(doc_id)
 ON DELETE CASCADE,seq INTEGER NOT NULL,level INTEGER NOT NULL,class TEXT NOT NULL,
 retrievable INTEGER NOT NULL,text TEXT NOT NULL,heading TEXT,norm_sha TEXT NOT NULL,
 canonical_ref TEXT,UNIQUE(doc_id,seq));
CREATE INDEX chunks_norm ON chunks(norm_sha);
CREATE TABLE vec(chunk_id INTEGER PRIMARY KEY REFERENCES chunks(chunk_id) ON DELETE CASCADE,
 space TEXT NOT NULL,model TEXT NOT NULL,v BLOB NOT NULL,page_sha TEXT);
CREATE TABLE edges(src TEXT NOT NULL,rel TEXT NOT NULL,dst TEXT NOT NULL,src_level INTEGER,
 dst_level INTEGER,how TEXT NOT NULL,ts INTEGER,meta_json TEXT NOT NULL DEFAULT '{}',
 PRIMARY KEY(src,rel,dst));
CREATE INDEX edges_dst ON edges(dst,rel);
CREATE TABLE embedding_docs(doc_key TEXT NOT NULL REFERENCES docs(key) ON DELETE CASCADE,
 space TEXT NOT NULL,embedded_ts INTEGER,observed_sha TEXT,refresh_sha TEXT,refresh_ts INTEGER,
 PRIMARY KEY(doc_key,space));
"""
V2_META = {
    "schema_version": "2", "vector_encoding": "f16", "vec_generation": "9",
    "embed_mode": "keyword only", "l1_filter_version": "2", "l1_reply_version": "3",
    "l1_reply_pending": '["h:pending"]', "last_embed": '{"embedded":2}',
    "last_ingest": '{"documents":5}', "l1_archived_at": "1001", "l2_scan_at": "1002",
    "l3_commit": "a" * 40, "l3_history_archived_at": "1003", "l45_commit": "b" * 40,
    "l5_desk_store_id": "desk-store", "l5_desk_seq": "17",
    "l5_desk_chain_hash": "chain", "l5_desk_rebuild_in_progress": "0",
    "app_notes:source-one": '{"signature":"note-signature","payload":"kept"}',
}


def _v2_index(path, *, bad_key=False, user_version=2):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(V2_INDEX_DDL)
        db.executemany("INSERT INTO meta VALUES(?,?)", V2_META.items())
        sources = [
            (1, TURN_KEY, 1, None), (2, "nx:record", 3, "frozen"),
            (3, "claim:" + CLAIM_ID, 4, "superseded"),
            (4, "ruling:DR-20261211-001", 5, "wiped"), (5, "wf:dock", 6, "live"),
        ]
        for ident, key, level, state_ in sources:
            _insert(db, "docs", {"doc_id": ident, "key": key, "level": level, "author": "fixture",
                    "kind": "turn" if level == 1 else "claim", "title": f"Document {ident}",
                    "event_ts": MS, "ingested_ts": MS, "state": state_,
                    "content_sha": f"content-{ident}", "page_sha": f"page-{ident}", "meta_json": "{}"})
            _insert(db, "chunks", {"chunk_id": ident, "doc_id": ident, "seq": 0, "level": level,
                    "class": "said" if level == 1 else "body", "retrievable": 1,
                    "text": WORDS, "norm_sha": "duplicate",
                    "canonical_ref": TURN_KEY + "¶0" if ident == 2 else "nx:missing¶8" if ident == 3 else None})
        _insert(db, "edges", {"src": "nx:record¶0", "rel": "quotes", "dst": TURN_KEY + "¶0",
                "src_level": 3, "dst_level": 1, "how": "verified"})
        for level in range(1, 7):
            db.execute(f"""CREATE VIEW fts_content_l{level} AS SELECT c.chunk_id,c.text,c.heading,d.title
                FROM chunks c JOIN docs d USING(doc_id) WHERE c.level={level} AND c.retrievable=1""")
            db.execute(f"""CREATE VIRTUAL TABLE fts_l{level} USING fts5(text,heading,title,
                content='fts_content_l{level}',content_rowid='chunk_id')""")
            db.execute(f"INSERT INTO fts_l{level}(fts_l{level}) VALUES('rebuild')")
        if bad_key:
            db.execute("UPDATE docs SET key='unknown:bad-source' WHERE doc_id=5")
        db.execute(f"PRAGMA user_version={user_version}")
        db.commit()


@pytest.mark.parametrize("user_version", [0, 2])
def test_at_a03_v2_migration_preserves_rows_states_canonical_pairs_and_typed_metadata(env, user_version):
    store = _module("memory.store")
    _v2_index(env.cfg["index_path"], user_version=user_version)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert "meta" not in _tables(db)
        docs = {r["key"]: dict(r) for r in db.execute("SELECT * FROM docs")}
        assert len(docs) == 5 and db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 5
        assert docs["nx:record"]["source_kind"] == "nexus_export"
        assert docs["nx:record"]["source_id"] == "record"
        assert docs["nx:record"]["export_state"] == "frozen"
        assert docs["nx:record"]["adjudication_state"] is None
        assert docs["wf:dock"]["export_state"] == "live"
        assert docs["claim:" + CLAIM_ID]["adjudication_state"] == "superseded"
        assert docs["ruling:DR-20261211-001"]["adjudication_state"] == "wiped"
        assert docs[TURN_KEY]["export_state"] is None and docs[TURN_KEY]["adjudication_state"] is None
        original = docs[TURN_KEY]["doc_id"]
        pairs = {r["doc_id"]: (r["canonical_doc_id"], r["canonical_chunk_index"])
                 for r in db.execute("SELECT * FROM chunks")}
        assert pairs[docs["nx:record"]["doc_id"]] == (original, 0)
        assert pairs[docs["claim:" + CLAIM_ID]["doc_id"]] == (None, None)
        manifest = store.get_manifest(db)
        assert manifest["vec_generation"] == 9 and manifest["vector_encoding"] == "f16"
        assert manifest["embed_mode"] == "keyword only"
        assert json.loads(manifest["l1_reply_pending_json"]) == ["h:pending"]
        assert json.loads(manifest["last_embed_json"]) == {"embedded": 2}
        assert json.loads(manifest["last_ingest_json"]) == {"documents": 5}
        marks = store.get_all_watermarks(db)
        assert marks["l1_history"]["cursor_int"] == 1001
        assert marks["l2_sessions"]["scan_ts"] == 1002
        assert marks["l3_nexus"]["cursor_text"] == "a" * 40
        assert marks["l3_history"]["cursor_int"] == 1003
        assert marks["l4_claims"]["cursor_text"] == "b" * 40
        assert marks["l5_desk"]["store_id"] == "desk-store"
        assert marks["l5_desk"]["cursor_int"] == 17 and marks["l5_desk"]["chain_hash"] == "chain"
        source_rows = db.execute("SELECT * FROM source_watermarks").fetchall()
        assert source_rows, "Legacy app_notes:* metadata must survive in source_watermarks"
        assert "note-signature" in json.dumps([dict(r) for r in source_rows])
        assert db.execute("SELECT count(*) FROM edges").fetchone()[0] == 1
        for level in range(1, 7):
            expected = db.execute("SELECT count(*) FROM chunks WHERE level=?", (level,)).fetchone()[0]
            assert len(db.execute(f"SELECT rowid FROM fts_l{level} WHERE fts_l{level} MATCH 'small'").fetchall()) == expected
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_at_a03_migration_failure_is_atomic_and_does_not_relabel_the_legacy_file(env):
    store = _module("memory.store")
    path = Path(env.cfg["index_path"])
    _v2_index(path, bad_key=True)
    with closing(sqlite3.connect(path)) as db:
        before = list(db.iterdump())
    with pytest.raises(ValueError):
        store.open_index(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert list(db.iterdump()) == before
        assert "source_kind" not in _columns(db, "docs")


def test_at_a03_reader_refuses_unmigrated_v2_and_is_read_only_after_migration(env):
    store = _module("memory.store")
    exception = getattr(store, "IndexMigrationRequired", None)
    assert exception is not None, "The strict reader needs IndexMigrationRequired"
    assert issubclass(exception, RuntimeError)
    _v2_index(env.cfg["index_path"])
    with pytest.raises(exception):
        store.open_reader(env.cfg)
    with closing(store.open_index(env.cfg["index_path"])):
        pass
    with closing(store.open_reader(env.cfg)) as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            db.execute("UPDATE index_manifest SET vec_generation=999")


def test_at_a03_compact_preserves_v3_metadata_and_nulls_an_excluded_integer_target(env):
    store, compact = _module("memory.store"), _module("memory.compact")
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        db.upsert_doc(_doc("nx:expired", event_ts=MS - 400 * 86400000),
                      [{"class": "body", "text": WORDS}])
        target = db.execute("SELECT doc_id FROM docs WHERE key='nx:expired'").fetchone()[0]
        db.upsert_doc(_doc("claim:" + CLAIM_ID, 4, adjudication_state="active"),
                      [{"class": "claim", "text": WORDS,
                        "canonical_doc_id": target, "canonical_chunk_index": 0}])
        store.set_watermark(db, "l4_claims", cursor_int=12, store_id="claims-store")
        store.set_source_watermark(db, "app_notes", "source", signature="kept")
        generation = store.get_manifest(db)["vec_generation"]
        db.commit()
    output = env.root / "compacted.sqlite3"
    compact.build_copy(env.cfg["index_path"], output, env.cfg, now_ms=MS)
    with closing(store.open_reader(path=output, cfg=env.cfg)) as db:
        assert {"index_manifest", "ingest_watermarks", "source_watermarks"} <= _tables(db)
        assert db.execute("SELECT key FROM docs").fetchall()[0][0] == "claim:" + CLAIM_ID
        assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 1
        assert tuple(db.execute("SELECT canonical_doc_id,canonical_chunk_index FROM chunks").fetchone()) == (None, None)
        assert store.get_watermark(db, "l4_claims")["cursor_int"] == 12
        assert store.get_source_watermark(db, "app_notes", "source")["signature"] == "kept"
        assert store.get_manifest(db)["vec_generation"] == generation + 1
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_at_a03_status_uses_manifest_and_watermarks_without_a_meta_table(env, monkeypatch):
    store, command = _module("memory.store"), _module("oc_mem")
    monkeypatch.setattr(command, "lazy", lambda *args: None)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        assert "meta" not in _tables(db)
        store.set_watermark(db, "l4_claims", cursor_int=31, store_id="claims-store")
        statements = []
        db.set_trace_callback(statements.append)
        result = command.status_data(db, env.cfg)
        assert set(result["levels"]) == {str(n) for n in range(1, 7)}
        assert not any("from meta" in sql.lower() for sql in statements)
        assert "31" in json.dumps(result)


# AT-A04: split state axes and integer canonical collapse, without vector calls.
@pytest.mark.parametrize("level,state_,history,allowed", [
    (4, "active", False, True), (4, "superseded", False, False),
    (4, "revoked", False, False), (4, "superseded", True, True),
    (5, "wiped", False, False), (5, "wiped", True, False),
    (5, "answered", False, True),
])
def test_at_a04_filters_use_adjudication_not_the_legacy_display_state(level, state_, history, allowed):
    search = _module("memory.search")
    hit = {"level": level, "event_ts": MS, "retrievable": 1, "meta": {},
           "adjudication_state": state_, "export_state": None}
    assert search.passes(hit, search.Query("small fix", history=history), {}, MS) is allowed


def test_at_a04_search_collapses_integer_canonical_chunks_and_emits_both_axes(env):
    store, search, labels = (_module("memory." + n) for n in ("store", "search", "labels"))
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        db.upsert_doc(_doc("nx:original", export_state="frozen"),
                      [{"class": "body", "text": WORDS}])
        original = db.execute("SELECT doc_id FROM docs WHERE key='nx:original'").fetchone()[0]
        db.upsert_doc(_doc("nx:copy", export_state="live"), [{"class": "body", "text": WORDS,
                      "canonical_doc_id": original, "canonical_chunk_index": 0}])
        result = search.search(db, search.Query("small sure fix", levels=[3], no_vectors=True,
                                               live=False, now_ms=MS), env.cfg)
        hits = result["levels"]["3"]
        assert len(hits) == 1 and hits[0]["ref"] == "nx:original¶0"
        assert hits[0]["export_state"] == "frozen" and hits[0]["adjudication_state"] is None
        assert hits[0]["state"] == "frozen"
        raw = store.chunk_by_doc_seq(db, original, 0)
        view = labels.hit_json(raw, now_ms=MS)
        assert view["export_state"] == "frozen" and view["adjudication_state"] is None
        db.upsert_doc(_doc("claim:" + CLAIM_ID, 4, adjudication_state="active"),
                      [{"class": "claim", "text": WORDS}])
        claim_doc = db.execute("SELECT doc_id FROM docs WHERE level=4").fetchone()[0]
        view = labels.hit_json(store.chunk_by_doc_seq(db, claim_doc, 0), now_ms=MS)
        assert view["state"] == view["adjudication_state"] == "active" and view["export_state"] is None


# AT-A05: durable schema and one-time, all-or-nothing legacy import.
def test_at_a05_claims_store_schema_and_durability_pragmas(env):
    config = json.loads((ROOT / "config/memory.json").read_text())
    assert config.get("claims_db_path") == "~/.local/state/opencode-companion/memory/claims.sqlite3"
    with _claims_store(env.cfg) as claims:
        db = _connection(claims)
        assert CLAIM_TABLES <= _tables(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        assert stat.S_IMODE(Path(env.cfg["claims_db_path"]).stat().st_mode) == 0o600
        row = db.execute("SELECT store_id,seq,schema_version FROM mem_claims_meta WHERE id=1").fetchone()
        assert row[0] and row[1] == 0 and row[2] == 1


@pytest.mark.parametrize("column,bad", [
    ("kind", "unlisted"), ("scope", "forever"), ("state", "wiped"),
    ("state", "revoked"), ("unverified", 2), ("version", 0), ("updated_seq", 0),
])
def test_at_a05_claim_constraints_reject_only_the_locked_invalid_values(env, column, bad):
    with _claims_store(env.cfg) as claims:
        db = _connection(claims)
        _seed_claim_sql(db)
        _rejects(db, f"UPDATE mem_claims SET {column}=?", (bad,))
        _rejects(db, "INSERT INTO mem_claim_supersedes VALUES(?,?)", (CLAIM_ID, CLAIM_ID))


def test_at_a05_imports_committed_claims_runs_quotes_and_programs_once(env):
    sha, _ = _legacy_claims(env)
    with _claims_store(env.cfg) as claims:
        claims.import_from_git(env.repo, Path(env.cfg["state_dir"]))
        db = _connection(claims)
        row = db.execute("SELECT claim_id,heading,state FROM mem_claims").fetchone()
        assert tuple(row) == (CLAIM_ID, "Make the small sure fix", "active")
        assert db.execute("SELECT ref,quote_text FROM mem_claim_quotes").fetchone()[1] == WORDS
        assert db.execute("SELECT program_ap FROM mem_claim_programs").fetchone()[0] == "[ap:TE5SN4]"
        assert tuple(db.execute("SELECT run_id,state FROM mem_claim_runs").fetchone()) == (RUN_ID, "finished")
        assert db.execute("SELECT day FROM mem_claim_run_days").fetchone()[0] == "2026-12-11"
        meta = tuple(db.execute("SELECT seq,imported_from_git_sha,imported_at_ms FROM mem_claims_meta").fetchone())
        assert meta[1] == sha and meta[2] is not None
        before = {name: list(db.execute(f"SELECT * FROM {name}")) for name in CLAIM_TABLES}
        again = claims.import_from_git(env.repo, Path(env.cfg["state_dir"]))
        assert again["already_imported"] is True
        assert {name: list(db.execute(f"SELECT * FROM {name}")) for name in CLAIM_TABLES} == before


@pytest.mark.parametrize("corruption", ["id", "yaml", "program", "enum"])
def test_at_a05_import_failure_names_file_and_line_and_commits_no_domain_rows(env, corruption):
    bad = _module("memory.formats").render_topic_file({
        "title": "Corrupt topic", "header": "> One invalid committed record.",
        "claims": [_claim(id="CLM-20261211-002")],
    })
    if corruption == "id":
        bad = bad.replace("CLM-20261211-002", "CLM-20261399-002")
    elif corruption == "yaml":
        bad = bad.replace("kind: rule", "kind: [unterminated")
    elif corruption == "program":
        bad = bad.replace("[ap:TE5SN4]", "[ap:!invalid]")
    else:
        bad = bad.replace("kind: rule", "kind: unknown")
    _legacy_claims(env, corrupt=bad)
    with _claims_store(env.cfg) as claims:
        with pytest.raises(ValueError) as caught:
            claims.import_from_git(env.repo, Path(env.cfg["state_dir"]))
        message = str(caught.value)
        assert "zz-corrupt.md" in message
        assert any(character.isdigit() for character in message.split("zz-corrupt.md", 1)[1]), (
            "The importer must report the corrupt file's line"
        )
        db = _connection(claims)
        for table in CLAIM_TABLES - {"mem_claims_meta"}:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("SELECT imported_from_git_sha FROM mem_claims_meta").fetchone()[0] is None


def test_at_a05_import_refuses_corrupt_cw_run_id_without_committing_the_valid_topic(env):
    _legacy_claims(env)
    run = Path(env.cfg["state_dir"]) / "claims/runs" / RUN_ID / "run.json"
    value = json.loads(run.read_text())
    value["run"] = "CW-20261399-120000"
    run.write_text(json.dumps(value))
    with _claims_store(env.cfg) as claims:
        with pytest.raises(ValueError, match="run.json"):
            claims.import_from_git(env.repo, Path(env.cfg["state_dir"]))
        db = _connection(claims)
        assert db.execute("SELECT count(*) FROM mem_claims").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM mem_claim_runs").fetchone()[0] == 0


def test_at_a05_import_legacy_is_exposed_by_the_memory_cli(env, monkeypatch, capsys):
    _legacy_claims(env)
    command = _module("oc_mem")
    # This is the same checkout-local handler the launcher dispatches, not a
    # production launcher subprocess (which intentionally loads published main).
    assert command.main(["claims", "import-legacy", "--dry-run"]) == 0
    if Path(env.cfg["claims_db_path"]).exists():
        with closing(sqlite3.connect(env.cfg["claims_db_path"])) as db:
            assert db.execute("SELECT count(*) FROM mem_claims").fetchone()[0] == 0
    capsys.readouterr()
    assert command.main(["claims", "import-legacy"]) == 0
    assert len(_disk_rows(env.cfg, "mem_claims")) == 1


# AT-A06: command writes precede S10; render appliers cannot read old Markdown.
def test_at_a06_live_add_confirm_revoke_and_horizon_commit_before_render_requests(env, monkeypatch, capsys):
    claims, writer = _module("memory.claims"), _module("memory.gitwriter")
    ids = _module("memory.ids")
    with _claims_store(env.cfg):
        pass
    monkeypatch.setattr(claims, "_now", lambda: NOW)
    monkeypatch.setattr(claims, "_ingest", lambda *args: None)
    monkeypatch.setattr(claims.seats, "caller_category", lambda: "terminal")
    _forbid_legacy(monkeypatch)
    minted, queued = [], []
    original_mint = ids.format_id

    def mint(*args, **kwargs):
        value = original_mint(*args, **kwargs)
        minted.append(value)
        return value

    monkeypatch.setattr(ids, "format_id", mint)
    for name, value in list(vars(claims).items()):
        if value is original_mint:
            monkeypatch.setattr(claims, name, mint)
    submit = writer.MemoryWriter.submit

    def observe_submit(self, kind, key, payload, **kwargs):
        rows = _disk_rows(env.cfg, "mem_claims")
        assert len(rows) == 1, "The claims transaction must be visible BEFORE S10 submission"
        action = payload.get("action") or kind
        assert action in {"render_topics", "render_horizon"}
        queued.append((action, deepcopy(rows[0])))
        return submit(self, kind, key, payload, **kwargs)

    monkeypatch.setattr(writer.MemoryWriter, "submit", observe_submit)
    monkeypatch.setattr(writer.MemoryWriter, "complete",
                        lambda self, request_id, **kw: {"commit": "noop", "result": {}})
    with closing(_module("memory.store").open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        _add_turn(db)
        draft = _claim()
        draft.update(topic_title="Small fixes", topic_header="Fix the small sure things.")
        file = env.root / "draft.yaml"
        file.write_text(yaml.safe_dump({"claims": [draft]}), encoding="utf-8")
        assert claims.cmd_claim_add(Namespace(store=db, file=str(file), json=True,
                                              dry_run=False, run=None), env.cfg) == 0
        ident = _disk_rows(env.cfg, "mem_claims")[0]["claim_id"]
        assert ids.parse_id(ident, expected_kind="CLM").canonical == ident
        assert ident in minted
        assert queued[-1][0] == "render_topics"
        assert queued[-1][1]["state"] == "active"
        assert claims.cmd_claim_confirm(Namespace(store=db, id=ident, claim_id=ident,
                                                  by_turn=TURN_REF, json=True), env.cfg) == 0
        assert queued[-1][1]["last_confirmed_at"] is not None
        assert claims.cmd_claim_revoke(Namespace(store=db, id=ident, claim_id=ident,
                    by_turn=TURN_REF, reason="Replaced by a current decision.", json=True), env.cfg) == 0
        assert queued[-1][1]["state"] == "revoked" and queued[-1][1]["revoked_at"]
        assert claims.cmd_claims_horizon(Namespace(store=db, run=None, json=True), env.cfg) == 0
        assert queued[-1][0] == "render_horizon"
        sequences = [row["updated_seq"] for action, row in queued if action == "render_topics"]
        assert sequences == sorted(set(sequences))
        capsys.readouterr()
        assert claims.cmd_claims_list(Namespace(state="all", topic=None, json=True), env.cfg) == 0
        assert ident in capsys.readouterr().out


def test_at_a06_digest_bundle_is_typed_not_yaml_reparsed(env):
    claims = _module("memory.claims")
    with closing(_module("memory.store").open_index(env.cfg["index_path"])) as db:
        _add_turn(db)
        bundle = claims.build_digest(db, "2026-12-11", company_pattern="small sure")
        assert is_dataclass(bundle) and type(bundle).__name__ == "DigestBundle"
        assert bundle.day == "2026-12-11" and bundle.turns == 1
        assert isinstance(bundle.characters, int) and bundle.characters >= len(WORDS)
        assert bundle.company is True and WORDS in bundle.markdown


def test_at_a06_claim_writer_run_and_finish_use_durable_run_rows_and_h19_ids(env, monkeypatch, capsys):
    claims, ids = _module("memory.claims"), _module("memory.ids")
    with _claims_store(env.cfg):
        pass
    monkeypatch.setattr(claims, "_now", lambda: NOW)
    monkeypatch.setattr(claims, "_ingest", lambda *args: None)
    monkeypatch.setattr(claims, "latest_published_root", lambda *args: ROOT, raising=False)
    monkeypatch.setattr(claims.seats, "caller_category", lambda: "terminal")
    _forbid_legacy(monkeypatch)
    minted = []
    format_run_id = ids.format_run_id

    def mint(*args, **kwargs):
        value = format_run_id(*args, **kwargs)
        minted.append(value)
        return value

    monkeypatch.setattr(ids, "format_run_id", mint)
    for name, value in list(vars(claims).items()):
        if value is format_run_id:
            monkeypatch.setattr(claims, name, mint)

    def launch(kind, folder, first_message, **kwargs):
        rows = _disk_rows(env.cfg, "mem_claim_runs")
        assert len(rows) == 1 and rows[0]["state"] in {"starting", "running"}
        assert rows[0]["run_id"] in minted, "The run must be durable before its seat launches"
        sid = "ses_fixture12345678"
        if callable(first_message):
            first_message(sid)
        return {"execution_id": sid}

    monkeypatch.setattr(claims.seats, "start_seat", launch)
    with closing(_module("memory.store").open_index(env.cfg["index_path"])) as db:
        _add_turn(db)
        assert claims.cmd_claims_run(Namespace(store=db, since="1d", no_wait=True, json=True), env.cfg) == 0
        capsys.readouterr()
        run = _disk_rows(env.cfg, "mem_claim_runs")[0]
        assert ids.parse_id(run["run_id"], expected_kind="CW").canonical == run["run_id"]
        assert run["state"] == "running" and run["session_id"] == "ses_fixture12345678"
        assert claims.cmd_claims_finish(Namespace(store=db, run=run["run_id"], json=True), env.cfg) == 0
        finished = _disk_rows(env.cfg, "mem_claim_runs")[0]
        assert finished["state"] == "finished" and finished["finished_at_ms"] is not None


@pytest.mark.parametrize("action", ["render_topics", "render_horizon"])
def test_at_a06_s10_renders_from_sqlite_and_records_the_real_git_commit(env, monkeypatch, action):
    writer = _module("memory.gitwriter")
    with _claims_store(env.cfg) as claims:
        _seed_claim_sql(_connection(claims), heading="SQLite is the authority")
    _forbid_legacy(monkeypatch)
    # Existing S10 kinds are retained unless the implementation registers the
    # action itself. The action and durable render ledger are the contract.
    registry = getattr(writer, "_MEMORY_APPLIERS", {})
    kind = action if action in registry else "claim" if action == "render_topics" else "horizon"
    mw = writer.MemoryWriter(env.repo.path, Path(env.cfg["state_dir"]))
    request = mw.submit(kind, "acceptance:" + action, {
        "action": action, "topic": "small-fixes", "target_slug": "small-fixes",
        "topics": ["small-fixes"], "slugs": ["small-fixes"],
        "claims_db_path": env.cfg["claims_db_path"], "now_iso": NOW.isoformat(),
        "by": "terminal", "reason": "Acceptance render from SQLite.",
    })
    done = mw.complete(request["id"])
    assert done["commit"] == env.repo.head()
    rel = "memory/claims/small-fixes.md" if action == "render_topics" else "memory/horizon.md"
    rendered = env.repo.show(rel)
    assert rendered and "SQLite is the authority" in rendered
    rows = _disk_rows(env.cfg, "mem_s10_applied_requests")
    entry = next(r for r in rows if r["request_id"] == request["id"])
    assert entry["action"] == action and entry["git_sha"] == done["commit"]
    assert entry["applied_at_ms"] is not None


# AT-A07: restoring another claims store is a full reconciliation, not a Git scan.
def test_at_a07_ingest_is_incremental_by_store_and_seq_and_ignores_markdown(env, monkeypatch):
    store, ingest = _module("memory.store"), _module("memory.l45_files")
    with _claims_store(env.cfg) as claims:
        db = _connection(claims)
        _seed_claim_sql(db, heading="First database wording")
        identity = db.execute("SELECT store_id FROM mem_claims_meta").fetchone()[0]
    _commit_files(env.repo, {"memory/claims/decoy.md": "# Only a Git decoy\n\nNot a claim.\n"})
    forbidden = _forbid_legacy(monkeypatch)
    monkeypatch.setattr(ingest, "GitRead", forbidden, raising=False)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as index:
        args = Namespace(store=index, full=False, now_ms=MS)
        ingest.ingest_claims(args, env.cfg)
        assert index.execute("SELECT title FROM docs WHERE level=4").fetchone()[0] == "First database wording"
        watermark = store.get_watermark(index, "l4_claims")
        assert watermark["store_id"] == identity and watermark["cursor_int"] == 1
        _commit_files(env.repo, {"memory/claims/decoy.md": "# Changed Git decoy\n\nStill not authority.\n"})
        ingest.ingest_claims(args, env.cfg)
        assert index.execute("SELECT count(*) FROM docs WHERE level=4").fetchone()[0] == 1
        with closing(sqlite3.connect(env.cfg["claims_db_path"])) as db:
            db.execute("UPDATE mem_claims SET heading=?,updated_seq=2,version=version+1,updated_at_ms=?",
                       ("Immediate SQLite change", MS + 1))
            db.execute("UPDATE mem_claims_meta SET seq=2")
            db.commit()
        ingest.ingest_claims(args, env.cfg)
        assert index.execute("SELECT title FROM docs WHERE level=4").fetchone()[0] == "Immediate SQLite change"
        assert store.get_watermark(index, "l4_claims")["cursor_int"] == 2
        # A restored store can have a smaller sequence. The identity, not a
        # monotone sequence assumption across stores, forces the rescan.
        with closing(sqlite3.connect(env.cfg["claims_db_path"])) as db:
            db.execute("UPDATE mem_claims_meta SET store_id='restored-store',seq=1")
            db.execute("UPDATE mem_claims SET heading='Restored database wording',updated_seq=1")
            db.commit()
        ingest.ingest_claims(args, env.cfg)
        assert index.execute("SELECT title FROM docs WHERE level=4").fetchone()[0] == "Restored database wording"
        assert store.get_watermark(index, "l4_claims")["store_id"] == "restored-store"
        assert store.get_watermark(index, "l4_claims")["cursor_int"] == 1
        with closing(sqlite3.connect(env.cfg["claims_db_path"])) as db:
            db.execute("UPDATE mem_claims SET heading='Explicit full reconciliation'")
            db.commit()
        args.full = True
        ingest.ingest_claims(args, env.cfg)
        assert index.execute("SELECT title FROM docs WHERE level=4").fetchone()[0] == "Explicit full reconciliation"


# AT-A08 through AT-A11: real catalog, marked vault, restore and SQLite census.
P_ASSET = {
    "name": "Memory claims database", "kind": "sqlite", "criticality": "critical",
    "retention_domain": "memory", "shrink_policy": "strict",
    "source": ".local/state/opencode-companion/memory/claims.sqlite3", "folder": "claims",
    "level": 1, "required": True, "tiers": ["6h", "daily"],
    "retention": {"6h": 4, "daily": 14, "weekly": 4},
    "restore": {
        "in_place_enabled": True,
        "units": ["oc-mem-claims.service", "oc-mem-claims.timer",
                  "oc-mem-ingest.service", "oc-mem-ingest.timer"],
        "locks": [".local/state/opencode-companion/memory/claims/run.lock",
                  ".local/state/opencode-companion/memory/ingest.lock"],
        "stop": "systemctl --user stop oc-mem-claims.timer oc-mem-claims.service oc-mem-ingest.timer oc-mem-ingest.service",
        "start": "systemctl --user start oc-mem-claims.timer oc-mem-ingest.timer",
    },
}


def _backup_catalog(tmp_path, *, declared=False):
    catalog = _module("backup.catalog")
    value = json.loads((ROOT / "config/backup.json").read_text())
    value.update(home=str(tmp_path / "home"), local_root=str(tmp_path / "vault"),
                 state_dir=str(tmp_path / "backup-state"), library_root=None,
                 decisions_dir=str(tmp_path / "decisions"), stage_reserve_bytes=0)
    Path(value["home"]).mkdir(exist_ok=True)
    if not declared:
        value["groups"] = {"P": deepcopy(P_ASSET), "M": value["groups"]["M"]}
    path = tmp_path / "backup-config.json"
    path.write_text(json.dumps(value))
    return catalog.load_catalog(path, Path(value["decisions_dir"]))


def test_at_a08_declared_group_p_is_dedicated_sqlite_and_group_a_never_covers_it(tmp_path):
    catalog = _backup_catalog(tmp_path, declared=True)
    assert "P" in catalog.groups, "The durable claims store needs dedicated backup Group P"
    asset = catalog.groups["P"]
    assert asset.kind == "sqlite" and asset.folder == "claims"
    assert asset.retention_domain == "memory" and asset.tiers == ("6h", "daily")
    assert asset.restore["in_place_enabled"] is True
    assert asset.criticality == "critical" and asset.shrink_policy == "strict"
    assert any(s.endswith("memory/claims.sqlite3") for s in asset.sources)
    assert all(a.folder != "claims" for g, a in catalog.groups.items() if g != "P")
    assert catalog.groups["M"].folder == "memory"
    assert catalog.groups["M"].raw["retention"] == {"newest": 1}
    assert asset.raw["retention"] == {"6h": 4, "daily": 14, "weekly": 4}
    assert set(P_ASSET["restore"]["units"]) <= set(asset.restore["units"])
    assert set(P_ASSET["restore"]["locks"]) <= set(asset.restore["locks"])
    target = P_ASSET["source"]
    for source in catalog.groups["A"].effective_sources:
        assert not (fnmatch.fnmatchcase(target, source) or target.startswith(source.rstrip("/") + "/")), (
            f"Group A overlaps claims.sqlite3 through {source}"
        )
    assert target not in catalog.groups["S"].effective_sources


def test_at_a09_group_p_online_snapshot_guarded_delete_and_restore(tmp_path, monkeypatch):
    catalog = _backup_catalog(tmp_path)
    vault = _module("backup.vault")
    vault.init_vaults(catalog)
    zones = vault.zones(catalog)
    source = catalog.home / P_ASSET["source"]
    source.parent.mkdir(parents=True)
    with closing(sqlite3.connect(source)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE claims_fixture(id INTEGER PRIMARY KEY,body TEXT)")
        db.execute("INSERT INTO claims_fixture VALUES(1,?)", (WORDS,))
        db.commit()
        snapshot = vault.sqlite_snapshot(source, "P", catalog, zones["stage"])
    assert snapshot["quick_check"] == "ok"
    staged = Path(snapshot["staged"])
    assert staged.name.startswith("P-")
    with closing(sqlite3.connect(staged)) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert db.execute("SELECT body FROM claims_fixture").fetchone()[0] == WORDS
    name = "20261211T1200Z-6h-claims"
    folder = zones["snapshots"].container / name
    folder.mkdir()
    packed = folder / "P.sqlite3.gz"
    with gzip.open(packed, "wb") as sink:
        sink.write(staged.read_bytes())
    checksum = hashlib.sha256(packed.read_bytes()).hexdigest()
    entry = {"status": "ok", "held_in": name, "mode": "packed", "kind": "sqlite",
             "bytes": staged.stat().st_size,
             "packed": [{"file": packed.name, "sha256": checksum, "bytes": packed.stat().st_size}]}
    (folder / "receipt.json").write_text(json.dumps({"groups": {"P": entry},
        "checksums": {packed.name: checksum}, "started_at": "2026-12-11T12:00:00Z"}))
    # The same staged artifact must pass the real stage-zone name guard.
    assert vault.guarded_delete(staged, zones["stage"], catalog) is True
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE claims_fixture SET body='Changed after the backup'")
        db.commit()
    monkeypatch.setattr(vault, "owner_running", lambda *a, **k: [])
    restored = vault.restore_in_place(catalog, "P", name, now=NOW)
    assert restored["quick_check"] == restored["quick_check_in_place"] == "ok"
    with closing(sqlite3.connect(source)) as db:
        assert db.execute("SELECT body FROM claims_fixture").fetchone()[0] == WORDS
    assert restored["moved_aside"]
    assert vault.guarded_delete(folder, zones["snapshots"], catalog) is True
    assert not folder.exists()


def test_at_a09_retention_uses_group_p_ladder_without_bloating_group_m(tmp_path):
    catalog, engine = _backup_catalog(tmp_path), _module("backup.engine")
    start = datetime(2026, 10, 25, tzinfo=timezone.utc)  # Sunday: explicit weekly firsts.
    snapshots, p_rows, m_rows = [], [], []
    for day in range(40):
        for hour in (0, 6, 12, 18):
            at = start + timedelta(days=day, hours=hour)
            name = at.strftime("%Y%m%dT%H%MZ") + "-6h-claims"
            row = {"name": name, "at": at, "tier": "6h", "label": "claims",
                   "receipt": {"groups": {"P": {"status": "ok"}}}}
            snapshots.append(row)
            p_rows.append(row)
        at = start + timedelta(days=day, hours=5)
        row = {"name": at.strftime("%Y%m%dT%H%MZ") + "-daily-memory", "at": at,
               "tier": "daily", "label": "memory", "receipt": {"groups": {"M": {"status": "ok"}}}}
        snapshots.append(row)
        m_rows.append(row)
    snapshots.sort(key=lambda row: row["at"])
    plan = engine.plan_thinning(snapshots, catalog, timezone.utc)
    expected_p = {row["name"] for row in p_rows[-4:]}
    expected_p |= {p_rows[day * 4]["name"] for day in range(26, 40)}
    # Four most recent Sunday buckets, taking the first snapshot in each.
    expected_p |= {p_rows[day * 4]["name"] for day in (14, 21, 28, 35)}
    kept_p = {row["name"] for row in p_rows if row["name"] in plan["keep"]}
    kept_m = {row["name"] for row in m_rows if row["name"] in plan["keep"]}
    assert kept_p == expected_p
    assert kept_m == {m_rows[-1]["name"]}


def test_at_a09_restore_help_discovers_enabled_sqlite_groups_from_the_catalog(tmp_path):
    catalog, vault = _backup_catalog(tmp_path), _module("backup.vault")
    with pytest.raises(vault.GuardError) as caught:
        vault.restore_in_place(catalog, "unknown", "unused")
    assert "P" in str(caught.value).replace(",", " ").replace(")", " ").split(), (
        "The in-place SQLite group list must include enabled Group P dynamically"
    )


def test_at_a10_census_declares_claims_and_engine_and_excludes_claim_sidecars():
    lines = {row["id"]: row for row in json.loads((ROOT / "config/census.json").read_text())["lines"]}
    assert "store:memory-claims" in lines
    claims = lines["store:memory-claims"]
    assert claims["kind"] == "sqlite" and claims["backup_group"] == "P"
    assert claims["paths"] == ["~/.local/state/opencode-companion/memory/claims.sqlite3"]
    assert claims["way"] == "windowed" and claims["line"] == 500_000_000
    assert claims["judged_from"] == "now" and claims["owner"] == "b196a429"
    assert lines["store:engine"]["backup_group"] == "N"
    assert "~/.local/state/opencode-companion/memory/claims.sqlite3*" in lines["store:memory-state"]["exclude"]


@pytest.mark.parametrize("group", ["N", "P", "Z"])
@pytest.mark.parametrize("form", ["mapping", "catalog", "default catalog"])
def test_at_a11_tables_discovers_every_sqlite_group_and_reads_real_backups(tmp_path, monkeypatch, group, form):
    census, catalog_mod = _module("oc_census"), _module("backup.catalog")
    from dataclasses import replace
    catalog = _backup_catalog(tmp_path)
    groups = {g: replace(catalog.groups["P"], group=g, folder=g.lower()) for g in ("N", "P", "Z")}
    catalog = replace(catalog, groups=groups)
    root = catalog.local_root
    folder = root / "snapshots/20261211T1200Z-6h-claims"
    folder.mkdir(parents=True)
    source = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE claim_rows(id INTEGER PRIMARY KEY,body TEXT)")
        db.executemany("INSERT INTO claim_rows(body) VALUES(?)", [(WORDS,)] * 20)
        db.execute("CREATE INDEX claims_body ON claim_rows(body)")
        db.commit()
        expected = dict(db.execute("SELECT name,sum(pgsize) FROM dbstat GROUP BY name"))
    for letter in groups:
        with gzip.open(folder / f"{letter}.sqlite3.gz", "wb") as sink:
            sink.write(source.read_bytes())
    (folder / "receipt.json").write_text(json.dumps({"groups": {
        g: {"status": "ok", "held_in": folder.name} for g in groups}}))
    mapping = {"local_root": str(root), "groups": {
        **{g: {"kind": "sqlite"} for g in groups}, "A": {"kind": "tree"},
        "G": {"kind": "nodes"}, "S": {"kind": "tree"}}}
    monkeypatch.setattr(catalog_mod, "load_catalog", lambda *args, **kwargs: catalog)
    config = mapping if form == "mapping" else catalog if form == "catalog" else None
    result = census.tables({"id": "store:fixture", "backup_group": group}, backup_config=config,
                           cache=tmp_path / "census-cache")
    assert {row["name"]: row["bytes"] for row in result["objects"]} == expected
    assert result["backup"].endswith(f"{group}.sqlite3.gz")
    assert not list((tmp_path / "census-cache").iterdir())
    helper = getattr(census, "_sqlite_backup_groups", None)
    assert callable(helper)
    discovered, local_root = helper(config)
    assert discovered == {"N", "P", "Z"} and local_root == root


@pytest.mark.parametrize("group", ["A", "G", "S"])
def test_at_a11_tables_ignores_non_sqlite_groups(tmp_path, group):
    census = _module("oc_census")
    assert census.tables({"id": "store:not-sqlite", "backup_group": group},
                         backup_config={"local_root": str(tmp_path / "absent"),
                                        "groups": {group: {"kind": "tree"}}}) == {}
