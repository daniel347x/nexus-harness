"""Rebuildable SQLite memory index, schema v3.

open_index(path, cfg=None) returns Index, a sqlite3.Connection with Row results. A
new file gets the v3 schema; an existing v2 file is migrated atomically.
open_reader(cfg=None, path=None) opens an EXISTING v3 index read-only: no DDL, no
journal_mode write, no commit and no incremental vacuum, and any other schema
version raises IndexMigrationRequired instead of reading a half-old file.
Both index.upsert_doc(doc, chunks, edges) and upsert_doc(index, doc, chunks, edges)
are supported. Documents and chunks are dictionaries using the SQL column names.
Chunks may omit seq (source order), norm_sha and retrievable; edges may omit
how (mechanical), ts and meta_json. Upsert returns True only when bytes changed.
chunk_by_ref returns a joined dictionary, including doc_key, ref and parsed meta.
doc_text joins non-context paragraphs in source order, never the Manager context.
Each chunk has one live vector row. Its named space identifies the model and
width; converting spaces replaces that row, never combines coordinates.
"""
from __future__ import annotations

from collections import defaultdict, deque
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def trim_heap():
    """Best-effort release of freed glibc arenas; no required behavior on other platforms."""
    if sys.platform != "linux":
        return
    try:
        import ctypes
        trim = ctypes.CDLL("libc.so.6").malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (OSError, AttributeError):
        pass


SCHEMA = """
CREATE TABLE index_manifest(
  id INTEGER PRIMARY KEY CHECK(id = 1),
  schema_version INTEGER NOT NULL CHECK(schema_version = 3),
  vector_encoding TEXT NOT NULL DEFAULT 'f16',
  vec_generation INTEGER NOT NULL DEFAULT 0 CHECK(vec_generation >= 0),
  embed_mode TEXT NOT NULL DEFAULT 'not built yet',
  l1_filter_version TEXT,
  l1_reply_version TEXT,
  l1_reply_pending_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(l1_reply_pending_json)),
  last_embed_json TEXT CHECK(last_embed_json IS NULL OR json_valid(last_embed_json)),
  last_ingest_json TEXT CHECK(last_ingest_json IS NULL OR json_valid(last_ingest_json)),
  updated_ts INTEGER NOT NULL);
CREATE TABLE ingest_watermarks(
  level_scope TEXT PRIMARY KEY CHECK(level_scope IN (
    'l1_history','l2_sessions','l3_history','l3_nexus',
    'l4_claims','l5_desk','l6_docks','app_notes')),
  cursor_int INTEGER,
  cursor_text TEXT,
  store_id TEXT,
  chain_hash TEXT,
  rebuild_in_progress INTEGER NOT NULL DEFAULT 0 CHECK(rebuild_in_progress IN (0, 1)),
  scan_ts INTEGER,
  last_counts_json TEXT CHECK(last_counts_json IS NULL OR json_valid(last_counts_json)),
  updated_ts INTEGER NOT NULL);
CREATE TABLE source_watermarks(
  source_scope TEXT NOT NULL,
  source_key TEXT NOT NULL,
  signature TEXT,
  payload_json TEXT CHECK(payload_json IS NULL OR json_valid(payload_json)),
  updated_ts INTEGER NOT NULL,
  PRIMARY KEY(source_scope, source_key));
CREATE TABLE docs(
  doc_id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,
  source_kind TEXT NOT NULL CHECK(source_kind IN (
    'history','app_note','reply_context','workflowy','nexus_export','claim','ruling')),
  source_id TEXT NOT NULL CHECK(length(source_id) > 0),
  level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 6),
  author TEXT NOT NULL,
  kind TEXT NOT NULL,
  title TEXT, session TEXT, program TEXT, ap TEXT, path TEXT,
  event_ts INTEGER NOT NULL,
  modified_ts INTEGER,
  ingested_ts INTEGER NOT NULL,
  export_state TEXT CHECK(export_state IS NULL OR export_state IN ('live','frozen')),
  adjudication_state TEXT CHECK(adjudication_state IS NULL OR adjudication_state IN (
    'active','superseded','revoked','answered','wiped')),
  content_sha TEXT NOT NULL,
  page_sha TEXT NOT NULL,
  meta_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(meta_json)),
  UNIQUE(source_kind, source_id));
CREATE INDEX docs_level_ts ON docs(level, event_ts);
CREATE INDEX docs_program ON docs(program);
CREATE INDEX docs_session ON docs(session);
CREATE INDEX docs_source ON docs(source_kind, source_id);
CREATE INDEX docs_level_adj ON docs(level, adjudication_state);
CREATE INDEX IF NOT EXISTS docs_level_path ON docs(level, path);
CREATE TABLE chunks(
  chunk_id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES docs(doc_id) ON DELETE CASCADE,
  seq INTEGER NOT NULL CHECK(seq >= 0),
  level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 6),
  class TEXT NOT NULL,
  retrievable INTEGER NOT NULL CHECK(retrievable IN (0, 1)),
  text TEXT NOT NULL,
  heading TEXT,
  norm_sha TEXT NOT NULL,
  canonical_doc_id INTEGER,
  canonical_chunk_index INTEGER,
  CHECK((canonical_doc_id IS NULL) = (canonical_chunk_index IS NULL)
    AND (canonical_doc_id IS NULL OR canonical_chunk_index >= 0)),
  UNIQUE(doc_id, seq),
  FOREIGN KEY(canonical_doc_id, canonical_chunk_index)
    REFERENCES chunks(doc_id, seq) ON DELETE SET NULL);
CREATE INDEX chunks_norm ON chunks(norm_sha);
CREATE INDEX chunks_canonical ON chunks(canonical_doc_id, canonical_chunk_index)
  WHERE canonical_doc_id IS NOT NULL;
CREATE TABLE vec(
  chunk_id INTEGER PRIMARY KEY REFERENCES chunks(chunk_id) ON DELETE CASCADE,
  space TEXT NOT NULL,
  model TEXT NOT NULL,
  v BLOB NOT NULL,
  page_sha TEXT);
CREATE TABLE edges(
  src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,
  src_level INTEGER, dst_level INTEGER,
  how TEXT NOT NULL,
  ts INTEGER, meta_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(src, rel, dst));
CREATE INDEX edges_dst ON edges(dst, rel);
"""
EMBED_SCHEMA = """CREATE TABLE IF NOT EXISTS embedding_docs(
  doc_key TEXT NOT NULL REFERENCES docs(key) ON DELETE CASCADE,
  space TEXT NOT NULL,
  embedded_ts INTEGER,
  observed_sha TEXT,
  refresh_sha TEXT,
  refresh_ts INTEGER,
  PRIMARY KEY(doc_key,space))"""
