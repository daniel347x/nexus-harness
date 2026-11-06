"""Normally content-free stream observation, never a connection or native-work owner.

Relay owns immutable physical cells. One off-path worker consumes already-forwarded
bytes and native scalar files, then publishes immutable enrichment. Neither status
nor relay publication takes a parser/writer/native-reader lock. Schema: §6 of
[ap:USO4Q5] rev 2; fingerprints deliberately differ from legacy JS SHA-1.
An explicitly enabled raw-argument recorder uses this same off-path parser only;
its bounded evidence ring is separate from all content-free status/accounting.
"""
from __future__ import annotations

import codecs
import hashlib
import itertools
import json
import os
import queue
import re
import threading
import time
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path

from raw_argument_recorder import RawArgumentRecorder

SCHEMA = 2
OBSERVE_HEADERS = {"x-oc-observe-" + name for name in (
    "schema", "call-id", "native-epoch", "plugin-generation", "plugin-hash", "kind", "agent", "model", "native-state")}
TERMINALS = {"response.completed", "response.incomplete", "response.failed", "error"}
KINDS = {"primary", "title", "generate", "compaction"}
EXECUTION_ENDS = {"session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"}
NATIVE_TYPES = {"session.step." + t for t in ("started", "streamed", "ended", "failed")} | {
    "session.tool.input.started", "session.tool.called", "session.tool.success", "session.tool.failed",
    "session.reasoning.started", "session.reasoning.ended", "session.text.ended", "session.retry.scheduled",
} | EXECUTION_ENDS
FINGERPRINT = "sha256-python-json-sort-keys-utf8-v1"
KEEP_HEADERS = re.compile(r"^(x-ratelimit-|x-codex-(?!turn-state)|openai-processing-ms$|x-request-id$|openai-model$)", re.I)
WIRE_TYPES = TERMINALS | {"response." + t for t in (
    "created", "in_progress", "queued", "output_item.added", "output_item.done", "content_part.added",
    "content_part.done", "output_text.delta", "output_text.done", "reasoning_summary_part.added",
    "reasoning_summary_part.done", "reasoning_summary_text.delta", "reasoning_summary_text.done",
    "reasoning_text.delta", "reasoning_text.done", "function_call_arguments.delta", "function_call_arguments.done")}


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) != float("inf") and value == value else None


