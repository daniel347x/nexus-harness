"""Memory-mapped per-level meaning lists, isolated by named embedding space.

source(store, phrasings, levels, *, cfg=None) -> None | dict.
The result dictionary has:
  lists: {level: [ranked_for_phrasing_0, ranked_for_phrasing_1, ...]}
    Each ranked list contains (chunk_id, cosine_score) pairs, best first, up to
    200 candidates so search can filter to list_depth.
  model: a printable model/provider description, mode: contextual or flat.
  reason: optional explanation when no meaning lists could be made.
Search owns filters, RRF, protection, copies, time, climbs and rendering.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory import codec, embed
from memory.spaces import HOSTED, configured_space
from memory.store import get_manifest


def _embed_mode(db) -> str:
    """The recorded probe mode; an index that has not been probed still means contextual."""
    mode = get_manifest(db)["embed_mode"]
    return "contextual" if mode in (None, "", "not built yet") else mode


def cache_paths(cfg, level):
    base = Path(cfg["cache_dir"]) / "vectors" / f"{configured_space(cfg).name}-L{level}"
    return Path(str(base) + ".npy"), Path(str(base) + ".ids.npy"), Path(str(base) + ".generation.json")


def database_identity(db):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        return "in memory " + str(id(db))
    stat = Path(path).stat()
    return f"{Path(path).resolve()}:{stat.st_dev}:{stat.st_ino}"


def file_stamp(path):
    target = Path(path)
    stat = target.stat()
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return [stat.st_ino, stat.st_size, digest]


def load_matrix(paths, generation, identity, *, space=HOSTED, encoding=codec.ENCODING):
    np = embed.numpy_module()
    matrix_path, ids_path, generation_path = paths
    try:
        metadata = json.loads(generation_path.read_text(encoding="utf-8"))
        if (int(metadata["generation"]) != int(generation) or metadata["index"] != identity
                or metadata.get("space") != space.name or metadata.get("model") != space.model
                or metadata.get("dimensions") != space.dimensions
                or metadata.get("encoding", "float16") != encoding):
            return None
        before = [file_stamp(matrix_path), file_stamp(ids_path)]
        if before != metadata["files"]:
            return None
        matrix = np.load(matrix_path, mmap_mode="r", allow_pickle=False)
        ids = np.load(ids_path, mmap_mode="r", allow_pickle=False)
        width = codec.byte_width(space.dimensions) if encoding == codec.ENCODING else space.dimensions
        dtype = np.dtype("uint8") if encoding == codec.ENCODING else np.dtype("<f2")
        if (matrix.shape != (len(ids), width) or matrix.dtype != dtype
                or ids.dtype != np.dtype("<i8") or ids.ndim != 1
                or before != [file_stamp(matrix_path), file_stamp(ids_path)]
                or metadata != json.loads(generation_path.read_text(encoding="utf-8"))):
            return None
        return matrix, ids
    except (OSError, ValueError, KeyError, TypeError):
        return None


# @beacon[
#   id=opc-memory@build_vector_matrix,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Streams one pinned level and named model space into a generation-matched matrix; converted indexes keep packed four-bit coordinates on disk and publish their encoding manifest last.,
# ]
def build_matrix(db, paths, generation, identity, level, *, space=HOSTED):
    """Stream a pinned result into the index's cache encoding; publish metadata last."""
    np = embed.numpy_module()
    matrix_path, ids_path, generation_path = paths
    matrix_path.parent.mkdir(parents=True, exist_ok=True)
    encoding = get_manifest(db)["vector_encoding"] or "float16"
    packed = encoding == codec.ENCODING
    sql = """SELECT v.chunk_id,v.v FROM vec v JOIN chunks c USING(chunk_id)
        WHERE c.level=? AND c.retrievable=1 AND v.space=? AND v.model=? ORDER BY v.chunk_id"""
    values = (level, space.name, space.model)
    temporary = []
    db.execute("SAVEPOINT vector_matrix")
    try:
        for path in paths:
            fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
            os.close(fd)
            temporary.append(Path(name))
        count = db.execute("SELECT count(*) FROM (" + sql + ")", values).fetchone()[0]
        width = codec.byte_width(space.dimensions) if packed else space.dimensions
        # No fetchall of a multi-gigabyte vector table, and no second float cache.
        matrix = np.lib.format.open_memmap(temporary[0], mode="w+",
            dtype=np.uint8 if packed else "<f2", shape=(count, width))
        ids = np.lib.format.open_memmap(temporary[1], mode="w+", dtype="<i8", shape=(count,))
        for pos, row in enumerate(db.execute(sql, values)):
            if packed:
                matrix[pos] = np.frombuffer(codec.pack(row["v"], space.dimensions), dtype=np.uint8)
            else:
                matrix[pos] = codec.decode(row["v"], space.dimensions)
            ids[pos] = row["chunk_id"]
        matrix.flush()
        ids.flush()
        del matrix, ids
        os.replace(temporary[0], matrix_path)
        os.replace(temporary[1], ids_path)
        metadata = {"generation": generation, "index": identity, "space": space.name,
                    "model": space.model, "dimensions": space.dimensions, "encoding": encoding,
                    "files": [file_stamp(matrix_path), file_stamp(ids_path)], "rows": count}
        temporary[2].write_text(json.dumps(metadata), encoding="utf-8")
        os.replace(temporary[2], generation_path)
    finally:
        db.execute("RELEASE vector_matrix")
        for path in temporary:
            path.unlink(missing_ok=True)