DOC_COLUMNS = ("key", "source_kind", "source_id", "level", "author", "kind", "title", "session",
               "program", "ap", "path", "event_ts", "modified_ts", "ingested_ts", "export_state",
               "adjudication_state", "content_sha", "page_sha", "meta_json")
JOINED = """SELECT c.*, d.key AS doc_key, d.key AS key, d.source_kind, d.source_id, d.author, d.kind,
 d.title, d.session, d.program, d.ap, d.path, d.event_ts, d.modified_ts, d.export_state,
 d.adjudication_state, d.meta_json, d.content_sha, d.page_sha
 FROM chunks c JOIN docs d ON d.doc_id=c.doc_id"""
SCHEMA_VERSION = 3
_MANIFEST_COLUMNS = frozenset({"vector_encoding", "vec_generation", "embed_mode", "l1_filter_version",
                               "l1_reply_version", "l1_reply_pending_json", "last_embed_json",
                               "last_ingest_json", "updated_ts"})
_WATERMARK_COLUMNS = ("cursor_int", "cursor_text", "store_id", "chain_hash",
                      "rebuild_in_progress", "scan_ts", "last_counts_json")
_UNSET = object()


class IndexMigrationRequired(RuntimeError):
    """The reader refuses a memory index whose schema version is not the current one."""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


class Index(sqlite3.Connection):
    config: dict
    live_info: dict
    read_only: bool = False

    def upsert_doc(self, doc, chunks, edges=()):
        return upsert_doc(self, doc, chunks, edges)

    def chunk_by_ref(self, ref):
        return chunk_by_ref(self, ref)

    def doc_text(self, ref):
        return doc_text(self, ref)

    def add_edges(self, edges):
        return add_edges(self, edges)

    # @beacon[
    #   id=opc-memory@commit_and_reclaim,
    #   slice_labels=opc-memory,opc-desk-rulings,
    #   kind=ast,
    #   comment=Commits, then on a converted file (auto_vacuum incremental) returns every freed page at once with PRAGMA incremental_vacuum, a write. Only a writer's commit reaches it: a read-only open_reader connection has read_only set, so this refuses before writing, and an unconverted file reclaims nothing and is never rewritten.,
    # ]
    def commit(self):
        """Return committed free pages on converted files; never rewrite old ones; refuse on a reader."""
        if getattr(self, "read_only", False):
            raise sqlite3.OperationalError("read-only memory index connection cannot commit")
        super().commit()
        if self.execute("PRAGMA auto_vacuum").fetchone()[0] == 2:
            self.execute("PRAGMA incremental_vacuum").fetchall()


