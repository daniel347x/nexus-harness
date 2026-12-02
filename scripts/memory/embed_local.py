"""Standalone local embedding runner: one warm Perplexity 0.6B model, JSON lines.

Run directly with the model environment's own Python:

    <venv>/bin/python scripts/memory/embed_local.py

Each stdin line is one JSON request; each stdout line is exactly one JSON
response and nothing else is ever written to stdout. Model and library logs go
to stderr only, and the model stays loaded for the life of the process.

This runner is standalone: it loads the local 0.6B checkpoint and publishes its
own 1,024-value space, ``pplx-local-ctx-1024``. It never serves the hosted 9B
space and never pads its native 1,024 values to 2,048; a request's
``dimensions``, when present, must equal the local space width.

Document request (nested page chunks, contextual mode):

    {"model": "perplexity-ai/pplx-embed-v2-context-0.6b",
     "input_type": "document", "dimensions": 1024,
     "input": [["chunk one of page zero", "chunk two of page zero"], [...]]}

Query request (flat phrasings):

    {"model": "perplexity-ai/pplx-embed-v2-context-0.6b",
     "input_type": "query", "dimensions": 1024,
     "input": ["what did Dan decide about the allocator", "..."]}

Document responses carry one entry per chunk, tagged with the page and the
chunk's position inside it; query responses carry one entry per phrasing:

    {"data": [{"embedding": [...], "document_index": 0, "chunk_index": 0}, ...],
     "model": "perplexity-ai/pplx-embed-v2-context-0.6b",
     "space": "pplx-local-ctx-1024", "dimensions": 1024}
    {"data": [{"embedding": [...], "index": 0}, ...], "model": "...",
     "space": "pplx-local-ctx-1024", "dimensions": 1024}

Every vector is the model's first 1,024 values and is L2-normalized; values
are finite and within [-1, 1], so they store without overflow as float16.

A failed request answers ``{"error": {"type": "<exception class name>"}}`` and
the loop carries on serving later lines.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory.spaces import LOCAL


LOCAL_SPACE = LOCAL.name
LOCAL_DIMENSIONS = LOCAL.dimensions
DEFAULT_MODEL = LOCAL.model
DEFAULT_DIMENSIONS = LOCAL_DIMENSIONS
MAX_BATCH_DOCUMENTS = 32
MAX_BATCH_TOKENS = 32768
MAX_QUERY_BATCH_TOKENS = 8192
# A forward pass pads every item to the batch's longest page, so its work is
# longest * count. Keep mixed long and short pages from overpacking a forward.
MAX_PADDED_WORK = 8192


def _document_text(model, chunks: list[str]) -> str:
    """Rebuild the exact joined text the model feeds its tokenizer for one document."""
    parts = [model.config.document_prefix]
    for index, chunk in enumerate(chunks):
        if index:
            parts.append(model.config.boundary_marker)
        parts.append(chunk)
    return "".join(parts)


def _token_length(tokenizer, text: str) -> int:
    return len(tokenizer(text, add_special_tokens=False)["input_ids"])


def _plan_batches(lengths: list[int], *, max_documents: int = MAX_BATCH_DOCUMENTS,
                  max_tokens: int = MAX_BATCH_TOKENS,
                  max_padded_work: int = MAX_PADDED_WORK) -> list[list[int]]:
    """Group item indexes greedily so one forward pass's padded work stays inside budget.

    The model pads every item in a batch to that batch's longest page, so a
    batch of ``n`` items is charged ``longest * n``, not the sum of true
    lengths; summing lengths would overpack a batch that is mostly short pages
    beside one long one. An item longer than the budget still becomes a
    singleton batch, and item order is never changed. Indexes are original
    positions, so callers can place every result without renumbering.
    """
    limit = min(max_tokens, max_padded_work)
    batches: list[list[int]] = []
    current: list[int] = []
    longest = 0
    for index, length in enumerate(lengths):
        if current and (len(current) >= max_documents
                        or max(longest, length) * (len(current) + 1) > limit):
            batches.append(current)
            current, longest = [], 0
        current.append(index)
        longest = max(longest, length)
    if current:
        batches.append(current)
    return batches


def _tidy_vector(values, dimensions: int) -> list[float]:
    """Keep the leading embedding dimensions, L2-normalize, and return plain floats."""
    import numpy as np

    vector = np.asarray(values, dtype=np.float32).reshape(-1)
    if vector.size < dimensions:
        raise ValueError("embedding has fewer values than the requested dimensions")
    if vector.size > dimensions:
        vector = vector[:dimensions]
    norm = float(np.linalg.norm(vector))
    if norm > 0.0:
        vector = vector / norm
    if not np.all(np.isfinite(vector)):
        raise ValueError("embedding is not finite")
    return vector.tolist()


def _reply(data: list[dict], model_name: str) -> dict:
    """Name the runner's own space and advertise the width derived from it."""
    return {"data": data, "model": model_name, "space": LOCAL_SPACE,
            "dimensions": LOCAL_DIMENSIONS}


