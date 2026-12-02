"""Rebuildable SQLite memory index, spec rev 1 §2.6.

open_index(path, cfg=None) returns Index, a sqlite3.Connection with Row results.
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

import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE docs(
  doc_id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,
  level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 6),
  author TEXT NOT NULL,
  kind TEXT NOT NULL,
  title TEXT, session TEXT, program TEXT, ap TEXT, path TEXT,
  event_ts INTEGER NOT NULL,
  modified_ts INTEGER,
  ingested_ts INTEGER NOT NULL,
  state TEXT,
  content_sha TEXT NOT NULL,
  page_sha TEXT NOT NULL,
  meta_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX docs_level_ts ON docs(level, event_ts);
CREATE INDEX docs_program ON docs(program);
CREATE INDEX docs_session ON docs(session);
CREATE TABLE chunks(
  chunk_id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES docs(doc_id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  level INTEGER NOT NULL,
  class TEXT NOT NULL,
  retrievable INTEGER NOT NULL,
  text TEXT NOT NULL,
  heading TEXT,
  norm_sha TEXT NOT NULL,
  canonical_ref TEXT,
  UNIQUE(doc_id, seq));
CREATE INDEX chunks_norm ON chunks(norm_sha);
CREATE TABLE vec(
  chunk_id INTEGER PRIMARY KEY REFERENCES chunks(chunk_id) ON DELETE CASCADE,
  space TEXT NOT NULL,
  model TEXT NOT NULL,
  v BLOB NOT NULL);
CREATE TABLE edges(
  src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,
  src_level INTEGER, dst_level INTEGER,
  how TEXT NOT NULL,
  ts INTEGER, meta_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(src, rel, dst));
CREATE INDEX edges_dst ON edges(dst, rel);
"""
DOC_COLUMNS = ("key", "level", "author", "kind", "title", "session", "program", "ap", "path",
               "event_ts", "modified_ts", "ingested_ts", "state", "content_sha", "page_sha", "meta_json")
JOINED = """SELECT c.*, d.key AS doc_key, d.key AS key, d.author, d.kind, d.title,
 d.session, d.program, d.ap, d.path, d.event_ts, d.modified_ts, d.state, d.meta_json,
 d.content_sha, d.page_sha FROM chunks c JOIN docs d ON d.doc_id=c.doc_id"""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def json_text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


class Index(sqlite3.Connection):
    config: dict
    live_info: dict

    def upsert_doc(self, doc, chunks, edges=()):
        return upsert_doc(self, doc, chunks, edges)

    def chunk_by_ref(self, ref):
        return chunk_by_ref(self, ref)

    def doc_text(self, ref):
        return doc_text(self, ref)

    def get_meta(self, key, default=None):
        return get_meta(self, key, default)

    def set_meta(self, key, value):
        return set_meta(self, key, value)

    def add_edges(self, edges):
        return add_edges(self, edges)


def open_index(path: Path | str | None = None, *, cfg: dict | None = None) -> Index:
    """Open one local index in WAL mode, creating the locked schema on first use."""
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
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone() is None:
        db.executescript(SCHEMA)
        for level in range(1, 7):
            db.execute(f"""CREATE VIRTUAL TABLE fts_l{level} USING fts5(
                text, heading, title, tokenize='unicode61 remove_diacritics 2')""")
        set_meta(db, "schema_version", "1")
        db.commit()
    return db


def get_meta(db, key: str, default=None):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(db, key: str, value):
    db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))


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


def delete_doc(db, key: str):
    row = db.execute("SELECT doc_id,level FROM docs WHERE key=?", (key,)).fetchone()
    if row is None:
        return
    db.execute(f"DELETE FROM fts_l{row['level']} WHERE rowid IN "
               "(SELECT chunk_id FROM chunks WHERE doc_id=?)", (row["doc_id"],))
    db.execute("""DELETE FROM edges WHERE (src=? OR substr(src,1,?)=?)
                  AND how IN ('mechanical','explicit','verified')""", (key, len(key) + 1, key + "¶"))
    # Stamp edges point into the doc and are owned by its ingestion.
    db.execute("DELETE FROM edges WHERE dst=? AND rel='appears_in' AND how='mechanical'", (key,))
    db.execute("DELETE FROM docs WHERE doc_id=?", (row["doc_id"],))


# @beacon[
#   id=opc-memory@upsert_doc,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Atomically replaces a changed document with labelled chunks and FTS rows; drops old vectors and rebuilds source-owned mechanical explicit and verified edges. Equal content hashes write nothing.,
# ]
def upsert_doc(db, doc: dict, chunks: list[dict], edges=()) -> bool:
    """Write one source document in a savepoint; the caller owns the outer commit."""
    from memory.quote import normalize
    d = dict(doc)
    chunks = [dict(c) for c in chunks]
    d.setdefault("content_sha", digest(json_text(chunks)))
    d.setdefault("page_sha", digest("\n\n".join(c["text"] for c in chunks)))
    old = db.execute("SELECT content_sha FROM docs WHERE key=?", (d["key"],)).fetchone()
    if old and old[0] == d["content_sha"]:
        return False
    d.setdefault("ingested_ts", int(time.time() * 1000))
    d["meta_json"] = json_text(d.get("meta_json", d.get("meta", {})))
    db.execute("SAVEPOINT upsert_doc")
    try:
        delete_doc(db, d["key"])
        cur = db.execute(f"INSERT INTO docs({','.join(DOC_COLUMNS)}) VALUES "
                         f"({','.join('?' for _ in DOC_COLUMNS)})", [d.get(k) for k in DOC_COLUMNS])
        for pos, chunk in enumerate(chunks):
            seq = chunk.get("seq", pos)
            cls = chunk.get("class", chunk.get("class_", "program"))
            retrieve = int(chunk.get("retrievable", cls != "context"))
            cur_chunk = db.execute("""INSERT INTO chunks
                (doc_id,seq,level,class,retrievable,text,heading,norm_sha,canonical_ref)
                VALUES(?,?,?,?,?,?,?,?,?)""", (cur.lastrowid, seq, d["level"], cls, retrieve,
                chunk["text"], chunk.get("heading"), chunk.get("norm_sha") or digest(normalize(chunk["text"])),
                chunk.get("canonical_ref")))
            if retrieve:
                db.execute(f"INSERT INTO fts_l{d['level']}(rowid,text,heading,title) VALUES(?,?,?,?)",
                           (cur_chunk.lastrowid, chunk["text"], chunk.get("heading"), d.get("title")))
        add_edges(db, edges)
        if old:
            set_meta(db, "vec_generation", int(get_meta(db, "vec_generation", 0)) + 1)
        db.execute("RELEASE upsert_doc")
    except BaseException:
        db.execute("ROLLBACK TO upsert_doc")
        db.execute("RELEASE upsert_doc")
        raise
    return True