# @beacon[
#   id=opc-memory@open_index,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=The one read-write opener creates or atomically migrates the schema-v3 index under WAL with incremental reclaim and idempotently adds docs_level_path for indexed L3 path reads without a version bump. Index.commit can wait on another writer and reclaim converted files; strictly read-only callers use open_reader instead.,
# ]
def open_index(path: Path | str | None = None, *, cfg: dict | None = None) -> Index:
    """Open or migrate v3 and ensure its additive level/path index without changing the version."""
    if path is None:
        from memory.config import load
        cfg = cfg or load()
        path = cfg["index_path"]
    if str(path) != ":memory:":
        path = Path(path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), factory=Index, timeout=10)
    db.row_factory = sqlite3.Row
    db.config, db.live_info = cfg or {}, {"on": False, "reason": "not requested"}
    fresh = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='docs'").fetchone() is None
    if fresh:
        # SQLite needs this before the first table, not after the file is filled.
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
    db.execute("PRAGMA journal_mode=WAL")
    if fresh:
        from memory.codec import ENCODING
        db.executescript(SCHEMA)
        create_fts(db)
        db.execute("INSERT INTO index_manifest(id,schema_version,vector_encoding,vec_generation,"
                   "embed_mode,updated_ts) VALUES(1,?,?,0,'not built yet',?)",
                   (SCHEMA_VERSION, ENCODING, int(time.time() * 1000)))
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        db.commit()
    else:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        legacy_meta = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None
        if version < SCHEMA_VERSION or legacy_meta:
            migrate_v2_to_v3(db)
    # The pragma is silently ignored inside a transaction, so every branch commits first.
    db.execute("PRAGMA foreign_keys=ON")
    # NULL witnesses adopt existing vectors as current until their document changes.
    if "page_sha" not in {r["name"] for r in db.execute("PRAGMA table_info(vec)")}:
        db.execute("ALTER TABLE vec ADD COLUMN page_sha TEXT")
    db.execute(EMBED_SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS docs_level_path ON docs(level, path)")
    db.commit()
    return db


# @beacon[
#   id=opc-memory@open_reader,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Opens an existing memory index with mode=ro and query_only using the same Index read interface and cfg; no DDL journal_mode change commit or incremental vacuum on open. A file whose PRAGMA user_version is not 3 is refused with IndexMigrationRequired, so no reader ever falls back to v2 meta, docs.state or canonical_ref, and a missing file is never created.,
# ]
def open_reader(cfg: dict | None = None, *, path: Path | str | None = None, timeout: float = 10.0) -> Index:
    """Open an existing index read-only; never creates, migrates, checkpoints or reclaims."""
    if path is None:
        path = (cfg or {}).get("index_path")
        if path is None:
            from memory.config import load
            path = load()["index_path"]
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"no memory index at {resolved}")
    db = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, factory=Index, timeout=timeout)
    db.row_factory = sqlite3.Row
    db.config, db.live_info = cfg or {}, {"on": False, "reason": "not requested"}
    db.read_only = True
    db.execute("PRAGMA query_only = ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        db.close()
        raise IndexMigrationRequired(
            f"memory index at {resolved} is schema version {version}; schema v{SCHEMA_VERSION} is required")
    return db


def create_fts(db):
    """Each external content view projects one level's retrievable chunks."""
    for level in range(1, 7):
        db.execute(f"""CREATE VIEW fts_content_l{level} AS
            SELECT c.chunk_id,c.text,c.heading,d.title FROM chunks c JOIN docs d USING(doc_id)
            WHERE c.level={level} AND c.retrievable=1""")
        db.execute(f"""CREATE VIRTUAL TABLE fts_l{level} USING fts5(
            text, heading, title, content='fts_content_l{level}', content_rowid='chunk_id',
            tokenize='unicode61 remove_diacritics 2')""")


def _int_or_none(value):
    """One legacy meta value as an INTEGER column, or None when it was never a number."""
    if value is None or value == "":
        return None
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _json_or_none(value):
    """One legacy meta value as valid JSON text, or None when it was not JSON."""
    if not isinstance(value, str):
        return None
    try:
        json.loads(value)
    except ValueError:
        return None
    return value


def _json_field(value, field: str):
    """One field of a legacy JSON object, or the raw value when it was not an object."""
    parsed = _json_or_none(value)
    if parsed is None:
        return value
    found = json.loads(parsed)
    return found.get(field) if isinstance(found, dict) else value


def get_manifest(db) -> dict:
    """The one index_manifest row: schema version, encoding, generation and ingest receipts."""
    row = db.execute("SELECT * FROM index_manifest WHERE id=1").fetchone()
    if row is None:
        raise ValueError("memory index has no index_manifest row")
    return dict(row)


def update_manifest(db, **fields) -> dict:
    """Update named index_manifest columns, refusing any name the table does not carry."""
    unknown = set(fields) - _MANIFEST_COLUMNS
    if unknown:
        raise ValueError(f"unknown index_manifest column(s): {sorted(unknown)}")
    values = dict(fields)
    values.setdefault("updated_ts", int(time.time() * 1000))
    assignments = ",".join(f"{name}=?" for name in values)
    db.execute(f"UPDATE index_manifest SET {assignments} WHERE id=1", list(values.values()))
    return get_manifest(db)


def bump_vec_generation(db) -> int:
    """Advance the one vector generation a reader compares its matrices against."""
    db.execute("UPDATE index_manifest SET vec_generation = vec_generation + 1, updated_ts = ? WHERE id = 1",
               (int(time.time() * 1000),))
    return int(db.execute("SELECT vec_generation FROM index_manifest WHERE id=1").fetchone()[0])


def get_watermark(db, level_scope: str) -> dict | None:
    """One level's ingest watermark, or None before its first run."""
    from memory import vocab
    vocab.validate_enum(level_scope, vocab.load_vocab().ingest_scopes, "level_scope")
    row = db.execute("SELECT * FROM ingest_watermarks WHERE level_scope=?", (level_scope,)).fetchone()
    return dict(row) if row else None


def set_watermark(db, level_scope: str, *, cursor_int=_UNSET, cursor_text=_UNSET, store_id=_UNSET,
                  chain_hash=_UNSET, rebuild_in_progress=_UNSET, scan_ts=_UNSET,
                  last_counts_json=_UNSET) -> dict:
    """Merge the named fields of one level's watermark onto whatever it already holds."""
    from memory import vocab
    vocab.validate_enum(level_scope, vocab.load_vocab().ingest_scopes, "level_scope")
    supplied = {"cursor_int": cursor_int, "cursor_text": cursor_text, "store_id": store_id,
                "chain_hash": chain_hash, "rebuild_in_progress": rebuild_in_progress,
                "scan_ts": scan_ts, "last_counts_json": last_counts_json}
    current = get_watermark(db, level_scope) or {}
    row = {name: current.get(name) for name in _WATERMARK_COLUMNS}
    for name, value in supplied.items():
        if value is not _UNSET:
            row[name] = value
    if row["rebuild_in_progress"] is None:
        row["rebuild_in_progress"] = 0
    row["updated_ts"] = int(time.time() * 1000)
    columns = ("level_scope", *_WATERMARK_COLUMNS, "updated_ts")
    db.execute("INSERT INTO ingest_watermarks(" + ",".join(columns) + ") VALUES("
               + ",".join("?" for _ in columns) + ") ON CONFLICT(level_scope) DO UPDATE SET "
               + ",".join(f"{name}=excluded.{name}" for name in (*_WATERMARK_COLUMNS, "updated_ts")),
               [level_scope, *(row[name] for name in _WATERMARK_COLUMNS), row["updated_ts"]])
    return get_watermark(db, level_scope)


def get_all_watermarks(db) -> dict[str, dict]:
    """Every level watermark that has ever run, keyed by its closed scope name."""
    return {row["level_scope"]: dict(row)
            for row in db.execute("SELECT * FROM ingest_watermarks ORDER BY level_scope")}


def get_source_watermark(db, source_scope: str, source_key: str) -> dict | None:
    """One per-source signature or payload receipt, or None before its first read."""
    row = db.execute("SELECT * FROM source_watermarks WHERE source_scope=? AND source_key=?",
                     (source_scope, source_key)).fetchone()
    return dict(row) if row else None


def set_source_watermark(db, source_scope: str, source_key: str, *, signature=None,
                         payload_json=None) -> dict:
    """Record one source's signature and optional payload under its scope."""
    db.execute("""INSERT INTO source_watermarks(source_scope,source_key,signature,payload_json,updated_ts)
        VALUES(?,?,?,?,?) ON CONFLICT(source_scope,source_key) DO UPDATE SET
        signature=excluded.signature,payload_json=excluded.payload_json,updated_ts=excluded.updated_ts""",
               (source_scope, source_key, signature, payload_json, int(time.time() * 1000)))
    return get_source_watermark(db, source_scope, source_key)


def delete_source_watermark(db, source_scope: str, source_key: str) -> None:
    """Forget one source's receipt so its next read is treated as new."""
    db.execute("DELETE FROM source_watermarks WHERE source_scope=? AND source_key=?",
               (source_scope, source_key))


def chunk_by_doc_seq(db, doc_id: int, seq: int) -> dict | None:
    """The joined row one integer canonical pair names, or None when it no longer exists."""
    return row_dict(db.execute(JOINED + " WHERE c.doc_id=? AND c.seq=?",
                               (int(doc_id), int(seq))).fetchone())


# @beacon[
#   id=opc-memory@migrate_v2_to_v3,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=One atomic BEGIN IMMEDIATE transaction that upgrades a v2 index to schema v3: validates every legacy document key first, splits docs.state into export_state and adjudication_state, resolves string canonical refs into the integer composite pair, rebuilds the tables, FTS and indexes, and translates every legacy meta row into the typed manifest, ingest watermarks and source watermarks. Individual statements only, never executescript, so any failure rolls back to a byte-identical v2 file.,
# ]
def migrate_v2_to_v3(db) -> None:
    """Upgrade a v2 index to schema v3 in one transaction; a failure leaves the file untouched."""
    from memory import vocab

    def exists(name: str) -> bool:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type=? AND name=?",
                          ("table", name)).fetchone() is not None

    def view_exists(name: str) -> bool:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type=? AND name=?",
                          ("view", name)).fetchone() is not None

    def rows(table: str) -> list[dict]:
        return [dict(row) for row in db.execute(f"SELECT * FROM {table}")]

    if db.in_transaction:
        db.commit()
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            legacy_meta = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM meta")} \
                if exists("meta") else {}
            old_docs = rows("docs")
            old_chunks = rows("chunks")
            old_vectors = rows("vec") if exists("vec") else []
            old_embedded = rows("embedding_docs") if exists("embedding_docs") else []
            edge_rows = rows("edges") if exists("edges") else None
            # Every key is validated before a single table is touched, so a bad key
            # rolls the whole migration back with the file byte-identical.
            key_to_doc = {}
            for doc in old_docs:
                doc["source_kind"], doc["source_id"] = vocab.split_doc_key(doc["key"])
                key_to_doc[doc["key"]] = doc["doc_id"]
            chunk_pairs = {(row["doc_id"], row["seq"]) for row in old_chunks}
            for level in range(1, 7):
                if view_exists(f"fts_content_l{level}"):
                    db.execute(f"DROP VIEW fts_content_l{level}")
                if exists(f"fts_l{level}"):
                    db.execute(f"DROP TABLE fts_l{level}")
            for name in ("vec", "embedding_docs", "edges", "chunks", "docs", "meta"):
                if exists(name):
                    db.execute(f"DROP TABLE {name}")
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute(EMBED_SCHEMA)
            create_fts(db)
            doc_columns = [r["name"] for r in db.execute("PRAGMA table_info(docs)")]
            for doc in old_docs:
                state = doc.get("state")
                doc["export_state"] = (state if doc["level"] in (3, 6)
                                       and state in ("live", "frozen") else None)
                doc["adjudication_state"] = (state if doc["level"] in (4, 5)
                                             and state in ("active", "superseded", "revoked",
                                                           "answered", "wiped") else None)
                db.execute(f"INSERT INTO docs({','.join(doc_columns)}) VALUES("
                           + ",".join("?" for _ in doc_columns) + ")",
                           [doc.get(column) for column in doc_columns])
            chunk_columns = [r["name"] for r in db.execute("PRAGMA table_info(chunks)")]
            for chunk in old_chunks:
                pair = (None, None)
                ref = chunk.get("canonical_ref")
                if ref:
                    target_key, _, target_seq = str(ref).rpartition("¶")
                    target_id = key_to_doc.get(target_key)
                    if target_seq.isdigit() and target_id is not None and (
                            target_id, int(target_seq)) in chunk_pairs:
                        pair = (target_id, int(target_seq))
                chunk["canonical_doc_id"], chunk["canonical_chunk_index"] = pair
                db.execute(f"INSERT INTO chunks({','.join(chunk_columns)}) VALUES("
                           + ",".join("?" for _ in chunk_columns) + ")",
                           [chunk.get(column) for column in chunk_columns])
            for table, entries in (("vec", old_vectors), ("embedding_docs", old_embedded)):
                if not entries:
                    continue
                columns = [r["name"] for r in db.execute(f"PRAGMA table_info({table})")]
                db.executemany(f"INSERT INTO {table}({','.join(columns)}) VALUES("
                               + ",".join("?" for _ in columns) + ")",
                               [[entry.get(column) for column in columns] for entry in entries])
            if edge_rows:
                columns = [r["name"] for r in db.execute("PRAGMA table_info(edges)")]
                db.executemany(f"INSERT OR REPLACE INTO edges({','.join(columns)}) VALUES("
                               + ",".join("?" for _ in columns) + ")",
                               [[entry.get(column) for column in columns] for entry in edge_rows])
            now_ms = int(time.time() * 1000)
            manifest = {
                "id": 1, "schema_version": SCHEMA_VERSION,
                "vector_encoding": legacy_meta.get("vector_encoding") or "f16",
                "vec_generation": _int_or_none(legacy_meta.get("vec_generation")) or 0,
                "embed_mode": legacy_meta.get("embed_mode") or "not built yet",
                "l1_filter_version": legacy_meta.get("l1_filter_version"),
                "l1_reply_version": legacy_meta.get("l1_reply_version"),
                "l1_reply_pending_json": legacy_meta.get("l1_reply_pending") or "[]",
                "last_embed_json": legacy_meta.get("last_embed"),
                "last_ingest_json": legacy_meta.get("last_ingest"),
                "updated_ts": now_ms,
            }
            columns = [r["name"] for r in db.execute("PRAGMA table_info(index_manifest)")]
            db.execute(f"INSERT INTO index_manifest({','.join(columns)}) VALUES("
                       + ",".join("?" for _ in columns) + ")",
                       [manifest.get(column) for column in columns])
            marks: dict[str, dict] = {}

            def mark(scope: str, **fields) -> None:
                kept = {name: value for name, value in fields.items() if value is not None}
                if kept:
                    marks.setdefault(scope, {}).update(kept)

            mark("l1_history", cursor_int=_int_or_none(legacy_meta.get("l1_archived_at")),
                 last_counts_json=_json_or_none(legacy_meta.get("last_l1_ingest")))
            mark("l2_sessions", scan_ts=_int_or_none(legacy_meta.get("l2_scan_at")))
            mark("l3_nexus", cursor_text=legacy_meta.get("l3_commit"))
            mark("l3_history", cursor_int=_int_or_none(legacy_meta.get("l3_history_archived_at")),
                 last_counts_json=_json_or_none(legacy_meta.get("last_l3_history_ingest")))
            mark("l4_claims", cursor_text=(legacy_meta.get("l4_commit")
                                          or legacy_meta.get("l45_commit")))
            mark("l5_desk", store_id=legacy_meta.get("l5_desk_store_id"),
                 cursor_int=_int_or_none(legacy_meta.get("l5_desk_seq")),
                 chain_hash=legacy_meta.get("l5_desk_chain_hash"),
                 rebuild_in_progress=_int_or_none(legacy_meta.get("l5_desk_rebuild_in_progress")))
            mark("l6_docks", cursor_text=legacy_meta.get("l6_commit"),
                 scan_ts=_int_or_none(legacy_meta.get("l6_scan_at")))
            mark("app_notes", scan_ts=_int_or_none(legacy_meta.get("app_notes_scan_at")),
                 last_counts_json=_json_or_none(legacy_meta.get("app_notes_last")))
            for scope, fields in marks.items():
                set_watermark(db, scope, **fields)
            sources: dict[tuple[str, str], dict] = {}
            for key, value in legacy_meta.items():
                if key.startswith("app_notes:"):
                    sources[("app_notes", key[len("app_notes:"):])] = {
                        "signature": _json_field(value, "signature"),
                        "payload_json": _json_or_none(value)}
                elif key.startswith("app_note_root:"):
                    sources[("app_note_root", key[len("app_note_root:"):])] = {
                        "signature": value, "payload_json": None}
                elif key.startswith("app_note:"):
                    sources[("app_notes", key)] = {
                        "signature": None, "payload_json": _json_or_none(value)}
                elif key.startswith("l2_archive:"):
                    sources[("l2_archive", key[len("l2_archive:"):])] = {
                        "signature": value, "payload_json": None}
            for (scope, source_key), fields in sources.items():
                set_source_watermark(db, scope, source_key, **fields)
            for level in range(1, 7):
                db.execute(f"INSERT INTO fts_l{level}(fts_l{level}) VALUES('rebuild')")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    finally:
        db.execute("PRAGMA foreign_keys=ON")
    remaining = db.execute("PRAGMA foreign_key_check").fetchall()
    if remaining:
        raise ValueError(f"migrated memory index violates {len(remaining)} foreign key(s)")


