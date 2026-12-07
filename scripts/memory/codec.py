"""Four-bit normalized coordinates; the embedding model and width do not change.

One sign bit and three magnitude bits per coordinate, two coordinates per byte.
The fixed magnitude codebook resolves the dense part of a normalized embedding
in units of 1/sqrt(dimensions), with an exact endpoint for sparse unit vectors.
There is no per-row scale, header, codebook, or second vector copy.
"""
from __future__ import annotations

import math

ENCODING = "normalized-q4-v1"


def byte_width(dimensions):
    return (dimensions + 1) // 2


def valid_sizes(dimensions):
    # Old files remain readable until the explicit operator conversion.
    return dimensions * 2, byte_width(dimensions)


def index_sizes(db, dimensions):
    from memory.store import get_meta
    return (valid_sizes(dimensions) if get_meta(db, "vector_encoding") == ENCODING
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
    from memory.store import get_meta
    return (encode(vector) if get_meta(db, "vector_encoding") == ENCODING
            else vector.astype("<f2").tobytes())
