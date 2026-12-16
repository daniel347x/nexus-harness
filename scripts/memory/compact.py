"""Explicit M1 copy-and-re-encode conversion with per-level windows; never called by ingest.

The live command is an operator act, with no other memory caller during the
Manager-picked quiet moment. A copy proof takes neither timer nor ingest lock.
Aged-out documents above level 1 leave whole according to retention_days; level 1
(Dan's own words) is never windowed.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from memory import codec, search, store, units
from memory.spaces import SPACES

L1_SEARCHES = (
    "No shadow. Just bring it live.",
    "if the fix is only one reordered line, why didn't it just go and make the fix?",
    "My entire day, all day, every day, is just answering stupid little questions",
    "memory",
    "Manager-Session-227",
)
TABLES = ("index_manifest", "ingest_watermarks", "source_watermarks", "docs", "chunks",
          "edges", "embedding_docs", "vec")
_META_TABLES = frozenset({"index_manifest", "ingest_watermarks", "source_watermarks"})
BATCH_ROWS = 1000


def reader(path, cfg=None):
    resolved = Path(path).resolve()
    db = sqlite3.connect(resolved.as_uri() + "?mode=ro",
                         uri=True, factory=store.Index)
    db.row_factory = sqlite3.Row
    db.config, db.live_info = cfg or {}, {"on": False, "reason": "copy proof"}
    db.read_only = True
    db.execute("PRAGMA query_only = ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != store.SCHEMA_VERSION:
        db.close()
        raise store.MemorySchemaMismatch(
            f"memory_schema_mismatch: {resolved} has PRAGMA user_version={version}; expected {store.SCHEMA_VERSION}")
    return db


def measure(db):
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    objects = {r[0]: r[1] for r in db.execute(
        "SELECT name,sum(pgsize) FROM dbstat GROUP BY name ORDER BY name")}
    levels = {}
    for level in range(1, 7):
        chunks = db.execute("""SELECT count(*),coalesce(sum(retrievable),0),
            coalesce(sum(length(cast(text AS BLOB))),0) FROM chunks WHERE level=?""", (level,)).fetchone()
        vec = db.execute("""SELECT count(*),coalesce(sum(length(v.v)),0)
            FROM vec v JOIN chunks c USING(chunk_id) WHERE c.level=?""", (level,)).fetchone()
        levels[str(level)] = {
            "documents": db.execute("SELECT count(*) FROM docs WHERE level=?", (level,)).fetchone()[0],
            "chunks": chunks[0], "retrievable": chunks[1], "text_bytes": chunks[2],
            "vectors": vec[0], "vector_payload_bytes": vec[1],
            "fts_bytes": sum(size for name, size in objects.items() if name.startswith(f"fts_l{level}_")),
        }
    text = sum(row["text_bytes"] for row in levels.values())
    return {"bytes": pages * page_size, "live_bytes": (pages - free) * page_size,
            "page_size": page_size, "page_count": pages, "freelist_count": free,
            "auto_vacuum": db.execute("PRAGMA auto_vacuum").fetchone()[0],
            "tables": objects, "levels": levels, "text_bytes": text,
            "index_to_text": pages * page_size / text if text else None}


def counts(db):
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in TABLES if table not in _META_TABLES}


def level_counts(db, level: int) -> dict:
    return {
        "docs": db.execute("SELECT count(*) FROM docs WHERE level=?", (level,)).fetchone()[0],
        "chunks": db.execute("SELECT count(*) FROM chunks WHERE level=?", (level,)).fetchone()[0],
        "vec": db.execute("SELECT count(*) FROM vec v JOIN chunks c USING(chunk_id) WHERE c.level=?",
                          (level,)).fetchone()[0],
    }


def answers(db, cfg, now):
    return [search.search(db, search.Query(question, levels=[1], no_vectors=True,
                                          history=True, live=False, top=3, now_ms=now),
                          cfg)["levels"]["1"] for question in L1_SEARCHES]


def temporary_file(parent, prefix):
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=parent)
    os.close(fd)
    return Path(name)


def remove_temporary(path):
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def sync_file(path):
    with Path(path).open("rb") as file:
        os.fsync(file.fileno())


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _doc_key_of(ref: str | None) -> str:
    return ref.rsplit("¶", 1)[0] if ref else ""


def copy_rows(source, target, table, *, excluded_doc_ids=frozenset(), excluded_doc_keys=frozenset(),
              excluded_chunk_ids=frozenset()):
    columns = store.TABLE_COLUMNS[table]
    sql = f"INSERT OR REPLACE INTO {table}({','.join(columns)}) VALUES(" + ",".join("?" for _ in columns) + ")"
    source_encoding = store.get_manifest(source)["vector_encoding"] if table == "vec" else None
    cursor = source.execute(f"SELECT * FROM {table}")
    copied = 0
    while rows := cursor.fetchmany(BATCH_ROWS):
        if table == "index_manifest":
            values = dict(rows[0]) if rows else None
            if values:
                values["schema_version"] = store.SCHEMA_VERSION
                values["vector_encoding"] = codec.ENCODING
                values["updated_ts"] = int(time.time() * 1000)
                rows = [tuple(values[column] for column in columns)]
        elif table == "docs" and excluded_doc_ids:
            rows = [row for row in rows if row["doc_id"] not in excluded_doc_ids]
        elif table == "chunks" and excluded_doc_ids:
            filtered = []
            for row in rows:
                if row["doc_id"] in excluded_doc_ids:
                    continue
                if row["canonical_doc_id"] is not None and row["canonical_doc_id"] in excluded_doc_ids:
                    values = dict(row)
                    values["canonical_doc_id"] = None
                    values["canonical_chunk_index"] = None
                    filtered.append(tuple(values[column] for column in columns))
                else:
                    filtered.append(row)
            rows = filtered
        elif table == "edges" and excluded_doc_keys:
            rows = [
                row for row in rows
                if _doc_key_of(row["src"]) not in excluded_doc_keys
                and not (row["rel"] in ("appears_in", "copy_of", "reply_context")
                         and _doc_key_of(row["dst"]) in excluded_doc_keys)
            ]
        elif table == "embedding_docs" and excluded_doc_keys:
            rows = [row for row in rows if row["doc_key"] not in excluded_doc_keys]
        elif table == "vec":
            encoded = []
            for row in rows:
                if excluded_chunk_ids and row["chunk_id"] in excluded_chunk_ids:
                    continue
                values = dict(row)
                space = SPACES.get(row["space"])
                dimensions = (space.dimensions if space else 1024 if row["space"] == "pplx-ctx-1024"
                              else len(row["v"]) * 2 if source_encoding == codec.ENCODING
                              else len(row["v"]) // 2)
                values["v"] = codec.pack(row["v"], dimensions)
                encoded.append(tuple(values[column] for column in columns))
            rows = encoded
        if rows:
            target.executemany(sql, rows)
            target.commit()
            copied += len(rows)
    return copied


# @beacon[
#   id=opc-memory@build_compact_copy,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Copies the schema-v3 metadata tables, documents, chunks, edges and vectors in batches into a new incremental-vacuum file, leaving out aged-out documents above level 1 whole, nulling an integer canonical pair whose document is excluded, re-encoding vectors and rebuilding external-content FTS; PRAGMA foreign_key_check, quick_check, unwindowed-level preservation and fixed level-one searches precede atomic publication, and the copy's vector generation is bumped once.,
# ]
def build_copy(source, destination, cfg, *, now_ms: int | None = None):
    """Prove a new compact windowed file while leaving the read-only source untouched."""
    from memory import retention
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = temporary_file(destination.parent, destination.name + ".compact-")
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    started = time.monotonic()
    window_table = retention.windows(cfg)
    try:
        with closing(reader(source, cfg)) as old:
            old.execute("BEGIN")
            before, original_counts = measure(old), counts(old)
            unwindowed = [lvl for lvl, days in window_table.items() if days is None]
            before_unwindowed = {lvl: level_counts(old, lvl) for lvl in unwindowed}
            before_answers = answers(old, cfg, now)
            excluded_doc_ids: set[int] = set()
            excluded_doc_keys: set[str] = set()
            pruned_by_level = {str(lvl): 0 for lvl in range(1, 7)}
            for row in old.execute("SELECT doc_id, key, level, event_ts, modified_ts FROM docs"):
                if retention.is_expired(row["level"], row["event_ts"], row["modified_ts"], now, cfg):
                    excluded_doc_ids.add(row["doc_id"])
                    excluded_doc_keys.add(row["key"])
                    pruned_by_level[str(row["level"])] += 1
            excluded_chunk_ids: set[int] = set()
            if excluded_doc_ids:
                for row in old.execute("SELECT chunk_id, doc_id FROM chunks"):
                    if row["doc_id"] in excluded_doc_ids:
                        excluded_chunk_ids.add(row["chunk_id"])
            copied_counts = {}
            with closing(store.open_index(temporary, cfg=cfg)) as new:
                # A whole-table copy can name a chunk a later batch inserts, so the copy
                # runs unenforced and PRAGMA foreign_key_check proves the finished file.
                new.execute("PRAGMA foreign_keys=OFF")
                for table in TABLES:
                    n = copy_rows(old, new, table, excluded_doc_ids=excluded_doc_ids,
                                  excluded_doc_keys=excluded_doc_keys,
                                  excluded_chunk_ids=excluded_chunk_ids)
                    if table not in _META_TABLES:
                        copied_counts[table] = n
                new.execute("PRAGMA foreign_keys=ON")
                broken = new.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise ValueError(f"converted index violates {len(broken)} foreign key(s)")
                store.bump_vec_generation(new)
                for level in range(1, 7):
                    new.execute(f"INSERT INTO fts_l{level}(fts_l{level}) VALUES('rebuild')")
                    new.execute(f"INSERT INTO fts_l{level}(fts_l{level}) VALUES('optimize')")
                new.commit()
                check = [r[0] for r in new.execute("PRAGMA quick_check")]
                if check != ["ok"]:
                    raise ValueError("converted index quick_check failed")
                after_answers = answers(new, cfg, now)
                if before_answers != after_answers:
                    raise ValueError("fixed level 1 search changed")
                if counts(new) != copied_counts:
                    raise ValueError("converted index row counts changed")
                for lvl in unwindowed:
                    if level_counts(new, lvl) != before_unwindowed[lvl]:
                        raise ValueError(f"unwindowed level {lvl} row counts changed")
                new.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                after = measure(new)
        sync_file(temporary)
        os.replace(temporary, destination)
        sync_directory(destination.parent)
        return {"source": str(source), "destination": str(destination),
                "window": retention.window_summary(cfg), "encoding": codec.ENCODING,
                "pruned": {"documents": len(excluded_doc_ids), "chunks": len(excluded_chunk_ids),
                           "by_level": pruned_by_level},
                "quick_check": check, "counts": copied_counts, "original_counts": original_counts,
                "before": before, "after": after,
                "level_1_searches": [{"question": question, "now_ms": now, "before": before_hit,
                                      "after": after_hit}
                                     for question, before_hit, after_hit in zip(
                                         L1_SEARCHES, before_answers, after_answers)],
                "seconds": round(time.monotonic() - started, 3)}
    finally:
        remove_temporary(temporary)


# @beacon[
#   id=opc-memory@compact_index,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Explicit operator conversion stops and restarts both memory timers through the X-12 registry-declared managers, drains the existing ingest lock, retains a complete read-only-source backup, proves the new compact file and swaps atomically; copy proofs touch neither timers nor the configured live index.,
# ]
def run(args, cfg, *, registry_path=None):
    """Convert in the operator's quiet moment, using the unit owner's registry manager routing."""
    if args.copy:
        return build_copy(Path(args.copy).expanduser(), Path(args.output).expanduser(), cfg)
    pair_managers = units._resolve_managers(registry_path=registry_path)
    timer_groups = [
        (manager, tuple(timer for timer in units.TIMERS if pair_managers[timer] == manager))
        for manager in dict.fromkeys(pair_managers.values())
    ]
    index = Path(cfg["index_path"])
    state = Path(cfg["state_dir"])
    state.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    retained = index.with_name(index.name + ".pre-compact-" + stamp)
    temporary = temporary_file(index.parent, index.name + ".compact-")
    try:
        for manager, timers in timer_groups:
            units._run_systemctl(manager, "stop", *timers)
        with (state / "ingest.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Online backup includes every committed WAL page without changing the source.
            with closing(reader(index)) as old, closing(sqlite3.connect(retained)) as backup:
                old.backup(backup, pages=1000)
                backup.commit()
                backup.execute("PRAGMA journal_mode=DELETE").fetchone()
            sync_file(retained)
            result = build_copy(retained, temporary, cfg)
            # No memory caller runs in this operator-picked window. Source connections
            # are closed; these sidecars belong to the old file, never the replacement.
            for suffix in ("-wal", "-shm"):
                Path(str(index) + suffix).unlink(missing_ok=True)
            os.replace(temporary, index)
            sync_directory(index.parent)
            with closing(reader(index)) as new, closing(reader(retained)) as old:
                check = [r[0] for r in new.execute("PRAGMA integrity_check")]
                if check != ["ok"] or counts(new) != result["counts"] or level_counts(new, 1) != level_counts(old, 1):
                    raise ValueError("post-swap index verification failed")
            result.update(destination=str(index), retained_original=str(retained),
                          post_swap_integrity_check=check,
                          retain_until="the next verified good group M backup")
            return result
    finally:
        remove_temporary(temporary)
        for manager, timers in timer_groups:
            units._run_systemctl(manager, "start", *timers)