def level_matrix(db, level, cfg):
    space = configured_space(cfg)
    generation = get_manifest(db)["vec_generation"]
    identity = database_identity(db)
    paths = cache_paths(cfg, level)
    encoding = get_manifest(db)["vector_encoding"] or "float16"
    result = load_matrix(paths, generation, identity, space=space, encoding=encoding)
    if result is None:
        build_matrix(db, paths, generation, identity, level, space=space)
        result = load_matrix(paths, generation, identity, space=space, encoding=encoding)
    if result is None:
        raise embed.EmbeddingError("vector cache changed while loading")
    return result


# @beacon[
#   id=opc-memory@maintain_vectors,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Explicitly rebuilds all six matrices in the index's storage encoding and retires legacy space rows and caches; converted indexes return freed pages incrementally without a whole-file vacuum.,
# ]
def maintain(db, cfg, *, rebuild=False, retire=None):
    """Explicit matrix rebuild and legacy retirement with the index's reclaim mode."""
    space = configured_space(cfg)
    result = {"mode": _embed_mode(db)}
    if rebuild:
        generation, identity = get_manifest(db)["vec_generation"], database_identity(db)
        levels = {}
        for level in range(1, 7):
            paths = cache_paths(cfg, level)
            build_matrix(db, paths, generation, identity, level, space=space)
            matrix, ids = load_matrix(paths, generation, identity, space=space,
                                     encoding=get_manifest(db)["vector_encoding"] or "float16")
            levels[str(level)] = len(ids)
            del matrix, ids
        result["matrix_rows"] = levels
    if retire:
        if retire != "pplx-ctx-1024" or retire == space.name:
            raise embed.EmbeddingError("retirement names the legacy embedding space only")
        rows, payload = db.execute("SELECT count(*),coalesce(sum(length(v)),0) FROM vec WHERE space=?",
                                   (retire,)).fetchone()
        db.execute("DELETE FROM vec WHERE space=?", (retire,))
        db.commit()
        removed, freed = [], 0
        root = Path(cfg["cache_dir"]) / "vectors"
        for path in sorted(root.glob(retire + "-L*")):
            # Include abandoned sibling .tmp files from a prior interrupted rebuild.
            if path.is_file():
                freed += path.stat().st_size
                removed.append(path.name)
                path.unlink()
        db_path = db.execute("PRAGMA database_list").fetchone()[2]
        before = Path(db_path).stat().st_size if db_path else 0
        if db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2:
            db.execute("PRAGMA incremental_vacuum").fetchall()
        else:
            # Explicit legacy-space retirement already compacted unconverted files.
            db.execute("VACUUM")
        checkpoint = list(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        after = Path(db_path).stat().st_size if db_path else 0
        result["retired"] = {"space": retire, "rows": rows, "payload_bytes": payload,
                             "cache_files": removed, "cache_bytes_freed": freed,
                             "database_bytes_before": before, "database_bytes_after": after,
                             "database_bytes_freed": max(0, before - after), "checkpoint": checkpoint}
    return result


# @beacon[
#   id=opc-memory@vector_source,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Search's vector leg: loads generation-matched named-space matrices from vectors/ and scores packed normalized-q4-v1 coordinates via cached 256-entry byte-pair lookup tables (codec.score_packed, matching decode_rows matmul to float32 precision at ~50x higher throughput); each level it scores whose matrix does not match (vec_generation bumped by upsert_doc replacing an existing document, by save_vectors saving any vector, by retention.prune/prune_misfiled_l2, or by compact; or a changed index identity, space, encoding or file stamp) is rebuilt inline first, SELECT-only on SQLite (level_matrix, build_matrix: every vector of the level streamed from the index), so a read can rewrite the cache. 200-candidate retrieval.,
# ]
def source(store, phrasings: list[str], levels: list[int], *, cfg: dict | None = None) -> dict | None:
    """Score the named model space in either encoding without another full float cache."""
    result = {"lists": {}, "reason": None, "mode": _embed_mode(store)}
    try:
        np = embed.numpy_module()
        if cfg is None:
            cfg = getattr(store, "config", None) or {}
        if not cfg.get("cache_dir"):
            from memory.config import load
            cfg = {**load(), **cfg}
        space = configured_space(cfg)
        if not levels or not store.execute("""SELECT 1 FROM vec v JOIN chunks c USING(chunk_id)
                WHERE v.space=? AND v.model=? AND c.retrievable=1 AND c.level IN (""" +
                ",".join("?" for _ in levels) + ") LIMIT 1",
                (space.name, space.model, *levels)).fetchone():
            result["reason"] = "no vectors yet: run oc.sh mem embed"
            return result
        matrices = {level: level_matrix(store, level, cfg) for level in levels}
        if not any(len(ids) for _, ids in matrices.values()):
            result["reason"] = "no vectors yet: run oc.sh mem embed"
            return result
        query = embed.query_vectors(phrasings, cfg=cfg, mode=result["mode"])
        result.update({key: query[key] for key in ("model", "mode", "reason") if key in query})
        if query.get("vectors") is None:
            return result
        queries = query["vectors"]
        if query.get("space") != space.name:
            raise embed.EmbeddingError("query embedding space mismatch")
        if queries.shape != (len(phrasings), space.dimensions):
            raise embed.EmbeddingError("query vector count mismatch")
        for level, (matrix, ids) in matrices.items():
            if not len(ids):
                continue
            ranked = []
            if matrix.dtype == np.dtype("uint8"):
                all_scores = codec.score_packed(matrix, queries, space.dimensions)
            else:
                all_scores = [matrix @ query_vector.astype(np.float32) for query_vector in queries]
            count = min(200, len(ids))
            for scores in all_scores:
                selected = np.argpartition(-scores, count - 1)[:count]
                selected = selected[np.lexsort((ids[selected], -scores[selected]))]
                ranked.append([(int(ids[pos]), float(scores[pos])) for pos in selected])
            result["lists"][level] = ranked
        missing = [str(level) for level, (_, ids) in matrices.items() if not len(ids)]
        if missing:
            result["reason"] = "no vectors yet in levels " + ", ".join(missing) + ": run oc.sh mem embed"
    except (embed.EmbeddingError, OSError, ValueError, KeyError) as exc:
        result.update(lists={}, reason="meaning vectors unavailable: " + embed.failure_name(exc))
    return result