def scalar_id(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w.\-:/@#+]+", value, re.ASCII) else None


def uuid_id(value):
    try:
        return str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def observation_header(name: str) -> bool:
    """The private request family only; never add it to response HOP_BY_HOP."""
    return name.lower() in OBSERVE_HEADERS or name.lower().startswith("x-oc-observe-")


def responses_route(route, path) -> bool:
    """One coverage predicate for immediate projection, parsing, accounting and reload."""
    return route == "openai" and path.startswith("/openai/v1/responses")


def request_metadata(headers) -> dict:
    h = {k.lower(): v for k, v in headers.items() if observation_header(k)}
    valid = h.get("x-oc-observe-schema") == "2" and all(uuid_id(h.get("x-oc-observe-" + k)) for k in (
        "call-id", "native-epoch", "plugin-generation")) and h.get("x-oc-observe-kind") in KINDS
    out = {"request_metadata": "complete" if valid else "invalid" if h else "missing"}
    for key in ("call_id", "native_epoch", "plugin_generation", "plugin_hash", "agent", "model"):
        value = h.get("x-oc-observe-" + key.replace("_", "-")) if valid else None
        out[key] = scalar_id(value)
    out["kind"] = h.get("x-oc-observe-kind") if valid else "primary"
    out["native_state"] = h.get("x-oc-observe-native-state") if h.get("x-oc-observe-native-state") in (
        "observing", "writer_error", "subscriber_error", "retired") else "unavailable"
    return out


def summarize_usage(usage) -> dict | None:
    """Numerical allowlist, not a serialization of the provider's attribution object."""
    if not isinstance(usage, dict):
        return None
    inp = usage.get("input_tokens_details") or {}
    outp = usage.get("output_tokens_details") or {}
    inp = inp if isinstance(inp, dict) else {}
    outp = outp if isinstance(outp, dict) else {}
    result = {k: v for k, v in {
        "input_tokens": number(usage.get("input_tokens")), "cached_tokens": number(inp.get("cached_tokens")),
        "cache_write_tokens": number(inp.get("cache_write_tokens")), "output_tokens": number(usage.get("output_tokens")),
        "reasoning_tokens": number(outp.get("reasoning_tokens")), "total_tokens": number(usage.get("total_tokens")),
    }.items() if v is not None}
    attribution = usage.get("attribution")
    if isinstance(attribution, dict):
        fields = attribution.get("request_fields")
        if isinstance(fields, dict):
            by_field = {}
            for key in ("tools", "instructions", "input", "messages", "system"):
                value = fields.get(key)
                if number(value) is not None:
                    by_field[key] = value
                elif isinstance(value, dict):
                    by_field[key] = {k: value[k] for k in ("input_tokens", "cached_tokens", "cache_write_tokens")
                                     if number(value.get(k)) is not None}
            if by_field:
                result["by_field"] = by_field
        items = attribution.get("items")
        if isinstance(items, dict) and items:
            vals = [v for v in items.values() if isinstance(v, dict)]
            result["by_items"] = {"count": len(vals)}
            for key in ("input_tokens", "cached_tokens"):
                nums = [number(v.get(key)) for v in vals]
                if any(n is not None for n in nums):
                    result["by_items"][key] = sum(n for n in nums if n is not None)
    return result or None


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def request_facts(body: bytes, selected: dict, per_tool: bool) -> dict:
    """Only the worker calls this, on the immutable original pre-transform request."""
    facts = {"request_bytes": len(body), "request_bytes_representation": "original-entity-bytes",
             "session_id_header": selected.get("session-id"), "fingerprint_scheme": FINGERPRINT}
    try:
        text = body.decode("utf-8")
        facts["request_chars"] = len(text.encode("utf-16-le")) // 2
        facts["request_chars_representation"] = "utf16-code-units"
        obj = json.loads(text)
        if not isinstance(obj, dict):
            return {**facts, "request_coverage": "request_not_object"}
        for key in ("model", "prompt_cache_key", "prompt_cache_retention", "service_tier"):
            if key in obj:
                facts["request_model" if key == "model" else key] = scalar_id(obj[key])
        facts.setdefault("prompt_cache_key", None)
        if isinstance(obj.get("store"), bool):
            facts["store"] = obj["store"]
        if isinstance(obj.get("reasoning"), dict):
            facts["reasoning"] = {k: scalar_id(obj["reasoning"][k]) for k in ("effort", "summary") if k in obj["reasoning"]}
        tools = obj.get("tools") if isinstance(obj.get("tools"), list) else []
        inputs = obj.get("input")
        if isinstance(inputs, list):
            facts["input_items"] = len(inputs)
        prefix = {"tools": fingerprint(tools), "instructions": fingerprint(obj.get("instructions", "")), "tool_count": len(tools)}
        if per_tool:
            prefix["per_tool"] = {scalar_id(t.get("name") or t.get("type")) or "?": fingerprint(t)
                                  for t in tools if isinstance(t, dict)}
            prefix["settings"] = {k: fingerprint(v) for k, v in obj.items() if k not in ("input", "tools", "instructions") and scalar_id(k)}
            prefix["items"] = [(scalar_id(it.get("type") or it.get("role")) or "?") + ":" + fingerprint(it)
                               for it in inputs or [] if isinstance(it, dict)] if isinstance(inputs, list) else []
        facts["prefix"] = prefix
        facts["request_coverage"] = "complete"
    except (UnicodeError, ValueError, TypeError, OverflowError):
        facts["request_coverage"] = "request_decode_error"
    return facts


class ResponseObserver:
    """Incremental SSE/JSON and optional decoding over bytes the relay already read.

    Buffers are ephemeral. Only typed scalar selections leave the normal observer;
    an opt-in event sink can retain raw argument events on this same off-path worker.
    """
    def __init__(self, content_type="", encoding="identity", clock=None, *, event_sink=None):
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.event_sink = event_sink
        self.encoding = encoding.lower().strip() or "identity"
        self.mode = "sse" if "event-stream" in content_type else "json" if "json" in content_type else None
        self.coverage = "observing" if self.encoding in ("identity", "gzip", "deflate") else "unsupported_encoding"
        self.decoder = codecs.getincrementaldecoder("utf-8")()
        self.decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS) if self.encoding == "gzip" else None
        self.encoded_prefix = b""
        self.buffer = ""
        self.data_lines = []
        self.decoded_bytes = 0
        self.event_counts = {}
        self.terminal_type = None
        self.terminal_at_ms = None
        self.witnesses = {"response_ids": set(), "item_ids": set(), "provider_call_ids": set()}
        self.found = {}

    def feed(self, chunk: bytes):
        if self.coverage not in ("observing", "complete"):
            return
        try:
            if self.encoding == "deflate" and self.decompressor is None:
                self.encoded_prefix += chunk
                if len(self.encoded_prefix) < 2:
                    return
                b = self.encoded_prefix
                self.decompressor = zlib.decompressobj(zlib.MAX_WBITS if (b[0] & 15) == 8 and int.from_bytes(b[:2], "big") % 31 == 0 else -zlib.MAX_WBITS)
                chunk, self.encoded_prefix = b, b""
            decoded = self.decompressor.decompress(chunk) if self.decompressor else chunk
            self._text(decoded)
        except (zlib.error, UnicodeError):
            self.coverage = "decode_error"

    def _text(self, decoded: bytes, final=False):
        self.decoded_bytes += len(decoded)
        self.buffer += self.decoder.decode(decoded, final=final)
        if self.mode is None:
            head = self.buffer.lstrip("\ufeff \r\n\t")
            if not head:
                return
            self.mode = "sse" if head.startswith(("data:", "event:", ":", "id:", "retry:")) else "json"
            self.buffer = self.buffer.lstrip("\ufeff")
        if self.mode != "sse":
            return
        while True:
            end = re.search(r"[\r\n]", self.buffer)
            if not end or (end.group() == "\r" and end.end() == len(self.buffer) and not final):
                break
            pos = end.start()
            width = 2 if self.buffer[pos:pos + 2] == "\r\n" else 1
            line, self.buffer = self.buffer[:pos], self.buffer[pos + width:]
            self._line(line)

    def _line(self, line):
        if not line:
            if self.data_lines:
                self._event("\n".join(self.data_lines))
                self.data_lines = []
        elif line == "data" or line.startswith("data:"):
            value = line[5:] if line.startswith("data:") else ""
            self.data_lines.append(value[1:] if value.startswith(" ") else value)

    def _event(self, value):
        if value.strip() == "[DONE]":
            return  # Not one of the native Responses terminal types.
        try:
            data = json.loads(value)
        except ValueError:
            self.found["parse_error"] = "event_json_error"
            return
        if not isinstance(data, dict):
            self.found["parse_error"] = "event_not_object"
            return
        if self.event_sink is not None:
            try:
                self.event_sink(data, value)
            except Exception:
                self.found["argument_capture_error"] = True
        typ = data.get("type")
        typ = typ if typ in WIRE_TYPES else "other"
        self.event_counts[typ] = self.event_counts.get(typ, 0) + 1
        if typ in TERMINALS:
            self.terminal_type, self.terminal_at_ms = typ, self.clock()
        response = data.get("response") if isinstance(data.get("response"), dict) else data if self.mode == "json" else {}
        rid = scalar_id(response.get("id"))
        if rid:
            self.witnesses["response_ids"].add(rid)
            self.found["response_id"] = rid
        if typ in WIRE_TYPES and typ.startswith("response."):
            item_id = scalar_id(data.get("item_id"))
            if item_id:
                self.witnesses["item_ids"].add(item_id)
            if typ in ("response.output_item.added", "response.output_item.done"):
                self._item(data.get("item"))
            if isinstance(response.get("output"), list):
                for item in response["output"]:
                    self._item(item)
        usage = summarize_usage(response.get("usage"))
        if usage is not None:
            self.found["usage"] = usage
            self.found["usage_event"] = typ
        for key in ("model", "service_tier", "prompt_cache_key"):
            if scalar_id(response.get(key)):
                self.found["response_" + key] = response[key]
        error = data.get("error") if isinstance(data.get("error"), dict) else response.get("error")
        code = scalar_id(error.get("code")) if isinstance(error, dict) else scalar_id(data.get("code")) if typ == "error" else None
        if code:
            self.found["provider_error_code"] = code

    def _item(self, item):
        if not isinstance(item, dict):
            return
        iid = scalar_id(item.get("id"))
        if iid:
            self.witnesses["item_ids"].add(iid)
        call = scalar_id(item.get("call_id")) if item.get("type") == "function_call" else None
        if call:
            self.witnesses["provider_call_ids"].add(call)

    def finish(self):
        if self.coverage == "observing":
            try:
                if self.decompressor:
                    self._text(self.decompressor.flush())
                    if not self.decompressor.eof:
                        self.coverage = "truncated_encoding"
                elif self.encoding == "deflate":
                    self.coverage = "truncated_encoding"
                self._text(b"", final=True)
                if self.mode == "sse":
                    if self.buffer:
                        self._line(self.buffer)
                    self._line("")
                elif self.buffer.strip():
                    self._event(self.buffer)
                if self.coverage == "observing":
                    self.coverage = self.found.get("parse_error", "complete")
            except (UnicodeError, zlib.error):
                self.coverage = "decode_error"
        self.buffer = ""
        self.data_lines = []
        return self.snapshot()

    def snapshot(self):
        return {"mode": self.mode or "unknown", "coverage": self.coverage, "encoding": self.encoding,
                "decoded_bytes": self.decoded_bytes, "event_counts": dict(self.event_counts),
                "terminal_type": self.terminal_type, "terminal_at_ms": self.terminal_at_ms,
                **{k: sorted(v) for k, v in self.witnesses.items()}, **self.found}


