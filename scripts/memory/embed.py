"""Perplexity contextual embeddings through OpenRouter, spec rev 1 §2.7.

The launcher's Python needs only the standard library plus lazily imported numpy.
HTTP workers never touch SQLite. Each completed request commits its vectors and
receipt before the next one is collected, so an interrupted fill is resumable.
Provider response bodies, credentials and exception messages never enter results.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from collections import deque
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import threading
import time
from urllib import error, request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory.store import bump_vec_generation, get_manifest, update_manifest
from memory.spaces import HOSTED, LOCAL, configured_space
from memory import codec

URL = "https://openrouter.ai/api/v1/embeddings"
MODEL = HOSTED.model
LOCAL_MODEL = LOCAL.model
SPACE = HOSTED.name
DIMENSIONS = HOSTED.dimensions
RETRY_SECONDS = (5, 20, 60)
# An estimate, not a budget: §12's 6.5 M tokens for approximately $0.80.
ESTIMATED_DOLLARS_PER_MILLION_TOKENS = 0.12


def _embed_mode(db) -> str:
    """The recorded probe mode; an index that has not been probed still means contextual."""
    mode = get_manifest(db)["embed_mode"]
    return "contextual" if mode in (None, "", "not built yet") else mode


class EmbeddingError(Exception):
    """Only fixed descriptions, HTTP status codes and type names are retained."""

    def __init__(self, reason: str, *, status=None, input_rejected=False, request_too_large=False):
        super().__init__(reason)
        self.status = status
        self.input_rejected = input_rejected
        self.request_too_large = request_too_large


def numpy_module():
    try:
        import numpy
        return numpy
    except ImportError:
        raise EmbeddingError("numpy is not installed") from None


def estimated_tokens(text: str) -> int:
    return math.ceil(len(text) / 3.6)


def failure_name(exc: Exception) -> str:
    return str(exc) if isinstance(exc, EmbeddingError) else type(exc).__name__


def usage_counts(response: dict, texts: list[str]) -> dict:
    usage = response.get("usage") or {}
    tokens = usage.get("prompt_tokens", usage.get("total_tokens"))
    supplied_tokens = isinstance(tokens, (int, float)) and math.isfinite(tokens) and tokens >= 0
    if not supplied_tokens:
        tokens = sum(estimated_tokens(text) for text in texts)
    dollars = usage.get("cost")
    supplied_cost = isinstance(dollars, (int, float)) and math.isfinite(dollars) and dollars >= 0
    if not supplied_cost:
        dollars = tokens * ESTIMATED_DOLLARS_PER_MILLION_TOKENS / 1_000_000
    return {"tokens": int(tokens), "dollars": float(dollars),
            "tokens_estimated": not supplied_tokens, "dollars_estimated": not supplied_cost}


def parse_vectors(response: dict, lengths: list[int], *, space=HOSTED):
    """Place either answer shape, keep the named width, normalize and encode f16."""
    np = numpy_module()
    data = response.get("data")
    if not isinstance(data, list) or len(data) != sum(lengths):
        raise EmbeddingError("response vector count mismatch")
    offsets, total = [], 0
    for size in lengths:
        offsets.append(total)
        total += size
    placed = [None] * total
    for flat, item in enumerate(data):
        if not isinstance(item, dict):
            raise EmbeddingError("invalid embedding response")
        if "document_index" in item and "chunk_index" in item:
            d, c = item.get("document_index"), item.get("chunk_index")
            if not isinstance(d, int) or not isinstance(c, int) or not (
                    0 <= d < len(lengths) and 0 <= c < lengths[d]):
                raise EmbeddingError("invalid embedding indices")
            pos = offsets[d] + c
        else:
            pos = flat
        if placed[pos] is not None:
            raise EmbeddingError("duplicate embedding indices")
        try:
            vector = np.asarray(item["embedding"][:space.dimensions], dtype=np.float32)
            norm = np.linalg.norm(vector)
            if vector.shape != (space.dimensions,) or not np.isfinite(vector).all() or not norm > 0:
                raise ValueError
            placed[pos] = (vector / norm).astype("<f2")
        except (KeyError, TypeError, ValueError, OverflowError):
            raise EmbeddingError("invalid embedding values") from None
    if any(vector is None for vector in placed):
        raise EmbeddingError("response vector count mismatch")
    return np.stack(placed) if placed else np.empty((0, space.dimensions), dtype="<f2")


class HostedClient:
    """Saved OpenCode credential stays in this object's memory, never its repr."""

    def __init__(self, cfg: dict, *, key_getter=None, opener=None, sleep=None):
        from oc_usage_api import active_api_key
        self.space = configured_space(cfg)
        if self.space.provider != "openrouter":
            raise EmbeddingError("hosted embedder does not serve the named space")
        self.model = self.space.model
        self.opener, self.sleep = opener or request.urlopen, sleep or time.sleep
        try:
            self._key, account = (key_getter or active_api_key)("openrouter")
        except Exception as exc:
            raise EmbeddingError("OpenRouter credential unavailable: " + type(exc).__name__) from None
        self.binding = str(account.get("binding") or "OpenCode saved credential").replace(
            self._key, "[redacted]")

    _TOO_LARGE_CODES = frozenset({
        "context_length_exceeded", "max_tokens_exceeded", "token_limit_exceeded",
        "request_too_large", "payload_too_large",
    })
    _INPUT_REJECTED_CODES = frozenset({
        "invalid_input", "invalid_input_type", "invalid_request_error", "invalid_value",
    })

    @classmethod
    def _classify_http_error(cls, status: int, body: bytes) -> tuple[bool, bool]:
        """Decide input_rejected and request_too_large from HTTP status and structured error.code/param only."""
        if status == 413:
            return False, True
        if status != 400:
            return False, False
        try:
            payload = json.loads(body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return False, False
        err = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(err, dict):
            return False, False
        err_code = str(err.get("code") or "").strip().lower()
        err_type = str(err.get("type") or "").strip().lower()
        err_param = str(err.get("param") or "").strip().lower()
        too_large = err_code in cls._TOO_LARGE_CODES or err_type in cls._TOO_LARGE_CODES
        rejected = (not too_large) and (
            err_param == "input"
            or err_code in cls._INPUT_REJECTED_CODES
            or err_type in cls._INPUT_REJECTED_CODES
        )
        return rejected, too_large

    def _once(self, payload):
        try:
            req = request.Request(URL, data=json.dumps(payload).encode("utf-8"), method="POST",
                headers={"Authorization": "Bearer " + self._key, "Content-Type": "application/json"})
            with self.opener(req, timeout=60) as response:
                result = json.loads(response.read())
            if not isinstance(result, dict):
                raise EmbeddingError("invalid embedding response")
            if result.get("error"):
                # Some routes return an error envelope with HTTP 200.
                code = result["error"].get("code") if isinstance(result["error"], dict) else None
                code = code if isinstance(code, int) else None
                raise EmbeddingError(str(code) if code else "provider error", status=code)
            return result
        except error.HTTPError as exc:
            code = exc.code
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            rejected, too_large = self._classify_http_error(code, raw)
            raise EmbeddingError(str(code), status=code, input_rejected=rejected,
                                 request_too_large=too_large) from None
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(type(exc).__name__) from None

    def embed(self, pages: list[list[str]], *, input_type="document", mode="contextual"):
        flat = [text for page in pages for text in page]
        nested = input_type == "document" and mode == "contextual"
        payload = {"model": self.model, "input_type": input_type, "dimensions": self.space.dimensions,
                   "input": pages if nested else flat}
        # Search asks once, then keeps keyword and edge retrieval without a local fallback.
        retries = RETRY_SECONDS if input_type == "document" else ()
        for attempt in range(len(retries) + 1):
            try:
                response = self._once(payload)
                matrix = parse_vectors(response, [len(p) for p in pages] if nested else [len(flat)],
                                       space=self.space)
                return matrix, usage_counts(response, flat)
            except EmbeddingError as exc:
                if attempt == len(retries) or not (
                        exc.status == 429 or isinstance(exc.status, int) and 500 <= exc.status < 600):
                    raise
                self.sleep(retries[attempt])

    def close(self):
        pass


@dataclass(frozen=True)
class Target:
    chunk_id: int
    key: str
    page_sha: str
    norm_sha: str
    parts: int = 1


@dataclass
class Page:
    texts: list[str] = field(default_factory=list)
    targets: list[Target | None] = field(default_factory=list)
    weights: list[int] = field(default_factory=list)

    @property
    def tokens(self):
        return sum(estimated_tokens(text) for text in self.texts)

    def add(self, text, target=None, weight=None):
        self.texts.append(text)
        self.targets.append(target)
        self.weights.append(weight if weight is not None else max(1, len(text)))


def pending_documents(db, args, *, space=HOSTED, interval_minutes=60, record=None, now=None):
    """Keep L1/L2 immediate; refresh every other document at most once per interval.

    First sight is immediate. An interrupted refresh may resume the same page,
    but a newer page waits even if the previous attempt never completed.
    """
    now = int(time.time() * 1000) if now is None else now
    terms, values = ["c.retrievable=1",
        "(v.chunk_id IS NULL OR (d.level IN (1,2) AND v.page_sha IS NOT NULL AND v.page_sha!=d.page_sha))"], [
        space.name, space.model, *codec.index_sizes(db, space.dimensions)]
    for column, selected in (("level", getattr(args, "levels", None)),
                             ("kind", getattr(args, "kinds", None))):
        if selected:
            terms.append(f"d.{column} IN ({','.join('?' for _ in selected)})")
            values.extend(selected)
    sql = """SELECT c.chunk_id,c.doc_id,d.key,d.level,d.page_sha FROM chunks c JOIN docs d USING(doc_id)
        LEFT JOIN vec v ON v.chunk_id=c.chunk_id AND v.space=? AND v.model=? AND length(v.v) IN (?,?)
        WHERE """ + " AND ".join(terms)
    sql += " ORDER BY d.event_ts DESC,d.doc_id DESC,c.seq"
    limit = getattr(args, "limit", None)
    candidates, documents = {}, {}
    for row in db.execute(sql, values):
        candidate = candidates.setdefault(row["doc_id"], {"row": row, "ids": set()})
        candidate["ids"].add(row["chunk_id"])
    plans, deferred = [], 0
    remaining = None if limit is None else max(0, limit)
    for doc_id, candidate in candidates.items():
        row, wanted = candidate["row"], candidate["ids"]
        state = db.execute("SELECT * FROM embedding_docs WHERE doc_key=? AND space=?",
                           (row["key"], space.name)).fetchone()
        last = state["embedded_ts"] if state else None
        timestamps = [value for value in (
            last, state["refresh_ts"] if state else None) if value is not None]
        latest = max(timestamps) if timestamps else None
        if row["level"] in (1, 2):
            reason = "immediate level"
        elif state and state["refresh_sha"] == row["page_sha"]:
            reason = "resume current page"
        elif latest is None:
            reason = "new document"
        elif now - latest >= interval_minutes * 60_000:
            reason = "interval elapsed"
        else:
            reason = "deferred until interval"
        plan = {"key": row["key"], "level": row["level"], "page_sha": row["page_sha"],
                "pending_chunks": len(wanted), "decision": reason, "embedded_ts": last,
                "observed_sha": state["observed_sha"] if state else None}
        if reason == "deferred until interval":
            deferred += len(wanted)
        elif remaining is None or remaining:
            selected = wanted if remaining is None else set(sorted(wanted)[:remaining])
            documents[doc_id] = selected
            if remaining is not None:
                remaining -= len(selected)
            db.execute("""INSERT INTO embedding_docs(doc_key,space,refresh_sha,refresh_ts)
                VALUES(?,?,?,?) ON CONFLICT(doc_key,space) DO UPDATE SET
                refresh_sha=excluded.refresh_sha,refresh_ts=excluded.refresh_ts
                WHERE embedding_docs.refresh_sha IS NOT excluded.refresh_sha""",
                (row["key"], space.name, row["page_sha"], now))
        else:
            plan["decision"] = "outside requested chunk limit"
        plans.append(plan)
    if record is not None:
        record.update(documents=plans, deferred_documents=sum(
            p["decision"] == "deferred until interval" for p in plans), deferred_chunks=deferred,
            reembed_interval_minutes=interval_minutes)
    return documents


# @beacon[
#   id=opc-memory@observe_documents,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Records covered source pages and adopts existing vector dates in float16 or compact storage after ingest; observations never bypass the hourly cadence and a manual embed is not an ingest.,
# ]
def observe_documents(db, args, *, space=HOSTED):
    """Record covered pages in either encoding without bypassing vector cadence."""
    levels = getattr(args, "levels", None) or list(range(1, 7))
    db.execute("""INSERT INTO embedding_docs(doc_key,space,embedded_ts,observed_sha)
        SELECT d.key,?,CASE WHEN EXISTS(
            SELECT 1 FROM chunks c JOIN vec v USING(chunk_id) WHERE c.doc_id=d.doc_id
            AND v.space=? AND v.model=? AND length(v.v) IN (?,?)) THEN d.ingested_ts END,d.page_sha
        FROM docs d WHERE d.level IN (""" + ",".join("?" for _ in levels) + """)
        ON CONFLICT(doc_key,space) DO UPDATE SET observed_sha=excluded.observed_sha
        WHERE embedding_docs.observed_sha IS NOT excluded.observed_sha""",
        (space.name, space.name, space.model, *codec.index_sizes(db, space.dimensions), *levels))
    db.commit()


def document_pages(db, doc_id, wanted, settings, mode):
    """Send only page cuts with selected targets, retaining their ordered context.

    A stored fenced block stays one source chunk. Its wire pieces are at most
    4,000 characters and their length-weighted mean becomes that chunk's vector.
    """
    doc = db.execute("SELECT key,page_sha FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
    rows = [dict(row) for row in db.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY seq", (doc_id,))]
    if not settings.get("context_rows", True):
        rows = [row for row in rows if row["class"] != "context"]
    if not rows:
        return
    opening = rows[0]["text"] if rows[0]["class"] == "context" else ""
    max_tokens = min(settings.get("max_page_tokens", 24000), 24000,
                     settings.get("max_request_tokens", 60000))
    # Ordinary source chunks are <= 1,200 chars; this also handles imported long text.
    wire_chars = max(1, int(max_tokens * 3.6) - len(opening) - 302)
    page, previous = Page(), ""
    for row in rows:
        # OpenRouter rejects empty input strings. Keep the source bytes untouched;
        # a missing context paragraph gets an explicit, non-retrievable wire label.
        text = row["text"] or ("[Empty context row.]" if row["class"] == "context"
                               else "[Empty source paragraph.]")
        cut = min(4000, wire_chars) if re.match(r"^\s*(```|~~~)", text) else wire_chars
        parts = [text[i:i + cut] for i in range(0, len(text), cut)] or [""]
        target = (Target(row["chunk_id"], doc["key"], doc["page_sha"], row["norm_sha"], len(parts))
                  if row["chunk_id"] in wanted else None)
        if mode == "flat":
            if row["retrievable"]:
                for part in parts:
                    prefix = "\n".join(value for value in (opening, previous[-300:]) if value)
                    item = prefix + "\n" + part if prefix else part
                    if page.texts and (page.tokens + estimated_tokens(item) > max_tokens
                                       or len(page.texts) >= 16000):
                        if any(page.targets):
                            yield page
                        page = Page()
                    page.add(item, target, len(part))
            previous = text
            continue
        for part in parts:
            if page.texts and (page.tokens + estimated_tokens(part) > max_tokens
                               or len(page.texts) >= 16000):
                if any(page.targets):
                    yield page
                page = Page()
                if opening:
                    page.add(opening)
            page.add(part, target, len(part))
        previous = text
    if page.texts:
        if any(page.targets):
            yield page


def batches(db, documents, settings, mode):
    token_limit = min(settings.get("max_request_tokens", 60000), 60000)
    page_limit = min(settings.get("max_request_pages", 200), 200)
    batch, tokens, chunks = [], 0, 0
    for doc_id, wanted in documents.items():
        for page in document_pages(db, doc_id, wanted, settings, mode):
            if batch and (tokens + page.tokens > token_limit or len(batch) >= page_limit
                          or chunks + len(page.texts) > 16000):
                yield batch
                batch, tokens, chunks = [], 0, 0
            batch.append(page)
            tokens += page.tokens
            chunks += len(page.texts)
    if batch:
        yield batch


def split_batch(batch):
    """Repack a token-limit rejection without changing source order or vector targets."""
    if len(batch) > 1:
        cut = len(batch) // 2
        return [batch[:cut], batch[cut:]]
    page = batch[0]
    if len(page.texts) < 2:
        return []
    cut = max(2 if page.targets[0] is None else 1, len(page.texts) // 2)
    left = Page(page.texts[:cut], page.targets[:cut], page.weights[:cut])
    right = Page(page.texts[cut:], page.targets[cut:], page.weights[cut:])
    if page.targets[0] is None:
        right.texts.insert(0, page.texts[0])
        right.targets.insert(0, None)
        right.weights.insert(0, page.weights[0])
    # A context row plus one oversized source item cannot be made smaller here.
    return [[left], [right]] if len(right.texts) < len(page.texts) else []


def probe_client(db, client):
    """Each embed run probes synthetic two-by-two input; input-specific 400 means flat."""
    pages = [["A synthetic page about gardens.", "Roses bloom in spring."],
             ["A synthetic page about music.", "A piano has black and white keys."]]
    fallback = None
    try:
        vectors, usage = client.embed(pages, mode="contextual")
        mode = "contextual"
    except EmbeddingError as exc:
        if exc.status != 400 or not exc.input_rejected:
            raise
        fallback = "nested input refused: 400; using flat items with page context"
        vectors, usage = client.embed(pages, mode="flat")
        mode = "flat"
    update_manifest(db, embed_mode=mode)
    db.commit()
    return {"mode": mode, "dimensions": vectors.shape[1], "reason": fallback, **usage}


def make_client(cfg, provider=None):
    provider = provider or cfg.get("embed", {}).get("provider", "openrouter")
    space = configured_space(cfg)
    if provider != space.provider:
        raise EmbeddingError("provider does not serve " + space.name +
                             "; local embeddings use " + LOCAL.name)
    if provider == "local":
        return LocalClient(cfg)
    return HostedClient(cfg)


# @beacon[
#   id=opc-memory@save_vectors,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Stores witnessed vectors in this index's compact or pre-conversion encoding and marks a refresh complete only when every current target is present in the same named model space.,
# ]
def save_vectors(db, batch, matrix, model, partials=None, *, space=HOSTED):
    """Commit the index's vector encoding and stamp only a completed refresh."""
    np = numpy_module()
    vector_sizes = codec.index_sizes(db, space.dimensions)
    if model != space.model or matrix.shape != (
            sum(len(page.texts) for page in batch), space.dimensions):
        raise EmbeddingError("embedding result does not match the named space")
    grouped = partials if partials is not None else {}
    for target, weight, vector in zip(
            [target for page in batch for target in page.targets],
            [weight for page in batch for weight in page.weights], matrix):
        if target is not None:
            grouped.setdefault(target, []).append((weight, vector))
    saved = 0
    try:
        for target, parts in list(grouped.items()):
            if len(parts) != target.parts:
                continue
            vector = sum(weight * value.astype(np.float32) for weight, value in parts)
            vector /= np.linalg.norm(vector)
            blob = codec.for_index(db, vector)
            cur = db.execute("""INSERT OR REPLACE INTO vec(chunk_id,space,model,v,page_sha)
                SELECT c.chunk_id,?,?,?,? FROM chunks c JOIN docs d USING(doc_id)
                WHERE c.chunk_id=? AND c.retrievable=1 AND d.key=? AND d.page_sha=? AND c.norm_sha=?""",
                (space.name, model, blob, target.page_sha,
                 target.chunk_id, target.key, target.page_sha, target.norm_sha))
            saved += cur.rowcount
            del grouped[target]
        if saved:
            bump_vec_generation(db)
            for key, sha in {(t.key, t.page_sha) for p in batch for t in p.targets if t}:
                db.execute("""UPDATE embedding_docs SET embedded_ts=?,refresh_sha=NULL,refresh_ts=NULL
                    WHERE doc_key=? AND space=? AND refresh_sha=? AND EXISTS(
                        SELECT 1 FROM docs d WHERE d.key=? AND d.page_sha=? AND NOT EXISTS(
                            SELECT 1 FROM chunks c LEFT JOIN vec v ON v.chunk_id=c.chunk_id
                             AND v.space=? AND v.model=? AND length(v.v) IN (?,?)
                            WHERE c.doc_id=d.doc_id AND c.retrievable=1 AND
                            (v.chunk_id IS NULL OR (d.level IN (1,2) AND v.page_sha IS NOT NULL
                                                    AND v.page_sha!=d.page_sha))))""",
                    (int(time.time() * 1000), key, space.name, sha, key, sha,
                      space.name, model, *vector_sizes))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return saved


def add_usage(record, usage):
    for key in ("tokens", "dollars"):
        record[key] += usage[key]
    for key in ("tokens_estimated", "dollars_estimated"):
        record[key] = record.get(key, False) or usage[key]


def finish_record(db, record, started, *, quiet=False):
    record["seconds"] = round(time.monotonic() - started, 3)
    record["dollars"] = round(record["dollars"], 9)
    update_manifest(db, last_embed_json=json.dumps(record, ensure_ascii=False))
    db.commit()
    if not quiet:
        print(f"embed: {record.get('chunks', 0)} chunks · {record['tokens']} tokens · "
              f"${record['dollars']:.6f}" + (" estimated" if record.get("dollars_estimated") else "") +
              f" · {record['seconds']:.3f} s · {record.get('mode', 'unavailable')}" +
              (f" · {record['reason']}" if record.get("reason") else ""))
    return record


def probe(args, cfg) -> dict:
    """CLI fn(args, cfg); prove account binding and shape without exposing the key."""
    started, db, client = time.monotonic(), args.store, None
    record = {"at": int(time.time() * 1000), "command": "probe", "chunks": 0,
              "tokens": 0, "dollars": 0, "exit_code": 0}
    try:
        numpy_module()
        client = make_client(cfg, getattr(args, "provider", None))
        result = probe_client(db, client)
        record.update(result, model=client.model, account=client.binding, space=client.space.name)
        if not getattr(args, "json", False):
            print(f"probe: {result['mode']} · {result['dimensions']} values · {client.binding}")
    except Exception as exc:
        record.update(reason="embedding probe failed: " + failure_name(exc), exit_code=1)
    finally:
        if client is not None:
            client.close()
    return finish_record(db, record, started, quiet=getattr(args, "json", False))


# @beacon[
#   id=opc-memory@embed_pending,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Keeps L1-L2 immediate and L3-L6 on their existing cadence with resumable named-space vectors in the index's storage encoding; compact rows remain current without paid re-embedding and no local fallback is added.,
# ]
def embed_pending(args, cfg) -> dict:
    """Resume named-space vectors in this index's encoding with unchanged cadence."""
    started, db, client = time.monotonic(), args.store, None
    record = {"at": int(time.time() * 1000), "command": "embed", "chunks": 0, "requests": 0,
              "failed_requests": 0, "tokens": 0, "dollars": 0, "exit_code": 0,
              "order": "newest documents first"}
    try:
        numpy_module()
        space = configured_space(cfg)
        vector_sizes = codec.index_sizes(db, space.dimensions)
        record.update(space=space.name, dimensions=space.dimensions)
        if getattr(args, "rebuild_cache", False) or getattr(args, "retire_space", None):
            from memory.vectors import maintain
            record.update(maintain(db, cfg, rebuild=getattr(args, "rebuild_cache", False),
                                  retire=getattr(args, "retire_space", None)))
            return finish_record(db, record, started, quiet=getattr(args, "json", False))
        settings = cfg.get("embed", {})
        documents = pending_documents(db, args, space=space,
            interval_minutes=settings.get("reembed_interval_minutes", 60), record=record,
            now=record["at"])
        for plan in record["documents"]:
            doc_id = db.execute("SELECT doc_id FROM docs WHERE key=?", (plan["key"],)).fetchone()[0]
            wanted = {r[0] for r in db.execute(
                "SELECT chunk_id FROM chunks WHERE doc_id=? AND retrievable=1", (doc_id,))}
            plan["estimated_tokens"] = sum(p.tokens for p in document_pages(
                db, doc_id, wanted, settings, _embed_mode(db)))
            plan["selected_estimated_tokens"] = sum(p.tokens for p in document_pages(
                db, doc_id, documents.get(doc_id, set()), settings, _embed_mode(db)))
        db.commit()
        record["selected"] = sum(map(len, documents.values()))
        if not documents:
            record.update(mode=_embed_mode(db), reason="no pending chunks")
        else:
            client = make_client(cfg, getattr(args, "provider", None))
            result = probe_client(db, client)
            add_usage(record, result)
            record.update(mode=result["mode"], model=client.model, account=client.binding,
                          reason=result["reason"])
            iterator = iter(batches(db, documents, cfg.get("embed", {}), result["mode"]))
            repacked = deque()
            concurrency = min(4, cfg.get("embed", {}).get("concurrency", 4))
            # LocalClient serializes its persistent model subprocess.
            if getattr(args, "provider", None) == "local" or isinstance(client, globals().get("LocalClient", ())):
                concurrency = 1
            partials = {}
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                active = {}
                def submit():
                    batch = repacked.popleft() if repacked else next(iterator, None)
                    if batch is None:
                        return False
                    active[pool.submit(client.embed, [p.texts for p in batch], mode=result["mode"])] = batch
                    return True
                for _ in range(concurrency):
                    if not submit():
                        break
                while active:
                    ready, _ = wait(active, return_when=FIRST_COMPLETED)
                    for future in ready:
                        batch = active.pop(future)
                        record["requests"] += 1
                        try:
                            matrix, usage = future.result()
                            add_usage(record, usage)
                            record["chunks"] += save_vectors(db, batch, matrix, client.model, partials,
                                                             space=client.space)
                        except Exception as exc:
                            smaller = split_batch(batch) if (
                                isinstance(exc, EmbeddingError) and exc.request_too_large) else []
                            if smaller:
                                repacked.extendleft(reversed(smaller))
                                record["split_requests"] = record.get("split_requests", 0) + 1
                            else:
                                record["failed_requests"] += 1
                                record.update(reason="embedding request failed: " + failure_name(exc), exit_code=1)
                        # Durable progress, even if the process dies during the next request.
                        finish_record(db, record, started, quiet=True)
                        submit()
            record["remaining_selected"] = sum(1 for ids in documents.values() for cid in ids
                if not db.execute("""SELECT 1 FROM vec v JOIN chunks c USING(chunk_id)
                    JOIN docs d USING(doc_id) WHERE v.chunk_id=? AND v.space=?
                    AND v.model=? AND length(v.v) IN (?,?) AND
                    (d.level NOT IN (1,2) OR v.page_sha IS NULL OR v.page_sha=d.page_sha)""",
                    (cid, space.name, space.model, *vector_sizes)).fetchone())
    except Exception as exc:
        record.update(reason="embedding failed: " + failure_name(exc), exit_code=1)
    finally:
        if client is not None:
            client.close()
    return finish_record(db, record, started, quiet=getattr(args, "json", False))


class LocalClient:
    """Explicit standalone local space; never a backup for the hosted space."""

    def __init__(self, cfg: dict, *, runner=None, popen=None):
        self.space = LOCAL
        self.model = self.space.model
        self.binding = "standalone local Perplexity model · " + self.space.name
        self._lock = threading.Lock()
        self._process = None
        self._popen = popen or subprocess.Popen
        runner_path = Path(__file__).with_name("embed_local.py")
        self._command = runner or [str(Path(cfg["cache_dir"]) / "venv/bin/python"),
                                  "-u", str(runner_path), "--model", self.model]
        if runner is None and not all(Path(p).is_file() for p in (self._command[0], runner_path)):
            raise EmbeddingError("local embedder venv or runner is missing")

    def embed(self, pages, *, input_type="document", mode="contextual"):
        with self._lock:
            try:
                if self._process is None:
                    self._process = self._popen(self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True, bufsize=1,
                        env={**os.environ, "TOKENIZERS_PARALLELISM": "false"})
                process = self._process
                flat = [text for page in pages for text in page]
                wire_pages = pages if mode == "contextual" else [[text] for text in flat]
                payload = {"model": self.model, "input_type": input_type, "dimensions": self.space.dimensions,
                           "input": flat if input_type == "query" else wire_pages}
                process.stdin.write(json.dumps(payload) + "\n")
                process.stdin.flush()
                with selectors.DefaultSelector() as ready:
                    ready.register(process.stdout, selectors.EVENT_READ)
                    if not ready.select(timeout=600):
                        raise EmbeddingError("local embedding timed out")
                response = json.loads(process.stdout.readline())
                if not isinstance(response, dict) or response.get("error"):
                    raise EmbeddingError("local model could not embed")
                if (response.get("space") != self.space.name or response.get("model") != self.model
                        or response.get("dimensions") != self.space.dimensions):
                    raise EmbeddingError("local response does not match its standalone space")
                lengths = [len(p) for p in wire_pages] if input_type == "document" else [len(flat)]
                matrix = parse_vectors(response, lengths, space=self.space)
                return matrix, {"tokens": sum(estimated_tokens(text) for text in flat), "dollars": 0.0,
                                "tokens_estimated": True, "dollars_estimated": False}
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingError("local embedding failed: " + type(exc).__name__) from None

    def close(self):
        process = self._process
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        finally:
            process.stdout.close()
            self._process = None


# @beacon[
#   id=opc-memory@query_vectors,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Embeds all search phrasings once in the configured named space at its model width; hosted failure returns a secret-free keyword-only reason and never calls or pads the standalone local embedder.,
# ]
def query_vectors(phrasings: list[str], *, cfg: dict | None = None, mode="contextual") -> dict:
    """Return vectors and their space identity, or a reason for keyword-only search."""
    client = None
    try:
        numpy_module()
        if cfg is None:
            from memory.config import load
            cfg = load()
        space = configured_space(cfg)
        client = make_client(cfg)
        matrix, _ = client.embed([phrasings], input_type="query", mode="flat")
        return {"vectors": matrix, "model": client.model + " · " + mode + " · " + space.name,
                "space": client.space.name, "mode": mode, "reason": None}
    except Exception as exc:
        return {"vectors": None, "mode": mode, "reason": "query embedding failed: " + failure_name(exc)}
    finally:
        if client is not None:
            client.close()