def _embed_documents(model, inputs: list, dimensions: int, model_name: str) -> dict:
    documents: list[list[str]] = []
    for document in inputs:
        if not isinstance(document, list) or any(
            not isinstance(chunk, str) for chunk in document
        ):
            raise TypeError("each document must be a list of text chunks")
        documents.append(document)
    data: list[dict] = []
    if documents:
        tokenizer = model.tokenizer
        lengths = [_token_length(tokenizer, _document_text(model, chunks))
                   for chunks in documents]
        for batch in _plan_batches(lengths):
            rows = model.encode(
                [documents[index] for index in batch],
                batch_size=len(batch),
                normalize_embeddings=True,
            )
            for document_index, matrix in zip(batch, rows, strict=True):
                for chunk_index, values in enumerate(matrix):
                    data.append({
                        "embedding": _tidy_vector(values, dimensions),
                        "document_index": document_index,
                        "chunk_index": chunk_index,
                    })
    return _reply(data, model_name)


def _embed_queries(model, inputs: list, dimensions: int, model_name: str) -> dict:
    queries: list[str] = []
    for text in inputs:
        if not isinstance(text, str):
            raise TypeError("each query must be a text string")
        queries.append(text)
    data: list[dict] = []
    if queries:
        tokenizer = model.tokenizer
        lengths = [_token_length(tokenizer, model.config.query_prefix + text)
                   for text in queries]
        for batch in _plan_batches(lengths, max_tokens=MAX_QUERY_BATCH_TOKENS):
            rows = model.encode_queries(
                [[queries[index]] for index in batch],
                batch_size=len(batch),
                normalize_embeddings=True,
            )
            for index, matrix in zip(batch, rows, strict=True):
                data.append({"embedding": _tidy_vector(matrix[0], dimensions),
                             "index": index})
    return _reply(data, model_name)


def handle_request(request, *, model, model_name: str) -> dict:
    """Answer one protocol request with the already loaded local model.

    The request's ``model`` field is informational: this process keeps one local
    model warm, answers every request with it, and names its own space in the
    response. ``dimensions`` must be the local space's width; a wider request
    is refused rather than zero-padded to another space's shape.
    """
    if not isinstance(request, dict):
        raise TypeError("request must be a JSON object")
    input_type = request.get("input_type")
    if input_type not in ("document", "query"):
        raise ValueError("input_type must be 'document' or 'query'")
    dimensions = request.get("dimensions", LOCAL_DIMENSIONS)
    if isinstance(dimensions, bool) or not isinstance(dimensions, int):
        raise ValueError("dimensions must be a positive integer")
    if dimensions != LOCAL_DIMENSIONS:
        raise ValueError("dimensions must equal the local space width")
    native = int(getattr(model.config, "embedding_dim", LOCAL_DIMENSIONS))
    if native < LOCAL_DIMENSIONS:
        raise ValueError("model embedding_dim is narrower than the local space")
    inputs = request.get("input")
    if not isinstance(inputs, list):
        raise TypeError("input must be a list")
    if input_type == "document":
        return _embed_documents(model, inputs, dimensions, model_name)
    return _embed_queries(model, inputs, dimensions, model_name)


def serve(stream_in, stream_out, *, model, model_name: str, log=None) -> None:
    """Read one JSON request per line, write one JSON response per line."""
    log = sys.stderr if log is None else log
    for raw in stream_in:
        line = raw.strip()
        if not line:
            continue
        try:
            response = handle_request(json.loads(line), model=model, model_name=model_name)
        except Exception as error:  # one bad request never stops the serving loop
            print(f"embed_local: request failed: {type(error).__name__}",
                  file=log, flush=True)
            response = {"error": {"type": type(error).__name__}}
        stream_out.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream_out.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Serve local memory embeddings as JSON lines on stdin/stdout.")
    parser.add_argument(
        "--model", default=os.environ.get("MEM_EMBED_LOCAL_MODEL", DEFAULT_MODEL),
        help="Hugging Face repo id or local directory of the embedder (default: %(default)s)")
    parser.add_argument(
        "--device", default=None,
        help="torch device such as cuda or cpu (default: cuda when available)")
    return parser


def load_model(name: str, device: str):
    """Load the standalone 0.6B contextual embedder once and keep it ready."""
    import torch
    from transformers import AutoModel, AutoTokenizer

    dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
    model = AutoModel.from_pretrained(
        name,
        trust_remote_code=True,
        dtype=dtype,
        attn_implementation="sdpa",
    )
    # The checkpoint's lazy tokenizer getter reads config._commit_hash, which this
    # transformers version does not set when it loads from the local cache, so the
    # tokenizer is resolved here and handed to the model's documented setter.
    model.tokenizer = AutoTokenizer.from_pretrained(
        name, trust_remote_code=True, padding_side="right")
    return model.to(device).eval()


# @beacon[
#   id=opc-memory@embed_local_main,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Standalone local Perplexity 0.6B JSON-lines runner in its own pplx-local-ctx-1024 space: document requests return ordered per-chunk vectors, query requests one per phrasing, padded batches stay bounded, and errors expose only their type.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Load once, serve the standalone local 1,024-value space, and exit when stdin closes."""
    args = build_parser().parse_args(argv)
    import torch

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    print(f"embed_local: loading {args.model} on {device}", file=sys.stderr, flush=True)
    try:
        model = load_model(args.model, device)
    except Exception as error:
        print(f"embed_local: load failed: {type(error).__name__}",
              file=sys.stderr, flush=True)
        return 1
    native = int(getattr(model.config, "embedding_dim", DEFAULT_DIMENSIONS))
    dtype = next(model.parameters()).dtype
    print(f"embed_local: ready (space={LOCAL_SPACE}, embedding_dim={LOCAL_DIMENSIONS}, "
          f"native={native}, dtype={dtype}, device={device})",
          file=sys.stderr, flush=True)
    serve(sys.stdin, sys.stdout, model=model, model_name=args.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