def row_dict(row) -> dict | None:
    if row is None:
        return None
    hit = dict(row)
    if "doc_key" in hit and "seq" in hit:
        hit["ref"] = f"{hit['doc_key']}¶{hit['seq']}"
    hit["meta"] = json.loads(hit.get("meta_json") or "{}")
    return hit


def chunk_by_ref(db, ref: str) -> dict | None:
    """Resolve one chunk ref; a document key alone selects its first retrievable row."""
    key, sep, seq = ref.rpartition("¶")
    if sep and seq.isdigit():
        row = db.execute(JOINED + " WHERE d.key=? AND c.seq=?", (key, int(seq))).fetchone()
    else:
        row = db.execute(JOINED + " WHERE d.key=? ORDER BY c.retrievable DESC,c.seq LIMIT 1",
                         (ref,)).fetchone()
    return row_dict(row)


def doc_text(db, ref: str) -> str:
    key = ref.rsplit("¶", 1)[0]
    rows = db.execute("""SELECT c.text FROM chunks c JOIN docs d USING(doc_id)
                        WHERE d.key=? AND c.class!='context' ORDER BY c.seq""", (key,))
    return "\n\n".join(row[0] for row in rows)


def add_edges(db, edges):
    for item in edges:
        e = dict(item)
        db.execute("""INSERT OR REPLACE INTO edges
            (src,rel,dst,src_level,dst_level,how,ts,meta_json) VALUES(?,?,?,?,?,?,?,?)""",
            (e["src"], e["rel"], e["dst"], e.get("src_level"), e.get("dst_level"),
             e.get("how", "mechanical"), e.get("ts"),
             json_text(e.get("meta_json", e.get("meta", {})))))


