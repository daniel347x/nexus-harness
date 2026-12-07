"""Explicit M1 copy-and-re-encode conversion; never called by ingest.

The live command is an operator act, with no other memory caller during the
Manager-picked quiet moment. A copy proof takes neither timer nor ingest lock.
All levels stay: the 90-day window waits for Dan's answer.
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
    "Manager-Session-351",
)
TABLES = ("meta", "docs", "chunks", "edges", "embedding_docs", "vec")
BATCH_ROWS = 1000


def reader(path, cfg=None):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",
                         uri=True, factory=store.Index)
    db.row_factory = sqlite3.Row
    db.config, db.live_info = cfg or {}, {"on": False, "reason": "copy proof"}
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
            for table in TABLES if table != "meta"}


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


def copy_rows(source, target, table):
    columns = [row["name"] for row in source.execute(f"PRAGMA table_info({table})")]
    sql = f"INSERT OR REPLACE INTO {table}({','.join(columns)}) VALUES(" + ",".join("?" for _ in columns) + ")"
    cursor = source.execute(f"SELECT * FROM {table}")
    while rows := cursor.fetchmany(BATCH_ROWS):
        if table == "meta":
            rows = [row for row in rows if row["key"] not in ("schema_version", "vector_encoding")]
        elif table == "vec":
            encoded = []
            for row in rows:
                values = dict(row)
                space = SPACES.get(row["space"])
                dimensions = (space.dimensions if space else 1024 if row["space"] == "pplx-ctx-1024"
                              else len(row["v"]) * 2 if store.get_meta(source, "vector_encoding") == codec.ENCODING
                              else len(row["v"]) // 2)
                values["v"] = codec.pack(row["v"], dimensions)
                encoded.append(tuple(values[column] for column in columns))
            rows = encoded
        target.executemany(sql, rows)
        target.commit()


# @beacon[
#   id=opc-memory@build_compact_copy,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Copies every indexed level in batches into a new incremental-vacuum file, re-encodes vectors and rebuilds external-content FTS; quick_check and the fixed level-one searches precede atomic publication.,
# ]
def build_copy(source, destination, cfg):
    """Prove a new compact file while leaving the read-only source untouched."""
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = temporary_file(destination.parent, destination.name + ".compact-")
    now, started = int(time.time() * 1000), time.monotonic()
    try:
        with closing(reader(source, cfg)) as old:
            old.execute("BEGIN")
            before, original_counts = measure(old), counts(old)
            before_answers = answers(old, cfg, now)
            with closing(store.open_index(temporary, cfg=cfg)) as new:
                for table in TABLES:
                    copy_rows(old, new, table)
                store.set_meta(new, "vec_generation", int(store.get_meta(old, "vec_generation", "0")) + 1)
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
                if counts(new) != original_counts:
                    raise ValueError("converted index row counts changed")
                new.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                after = measure(new)
        sync_file(temporary)
        os.replace(temporary, destination)
        sync_directory(destination.parent)
        return {"source": str(source), "destination": str(destination),
                "window": "none; Dan's answer is pending", "encoding": codec.ENCODING,
                "quick_check": check, "counts": original_counts, "before": before, "after": after,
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
#   comment=Explicit operator conversion stops both memory timers, drains the existing ingest lock, retains a complete read-only-source backup, proves the new file and swaps atomically; copy proofs touch neither timers nor the configured live index.,
# ]
def run(args, cfg):
    """Convert only on explicit request; the Manager supplies the quiet moment."""
    if args.copy:
        return build_copy(Path(args.copy).expanduser(), Path(args.output).expanduser(), cfg)
    index = Path(cfg["index_path"])
    state = Path(cfg["state_dir"])
    state.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    retained = index.with_name(index.name + ".pre-compact-" + stamp)
    temporary = temporary_file(index.parent, index.name + ".compact-")
    try:
        units._sudo("systemctl", "stop", *units.TIMERS)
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
                if check != ["ok"] or counts(new) != counts(old):
                    raise ValueError("post-swap index verification failed")
            result.update(destination=str(index), retained_original=str(retained),
                          post_swap_integrity_check=check,
                          retain_until="the next verified good group M backup")
            return result
    finally:
        remove_temporary(temporary)
        units._sudo("systemctl", "start", *units.TIMERS)
