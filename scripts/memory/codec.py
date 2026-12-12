"""Four-bit normalized coordinates; the embedding model and width do not change.

One sign bit and three magnitude bits per coordinate, two coordinates per byte.
The fixed magnitude codebook resolves the dense part of a normalized embedding
in units of 1/sqrt(dimensions), with an exact endpoint for sparse unit vectors.
There is no per-row scale, header, codebook, or second vector copy.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import math
import os

ENCODING = "normalized-q4-v1"


def byte_width(dimensions):
    return (dimensions + 1) // 2


def valid_sizes(dimensions):
    # Old files remain readable until the explicit operator conversion.
    return dimensions * 2, byte_width(dimensions)


def index_sizes(db, dimensions):
    from memory.store import get_manifest
    return (valid_sizes(dimensions) if get_manifest(db)["vector_encoding"] == ENCODING
            else (dimensions * 2, dimensions * 2))


def codebook(dimensions):
    from memory.embed import numpy_module
    np = numpy_module()
    return np.asarray([0, 0.5, 1, 1.5, 2.25, 3.25, 5, math.sqrt(dimensions)],
                      dtype=np.float32) / math.sqrt(dimensions)


# @beacon[
#   id=opc-memory@encode_vector,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Encodes normalized native-width meaning vectors in four bits per coordinate with a fixed magnitude codebook and no per-row overhead; the named model space stays unchanged.,
# ]
def encode(vector):
    """Pack a normalized vector at exactly one quarter of its float16 payload."""
    from memory.embed import EmbeddingError, numpy_module
    np = numpy_module()
    values = np.asarray(vector, dtype=np.float32)
    norm = np.linalg.norm(values)
    if values.ndim != 1 or not np.isfinite(values).all() or not norm > 0:
        raise EmbeddingError("invalid stored vector")
    values = values / norm
    levels = codebook(len(values))
    boundaries = (levels[:-1] + levels[1:]) / 2
    codes = np.searchsorted(boundaries, np.abs(values)).astype(np.uint8)
    codes |= ((values < 0) & (codes != 0)).astype(np.uint8) << 3
    if len(codes) % 2:
        codes = np.pad(codes, (0, 1))
    return (codes[::2] | (codes[1::2] << 4)).tobytes()


def decode_rows(packed, dimensions):
    """Decode a scoring block, not a second full float matrix on disk."""
    from memory.embed import numpy_module
    np = numpy_module()
    codes = np.empty((len(packed), packed.shape[1] * 2), dtype=np.uint8)
    codes[:, ::2], codes[:, 1::2] = packed & 15, packed >> 4
    codes = codes[:, :dimensions]
    result = codebook(dimensions)[codes & 7]
    result *= np.where(codes & 8, -1, 1)
    norms = np.linalg.norm(result, axis=1, keepdims=True)
    np.divide(result, norms, out=result, where=norms != 0)
    return result


@lru_cache(maxsize=8)
def _pair_tables(dimensions: int):
    """Cached 256-entry byte-pair codebook values and squared norms for LUT scoring."""
    from memory.embed import numpy_module
    np = numpy_module()
    cb = codebook(dimensions)
    signed = np.empty(16, dtype=np.float32)
    signed[:8] = cb
    signed[8:] = -cb
    signed[8] = 0.0  # negative zero sign bit with magnitude code 0 stays 0
    lo = np.arange(256, dtype=np.uint8) & 15
    hi = np.arange(256, dtype=np.uint8) >> 4
    pair_vals = np.stack([signed[lo], signed[hi]], axis=1).astype(np.float32)
    norm2_lut = (pair_vals[:, 0] ** 2 + pair_vals[:, 1] ** 2).astype(np.float32)
    return pair_vals, norm2_lut


# @beacon[
#   id=opc-memory@score_packed,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Scores normalized-q4-v1 packed uint8 vector matrices against one or more float32 query vectors using cached 256-entry byte-pair lookup tables, matching decode_rows matmul to float32 precision (~3e-8) at ~50x higher throughput.,
# ]
def score_packed(packed, queries, dimensions: int, *, block: int = 2048, workers: int | None = None):
    """Exact cosine similarity over packed uint8 vectors without materializing float32 rows."""
    from memory.embed import numpy_module
    np = numpy_module()
    q_arr = np.asarray(queries, dtype=np.float32)
    single = q_arr.ndim == 1
    if single:
        q_arr = q_arr[None, :]
    n_rows, n_bytes = packed.shape
    n_queries = len(q_arr)
    out = np.empty((n_queries, n_rows), dtype=np.float32)
    if n_rows == 0 or n_queries == 0:
        return out[0] if single else out
    pair_vals, norm2_lut = _pair_tables(dimensions)
    odd = bool(dimensions % 2)
    q_padded = np.pad(q_arr, ((0, 0), (0, 1))) if odd else q_arr
    luts = [(q_row.reshape(n_bytes, 2) @ pair_vals.T).reshape(-1) for q_row in q_padded]
    offsets = (np.arange(n_bytes, dtype=np.int32) * 256)[None, :]

    def run_slice(start: int, end: int):
        for pos in range(start, end, block):
            stop = min(pos + block, end)
            blk = packed[pos:stop]
            if odd:
                blk = blk.copy()
                blk[:, -1] &= 15
            idx = offsets + blk
            norms = np.sqrt(norm2_lut[blk].sum(axis=1))
            inv = np.where(norms != 0, 1.0 / np.where(norms != 0, norms, 1.0), 0.0).astype(np.float32)
            for qi, lut in enumerate(luts):
                out[qi, pos:stop] = lut[idx].sum(axis=1) * inv

    n_threads = workers if workers is not None else min(12, os.cpu_count() or 4)
    if n_threads <= 1 or n_rows <= block * 2:
        run_slice(0, n_rows)
    else:
        chunk = (n_rows + n_threads - 1) // n_threads
        with ThreadPoolExecutor(max_workers=n_threads) as pool:
            futures = [pool.submit(run_slice, pos, min(pos + chunk, n_rows))
                       for pos in range(0, n_rows, chunk)]
            for future in futures:
                future.result()
    return out[0] if single else out


def decode(blob, dimensions):
    from memory.embed import EmbeddingError, numpy_module
    np = numpy_module()
    if len(blob) == dimensions * 2:
        result = np.frombuffer(blob, dtype="<f2").astype(np.float32)
    elif len(blob) == byte_width(dimensions):
        result = decode_rows(np.frombuffer(blob, dtype=np.uint8)[None], dimensions)[0]
    else:
        raise EmbeddingError("invalid stored vector")
    if not np.isfinite(result).all() or not np.linalg.norm(result) > 0:
        raise EmbeddingError("invalid stored vector")
    return result


def pack(blob, dimensions):
    if len(blob) == byte_width(dimensions):
        return blob
    return encode(decode(blob, dimensions))


def for_index(db, vector):
    from memory.store import get_manifest
    return (encode(vector) if get_manifest(db)["vector_encoding"] == ENCODING
            else vector.astype("<f2").tobytes())