def _fts_is_external(db, level: int) -> bool:
    """Whether one level's FTS index is an external-content table (the v3 shape)."""
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                     (f"fts_l{level}",)).fetchone()
    return bool(row and "content=" in (row[0] or ""))


def delete_doc(db, key: str, *, all_edges: bool = False):
    row = db.execute("SELECT doc_id,level FROM docs WHERE key=?", (key,)).fetchone()
    if row is None:
        return
    if _fts_is_external(db, row["level"]):
        # External-content deletes need the OLD token values, before cascading
        # chunks or replacing the document's title; a plain fts5 index refuses that
        # command and takes a rowid delete instead. Never the other way round: a
        # rowid delete on external content corrupts the index.
        db.execute(f"""INSERT INTO fts_l{row['level']}(fts_l{row['level']},rowid,text,heading,title)
            SELECT 'delete',c.chunk_id,c.text,c.heading,d.title
            FROM chunks c JOIN docs d USING(doc_id) WHERE c.doc_id=? AND c.retrievable=1""",
            (row["doc_id"],))
    else:
        db.execute(f"DELETE FROM fts_l{row['level']} WHERE rowid IN "
                   "(SELECT chunk_id FROM chunks WHERE doc_id=?)", (row["doc_id"],))
    prefix = key + "¶"
    upper = key + chr(ord("¶") + 1)
    if all_edges:
        # Whole-document pruning removes declared edges and incoming links via indexed range scans.
        db.execute("DELETE FROM edges WHERE src=? OR (src>=? AND src<?)", (key, prefix, upper))
        db.execute("""DELETE FROM edges WHERE (dst=? OR (dst>=? AND dst<?))
                      AND rel IN ('appears_in','copy_of','reply_context')""", (key, prefix, upper))
    else:
        db.execute("""DELETE FROM edges WHERE (src=? OR (src>=? AND src<?))
                      AND how IN ('mechanical','explicit','verified')""", (key, prefix, upper))
        # Stamp edges point into the doc and are owned by its ingestion.
        db.execute("DELETE FROM edges WHERE dst=? AND rel='appears_in' AND how='mechanical'", (key,))
    # Clear both integer halves of every canonical pair naming this document, so the
    # composite foreign key never has to reach across the delete.
    db.execute("""UPDATE chunks SET canonical_doc_id=NULL, canonical_chunk_index=NULL
                  WHERE canonical_doc_id=?""", (row["doc_id"],))
    db.execute("DELETE FROM docs WHERE doc_id=?", (row["doc_id"],))


