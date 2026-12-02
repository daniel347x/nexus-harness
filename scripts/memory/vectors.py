"""Memory-mapped per-level meaning lists in the shared Perplexity vector space.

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

import sys
import json
import os
from pathlib import Path
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory import embed
from memory.store import get_meta


def cache_paths(cfg, level):
    base = Path(cfg["cache_dir"]) / "vectors" / f"{embed.SPACE}-L{level}"
    return Path(str(base) + ".npy"), Path(str(base) + ".ids.npy"), Path(str(base) + ".generation.json")


def database_identity(db):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        return "in memory " + str(id(db))
    stat = Path(path).stat()
    return f"{Path(path).resolve()}:{stat.st_dev}:{stat.st_ino}"


def file_stamp(path):
    stat = path.stat()
    return [stat.st_ino, stat.st_mtime_ns, stat.st_size]


def load_matrix(paths, generation, identity):
    np = embed.numpy_module()
    matrix_path, ids_path, generation_path = paths
    try:
        metadata = json.loads(generation_path.read_text(encoding="utf-8"))
        if metadata["generation"] != generation or metadata["index"] != identity:
            return None
        before = [file_stamp(matrix_path), file_stamp(ids_path)]
        if before != metadata["files"]:
            return None
        matrix = np.load(matrix_path, mmap_mode="r", allow_pickle=False)
        ids = np.load(ids_path, mmap_mode="r", allow_pickle=False)
        if (matrix.shape != (len(ids), embed.DIMENSIONS) or matrix.dtype != np.dtype("<f2")
                or ids.dtype != np.dtype("<i8") or ids.ndim != 1
                or before != [file_stamp(matrix_path), file_stamp(ids_path)]
                or metadata != json.loads(generation_path.read_text(encoding="utf-8"))):
            return None
        return matrix, ids
    except (OSError, ValueError, KeyError, TypeError):
        return None


def build_matrix(db, paths, generation, identity, level):
    """Write siblings, then rename; the generation manifest is published last."""
    np = embed.numpy_module()
    matrix_path, ids_path, generation_path = paths
    matrix_path.parent.mkdir(parents=True, exist_ok=True)
    # Fetch one pinned read result, rather than mixing counts and rows across an ingest.
    rows = db.execute("""SELECT v.chunk_id,v.v FROM vec v JOIN chunks c USING(chunk_id)
        WHERE c.level=? AND c.retrievable=1 AND v.space=? ORDER BY v.chunk_id""",
        (level, embed.SPACE)).fetchall()
    temporary = []
    try:
        for path in paths:
            fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
            os.close(fd)
            temporary.append(Path(name))
        # This is a rebuild only; searches thereafter read the files memory-mapped.
        matrix = np.empty((len(rows), embed.DIMENSIONS), dtype="<f2")
        ids = np.empty(len(rows), dtype="<i8")
        for pos, row in enumerate(rows):
            vector = np.frombuffer(row["v"], dtype="<f2")
            if vector.shape != (embed.DIMENSIONS,) or not np.isfinite(vector).all():
                raise embed.EmbeddingError("invalid stored vector")
            matrix[pos], ids[pos] = vector, row["chunk_id"]
        for path, array in zip(temporary, (matrix, ids)):
            with path.open("wb") as out:
                np.save(out, array, allow_pickle=False)
        os.replace(temporary[0], matrix_path)
        os.replace(temporary[1], ids_path)
        metadata = {"generation": generation, "index": identity,
                    "files": [file_stamp(matrix_path), file_stamp(ids_path)], "rows": len(rows)}
        temporary[2].write_text(json.dumps(metadata), encoding="utf-8")
        os.replace(temporary[2], generation_path)
    finally:
        for path in temporary:
            path.unlink(missing_ok=True)


def level_matrix(db, level, cfg):
    generation = get_meta(db, "vec_generation", "0")
    identity = database_identity(db)
    paths = cache_paths(cfg, level)
    result = load_matrix(paths, generation, identity)
    if result is None:
        build_matrix(db, paths, generation, identity, level)
        result = load_matrix(paths, generation, identity)
    if result is None:
        raise embed.EmbeddingError("vector cache changed while loading")
    return result


# @beacon[
#   id=opc-memory@vector_source,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Loads generation-matched memory-mapped per-level matrices, embeds all query phrasings in the shared Perplexity space, and returns up to 200 cosine candidates per phrasing; missing or broken vectors leave keyword search available with a reason.,
# ]
def source(store, phrasings: list[str], levels: list[int], *, cfg: dict | None = None) -> dict | None:
    """Search owns filters, fusion and labels; this adapter never fails its search."""
    result = {"lists": {}, "reason": None, "mode": get_meta(store, "embed_mode", "contextual")}
    try:
        np = embed.numpy_module()
        if not levels or not store.execute("""SELECT 1 FROM vec v JOIN chunks c USING(chunk_id)
                WHERE v.space=? AND c.retrievable=1 AND c.level IN (""" +
                ",".join("?" for _ in levels) + ") LIMIT 1", (embed.SPACE, *levels)).fetchone():
            result["reason"] = "no vectors yet: run oc.sh mem embed"
            return result
        if cfg is None:
            cfg = getattr(store, "config", None) or {}
        if not cfg.get("cache_dir"):
            from memory.config import load
            cfg = {**load(), **cfg}
        matrices = {level: level_matrix(store, level, cfg) for level in levels}
        if not any(len(ids) for _, ids in matrices.values()):
            result["reason"] = "no vectors yet: run oc.sh mem embed"
            return result
        query = embed.query_vectors(phrasings, cfg=cfg, mode=result["mode"])
        result.update({key: query[key] for key in ("model", "mode", "reason") if key in query})
        if query.get("vectors") is None:
            return result
        queries = query["vectors"]
        if queries.shape != (len(phrasings), embed.DIMENSIONS):
            raise embed.EmbeddingError("query vector count mismatch")
        for level, (matrix, ids) in matrices.items():
            if not len(ids):
                continue
            ranked = []
            for query_vector in queries:
                scores = matrix @ query_vector.astype(np.float32)
                count = min(200, len(ids))
                selected = np.argpartition(-scores, count - 1)[:count]
                selected = selected[np.lexsort((ids[selected], -scores[selected]))]
                ranked.append([(int(ids[pos]), float(scores[pos])) for pos in selected])
            result["lists"][level] = ranked
        missing = [str(level) for level, (_, ids) in matrices.items() if not len(ids)]
        if missing:
            result["reason"] = "no vectors yet in levels " + ", ".join(missing) + ": run oc.sh mem embed"
    except Exception as exc:
        result.update(lists={}, reason="meaning vectors unavailable: " + embed.failure_name(exc))
    return result