# @beacon[
#   id=opc-stream@RelayWitness,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Relay-owned immutable transport cells publish actual EOF and successful terminator flush or the real error edge without a parser or disk lock.,
# ]
class RelayWitness:
    """Only Relay mutates these physical facts; all publication is memory-only."""
    def __init__(self, store, base):
        self.store = store
        self.base = base
        self.key = None
        self.cell = {}

    def attempt(self, attempt):
        prior_retry = self.cell.get("retry")
        if prior_retry:
            self._publish(retry={**prior_retry, "phase": "retried", "next_try_at": None}, relay_phase="unknown")
        self.key = (self.base["exchange_id"], attempt)
        self.cell = {**self.base, "proxy_attempt": attempt, "attempt_started_at_ms": self.store.clock(),
                     "relay_phase": "reading", "relay_end_at_ms": None, "upstream_status": None,
                     "encoding": "identity", "upstream_bytes": 0, "downstream_bytes": 0,
                     "chunks_read": 0, "chunks_written": 0, "upstream_eof": False,
                     "read_error": None, "write_error": None, "terminator_written": False,
                     "terminator_flushed": False, "delivery": "known_writes", "retry":
                     {**prior_retry, "phase": "retrying", "attempt": attempt, "proxy_attempt": attempt,
                      "next_try_at": None, "updated": time.time()} if prior_retry else None}
        self._publish()

    def _publish(self, **fields):
        now = self.store.clock()
        self.cell = {**self.cell, **fields, "observation_seq": next(self.store.sequence), "observed_at_ms": now}
        self.store.transport[self.key] = self.cell

    def response(self, status, headers):
        selected = {k.lower(): v for k, v in headers if KEEP_HEADERS.match(k)}
        h = {k.lower(): v for k, v in headers if k.lower() in ("content-type", "content-encoding")}
        self._publish(upstream_status=status, encoding=h.get("content-encoding", "identity"), content_type=h.get("content-type"))
        self.store.offer("response", (self.key, h, selected))

    def chunk(self, data, written):
        self._publish(upstream_bytes=self.cell["upstream_bytes"] + len(data), chunks_read=self.cell["chunks_read"] + 1,
                      downstream_bytes=self.cell["downstream_bytes"] + (len(data) if written else 0),
                      chunks_written=self.cell["chunks_written"] + int(written),
                      delivery="known_writes" if written and self.cell["delivery"] == "known_writes" else "unknown")
        self.store.offer("chunk", (self.key, data))

    def retry(self, **fields):
        state = {**(self.cell.get("retry") or {}), **fields, "updated": time.time(),
                 "exchange_id": self.base["exchange_id"], "proxy_attempt": self.cell["proxy_attempt"]}
        self._publish(retry=state, relay_phase="backoff" if state.get("phase") == "backoff" else self.cell["relay_phase"])

    def end(self, phase, **fields):
        """Call in the successful terminator-flush edge, or actual error edge, never finally."""
        self._publish(relay_phase=phase, relay_end_at_ms=self.store.clock(), **fields)
        self.store.offer("end", self.key)


