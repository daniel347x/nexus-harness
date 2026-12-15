"""Per-level retention windows, whole-document pruning, and explicit L2 cut cleanup.

Target windows (Dan's ruling / M1 Leg 2 speed proof):
  L1 none · L2 730 days (2 years) · L3 180 days · L4 none · L5 730 days (2 years) · L6 none.

Level 1 (Dan's own words) is never windowed or dropped. Every aged-out document
leaves the index whole (docs, chunks, vec, external FTS5, edges, embedding_docs)
and pruned levels refresh their vectors/ NumPy cache so aged-out rows leave the
search cache too. Removing the five misfiled Oct/Nov program-cut Docks from L2 is
a separate explicit one-off operator command, never run implicitly by ingest.

Desk run scratch folders under <state_dir>/desk/runs are trimmed only by
trim_desk_runs, and only after the exact live-Desk gate: aged terminal runs leave,
while active, recent and unknown folders stay.
"""
from __future__ import annotations

from contextlib import closing
import fcntl
import json
from pathlib import Path
import re
import shutil
import time

from memory import compact, store, vectors
from memory.spaces import configured_space

DAY_MS = 86_400_000
DEFAULT_RETENTION_DAYS: dict[int, int | None] = {
    1: None,
    2: 730,
    3: 180,
    4: None,
    5: 730,
    6: None,
}
TERMINAL_DESK_RUN_STATES = frozenset(("finished", "superseded"))
DESK_RUN_SCRATCH_DAYS = 30
EARLIER_CUT = re.compile(r"·\s*earlier record,\s*cut at -\d+\b", re.I)