# @beacon[
#   id=opc-memory@upsert_doc,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Replaces current documents and their external full-text entries; retains L3-L6 vectors by text digest class and retrievability without holding old chunk text, preserving either storage encoding while L1-L2 refresh immediately. Derives and validates source identity, refuses retired state and canonical_ref fields, writes resolving integer canonical pairs and bumps the manifest vector generation.,
# ]
def upsert_doc(db, doc: dict, chunks: list[dict], edges=()) -> bool:
    """Replace current text and postings; retain hourly-level vectors without keeping old text copies."""
    from memory import vocab
    from memory.quote import normalize
    d = dict(doc)
    chunks = [dict(c) for c in chunks]
    if "state" in d:
        raise ValueError("legacy doc field 'state' is retired; use export_state or adjudication_state")
    for chunk in chunks:
        if "canonical_ref" in chunk:
            raise ValueError("legacy chunk field 'canonical_ref' is retired; "
                             "use canonical_doc_id and canonical_chunk_index")
    if d.get("key") is not None:
        derived_kind, derived_id = vocab.split_doc_key(d["key"])
        if d.get("source_kind") is not None and d["source_kind"] != derived_kind:
            raise ValueError("doc source_kind mismatches key")
        if d.get("source_id") is not None and d["source_id"] != derived_id:
            raise ValueError("doc source_id mismatches key")
        d["source_kind"], d["source_id"] = derived_kind, derived_id
    else:
        d["key"] = vocab.format_doc_key(d["source_kind"], d["source_id"])
    d.setdefault("content_sha", digest(json_text(chunks)))
    d.setdefault("page_sha", digest("\n\n".join(c["text"] for c in chunks)))
    old = db.execute("SELECT * FROM docs WHERE key=?", (d["key"],)).fetchone()
    if old and old["content_sha"] == d["content_sha"]:
        return False
    d.setdefault("ingested_ts", int(time.time() * 1000))
    d["meta_json"] = json_text(d.get("meta_json", d.get("meta", {})))
    db.execute("SAVEPOINT upsert_doc")
    try:
        retained = defaultdict(deque)
        cadence = [dict(r) for r in db.execute(
            "SELECT * FROM embedding_docs WHERE doc_key=?", (d["key"],))]
        if old:
            from memory.spaces import SPACES
            from memory.codec import index_sizes
            seeded = {r["space"] for r in cadence}
            for row in db.execute("""SELECT c.text,c.class,c.retrievable,v.*
                    FROM chunks c JOIN vec v USING(chunk_id) WHERE c.doc_id=? ORDER BY c.seq""",
                    (old["doc_id"],)):
                if d["level"] == old["level"] and d["level"] not in (1, 2):
                    retained[(digest(row["text"]), row["class"], row["retrievable"])].append(
                        {"space": row["space"], "model": row["model"], "v": row["v"],
                         "page_sha": row["page_sha"] or old["page_sha"]})
                space = SPACES.get(row["space"])
                if (space and row["space"] not in seeded and row["model"] == space.model
                        and len(row["v"]) in index_sizes(db, space.dimensions)):
                    # Legacy vectors predate cadence receipts. Their last source
                    # ingestion is a lower bound on when they were embedded.
                    cadence.append({"doc_key": d["key"], "space": space.name,
                        "embedded_ts": old["ingested_ts"], "observed_sha": old["page_sha"],
                        "refresh_sha": None, "refresh_ts": None})
                    seeded.add(space.name)
        delete_doc(db, d["key"])
        cur = db.execute(f"INSERT INTO docs({','.join(DOC_COLUMNS)}) VALUES "
                         f"({','.join('?' for _ in DOC_COLUMNS)})", [d.get(k) for k in DOC_COLUMNS])
        doc_id = cur.lastrowid
        canonical = []
        for pos, chunk in enumerate(chunks):
            seq = chunk.get("seq", pos)
            cls = chunk.get("class", chunk.get("class_", "program"))
            retrieve = int(chunk.get("retrievable", cls != "context"))
            cur_chunk = db.execute("""INSERT INTO chunks
                (doc_id,seq,level,class,retrievable,text,heading,norm_sha)
                VALUES(?,?,?,?,?,?,?,?)""", (doc_id, seq, d["level"], cls, retrieve,
                chunk["text"], chunk.get("heading"), chunk.get("norm_sha") or digest(normalize(chunk["text"]))))
            pair = (chunk.get("canonical_doc_id"), chunk.get("canonical_chunk_index"))
            if (pair[0] is None) != (pair[1] is None):
                raise ValueError("chunk canonical_doc_id and canonical_chunk_index are set together")
            if pair[0] is not None:
                canonical.append((cur_chunk.lastrowid, int(pair[0]), int(pair[1])))
            if retrieve:
                db.execute(f"INSERT INTO fts_l{d['level']}(rowid,text,heading,title) VALUES(?,?,?,?)",
                            (cur_chunk.lastrowid, chunk["text"], chunk.get("heading"), d.get("title")))
                previous = retained[(digest(chunk["text"]), cls, retrieve)]
                if previous:
                    vector = previous.popleft()
                    db.execute("INSERT INTO vec(chunk_id,space,model,v,page_sha) VALUES(?,?,?,?,?)",
                        (cur_chunk.lastrowid, vector["space"], vector["model"],
                         vector["v"], vector["page_sha"]))
        # A pair inherited from a replaced document names the old row id; a pair that no
        # longer resolves is written empty, and the readers rebuild it through edges.copy_of.
        old_doc_id = old["doc_id"] if old else None
        for chunk_id, target_id, target_seq in canonical:
            if target_id == old_doc_id:
                target_id = doc_id
            if db.execute("SELECT 1 FROM chunks WHERE doc_id=? AND seq=?",
                          (target_id, target_seq)).fetchone():
                db.execute("""UPDATE chunks SET canonical_doc_id=?, canonical_chunk_index=?
                              WHERE chunk_id=?""", (target_id, target_seq, chunk_id))
        for row in cadence:
            db.execute("""INSERT INTO embedding_docs
                (doc_key,space,embedded_ts,observed_sha,refresh_sha,refresh_ts) VALUES(?,?,?,?,?,?)""",
                tuple(row[k] for k in ("doc_key", "space", "embedded_ts", "observed_sha",
                                      "refresh_sha", "refresh_ts")))
        add_edges(db, edges)
        if old:
            bump_vec_generation(db)
        db.execute("RELEASE upsert_doc")
    except BaseException:
        db.execute("ROLLBACK TO upsert_doc")
        db.execute("RELEASE upsert_doc")
        raise
    return True