# @beacon[
#   id=opc-stream@ObservationStore,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Off-path Responses observation resumes exact native witnesses and optionally records bounded argument/request evidence through its existing hand-off and parser; capture never owns relay completion.,
# ]
class ObservationStore:
    """Authoritative transport plus separately published semantic/native projection.

    The unbounded SimpleQueue is a hand-off, never an admission queue. The worker
    owns parsing, file reads and file writes; status reads published snapshots only.
    A later execution end resolves any epoch's same-session ending, never a binding
    or phase: native step/attempt witnesses remain exact and epoch-qualified.
    Outside the OpenAI Responses route, relay end is resolved history immediately,
    even before enrichment; retry and transport observations remain available.
    Native cursors and needed scalar witnesses are checkpointed atomically with
    the unresolved projection. Restart reads only appended/new native bytes in
    every epoch (one full read if no usable checkpoint), with no age-based read
    filter and no native-file mutation. An old process may still append later.
    Only byte-derived native file gap/invalid qualifications cross a restart.
    Missing/replaced/read-error qualifications belong to the store that observes
    them; vanished files' cursors are not restored in a fresh store.
    """
    def __init__(self, state_dir, usage_dir=None, native_root=None, *, clock=None, proxy_hash=None, raw_arguments=None):
        self.state_dir = Path(state_dir)
        self.usage_dir = Path(usage_dir) if usage_dir else self.state_dir.parent / "opencode-companion"
        self.native_root = Path(native_root or os.environ.get("OC_STREAM_NATIVE_ROOT", self.usage_dir / "stream-native"))
        self.persist_path = self.state_dir / "stream-unresolved.json"
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.epoch = str(uuid.uuid4())
        self.pid = os.getpid()
        self.proxy_hash = proxy_hash
        self.exchange_sequence = itertools.count(1)
        self.sequence = itertools.count(1)
        self.transport = {}
        self.enrichment = {}
        self.retained = {}
        self.health = {"worker_state": "not_started", "native_state": "unavailable", "persistence_state": "not_loaded", "coverage": []}
        self.raw_arguments = RawArgumentRecorder(raw_arguments, self.state_dir, self.clock, self._health_error)
        self.jobs = queue.SimpleQueue()
        self.stop_event = threading.Event()
        self.worker = None
        self.parsers = {}
        self.requests = {}
        self.response_headers = {}
        self.native_events = {}
        self.native_files = {}
        self.native_generations = {}
        self.last_persisted = None
        self.semantic = {}
        self.dirty = set()
        self.native_revision = 0
        self.reduced_native_revision = -1
        self.attempt_cache = []
        self.native_index = {}
        self.execution_ends = {}

    def start(self):
        if self.worker is None:
            self.health = {**self.health, "worker_state": "starting"}
            self.worker = threading.Thread(target=self._run, name="stream-observation", daemon=True)
            self.worker.start()
        return self

    def stop(self):
        """Retire only this observer; relay threads never call or join this method."""
        self.stop_event.set()
        self.offer("stop", None)

    def offer(self, kind, value):
        try:
            self.jobs.put((kind, value))
        except Exception:
            self._health_error("observation_enqueue_error")

    def _health_error(self, code):
        if code.startswith("native_") and code not in self.health["coverage"]:
            self.native_revision += 1
        self.health = {**self.health, "coverage": sorted(set(self.health["coverage"]) | {code})}

    def open_exchange(self, *, headers, session, route, model, original_body, started_at_ms, path):
        metadata = request_metadata(headers)
        base = {"schema": 2, "source": "proxy", "proxy_epoch": self.epoch, "proxy_pid": self.pid,
                "proxy_hash": self.proxy_hash, "exchange_id": f"{self.epoch}:{next(self.exchange_sequence)}",
                 "session_id": session, "route": route, "path": path, "started_at_ms": started_at_ms, **metadata}
        base["model"] = metadata["model"] or scalar_id(model)
        witness = RelayWitness(self, base)
        selected = {k.lower(): v for k, v in headers.items() if k.lower() == "session-id"}
        self.offer("request", (base["exchange_id"], original_body, selected, path, base))
        return witness

    def legacy_sessions(self, session=None):
        groups = {}
        now = time.time()
        for cell in list(self.transport.values()):
            state = cell.get("retry")
            sid = cell["session_id"]
            if not state or (session is not None and sid != session):
                continue
            if state.get("phase") != "backoff" and state.get("updated", 0) < now - 3600:
                continue
            groups.setdefault(sid, []).append(state)
        result = {}
        for sid, states in groups.items():
            # A recovered *older attempt* must not mask the current retry of this exchange.
            current = {}
            for s in states:
                if s["exchange_id"] not in current or s["proxy_attempt"] >= current[s["exchange_id"]]["proxy_attempt"]:
                    current[s["exchange_id"]] = s
            ordered = sorted(current.values(), key=lambda s: (s.get("phase") == "backoff", s.get("updated", 0)), reverse=True)
            value = dict(ordered[0])
            value["exchange_ids"] = [s["exchange_id"] for s in ordered]
            if value.get("next_try_at"):
                value["next_in_s"] = max(0, round(value["next_try_at"] - now))
            result[sid] = value
        return result

    def snapshot(self, session=None):
        """No parser/native/file/formatting lock: physical after-states are immediately visible."""
        now = self.clock()
        reduced = self.enrichment
        rows = dict(self.retained)
        for key, cell in list(self.transport.items()):
            row = self._project(cell, reduced.get(key), now)
            if session is None or row["session_id"] == session:
                rows[key] = row
        health = {"schema": 2, "source": "proxy", "proxy_epoch": self.epoch, "proxy_pid": self.pid,
                  "proxy_hash": self.proxy_hash, "as_of_ms": now, **self.health}
        return {"schema": 2, "streams": [r for r in rows.values() if session is None or r["session_id"] == session],
                "observation": health, "sessions": self.legacy_sessions(session)}

    def _project(self, cell, enrichment, now):
        extra = enrichment or {}
        coverage = set(extra.get("coverage", []))
        if cell["request_metadata"] != "complete":
            coverage.add("request_metadata_" + cell["request_metadata"])
        if cell["native_state"] != "observing":
            coverage.add("native_" + cell["native_state"])
        coverage.update(self.health["coverage"])
        if not extra:
            coverage.add("enrichment_pending")
        auxiliary = cell["kind"] in ("title", "generate", "compaction")
        ended = cell["relay_end_at_ms"] is not None
        resolved_by = "auxiliary_relay_end" if auxiliary and ended else extra.get("resolved_by")
        if not responses_route(cell["route"], cell["path"]):
            coverage.add("outside_route_coverage")
            if ended:
                resolved_by = "outside_route_coverage"
        return {**cell, **extra, "as_of_ms": now, "coverage": sorted(coverage),
                "semantic": extra.get("semantic", {"coverage": "pending"}),
                "native_step": extra.get("native_step"), "native_attempt": extra.get("native_attempt"),
                "provider_phase": extra.get("provider_phase", "unknown"), "step_phase": extra.get("step_phase", "unknown"),
                "tools": extra.get("tools", {"phase": "unknown"}), "native_as_of_ms": extra.get("native_as_of_ms"),
                "unresolved": bool(ended and not resolved_by), "resolved_by": resolved_by}

    def _consume(self, kind, value):
        if kind == "native":
            self.native_fact(value)
        elif kind == "request":
            eid, body, headers, path, base = value
            self.raw_arguments.request(base, body)
            self.requests[eid] = {**request_facts(body, headers, (self.usage_dir / "per-tool").exists()), "path": path}
        elif kind == "response":
            key, headers, selected = value
            cell = self.transport[key]
            self.response_headers[key] = selected
            if responses_route(cell["route"], cell["path"]):
                self.parsers[key] = ResponseObserver(headers.get("content-type", ""), headers.get("content-encoding", "identity"), self.clock,
                                                    event_sink=self.raw_arguments.sink(cell))
                self.dirty.add(key)
        elif kind == "chunk":
            key, chunk = value
            if key in self.parsers:
                self.parsers[key].feed(chunk)
                self.dirty.add(key)
        elif kind == "end":
            key = value
            if key in self.parsers:
                self.parsers[key].finish()
                self.dirty.add(key)
            self._reduce()
            if key in self.parsers:
                self.raw_arguments.finish(self.transport[key], self.parsers[key].snapshot(),
                                          self.enrichment.get(key, {}).get("native_step"))
            self._persist()
            self._write_usage(key)

    def _write_usage(self, key):
        cell = self.transport[key]
        if not responses_route(cell["route"], cell["path"]):
            return
        row = self._project(cell, self.enrichment.get(key), self.clock())
        semantic = row["semantic"]
        rec = {"schema": 2, "source": "proxy", "time": datetime.fromtimestamp(cell["started_at_ms"] / 1000, timezone.utc).isoformat().replace("+00:00", "Z"),
               "session": cell["session_id"], "model": cell["model"], "agent": cell["agent"], "kind": cell["kind"],
               "status": cell["upstream_status"], "ms": cell["relay_end_at_ms"] - cell["started_at_ms"],
               "content_type": cell.get("content_type"),
               **self.requests.get(key[0], {}), **semantic, "headers": self.response_headers.get(key, {}),
               **{k: row[k] for k in ("exchange_id", "proxy_attempt", "call_id", "proxy_epoch", "proxy_pid", "proxy_hash",
                   "native_epoch", "plugin_generation", "plugin_hash", "observation_seq", "observed_at_ms", "as_of_ms",
                   "relay_phase", "relay_end_at_ms", "upstream_eof", "upstream_bytes", "downstream_bytes", "delivery", "coverage")}}
        try:
            self.usage_dir.mkdir(parents=True, exist_ok=True)
            with (self.usage_dir / "openai-usage.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            self._health_error("usage_writer_error")

    def native_fact(self, fact):
        """Accept the subscriber's whitelist only, never an arbitrary native event object."""
        if not isinstance(fact, dict) or fact.get("schema") != 2 or not scalar_id(fact.get("native_epoch")) or not scalar_id(fact.get("plugin_generation")):
            return
        gen = (fact["native_epoch"], fact["plugin_generation"])
        typ = fact.get("type")
        state = self.native_generations.setdefault(gen, {"state": "observing", "coverage": [], "as_of_ms": None})
        state["as_of_ms"] = number(fact.get("observed_at_ms"))
        if typ and typ.startswith("observation."):
            if typ == "observation.generation.retired":
                state["state"] = "retired"
            if typ in ("observation.generation.error", "observation.generation.gap"):
                code = fact.get("coverage_code")
                code = code if code in ("native_writer_error", "native_subscriber_error", "native_subscriber_ended", "native_session_identity_unavailable") else "native_event_gap" if typ.endswith("gap") else "native_observer_error"
                state["coverage"] = sorted(set(state["coverage"]) | {code})
            self.native_revision += 1
            return
        if typ not in NATIVE_TYPES or not scalar_id(fact.get("session_id")) or not scalar_id(fact.get("event_id")):
            return
        clean = {"schema": 2, "type": typ, "native_epoch": gen[0], "plugin_generation": gen[1]}
        for k in ("event_id", "session_id", "assistant_message_id", "aggregate_id", "provider_call_id", "item_id", "response_id", "model", "agent"):
            if scalar_id(fact.get(k)):
                clean[k] = fact[k]
        for k in ("created", "aggregate_seq", "observation_seq", "observed_at_ms", "retry_attempt", "retry_at"):
            if number(fact.get(k)) is not None:
                clean[k] = fact[k]
        key = (gen[0], fact["event_id"])
        if self.native_events.get(key) != clean:
            self.native_events[key] = clean
            self.native_revision += 1

    def _tail_native(self):
        try:
            paths = list(self.native_root.glob("*/*.jsonl"))
            for path in paths:
                previous = dict(self.native_files.get(path, {"offset": 0, "seq": 0, "identity": None}))
                stat = path.stat()
                identity = (stat.st_dev, stat.st_ino)
                if ((previous["identity"] and identity != previous["identity"]) or stat.st_size < previous["offset"] or
                        (previous["offset"] and stat.st_size == previous["offset"] and
                         previous.get("mtime_ns", stat.st_mtime_ns) != stat.st_mtime_ns)):
                    self._health_error("native_file_replaced")
                    previous = {"offset": 0, "seq": 0, "identity": identity}
                if stat.st_size == previous["offset"]:
                    # A persisted EOF is not missing history and does not require an open/read.
                    self.native_files[path] = {**previous, "identity": identity, "mtime_ns": stat.st_mtime_ns}
                    continue
                with path.open("rb") as f:
                    f.seek(previous["offset"])
                    while True:
                        line = f.readline()
                        if not line or not line.endswith(b"\n"):
                            break
                        previous["offset"] = f.tell()
                        try:
                            fact = json.loads(line)
                            seq = fact.get("observation_seq")
                            if seq != previous["seq"] + 1:
                                self._health_error("native_file_gap")
                            previous["seq"] = seq if isinstance(seq, int) else previous["seq"]
                            self.native_fact(fact)
                        except (ValueError, AttributeError, TypeError):
                            self._health_error("native_file_invalid")
                    stat = os.fstat(f.fileno())  # include any appends consumed after the initial stat
                previous["identity"] = identity
                previous["mtime_ns"] = stat.st_mtime_ns
                self.native_files[path] = previous
            if any(path not in paths for path in self.native_files):
                self._health_error("native_file_missing")
            self.health = {**self.health, "native_state": "observed" if self.native_generations else "unavailable"}
        except OSError:
            self.health = {**self.health, "native_state": "unavailable"}
            self._health_error("native_reader_error")

    def _native_attempts(self):
        grouped = {}
        for event in self.native_events.values():
            if event.get("assistant_message_id"):
                grouped.setdefault((event["native_epoch"], event["session_id"], event["assistant_message_id"]), []).append(event)
        attempts = []
        for identity, events in grouped.items():
            ordered = sorted(events, key=lambda e: (e.get("aggregate_seq", -1), e["event_id"]))
            current = None
            tool_owners = {}
            for e in ordered:
                if e["type"] == "session.step.started" and e.get("aggregate_seq") is not None:
                    current = {"identity": identity, "start": e, "events": [], "witnesses": set(), "tools": {}}
                    attempts.append(current)
                if current is None or e.get("aggregate_seq") is None:
                    continue
                owner = current
                call = e.get("provider_call_id")
                if e["type"] == "session.tool.input.started" and call:
                    tool_owners[call] = current
                elif e["type"].startswith("session.tool.") and call and call in tool_owners:
                    owner = tool_owners[call]
                owner["events"].append(e)
                for field in ("provider_call_id", "item_id", "response_id"):
                    if e.get(field):
                        owner["witnesses"].add((field, e[field]))
                if call and e["type"].startswith("session.tool."):
                    owner["tools"][call] = {"session.tool.input.started": "streaming", "session.tool.called": "running",
                                            "session.tool.success": "completed", "session.tool.failed": "error"}.get(e["type"], "unknown")
        for a in attempts:
            a["types"] = {e["type"] for e in a["events"]}
            a["as_of_ms"] = max(e.get("observed_at_ms", 0) for e in a["events"])
        return attempts

    def _reduce(self):
        if not self.dirty and self.reduced_native_revision == self.native_revision and self.transport.keys() == self.enrichment.keys():
            return
        if self.reduced_native_revision != self.native_revision:
            self.attempt_cache = self._native_attempts()
            self.native_index = {}
            self.execution_ends = {}
            for a in self.attempt_cache:
                for field, value in a["witnesses"]:
                    self.native_index.setdefault((*a["identity"][:2], field, value), []).append(a)
            for e in self.native_events.values():
                if e["type"] in EXECUTION_ENDS:
                    for identity in ((e["native_epoch"], e["session_id"]), (None, e["session_id"])):
                        self.execution_ends[identity] = max(self.execution_ends.get(identity, 0), e.get("created", 0))
        attempts = self.attempt_cache
        for key in self.dirty:
            if key in self.parsers:
                self.semantic[key] = self.parsers[key].snapshot()
        semantic = self.semantic
        # Uniqueness includes every exchange/attempt, including concurrent same-call exchanges.
        wire_index = {}
        for key, s in semantic.items():
            cell = self.transport[key]
            for plural, field in (("provider_call_ids", "provider_call_id"), ("item_ids", "item_id"), ("response_ids", "response_id")):
                for value in s[plural]:
                    wire_index.setdefault((cell["native_epoch"], cell["session_id"], cell["route"], field, value), set()).add(key)
        result = {}
        for key, cell in list(self.transport.items()):
            sem = semantic.get(key, {"coverage": "outside_route_coverage"})
            coverage = []
            pairs = {(field, value) for plural, field in (("provider_call_ids", "provider_call_id"), ("item_ids", "item_id"), ("response_ids", "response_id")) for value in sem.get(plural, [])}
            candidates = list({id(a): a for field, value in pairs for a in self.native_index.get((cell["native_epoch"], cell["session_id"], field, value), [])}.values()) if cell["route"] == "openai" else []
            conflicts = [value for field, value in pairs if len(wire_index.get((cell["native_epoch"], cell["session_id"], cell["route"], field, value), ())) > 1]
            native = {"native_step": None, "native_attempt": None, "provider_phase": "unknown", "step_phase": "unknown", "tools": {"phase": "unknown"}, "native_as_of_ms": None}
            resolved = None
            if len(candidates) == 1 and not conflicts:
                a = candidates[0]
                start = a["start"]
                types = a["types"]
                generations = [self.native_generations.get((cell["native_epoch"], e["plugin_generation"]), {}) for e in a["events"]]
                native_coverage = sorted({code for gen in generations for code in gen.get("coverage", [])})
                coverage.extend(native_coverage)
                retired = any(gen.get("state") == "retired" for gen in generations)
                if retired:
                    coverage.append("native_generation_retired")
                returned = bool(types & {"session.step.streamed", "session.step.ended", "session.step.failed"})
                gap = bool(native_coverage or cell["native_state"] in ("writer_error", "subscriber_error") or
                           any(c.startswith("native_file_") or c == "native_reader_error" for c in self.health["coverage"]))
                uncertain = gap or retired
                tools = {name: sum(s == name for s in a["tools"].values()) for name in ("streaming", "running", "completed", "error")}
                tools["phase"] = "unknown" if uncertain else "pending" if tools["streaming"] + tools["running"] else "settled" if a["tools"] else "none"
                native = {"native_step": {"native_epoch": a["identity"][0], "session_id": a["identity"][1], "assistant_message_id": a["identity"][2]},
                          "native_attempt": {"start_event_id": start["event_id"], "start_seq": start["aggregate_seq"]},
                          "provider_phase": "returned" if returned else "unknown" if uncertain else "open",
                          "step_phase": "failed" if "session.step.failed" in types else "ended" if "session.step.ended" in types else "unknown" if uncertain else "open",
                          "tools": tools, "native_as_of_ms": a["as_of_ms"]}
                if gap:
                    # A missing Started on a reused assistant must not donate the older attempt's
                    # Streamed/Ended to this exchange. Retain a *previously proved* binding only
                    # as qualified last facts; a newly gapped join remains unbound until positive coverage.
                    previous = self.enrichment.get(key) or {}
                    same = previous.get("native_step") == native["native_step"] and previous.get("native_attempt") == native["native_attempt"]
                    coverage.append("native_binding_coverage_gap")
                    if same:
                        native = {k: previous.get(k) for k in native}
                        native["provider_phase"] = "returned" if previous.get("provider_phase") == "returned" else "unknown"
                        native["step_phase"] = previous.get("step_phase") if previous.get("step_phase") in ("ended", "failed") else "unknown"
                        native["tools"] = {**(previous.get("tools") or {}), "phase": "unknown"}
                        resolved = previous.get("resolved_by")
                    else:
                        native = {"native_step": None, "native_attempt": None, "provider_phase": "unknown",
                                  "step_phase": "unknown", "tools": {"phase": "unknown"}, "native_as_of_ms": a["as_of_ms"]}
                elif returned:
                    resolved = "native_provider_return"
            else:
                coverage.append("native_binding_ambiguous" if candidates or conflicts else "native_binding_absent")
            if self.execution_ends.get((None, cell["session_id"]), 0) > cell["started_at_ms"]:
                resolved = "native_execution_end"
            if cell["relay_end_at_ms"] is not None and cell["kind"] in ("title", "generate", "compaction"):
                resolved = "auxiliary_relay_end"
            result[key] = {"semantic": sem, **native, "coverage": sorted(set(coverage)), "resolved_by": resolved}
        # Resolution (c) is session-only across native epochs, never a step/phase join.
        for key, row in list(self.retained.items()):
            ended = self.execution_ends.get((None, row["session_id"]), 0) > row["started_at_ms"]
            bound = row.get("native_step")
            attempt = row.get("native_attempt")
            if bound and attempt:
                matching = [a for a in attempts if a["identity"] == (bound["native_epoch"], bound["session_id"], bound["assistant_message_id"]) and a["start"]["event_id"] == attempt["start_event_id"]]
                file_gap = any(c.startswith("native_file_") or c == "native_reader_error" for c in self.health["coverage"])
                ended |= any(e["type"] in ("session.step.streamed", "session.step.ended", "session.step.failed")
                             for a in matching if not file_gap and not any(self.native_generations.get((bound["native_epoch"], item["plugin_generation"]), {}).get("coverage") for item in a["events"])
                             for e in a["events"])
            if ended:
                self.retained.pop(key, None)
        self.enrichment = result
        self.dirty.clear()
        self.reduced_native_revision = self.native_revision

    def _load(self):
        try:
            data = json.loads(self.persist_path.read_text(encoding="utf-8"))
            if data.get("schema") != 2:
                raise ValueError("schema")
            for row in data.get("streams", []):
                # Pre-activation snapshots had no path. Keep a possible Responses
                # ending conservatively, but never retain a known outside-route row.
                path = row.get("path", "" if row.get("semantic", {}).get("coverage") == "outside_route_coverage" else "/openai/v1/responses")
                if not responses_route(row.get("route"), path):
                    continue
                if row.get("unresolved") and row.get("exchange_id") and row.get("proxy_attempt"):
                    self.retained[(row["exchange_id"], row["proxy_attempt"])] = {
                        **row, "provider_phase": "unknown", "step_phase": "unknown",
                        "coverage": sorted((set(row.get("coverage", [])) - {
                            "native_file_missing", "native_file_replaced", "native_reader_error"}) |
                            {"proxy_restart", "native_generation_gap"})}
            checkpoint = data.get("native_checkpoint")
            if checkpoint and checkpoint.get("version") == 1 and checkpoint.get("root") == str(self.native_root):
                # Validate all cursors before installing any: a corrupt checkpoint gets
                # the existing qualified full-read fallback, never a partial skip.
                files = {}
                for item in checkpoint["files"]:
                    relative = Path(item["path"])
                    if relative.is_absolute() or len(relative.parts) != 2 or ".." in relative.parts:
                        raise ValueError("native_cursor_path")
                    if (not all(isinstance(item[k], int) and item[k] >= 0 for k in ("offset", "seq", "mtime_ns")) or
                            len(item["identity"]) != 2 or not all(isinstance(v, int) for v in item["identity"])):
                        raise ValueError("native_cursor")
                    files[self.native_root / relative] = {k: item[k] for k in ("offset", "seq", "mtime_ns")}
                    files[self.native_root / relative]["identity"] = tuple(item["identity"])
                for fact in checkpoint["events"]:
                    self.native_fact(fact)  # the same scalar boundary as newly read facts
                for epoch, generation, state in checkpoint["generations"]:
                    self.native_generations[(epoch, generation)] = state
                for code in checkpoint["coverage"]:
                    if code in ("native_file_gap", "native_file_invalid"):
                        self._health_error(code)  # evidence in skipped bytes, not a prior store's I/O state
                # Absence at startup is not a disappearance observed by this store.
                # Live disappearances still take the existing _tail_native path.
                self.native_files = {path: cursor for path, cursor in files.items() if path.exists()}
                self.health = {**self.health, "native_state": "observed" if self.native_generations else "unavailable"}
                self.native_revision += 1
            self.health = {**self.health, "persistence_state": "retained"}
            self._health_error("proxy_restart_coverage_gap")
        except FileNotFoundError:
            self.health = {**self.health, "persistence_state": "new"}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            self.health = {**self.health, "persistence_state": "unavailable"}
            self._health_error("persistence_read_error")

    def _persist(self):
        # Cursors never get ahead of reduction in the same atomic checkpoint.
        self._reduce()
        projected = self.snapshot()["streams"]
        rows = [r for r in projected if r["unresolved"]]
        # Persist the last fact clock, not a fresh display clock or an invented current native phase.
        stable = [{**r, "as_of_ms": max(r.get("observed_at_ms", 0), r.get("native_as_of_ms") or 0)} for r in rows]
        needed = [r for r in projected if r["unresolved"] or r.get("relay_end_at_ms") is None]
        sessions = {r["session_id"] for r in needed}
        starts = {(r["native_step"]["native_epoch"], r["native_step"]["session_id"], r["native_step"]["assistant_message_id"],
                   r["native_attempt"]["start_event_id"]) for r in needed if r.get("native_step") and r.get("native_attempt")}
        witnesses = {(r.get("native_epoch"), r["session_id"], field, value) for r in needed
                     for plural, field in (("provider_call_ids", "provider_call_id"), ("item_ids", "item_id"), ("response_ids", "response_id"))
                     for value in r.get("semantic", {}).get(plural, [])}
        events = {}
        for attempt in self.attempt_cache:
            epoch, session, _ = attempt["identity"]
            open_step = (not attempt["types"] & {"session.step.ended", "session.step.failed"} and
                         self.execution_ends.get((None, session), 0) <= attempt["start"].get("created", 0))
            if (open_step or (*attempt["identity"], attempt["start"]["event_id"]) in starts or
                    any((epoch, session, field, value) in witnesses for field, value in attempt["witnesses"])):
                for event in attempt["events"]:
                    events[(event["native_epoch"], event["event_id"])] = event
        for key, event in self.native_events.items():
            if event["type"] in EXECUTION_ENDS and event["session_id"] in sessions:
                events[key] = event
        checkpoint = {"version": 1, "root": str(self.native_root),
                      "files": [{"path": str(path.relative_to(self.native_root)), **cursor}
                                for path, cursor in self.native_files.items()],
                      "events": list(events.values()),
                      "generations": [[*key, state] for key, state in self.native_generations.items()],
                      "coverage": [c for c in self.health["coverage"] if c in ("native_file_gap", "native_file_invalid")]}
        text = json.dumps({"schema": 2, "source": "proxy", "proxy_epoch": self.epoch, "streams": stable,
                           "native_checkpoint": checkpoint}, sort_keys=True)
        if text == self.last_persisted:
            return
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            temp = self.persist_path.with_suffix(".tmp")
            temp.write_text(text, encoding="utf-8")
            temp.replace(self.persist_path)
            self.last_persisted = text
            self.health = {**self.health, "persistence_state": "written"}
        except OSError:
            self.health = {**self.health, "persistence_state": "unavailable"}
            self._health_error("persistence_writer_error")

    def _prune(self):
        """Retain (c)'s cross-epoch execution witness while any row for its session remains."""
        now = self.clock()
        removed = set()
        for key, cell in list(self.transport.items()):
            row = self._project(cell, self.enrichment.get(key), now)
            if (cell["relay_end_at_ms"] is not None or (cell.get("retry") or {}).get("phase") == "retried") and not row["unresolved"] and (cell["relay_end_at_ms"] or cell["observed_at_ms"]) < now - 3600_000:
                self.transport.pop(key, None)
                self.parsers.pop(key, None)
                self.semantic.pop(key, None)
                self.response_headers.pop(key, None)
                removed.add(key[0])
        exchanges = {k[0] for k in self.transport}
        for eid in removed - exchanges:
            self.requests.pop(eid, None)
        held_sessions = {(c.get("native_epoch"), c["session_id"]) for c in list(self.transport.values()) + list(self.retained.values())}
        execution_sessions = {sid for _, sid in held_sessions}
        old_events = [key for key, event in self.native_events.items() if
                       (event["native_epoch"], event["session_id"]) not in held_sessions and
                       (None, event["session_id"]) not in held_sessions and
                       not (event["type"] in EXECUTION_ENDS and event["session_id"] in execution_sessions) and
                       event.get("created", now) < now - 3600_000]
        for key in old_events:
            self.native_events.pop(key, None)
        if old_events:
            self.native_revision += 1

    def _run(self):
        try:
            self._load()
            self.health = {**self.health, "worker_state": "observing"}
            next_native = time.monotonic()
            while not self.stop_event.is_set():
                try:
                    kind, value = self.jobs.get(timeout=0.25)
                    if kind == "stop":
                        break
                    try:
                        self._consume(kind, value)
                    except Exception:
                        self._health_error("observer_processing_error")
                except queue.Empty:
                    pass
                if time.monotonic() >= next_native:
                    self._tail_native()
                    next_native = time.monotonic() + 0.25  # display transport, never a silence detector
                    self._reduce()
                    self._persist()
                    self._prune()
                self._reduce()
        except Exception:
            self.health = {**self.health, "worker_state": "failed"}
            self._health_error("observer_worker_error")
        finally:
            if self.health["worker_state"] != "failed":
                self.health = {**self.health, "worker_state": "retired"}