def _to_ms(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        return int(num) if num >= 100_000_000_000 else int(num * 1000)
    return None


def windows(cfg: dict | None = None) -> dict[int, int | None]:
    """Effective per-level retention windows in days; L1 is always None."""
    result = dict(DEFAULT_RETENTION_DAYS)
    raw = (cfg or {}).get("retention_days")
    if isinstance(raw, dict):
        for level in range(2, 7):
            key = str(level) if str(level) in raw else level
            if key not in raw:
                continue
            value = raw[key]
            if value is None:
                result[level] = None
            else:
                days = int(value)
                if days <= 0:
                    raise ValueError(f"retention_days for level {level} must be positive or null")
                result[level] = days
    result[1] = None
    return result


def configured_windows(cfg: dict | None) -> dict[int, int | None]:
    """Admission windows from cfg: active when cfg names retention_days, inactive on bare test dicts."""
    if not isinstance(cfg, dict) or "retention_days" not in cfg:
        return {level: None for level in range(1, 7)}
    return windows(cfg)


def window_summary(cfg: dict | None = None) -> dict[str, int | None]:
    return {str(level): days for level, days in windows(cfg).items()}


def cutoff_ms(level: int, now_ms: int, cfg: dict | None = None, *,
              table: dict[int, int | None] | None = None) -> int | None:
    if level == 1:
        return None
    days = (table if table is not None else windows(cfg)).get(level)
    return None if days is None else now_ms - days * DAY_MS


def source_ts(event_ts, modified_ts) -> int:
    """Source last-change clock: modified_ts when non-zero, else event_ts."""
    mod = int(modified_ts or 0)
    if mod > 0:
        return mod
    return int(event_ts or 0)


def is_expired(level: int, event_ts, modified_ts, now_ms: int, cfg: dict | None = None, *,
               admission: bool = False) -> bool:
    """True when a dated source at a windowed level is strictly older than its cutoff."""
    if level == 1:
        return False
    table = configured_windows(cfg) if admission else windows(cfg)
    cutoff = cutoff_ms(level, now_ms, cfg, table=table)
    if cutoff is None:
        return False
    ts = source_ts(event_ts, modified_ts)
    # Undated records (ts <= 0) have no source date and are never treated as 1970.
    return ts > 0 and ts < cutoff


def is_misfiled_l2_cut(title: str | None, meta: dict | str | None = None) -> bool:
    """True for old program-cut Docks wrongly filed under L2, never genuine Manager notes."""
    parsed = json.loads(meta) if isinstance(meta, str) and meta else (meta if isinstance(meta, dict) else {})
    name = str(parsed.get("original_name") or title or "")
    tags = set(parsed.get("tags") or []) | set(name.split())
    if "#sift-sessions--suppress" in tags:
        return True
    return bool(EARLIER_CUT.search(name))


def _refresh_level_caches(db, cfg: dict | None, levels: list[int]) -> list[int]:
    """Rebuild existing vectors/ matrices for pruned levels so aged-out rows leave the cache."""
    if not levels or not cfg or not cfg.get("cache_dir"):
        return []
    space = configured_space(cfg)
    generation = store.get_manifest(db)["vec_generation"]
    identity = vectors.database_identity(db)
    refreshed = []
    for level in sorted(set(levels)):
        paths = vectors.cache_paths(cfg, level)
        if any(path.exists() for path in paths):
            vectors.build_matrix(db, paths, generation, identity, level, space=space)
            refreshed.append(level)
    return refreshed


# @beacon[
#   id=opc-memory@prune_expired,
#   slice_labels=opc-memory,opc-memory-time,opc-desk-rulings,opc-stores,
#   kind=ast,
#   comment=Deletes whole aged-out documents at levels 2, 3, and 5 (never L1, L4, L6, or claims), bumps vec_generation, refreshes pruned levels' vectors/ caches, and runs PRAGMA incremental_vacuum after a non-empty prune. With trim_runs and a configured state_dir it trims aged terminal Desk run scratch folders through Room.desk_run.,
# ]
def prune(db, cfg: dict | None = None, *, now_ms: int | None = None,
          levels: list[int] | None = None, refresh_vectors: bool = True,
          dry_run: bool = False, room=None, trim_runs: bool = False) -> dict:
    """Delete whole aged-out documents above L1 (L2/L3/L5), vacuum non-empty prunes, and sync vectors/."""
    started = time.monotonic()
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    table = windows(cfg)
    selected = [lvl for lvl in (levels or range(2, 7)) if lvl != 1 and table.get(lvl) is not None]
    by_level: dict[str, dict] = {}
    total_docs = total_chunks = total_vectors = 0
    pruned_levels: list[int] = []
    for level in sorted(set(selected)):
        cutoff = cutoff_ms(level, now, table=table)
        assert cutoff is not None
        rows = db.execute(
            """SELECT doc_id, key FROM docs
               WHERE level=? AND COALESCE(NULLIF(modified_ts, 0), event_ts) > 0
                 AND COALESCE(NULLIF(modified_ts, 0), event_ts) < ?""",
            (level, cutoff),
        ).fetchall()
        if not rows:
            by_level[str(level)] = {"window_days": table[level], "documents": 0, "chunks": 0, "vectors": 0}
            continue
        lvl_chunks = lvl_vectors = 0
        for row in rows:
            doc_id, key = row["doc_id"], row["key"]
            n_chunks = db.execute("SELECT count(*) FROM chunks WHERE doc_id=?", (doc_id,)).fetchone()[0]
            n_vecs = db.execute(
                "SELECT count(*) FROM vec v JOIN chunks c USING(chunk_id) WHERE c.doc_id=?",
                (doc_id,),
            ).fetchone()[0]
            lvl_chunks += n_chunks
            lvl_vectors += n_vecs
            if not dry_run:
                store.delete_doc(db, key, all_edges=True)
        total_docs += len(rows)
        total_chunks += lvl_chunks
        total_vectors += lvl_vectors
        pruned_levels.append(level)
        by_level[str(level)] = {
            "window_days": table[level], "documents": len(rows),
            "chunks": lvl_chunks, "vectors": lvl_vectors,
        }
    refreshed: list[int] = []
    if not dry_run and total_docs:
        if total_vectors:
            store.bump_vec_generation(db)
        db.commit()
        db.execute("PRAGMA incremental_vacuum").fetchall()
        if refresh_vectors:
            refreshed = _refresh_level_caches(db, cfg, pruned_levels)
    result = {
        "dry_run": dry_run,
        "now_ms": now,
        "windows": window_summary(cfg),
        "documents": total_docs,
        "chunks": total_chunks,
        "vectors": total_vectors,
        "by_level": by_level,
        "vectors_refreshed": refreshed,
        "seconds": round(time.monotonic() - started, 3),
    }
    if trim_runs and cfg and cfg.get("state_dir"):
        result["desk_runs"] = trim_desk_runs(cfg, room=room, now_ms=now, dry_run=dry_run)
    return result


# @beacon[
#   id=opc-memory@trim_desk_runs,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Removes aged terminal Desk run scratch folders under state_dir/desk/runs using Room.desk_run (Desk v4 finished/superseded states and finished_at/started_at timestamps; zero direct Desk reader). Active, recent, and unknown folders stay.,
# ]
def trim_desk_runs(cfg: dict, *, room=None, now_ms: int | None = None,
                   keep_days: int | None = None, dry_run: bool = False) -> dict:
    """Delete only aged terminal Desk run scratch folders via Room.desk_run; every other folder stays."""
    owned = None
    if room is None:
        from engine.room import Room
        room = owned = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
    try:
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        days = int(cfg.get("desk_run_scratch_days", DESK_RUN_SCRATCH_DAYS) if keep_days is None else keep_days)
        cutoff = now - days * DAY_MS
        runs = Path(cfg["state_dir"]) / "desk" / "runs"
        candidates = (sorted(p for p in runs.iterdir() if p.name.startswith("DK-") and p.is_dir())
                      if runs.is_dir() else [])
        removed: list[str] = []
        kept_active = kept_recent = kept_unknown = 0
        for path in candidates:
            ans = room.desk_run(path.name)
            if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
                err = ans.get("error") if isinstance(ans, dict) else ans
                raise RuntimeError(f"room_desk_run_failed: {path.name}: {err}")
            row = ans.get("data")
            if row is None:
                kept_unknown += 1
            elif row.get("state") not in TERMINAL_DESK_RUN_STATES:
                kept_active += 1
            else:
                ts_ms = _to_ms(row.get("finished_at")) or _to_ms(row.get("started_at"))
                if ts_ms is None or ts_ms >= cutoff:
                    kept_recent += 1
                else:
                    if not dry_run:
                        shutil.rmtree(path)
                    removed.append(path.name)
        return {"removed": len(removed), "removed_run_ids": removed, "kept_active": kept_active,
                "kept_recent": kept_recent, "kept_unknown": kept_unknown,
                "dry_run": dry_run, "keep_days": days}
    finally:
        if owned is not None:
            owned.store.close()


def prune_note_records(cfg: dict | None, *, now_ms: int | None = None,
                       dry_run: bool = False) -> dict:
    """Prune note classification/verification JSON records and calls.jsonl strictly by recorded created_at.

    Zero code default: if note_record_retention_days is None or missing, drops nothing.
    Records lacking a valid created_at timestamp inside their JSON are listed and never deleted.
    """
    keep_days = cfg.get("note_record_retention_days") if isinstance(cfg, dict) else None
    if keep_days is None:
        return {
            "dropped": 0,
            "dropped_files": [],
            "dropped_call_rows": 0,
            "unrecorded_time": [],
            "unrecorded_call_rows": 0,
            "dry_run": dry_run,
            "why": "note_record_retention_days not configured",
        }
    if isinstance(keep_days, bool) or not isinstance(keep_days, (int, float)) or keep_days <= 0:
        raise ValueError(
            f"note_record_retention_days must be a positive number or null, got {keep_days!r}"
        )
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    cutoff = now - int(keep_days * DAY_MS)
    state_dir = Path(cfg["state_dir"]).expanduser() if cfg and cfg.get("state_dir") else None
    dropped_files: list[str] = []
    unrecorded_time: list[str] = []
    dropped_call_rows = 0
    unrecorded_call_rows = 0
    if state_dir is not None:
        for folder_name in ("app-note-parts", "app-note-verification"):
            folder = state_dir / folder_name
            if not folder.is_dir():
                continue
            for path in sorted(folder.iterdir()):
                if not path.is_file():
                    continue
                if path.suffix == ".json":
                    try:
                        payload = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as exc:
                        raise RuntimeError(f"note_record_unreadable: {path}: {exc}") from exc
                    ts_ms = _to_ms(payload.get("created_at")) if isinstance(payload, dict) else None
                    if ts_ms is None:
                        unrecorded_time.append(str(path))
                        continue
                    if ts_ms < cutoff:
                        dropped_files.append(str(path))
                        if not dry_run:
                            path.unlink()
                elif path.name == "calls.jsonl":
                    raw_lines = path.read_text(encoding="utf-8").splitlines()
                    kept_lines: list[str] = []
                    file_dropped = 0
                    for lineno, line in enumerate(raw_lines, start=1):
                        if not line.strip():
                            continue
                        try:
                            row = json.loads(line)
                        except ValueError as exc:
                            raise RuntimeError(f"note_record_unreadable: {path}:{lineno}: {exc}") from exc
                        ts_ms = _to_ms(row.get("created_at")) if isinstance(row, dict) else None
                        if ts_ms is None:
                            unrecorded_call_rows += 1
                            kept_lines.append(line)
                            continue
                        if ts_ms < cutoff:
                            file_dropped += 1
                            dropped_call_rows += 1
                        else:
                            kept_lines.append(line)
                    if file_dropped and not dry_run:
                        tmp = path.with_suffix(".jsonl.tmp")
                        content = ("\n".join(kept_lines) + "\n") if kept_lines else ""
                        tmp.write_text(content, encoding="utf-8")
                        tmp.replace(path)
    return {
        "dropped": len(dropped_files) + dropped_call_rows,
        "dropped_files": dropped_files,
        "dropped_call_rows": dropped_call_rows,
        "unrecorded_time": unrecorded_time,
        "unrecorded_call_rows": unrecorded_call_rows,
        "dry_run": dry_run,
        "keep_days": keep_days,
    }


# @beacon[
#   id=opc-memory@prune_all,
#   slice_labels=opc-memory,opc-stores,
#   kind=ast,
#   comment=Runs unified memory retention for oc.sh mem prune: index retention (L2/L3/L5 only, keeping L1/L4/L6/claims forever), ClaimsStore.prune_runs under claims/run.lock when claims_run_retention_days is set, note classification record pruning by JSON created_at when note_record_retention_days is set, and PRAGMA incremental_vacuum.,
# ]
def prune_all(db, cfg: dict, *, room=None, now_ms: int | None = None,
              dry_run: bool = False) -> dict:
    """Unified oc.sh mem prune: index (L2/L3/L5), mem_claim_runs under run.lock, and note records."""
    from memory.claims_store import ClaimsStore

    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    index_result = prune(db, cfg, now_ms=now, dry_run=dry_run, room=room)

    claims_path_raw = cfg.get("claims_db_path") if isinstance(cfg, dict) else None
    if claims_path_raw:
        claims_path = Path(claims_path_raw).expanduser()
    elif isinstance(cfg, dict) and cfg.get("state_dir"):
        claims_path = Path(cfg["state_dir"]).expanduser() / "claims.sqlite3"
    else:
        claims_path = None

    if claims_path is not None and claims_path.is_file():
        lock_dir = (
            Path(cfg["state_dir"]).expanduser() / "claims"
            if isinstance(cfg, dict) and cfg.get("state_dir")
            else claims_path.parent / "claims"
        )
        lock_dir.mkdir(parents=True, exist_ok=True)
        with (lock_dir / "run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with ClaimsStore(claims_path) as cs:
                claims_result = cs.prune_runs(
                    keep_days=cfg.get("claims_run_retention_days") if isinstance(cfg, dict) else None,
                    now_ms=now,
                    room=room,
                    dry_run=dry_run,
                )
    else:
        claims_result = {
            "dropped": 0,
            "run_ids": [],
            "kept": 0,
            "dry_run": dry_run,
            "why": "claims database absent",
        }

    note_result = prune_note_records(cfg, now_ms=now, dry_run=dry_run)
    return {
        "dry_run": dry_run,
        "now_ms": now,
        "index": index_result,
        "claims_runs": claims_result,
        "note_records": note_result,
    }


def _find_misfiled_l2(db) -> list[dict]:
    found = []
    for row in db.execute("SELECT doc_id, key, title, session, ap, meta_json FROM docs WHERE level=2 ORDER BY doc_id"):
        if not is_misfiled_l2_cut(row["title"], row["meta_json"]):
            continue
        c_row = db.execute(
            "SELECT count(*), coalesce(sum(length(cast(text AS BLOB))), 0) FROM chunks WHERE doc_id=?",
            (row["doc_id"],),
        ).fetchone()
        v_count = db.execute(
            "SELECT count(*) FROM vec v JOIN chunks c USING(chunk_id) WHERE c.doc_id=?",
            (row["doc_id"],),
        ).fetchone()[0]
        found.append({
            "doc_id": row["doc_id"], "key": row["key"], "title": row["title"],
            "session": row["session"], "ap": row["ap"],
            "chunks": c_row[0], "text_bytes": c_row[1], "vectors": v_count,
        })
    return found


def _l2_cache_bytes(cfg: dict | None) -> int | None:
    if not cfg or not cfg.get("cache_dir"):
        return None
    paths = vectors.cache_paths(cfg, 2)
    existing = [p.stat().st_size for p in paths if p.exists()]
    return sum(existing) if existing else 0


# @beacon[
#   id=opc-memory@prune_misfiled_l2,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Explicit one-off operator command to remove the misfiled Oct/Nov program-cut Docks from L2 whole across all tables and refresh L2's vectors/ cache, verified with quick_check and fixed L1 searches; --copy never touches the configured live index.,
# ]
def prune_misfiled_l2(args, cfg: dict) -> dict:
    """Explicit one-off removal of misfiled L2 program-cut Docks; never run by ingest."""
    started = time.monotonic()
    is_copy = bool(getattr(args, "copy", None))
    dry_run = bool(getattr(args, "dry_run", False))
    index_path = Path(args.copy).expanduser() if is_copy else Path(cfg["index_path"]).expanduser()
    effective_cfg = dict(cfg)
    effective_cfg["index_path"] = str(index_path)
    if is_copy:
        cache_override = getattr(args, "cache_dir", None)
        effective_cfg["cache_dir"] = str(Path(cache_override).expanduser()) if cache_override else None
    if dry_run:
        with closing(compact.reader(index_path, effective_cfg)) as ro:
            matched = _find_misfiled_l2(ro)
        return {
            "dry_run": True,
            "copy": is_copy,
            "index": str(index_path),
            "matched_documents": len(matched),
            "matched_chunks": sum(m["chunks"] for m in matched),
            "matched_vectors": sum(m["vectors"] for m in matched),
            "matched_text_bytes": sum(m["text_bytes"] for m in matched),
            "removed": [{k: v for k, v in m.items() if k != "doc_id"} for m in matched],
            "seconds": round(time.monotonic() - started, 3),
        }

    def execute():
        now = int(time.time() * 1000)
        cache_before = _l2_cache_bytes(effective_cfg)
        with closing(store.open_index(index_path, cfg=effective_cfg)) as db:
            before = compact.measure(db)
            before_l1_docs = db.execute("SELECT count(*) FROM docs WHERE level=1").fetchone()[0]
            before_answers = compact.answers(db, effective_cfg, now)
            matched = _find_misfiled_l2(db)
            for item in matched:
                store.delete_doc(db, item["key"], all_edges=True)
            deleted_vecs = sum(item["vectors"] for item in matched)
            if matched and deleted_vecs:
                store.bump_vec_generation(db)
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            check = [r[0] for r in db.execute("PRAGMA quick_check")]
            if check != ["ok"]:
                raise ValueError("index quick_check failed after misfiled L2 prune")
            after_l1_docs = db.execute("SELECT count(*) FROM docs WHERE level=1").fetchone()[0]
            if after_l1_docs != before_l1_docs:
                raise ValueError("level 1 document count changed during misfiled L2 prune")
            after_answers = compact.answers(db, effective_cfg, now)
            if after_answers != before_answers:
                raise ValueError("fixed level 1 search changed after misfiled L2 prune")
            refreshed = _refresh_level_caches(db, effective_cfg, [2]) if matched else []
            after = compact.measure(db)
        cache_after = _l2_cache_bytes(effective_cfg)
        return {
            "dry_run": False,
            "copy": is_copy,
            "index": str(index_path),
            "deleted_documents": len(matched),
            "deleted_chunks": sum(m["chunks"] for m in matched),
            "deleted_vectors": deleted_vecs,
            "deleted_text_bytes": sum(m["text_bytes"] for m in matched),
            "removed": [{k: v for k, v in m.items() if k != "doc_id"} for m in matched],
            "quick_check": check,
            "vectors_refreshed": refreshed,
            "l2_cache_bytes_before": cache_before,
            "l2_cache_bytes_after": cache_after,
            "before": before,
            "after": after,
            "level_1_searches": [
                {"question": q, "now_ms": now, "before": b, "after": a}
                for q, b, a in zip(compact.L1_SEARCHES, before_answers, after_answers)
            ],
            "seconds": round(time.monotonic() - started, 3),
        }

    if is_copy:
        return execute()
    state = Path(cfg["state_dir"])
    state.mkdir(parents=True, exist_ok=True)
    with (state / "ingest.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return execute()
