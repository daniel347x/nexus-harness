"""Local embedding runner for the memory meaning index: one warm model, JSON lines.

Started once by the memory embed layer with this environment's own Python:

    <venv>/bin/python scripts/memory/embed_local.py

Each stdin line is one JSON request; each stdout line is exactly one JSON
response and nothing else is ever written to stdout. Model and library logs go
to stderr only, and the model stays loaded for the life of the process.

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
     "model": "perplexity-ai/pplx-embed-v2-context-0.6b"}
    {"data": [{"embedding": [...], "index": 0}, ...], "model": "..."}

Every vector keeps the model's first ``dimensions`` values (1024 by default,
the shared pplx-ctx-1024 space) and is L2-normalized; values are finite and
within [-1, 1], so they store without overflow as float16.

A failed request answers ``{"error": {"type": "<exception class name>"}}`` and
the loop carries on serving later lines.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

DEFAULT_MODEL = "perplexity-ai/pplx-embed-v2-context-0.6b"
DEFAULT_DIMENSIONS = 1024
MAX_BATCH_DOCUMENTS = 32
MAX_BATCH_TOKENS = 32768
MAX_QUERY_BATCH_TOKENS = 8192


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
                  max_tokens: int = MAX_BATCH_TOKENS) -> list[list[int]]:
    """Group item indexes greedily so one forward pass stays inside one token budget."""
    batches: list[list[int]] = []
    current: list[int] = []
    total = 0
    for index, length in enumerate(lengths):
        if current and (len(current) >= max_documents or total + length > max_tokens):
            batches.append(current)
            current, total = [], 0
        current.append(index)
        total += length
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
    return {"data": data, "model": model_name}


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
    return {"data": data, "model": model_name}


def handle_request(request, *, model, model_name: str) -> dict:
    """Answer one protocol request with the already loaded local model.

    The request's ``model`` field is informational: this process keeps one local
    model warm, answers every request with it, and names it in the response.
    """
    if not isinstance(request, dict):
        raise TypeError("request must be a JSON object")
    input_type = request.get("input_type")
    if input_type not in ("document", "query"):
        raise ValueError("input_type must be 'document' or 'query'")
    dimensions = request.get("dimensions", DEFAULT_DIMENSIONS)
    if isinstance(dimensions, bool) or not isinstance(dimensions, int) or dimensions < 1:
        raise ValueError("dimensions must be a positive integer")
    native = int(getattr(model.config, "embedding_dim", DEFAULT_DIMENSIONS))
    if dimensions > native:
        raise ValueError("dimensions exceeds the model's embedding_dim")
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
    """Load the contextual embedder once in bf16 on the GPU and keep it ready."""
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
#   comment=Serves JSON lines with one warm local Perplexity contextual embedder: document requests return ordered per-chunk vectors, query requests return one vector per phrasing, and errors expose only their type on both output streams.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Load once, serve the shared embedding space, and exit when stdin closes."""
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
    print(f"embed_local: ready (embedding_dim={native}, dtype={dtype}, device={device})",
          file=sys.stderr, flush=True)
    serve(sys.stdin, sys.stdout, model=model, model_name=args.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
