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
from array import array
import hashlib
import itertools
import json
import os
import queue
import re
import secrets
import shutil
import sys
import threading
import time
import uuid
import zlib
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parent / "scripts"
for _path in (str(HERE), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from engine.proxy.store import utc_now_iso
from engine.state.process import capture_witness, read_process
from raw_argument_recorder import RawArgumentRecorder


def _read_current_supervisor_record(state_dir: Path, *, current_invocation_id=None, invocation_reader=None):
    """Delegate supervisor.json reads to oc_payload_proxy's single InvocationID-gated reader."""
    from oc_payload_proxy import read_current_supervisor_record

    return read_current_supervisor_record(
        Path(state_dir),
        current_invocation_id=current_invocation_id,
        invocation_reader=invocation_reader,
    )


CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "proxy_wire_contract.json"


def _load_wire_contract(path: Path) -> dict:
    """Read the commit-pinned wire contract; a missing or wrong file stops import loudly, never silently."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"[stream-observation] {path}: no proxy wire contract") from None
    except ValueError as exc:
        raise SystemExit(f"[stream-observation] {path}: not JSON ({exc})") from None
    if not isinstance(data, dict) or data.get("schema") != "proxy-wire-contract/1":
        got = data.get("schema") if isinstance(data, dict) else type(data).__name__
        raise SystemExit(f"[stream-observation] {path}: schema must be 'proxy-wire-contract/1', not {got!r}")
    return data


def _compile_keep_headers(obs: dict) -> re.Pattern:
    """The upstream response headers worth keeping, compiled from the wire contract's keep/drop lists.

    A dropped header wins over a kept prefix: `x-codex-turn-state` is dropped while every other `x-codex-` survives,
    so its prefix carries a negative lookahead for the remainder. Exact names are anchored whole."""
    dropped = [str(name).lower() for name in obs.get("drop_response_headers") or ()]
    alternatives = []
    for prefix in (str(p).lower() for p in obs.get("keep_response_header_prefixes") or ()):
        blocked = [name[len(prefix):] for name in dropped if name.startswith(prefix) and len(name) > len(prefix)]
        alternatives.append(re.escape(prefix) + (f"(?!{'|'.join(re.escape(b) for b in blocked)})" if blocked else ""))
    for exact in (str(name).lower() for name in obs.get("keep_response_headers_exact") or ()):
        alternatives.append(re.escape(exact) + "$")
    return re.compile(r"^(" + "|".join(alternatives) + ")", re.I)


WIRE = _load_wire_contract(CONFIG_PATH)
_OBS = WIRE["observe"]
OBSERVE_SCHEMA_VERSION = str(_OBS["schema_version"])
RESPONSES_ROUTE_ID = str(_OBS["route_id"])
RESPONSES_PATH_PREFIX = str(_OBS["path_prefix"])
NATIVE_STATE_FALLBACK = str(_OBS["native_state_fallback"])
_OBSERVE_PREFIXES = ("x-oc-observe-",)

SCHEMA = 2
OBSERVE_HEADERS = frozenset(_OBS["headers"])
TERMINALS = {"response.completed", "response.incomplete", "response.failed", "error"}
KINDS = frozenset(_OBS["kinds"])
NATIVE_STATES = frozenset(_OBS["native_states"])
EXECUTION_ENDS = {"session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"}
NATIVE_TYPES = {"session.step." + t for t in ("started", "streamed", "ended", "failed")} | {
    "session.tool.input.started", "session.tool.called", "session.tool.success", "session.tool.failed",
    "session.reasoning.started", "session.reasoning.ended", "session.text.ended", "session.retry.scheduled",
} | EXECUTION_ENDS
NATIVE_COVERAGE_CODES = {"native_writer_error", "native_subscriber_error", "native_subscriber_ended",
    "native_session_identity_unavailable", "native_event_gap", "native_observer_error"}
FINGERPRINT = "sha256-python-json-sort-keys-utf8-v1"
KEEP_HEADERS = _compile_keep_headers(_OBS)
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
    low = name.lower()
    return low in OBSERVE_HEADERS or any(low.startswith(prefix) for prefix in _OBSERVE_PREFIXES)


def responses_route(route, path) -> bool:
    """One coverage predicate for immediate projection, parsing, accounting and reload."""
    return route == RESPONSES_ROUTE_ID and path.startswith(RESPONSES_PATH_PREFIX)


# @beacon[
#   id=opc-stream@request_metadata,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Validates private schema-2 observation headers against the wire contract; missing or invalid request metadata leaves kind and attribution unknown instead of fabricating a primary call.,
# ]
def request_metadata(headers) -> dict:
    h = {k.lower(): v for k, v in headers.items() if observation_header(k)}
    valid = h.get("x-oc-observe-schema") == OBSERVE_SCHEMA_VERSION and all(uuid_id(h.get("x-oc-observe-" + k)) for k in (
        "call-id", "native-epoch", "plugin-generation")) and h.get("x-oc-observe-kind") in KINDS
    out = {"request_metadata": "complete" if valid else "invalid" if h else "missing"}
    for key in ("call_id", "native_epoch", "plugin_generation", "plugin_hash", "agent", "model"):
        value = h.get("x-oc-observe-" + key.replace("_", "-")) if valid else None
        out[key] = scalar_id(value)
    out["kind"] = h.get("x-oc-observe-kind") if valid else None
    out["native_state"] = h.get("x-oc-observe-native-state") if h.get("x-oc-observe-native-state") in NATIVE_STATES else NATIVE_STATE_FALLBACK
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
            except (OSError, TypeError, ValueError, RuntimeError):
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
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Relay-owned immutable transport cells publish actual ending or error edges independently of parsing; memory-only changed-key and terminal-input hand-offs preserve concurrent admission and queued enrichment lifetime.,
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
            self.store.offer("attempt_done", self.key)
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
        self.store.transport_revision = self.cell["observation_seq"]
        changed = self.store.changed_transport
        if self.store.health["worker_state"] not in ("failed", "retired"):
            changed.put(self.key)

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
#   id=opc-stream@ObservationQueue,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Unbounded FIFO hand-off with content-free backlog and in-flight progress scalars; its tiny accounting mutex never covers parsing native I/O or persistence.,
# ]
class ObservationQueue:
    """Account the existing FIFO, including a currently executing job, not model work."""
    def __init__(self, clock):
        self.queue = queue.SimpleQueue()
        self.clock = clock
        self.lock = threading.Lock()
        self.pending = deque()
        self.bytes = 0
        self.offered = self.consumed = 0
        self.current = None
        self.last_consumed_at_ms = None

    def put(self, job):
        kind, value = job
        size = len(value[1]) if kind in ("request", "chunk") and isinstance(value[1], bytes) else 0
        entry = (kind, self.clock(), size)
        with self.lock:
            self.pending.append(entry)
            self.bytes += size
            self.offered += 1
            self.queue.put((job, entry))

    def get(self, *args, **kwargs):
        job, entry = self.queue.get(*args, **kwargs)
        with self.lock:
            self.pending.popleft()
            self.bytes -= entry[2]
            self.current = entry
        return job

    def complete(self):
        with self.lock:
            self.current = None
            self.consumed += 1
            self.last_consumed_at_ms = self.clock()

    def empty(self):
        return self.queue.empty()

    def qsize(self):
        return self.queue.qsize()

    def snapshot(self):
        with self.lock:
            first = self.current or (self.pending[0] if self.pending else None)
            return {"queued_jobs": len(self.pending), "queued_bytes": self.bytes,
                "in_flight": self.current[0] if self.current else None,
                "oldest_pending_at_ms": first[1] if first else None,
                "oldest_pending_age_ms": max(0, self.clock() - first[1]) if first else 0,
                "offered_jobs": self.offered, "consumed_jobs": self.consumed,
                "last_consumed_at_ms": self.last_consumed_at_ms}


# @beacon[
#   id=opc-stream@ObservationStore,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Atomic-replace whole epoch snapshots with whole I-9 process witnesses, recorded created_at timestamps, (st_dev, st_ino)+offset native file cursors, current-InvocationID supervisor.json + I-9 read_process peer observation, R11 write-error and missing-owner hold status surfacing, and Design §3.9.7 closed-epoch/stream-native retention acts; zero live sockets, locks, or timestamp-stat checks.,
# ]
class ObservationStore:
    """Authoritative transport plus separately published semantic/native projection.

    Each worker is the sole writer of its epoch snapshot, published whole by
    atomic replace (temp file, fsync, rename) carrying a whole I-9 process
    witness (pid, pid_start, boot_id) and recorded created_at timestamp. Readers
    read whole files with no locks, no live observation socket, and no stat-time
    change tests: peer epochs are selected strictly from supervisor.json when
    its invocation_id matches systemd's current InvocationID (record_not_current
    otherwise), and each listed worker is treated as live only while I-9
    read_process returns alive (gone ends live display; not known is reported
    visibly beside recorded_state). Native file cursors track (st_dev, st_ino)
    identity and byte offset against st_size. Closed-epoch and stream-native
    disk retention live in prune_closed_epochs and prune_closed_native_epochs
    (Design §3.9.7).
    """
    def __init__(
        self,
        state_dir,
        usage_dir=None,
        native_root=None,
        *,
        clock=None,
        proxy_hash=None,
        raw_arguments=None,
        current_invocation_id=None,
        invocation_reader=None,
        process_reader=None,
    ):
        self.state_dir = Path(state_dir)
        self.usage_dir = Path(usage_dir) if usage_dir else self.state_dir.parent / "opencode-companion"
        self.native_root = Path(native_root) if native_root is not None else self.usage_dir / "stream-native"
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.current_invocation_id = current_invocation_id
        self.invocation_reader = invocation_reader
        self.process_reader = process_reader or read_process
        self.epoch = f"e-{uuid.uuid4().hex}"
        self.created_at = utc_now_iso()
        self.pid = os.getpid()
        self.process_witness = capture_witness(self.pid)
        self._status_lock = threading.Lock()
        self.proxy_exchange_write_error = 0
        self.held_missing_owner: list[str] = []
        self.epoch_dir = self.state_dir / "stream-epochs"
        self.legacy_path = self.state_dir / "stream-unresolved.json"
        self.persist_path = self.epoch_dir / (self.epoch + ".json")
        self.proxy_hash = proxy_hash
        self.exchange_sequence = itertools.count(1)
        self.sequence = itertools.count(1)
        self.transport = {}
        self.changed_transport = queue.SimpleQueue()
        self.transport_revision = 0
        self.enrichment = {}
        self.retained = {}
        self.health = {
            "worker_state": "not_started",
            "native_state": "unavailable",
            "persistence_state": "not_loaded",
            "supervisor_record": "not_loaded",
            "sources": [],
            "coverage": [],
        }
        self.raw_arguments = RawArgumentRecorder(raw_arguments, self.state_dir, self.clock, self._health_error)
        self.jobs = ObservationQueue(self.clock)
        self.stop_event = threading.Event()
        self.retiring = threading.Event()
        self.retirement_needs = None
        self.completed_inputs = set()
        self.worker = None
        self.parsers = {}
        self.requests = {}
        self.response_headers = {}
        self.native_events = {}
        self.native_files = {}
        self.native_generations = {}
        self.last_persisted = None
        self.semantic = {}
        self.wire_witnesses = {}
        self.dirty = set()
        self.native_revision = 0
        self.native_cursor_revision = 0
        self.reduced_native_revision = -1
        self.attempt_cache = []
        self.native_index = {}
        self.assistant_events = defaultdict(dict)
        self.session_events = defaultdict(dict)
        self.changed_assistants = set()
        self.changed_sessions = set()
        self.changed_generations = set()
        self.attempt_map = {}
        self.assistant_attempts = {}
        self.wire_index = defaultdict(set)
        self.row_scopes = defaultdict(set)
        self.indexed_rows = {}
        self.foreign_dirty = set()
        self.foreign_revision = 0
        self.enrichment_revision = 0
        self.persist_token = None
        self.checkpoint_cache = {}
        self.tail_work = None
        self.cooperative = False
        self.finalizing = False
        self.history_indexes = {}
        self.recoveries = {}
        self.recovery_work = None
        self.recovery_revision = 0
        self.deferred_bindings = set()
        self.execution_ends = {}
        self.execution_witnesses = {}
        self.checkpoint_version = None
        self.committed_checkpoint = None
        self.write_sequence = 0
        self.epoch_snapshots = {}
        self.foreign_resolutions = {}
        self.acknowledged_resolutions = {}
        self.settled = {}
        # Passive display evidence is not an unresolved authority, recovery need,
        # completion proof or reason to hold a retiring observer open.
        self.step_displays = {}
        self.step_display_ends = set()
        self.pending_native_needs = {}
        self.native_obligations = set()
        # Open any existing epoch snapshots at startup to seed native cursors before serving.
        self.seed_files = []
        self.seed_error = False
        try:
            paths = self._snapshot_paths()
            for path in paths:
                try:
                    self.seed_files.append(path.open("rb"))
                except FileNotFoundError:
                    continue
        except OSError:
            self.seed_error = True

    def start(self):
        if self.worker is None:
            self.health = {**self.health, "worker_state": "starting"}
            self.worker = threading.Thread(target=self._run, name="stream-observation", daemon=True)
            self.worker.start()
        return self

    def stop(self):
        """Queue one FIFO stop after prior offers; never join or control a relay."""
        if not self.stop_event.is_set():
            self.retire()
            self.stop_event.set()
            self.offer("stop", None)

    def retire(self):
        """Freeze foreign completion obligations; admitted local work still owns its FIFO."""
        if self.retirement_needs is None:
            self.retirement_needs = (set(self.native_obligations) | set(self.recoveries) | set(self.retained) |
                set(self.pending_native_needs))
        self.retiring.set()

    def finish(self):
        """Process retirement only, AFTER all accepted relays drain; no join cutoff."""
        self.stop()
        if self.worker is not None:
            self.worker.join()
        if self.health["worker_state"] == "failed":
            self._persist_failed(final=True)
        for seed in self.seed_files:
            seed.close()
        self.seed_files = []

    def _writer(self):
        health = self.health
        witness = dict(self.process_witness) if isinstance(self.process_witness, dict) else None
        writer = {
            "pid": self.pid,
            "pid_start": witness["pid_start"] if witness else None,
            "boot_id": witness["boot_id"] if witness else None,
            "witness": witness,
            "state": health["worker_state"],
        }
        if "worker_failure" in health:
            writer["failure"] = health["worker_failure"]
        if "job_failure" in health:
            writer["job_failure"] = health["job_failure"]
        return writer

    def offer(self, kind, value):
        # This is an observation hand-off, not admission/backpressure. A dead
        # consumer must not retain every future request/body/chunk indefinitely.
        jobs = self.jobs  # an already-started offer cannot repopulate the replacement dead queue
        if self.health["worker_state"] in ("failed", "retired"):
            return
        try:
            jobs.put((kind, value))
        except (OSError, TypeError, ValueError, RuntimeError):
            self._health_error("observation_enqueue_error")

    def _health_error(self, code):
        if code.startswith("native_") and code not in self.health["coverage"]:
            self.native_revision += 1
        self.health = {**self.health, "coverage": sorted(set(self.health["coverage"]) | {code})}

    def record_proxy_exchange_write_error(self) -> int:
        """Increment the hot-path R11 proxy_exchanges write error count and expose it in status coverage."""
        with self._status_lock:
            self.proxy_exchange_write_error += 1
            count = self.proxy_exchange_write_error
        self._health_error("proxy_exchange_write_error")
        return count

    def set_held_missing_owner(self, epochs) -> list[str]:
        """Publish stream-native folders held for missing/invalid owner.json in status health (no Mail)."""
        items = sorted({str(e) for e in epochs if isinstance(e, str) and e})
        with self._status_lock:
            self.held_missing_owner = items
        if items:
            self._health_error("native_owner_missing")
        else:
            cov = [c for c in self.health["coverage"] if c != "native_owner_missing"]
            self.health = {**self.health, "coverage": cov}
        return items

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
        cells = {**self.retained, **self.transport}
        for cell in cells.values():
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
        rows = dict(self.step_displays)
        rows.update(self.retained)
        for key, task in list(self.recoveries.items()):
            if key in rows:
                code = "native_evidence_unavailable" if task.get("unavailable") else "native_recovering"
                rows[key] = {**rows[key], "coverage": sorted(set(rows[key].get("coverage", [])) | {code})}
        for key, cell in list(self.transport.items()):
            row = self._project(cell, reduced.get(key), now)
            if session is None or row["session_id"] == session:
                rows[key] = row
        with self._status_lock:
            write_errors = self.proxy_exchange_write_error
            missing_owners = list(self.held_missing_owner)
        health = {"schema": 2, "source": "proxy", "proxy_epoch": self.epoch, "proxy_pid": self.pid,
                  "proxy_hash": self.proxy_hash, "created_at": self.created_at, "as_of_ms": now, **self.health,
                  "proxy_exchange_write_error": write_errors, "held_missing_owner": missing_owners,
                  "progress": self.jobs.snapshot(), "recovering_needs": len(self.recoveries),
                  "native_catchup": self.tail_work is not None, "retiring": self.retiring.is_set()}
        return {"schema": 2, "streams": [{**r, "step_unresolved": False} if key in self.step_display_ends else r
                    for key, r in rows.items() if session is None or r["session_id"] == session],
                "observation": health, "sessions": self.legacy_sessions(session)}

    def _project(self, cell, enrichment, now):
        """Keep provider-return authority separate from a completed reply's open native step."""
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
        resolved_by = resolved_by or self.settled.get((cell["exchange_id"], cell["proxy_attempt"]))
        if not responses_route(cell["route"], cell["path"]):
            coverage.add("outside_route_coverage")
            if ended:
                resolved_by = "outside_route_coverage"
        step_unresolved = bool((cell["exchange_id"], cell["proxy_attempt"]) not in self.step_display_ends and
            ended and not auxiliary and resolved_by not in ("native_execution_end", "outside_route_coverage") and
            extra.get("semantic", {}).get("terminal_type") == "response.completed" and extra.get("native_step") and
            extra.get("step_phase") == "open" and extra.get("tools", {}).get("phase") in ("settled", "none"))
        return {**cell, **extra, "as_of_ms": now, "coverage": sorted(coverage),
                "semantic": extra.get("semantic", {"coverage": "pending"}),
                "native_step": extra.get("native_step"), "native_attempt": extra.get("native_attempt"),
                "provider_phase": extra.get("provider_phase", "unknown"), "step_phase": extra.get("step_phase", "unknown"),
                "tools": extra.get("tools", {"phase": "unknown"}), "native_as_of_ms": extra.get("native_as_of_ms"),
                "unresolved": bool(ended and not resolved_by), "resolved_by": resolved_by,
                "step_unresolved": step_unresolved}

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
            self._write_usage(key)
            self.completed_inputs.add(key)
        elif kind == "attempt_done":
            self.completed_inputs.add(value)

    # @beacon[
    #   id=opc-stream@write_usage,
    #   slice_labels=opc-basic,opc-stores,opc-proxy-plugins,opc-usage-store,
    #   kind=ast,
    #   comment=The sole response tap writer appends scalar accounting to the UTC date of the write, preserving the request's original time inside the row; it never controls a model connection.,
    # ]
    def _write_usage(self, key):
        """Append one accounting row to the write day's file, including requests begun before midnight."""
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
            day = datetime.fromtimestamp(self.clock() / 1000, timezone.utc).date().isoformat()
            with (self.usage_dir / f"openai-usage-{day}.jsonl").open("a", encoding="utf-8") as f:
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
        before = dict(state)
        state["as_of_ms"] = max(state.get("as_of_ms") or 0, number(fact.get("observed_at_ms")) or 0) or None
        if typ and typ.startswith("observation."):
            if typ == "observation.generation.retired":
                state["state"] = "retired"
            if typ in ("observation.generation.error", "observation.generation.gap"):
                code = fact.get("coverage_code")
                code = code if code in ("native_writer_error", "native_subscriber_error", "native_subscriber_ended", "native_session_identity_unavailable") else "native_event_gap" if typ.endswith("gap") else "native_observer_error"
                state["coverage"] = sorted(set(state["coverage"]) | {code})
            if state != before:
                self.native_revision += 1
                self.changed_generations.add(gen)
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
            if key in self.native_events:
                self._drop_native_event(key)
            self.native_events[key] = clean
            self.session_events[clean["session_id"]][key] = clean
            if clean.get("assistant_message_id"):
                identity = (gen[0], clean["session_id"], clean["assistant_message_id"])
                self.assistant_events[identity][key] = clean
                self.changed_assistants.add(identity)
            self.changed_sessions.add((gen[0], clean["session_id"]))
            if typ in EXECUTION_ENDS:
                self.changed_sessions.add((None, clean["session_id"]))
            self.native_revision += 1

    def _drop_native_event(self, key):
        event = self.native_events.pop(key)
        session = event["session_id"]
        self.session_events[session].pop(key, None)
        if not self.session_events[session]:
            self.session_events.pop(session)
        if event.get("assistant_message_id"):
            identity = (event["native_epoch"], session, event["assistant_message_id"])
            self.assistant_events[identity].pop(key, None)
            if not self.assistant_events[identity]:
                self.assistant_events.pop(identity)
            self.changed_assistants.add(identity)
        self.changed_sessions.add((event["native_epoch"], session))
        if event["type"] in EXECUTION_ENDS:
            self.changed_sessions.add((None, session))

    def _history_span(self, path, identity, start, end, fact):
        """Ephemeral offsets only: one index pass, then only the requested session's bytes."""
        index = self.history_indexes.get(path)
        if index is None or index["identity"] != identity:
            index = {"identity": identity, "offset": 0, "sessions": defaultdict(lambda: array("Q"))}
            self.history_indexes[path] = index
        if start != index["offset"]:
            return  # a restored suffix is not an index of its skipped prefix
        session = scalar_id(fact.get("session_id")) if isinstance(fact, dict) else None
        if session:
            spans = index["sessions"][session]
            if spans and spans[-1] == start:
                spans[-1] = end
            else:
                spans.extend((start, end))
        index["offset"] = end

    def _tail_native(self):
        """Fair native slices in the worker; synchronous callers drain one finite frontier."""
        if self.tail_work is None:
            self.tail_work = self._native_slices()
        while True:
            try:
                next(self.tail_work)
            except StopIteration:
                self.tail_work = None
                self.foreign_dirty.update(self.deferred_bindings)
                self.deferred_bindings.clear()
                break
            if self.cooperative:
                break
        if not self.finalizing:
            self._recover_native()

    # @beacon[
    #   id=opc-stream@native_slices,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Tails native scalar files using (st_dev, st_ino) identity and byte offset against st_size with an incremental prefix witness and no mtime checks.,
    # ]
    def _native_slices(self):
        """Tail native files using (st_dev, st_ino) identity and byte offset against st_size."""
        try:
            paths = list(self.native_root.glob("*/*.jsonl"))
            if self.finalizing:
                epochs = {row.get("native_epoch") for row in list(self.transport.values())}
                paths = [path for path in paths if path.parent.name in epochs]
        except OSError:
            self.health = {**self.health, "native_state": "unavailable"}
            self._health_error("native_reader_error")
            return
        if "native_reader_error" in self.health["coverage"]:
            self.health = {**self.health, "coverage": [c for c in self.health["coverage"] if c != "native_reader_error"]}
            self.native_revision += 1
        for path in paths:
            previous = dict(self.native_files.get(path, {"offset": 0, "seq": 0, "identity": None, "coverage": []}))
            self.native_files[path] = previous
            try:
                stat = path.stat()
                identity = (stat.st_dev, stat.st_ino)
                replaced = bool(previous["identity"] and identity != previous["identity"]) or stat.st_size < previous["offset"]
                if replaced:
                    self._file_error(path, "native_file_replaced")
                    previous = {"offset": 0, "seq": 0, "identity": identity,
                                "coverage": list(self.native_files[path]["coverage"])}
                    self.native_files[path] = previous
                rebuild = previous.get("prefix_rebuild")
                if previous["offset"] and not previous.get("prefix_digest"):
                    rebuild = {"offset": previous["offset"], "seq": previous["seq"]}
                expected = {}
                if rebuild:
                    previous.update(offset=0, seq=0, prefix_rebuild=rebuild)
                    previous.pop("prefix_digest", None)
                    self.history_indexes.pop(path, None)
                    expected = {key: event for key, event in self.native_events.items()
                        if (event["native_epoch"], event["plugin_generation"]) == (path.parent.name, path.stem) and
                        event.get("observation_seq", 0) <= rebuild["seq"]}
                previous.setdefault("prefix_digest", hashlib.sha256(b"native-prefix-v1").hexdigest())
                if stat.st_size == previous["offset"]:
                    self.native_files[path] = {**previous, "identity": identity}
                else:
                    with path.open("rb") as f:
                        f.seek(previous["offset"])
                        frontier = stat.st_size
                        count = 0
                        while f.tell() < frontier:
                            start = f.tell()
                            line = f.readline()
                            if not line or not line.endswith(b"\n"):
                                break
                            previous["offset"] = f.tell()
                            previous["prefix_digest"] = hashlib.sha256(bytes.fromhex(previous["prefix_digest"]) + line).hexdigest()
                            self.native_cursor_revision += 1
                            try:
                                fact = json.loads(line)
                                if (not isinstance(fact, dict) or fact.get("schema") != 2 or
                                        fact.get("native_epoch") != path.parent.name or fact.get("plugin_generation") != path.stem):
                                    raise ValueError("native_file_identity")
                                seq = fact.get("observation_seq")
                                if seq != previous["seq"] + 1:
                                    self._file_error(path, "native_file_gap")
                                previous["seq"] = seq if isinstance(seq, int) else previous["seq"]
                                self.native_fact(fact)
                                key = (fact["native_epoch"], fact.get("event_id"))
                                prior = expected.pop(key, None)
                                if prior is not None and prior != self.native_events.get(key):
                                    self._file_error(path, "native_file_replaced")
                                if rebuild and previous["offset"] == rebuild["offset"] and previous["seq"] != rebuild["seq"]:
                                    self._file_error(path, "native_file_gap")
                                self._history_span(path, identity, start, previous["offset"], fact)
                            except (ValueError, AttributeError, TypeError):
                                self._history_span(path, identity, start, previous["offset"], {})
                                self._file_error(path, "native_file_invalid")
                            count += 1
                            if count % 128 == 0:
                                yield
                        after = os.fstat(f.fileno())
                        if (after.st_dev, after.st_ino) != identity or after.st_size < previous["offset"]:
                            self._file_error(path, "native_file_replaced")
                    previous["identity"] = identity
                    self.native_files[path] = previous
                rebuilt = bool(rebuild and previous["offset"] >= rebuild["offset"])
                if rebuilt:
                    if expected:
                        self._file_error(path, "native_file_replaced")
                    previous.pop("prefix_rebuild", None)
                state = self.native_generations.get((path.parent.name, path.stem), {})
                if ((rebuilt or state.get("evidence_gap") and not state.get("revalidated_prefix")) and
                        previous["offset"] and previous.get("prefix_digest") and not previous.get("prefix_rebuild") and
                        not state.get("evidence_gap_confirmed") and
                        state.get("legacy_gap_identity") in (None, list(identity)) and
                        not set(previous["coverage"]) & {"native_file_gap", "native_file_invalid"}):
                    proof = {k: previous[k] for k in ("offset", "seq", "prefix_digest")}
                    proof["identity"] = list(identity)
                    state["revalidated_prefix"] = proof
                    state.pop("evidence_gap", None)
                    previous["coverage"] = [c for c in previous["coverage"] if c != "native_file_replaced"]
                    self.native_revision += 1
                    self.changed_generations.add((path.parent.name, path.stem))
                if "native_reader_error" in previous["coverage"]:
                    previous["coverage"].remove("native_reader_error")
                    self.native_revision += 1
            except OSError:
                self._file_error(path, "native_reader_error")
            yield
        if not self.finalizing:
            for path in set(self.native_files) - set(paths):
                self._forget_native_file(path)
        self.health = {**self.health, "native_state": "observed" if self.native_generations else "unavailable"}

    def _file_error(self, path, code):
        """Scope qualifications to a file; confirmed loss cannot be healed by a legacy revalidation."""
        cursor = self.native_files[path]
        if code not in cursor["coverage"]:
            cursor["coverage"] = sorted(set(cursor["coverage"]) | {code})
            self.native_revision += 1
            self.changed_generations.add((path.parent.name, path.stem))
        if code == "native_file_replaced":
            self.history_indexes.pop(path, None)
            state = self.native_generations.setdefault((path.parent.name, path.stem),
                {"state": "observing", "coverage": [], "as_of_ms": None})
            if not state.get("evidence_gap_confirmed"):
                self.native_revision += 1
                self.changed_generations.add((path.parent.name, path.stem))
            state["evidence_gap"] = True
            state["evidence_gap_confirmed"] = True

    def _forget_native_file(self, path):
        """Drop vanished cursors/codes and confirm evidence loss, never a healable legacy latch."""
        self.native_files.pop(path, None)
        self.history_indexes.pop(path, None)
        generation = (path.parent.name, path.stem)
        state = self.native_generations.setdefault(generation, {"state": "observing", "coverage": [], "as_of_ms": None})
        state["evidence_gap"] = True
        state["evidence_gap_confirmed"] = True
        self.native_revision += 1
        self.changed_generations.add(generation)

    def _native_coverage(self, epoch, generations):
        codes = set()
        for generation in generations:
            state = self.native_generations.get((epoch, generation), {})
            codes.update(state.get("coverage", []))
            if state.get("evidence_gap"):
                codes.add("native_evidence_unavailable")
            path = self.native_root / str(epoch) / (str(generation) + ".jsonl")
            codes.update(self.native_files.get(path, {}).get("coverage", []))
        if "native_reader_error" in self.health["coverage"]:
            codes.add("native_reader_error")
        return sorted(codes)

    def _native_attempts(self):
        grouped = {identity: self.assistant_events.get(identity, {}).values() for identity in self.changed_assistants}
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

    def _index_row(self, key, row):
        previous = self.indexed_rows.get(key)
        scope = (row.get("native_epoch"), row["session_id"])
        if previous != scope:
            if previous:
                for identity in (previous, (None, previous[1]), (previous[0], None)):
                    self.row_scopes[identity].discard(key)
            for identity in (scope, (None, scope[1]), (scope[0], None)):
                self.row_scopes[identity].add(key)
            self.indexed_rows[key] = scope

    def _unindex_row(self, key):
        scope = self.indexed_rows.pop(key, None)
        if scope:
            for identity in (scope, (None, scope[1]), (scope[0], None)):
                self.row_scopes[identity].discard(key)
                if not self.row_scopes[identity]:
                    self.row_scopes.pop(identity, None)

    def _index_wire(self, key, witness):
        """Update only changed typed dependencies, returning affected competing keys."""
        previous = self.wire_witnesses.get(key)
        if previous == witness:
            return set()
        affected = {key}
        for value, add in ((previous, False), (witness, True)):
            if value:
                for plural, field in (("provider_call_ids", "provider_call_id"), ("item_ids", "item_id"), ("response_ids", "response_id")):
                    for item in value.get(plural, []):
                        identity = (value["native_epoch"], value["session_id"], value["route"], field, item)
                        members = self.wire_index[identity]
                        affected.update(members)
                        if add:
                            members.add(key)
                        else:
                            members.discard(key)
                        if not members:
                            self.wire_index.pop(identity, None)
        if witness:
            self.wire_witnesses[key] = witness
        else:
            self.wire_witnesses.pop(key, None)
        return affected

    # @beacon[
    #   id=opc-stream@reduce,
    #   slice_labels=opc-basic,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Rejoins changed local and retained rows through exact typed identities after positive source revalidation; provider-return authority remains separate from passive step visibility and scoped recovery proofs.,
    # ]
    def _reduce(self):
        changed = set(self.dirty) | self.foreign_dirty
        self.foreign_dirty = set()
        while not self.changed_transport.empty():
            changed.add(self.changed_transport.get())
        if self.reduced_native_revision != self.native_revision:
            additions = self._native_attempts()
            for identity in self.changed_assistants:
                for old_key in self.assistant_attempts.pop(identity, ()):
                    old = self.attempt_map.pop(old_key)
                    for field, value in old["witnesses"]:
                        index_key = (*identity[:2], field, value)
                        self.native_index[index_key].pop(old_key, None)
                        if not self.native_index[index_key]:
                            self.native_index.pop(index_key)
            for a in additions:
                attempt_key = (*a["identity"], a["start"]["event_id"])
                self.attempt_map[attempt_key] = a
                self.assistant_attempts.setdefault(a["identity"], set()).add(attempt_key)
                for field, value in a["witnesses"]:
                    self.native_index.setdefault((*a["identity"][:2], field, value), {})[attempt_key] = a
            self.attempt_cache = self.attempt_map.values()
            for identity in self.changed_sessions:
                epoch, session = identity
                ends = [e for e in self.session_events.get(session, {}).values() if e["type"] in EXECUTION_ENDS and
                        (epoch is None or e["native_epoch"] == epoch)]
                end = max(ends, key=lambda e: e.get("created", 0), default=None)
                self.execution_ends.pop(identity, None)
                self.execution_witnesses.pop(identity, None)
                if end:
                    self.execution_ends[identity] = end.get("created", 0)
                    self.execution_witnesses[identity] = end
                changed.update(self.row_scopes.get(identity, ()))
            for epoch, _ in self.changed_generations:
                changed.update(self.row_scopes.get((epoch, None), ()))
        if not changed and self.reduced_native_revision == self.native_revision:
            return
        for key in self.dirty:
            if key in self.parsers:
                self.semantic[key] = self.parsers[key].snapshot()
        semantic = self.semantic
        # One authority union, not writer-local uniqueness. The same exact key
        # seen via live and durable publication counts once; distinct exchanges
        # remain competitors even when their prepared call/session are equal.
        # A newly admitted decision can need a resolved row whose dependency-only
        # wire index was legitimately released earlier. Revisit that known scope
        # once on admission, not every historical row on every chunk.
        for key in list(changed):
            cell = self.transport.get(key) or self.retained.get(key)
            if cell is not None and key not in self.indexed_rows:
                changed.update(self.row_scopes.get((cell.get("native_epoch"), cell["session_id"]), ()))
        for key in list(changed):
            cell = self.transport.get(key) or self.retained.get(key)
            if cell is None:
                continue
            self._index_row(key, cell)
            s = semantic.get(key, {}) if key in self.transport else cell.get("semantic", {})
            witness = wire_identity_witness(cell, s, self.wire_witnesses.get(key))
            if witness:
                changed.update(self._index_wire(key, witness))
        # A resolved original's live row is not the lifetime of its competing
        # typed identity. These dependency-only scalars own no foreign stream.
        wire_index = self.wire_index
        result = self.enrichment
        for key in changed:
            local = key in self.transport
            cell = self.transport.get(key) or self.retained.get(key)
            if cell is None:
                continue
            if not local and not self.native_generations.get((cell.get("native_epoch"), cell.get("plugin_generation")), {}).get("revalidated_prefix"):
                continue  # healthy foreign authority keeps its original binding/proof ownership
            sem = semantic.get(key, {"coverage": "pending" if responses_route(cell["route"], cell["path"]) else "outside_route_coverage"}) if local else cell.get("semantic", {})
            coverage = self._native_coverage(cell["native_epoch"], {cell["plugin_generation"]})
            pairs = {(field, value) for plural, field in (("provider_call_ids", "provider_call_id"), ("item_ids", "item_id"), ("response_ids", "response_id")) for value in sem.get(plural, [])}
            candidates = list({id(a): a for field, value in pairs for a in self.native_index.get((cell["native_epoch"], cell["session_id"], field, value), {}).values()}.values()) if cell["route"] == "openai" else []
            conflicts = [value for field, value in pairs if len(wire_index.get((cell["native_epoch"], cell["session_id"], cell["route"], field, value), ())) > 1]
            native = {"native_step": None, "native_attempt": None, "provider_phase": "unknown", "step_phase": "unknown", "tools": {"phase": "unknown"}, "native_as_of_ms": None}
            resolved = None
            if len(candidates) == 1 and not conflicts:
                a = candidates[0]
                start = a["start"]
                types = a["types"]
                generations = [self.native_generations.get((cell["native_epoch"], e["plugin_generation"]), {}) for e in a["events"]]
                native_coverage = self._native_coverage(cell["native_epoch"],
                    {cell["plugin_generation"]} | {e["plugin_generation"] for e in a["events"]})
                coverage.extend(native_coverage)
                retired = any(gen.get("state") == "retired" for gen in generations)
                if retired:
                    coverage.append("native_generation_retired")
                returned = bool(types & {"session.step.streamed", "session.step.ended", "session.step.failed"})
                pending = self.tail_work is not None or key in self.recoveries
                if pending:
                    self.deferred_bindings.add(key)
                    coverage.append("native_recovering")
                gap = bool(native_coverage or pending or cell["native_state"] in ("writer_error", "subscriber_error"))
                uncertain = gap or retired
                tools = {name: sum(s == name for s in a["tools"].values()) for name in ("streaming", "running", "completed", "error")}
                tools["phase"] = "unknown" if uncertain else "pending" if tools["streaming"] + tools["running"] else "settled" if a["tools"] else "none"
                native = {"native_step": {"native_epoch": a["identity"][0], "session_id": a["identity"][1], "assistant_message_id": a["identity"][2]},
                          "native_attempt": {"start_event_id": start["event_id"], "start_seq": start["aggregate_seq"]},
                          "provider_phase": "returned" if returned else "unknown" if uncertain else "open",
                          "step_phase": "failed" if "session.step.failed" in types else "ended" if "session.step.ended" in types else "unknown" if uncertain else "open",
                          "tools": tools, "native_as_of_ms": a["as_of_ms"],
                          "step_unresolved_since_ms": max([cell.get("relay_end_at_ms") or 0] +
                              [e.get("observed_at_ms", e.get("created", 0)) for e in a["events"] if
                               e["type"] in ("session.step.streamed", "session.tool.success", "session.tool.failed")])}
                if gap:
                    # A missing Started on a reused assistant must not donate the older attempt's
                    # Streamed/Ended to this exchange. Retain a *previously proved* binding only
                    # as qualified last facts; a newly gapped join remains unbound until positive coverage.
                    previous = (self.enrichment.get(key) if local else cell) or {}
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
            if not local:
                # Reconstruct qualified retained rows too. A false legacy latch
                # may have prevented their first binding, not just their phases.
                old_codes = set(cell.get("coverage", []))
                if any(self.native_generations.get((cell.get("native_epoch"), gen), {}).get("revalidated_prefix")
                       for gen in {cell.get("plugin_generation")}):
                    old_codes -= {"native_file_replaced", "native_evidence_unavailable", "native_binding_coverage_gap",
                                  "native_binding_absent", "native_recovering"}
                updated = {**cell, **native, "coverage": sorted(old_codes | set(coverage)),
                    "step_unresolved": bool(cell.get("relay_end_at_ms") is not None and
                        cell.get("kind") not in ("title", "generate", "compaction") and
                        sem.get("terminal_type") == "response.completed" and native.get("native_step") and
                        native.get("step_phase") == "open" and native.get("tools", {}).get("phase") in ("settled", "none") and
                        resolved != "native_execution_end")}
                if key in self.retained:
                    self.retained[key] = updated
                continue  # the existing foreign proof/acknowledgement owner resolves it
            if resolved:
                self.settled[key] = resolved
            result[key] = {"semantic": sem, **native, "coverage": sorted(set(coverage)), "resolved_by": resolved}
            # A proof can precede this key's newly parsed/bound projection. Test
            # only this changed key, not the entire durable authority union.
            target = {**cell, **result[key]}
            proof = next((p for p in getattr(self, "proof_index", {}).get(key, ()) if resolution_applies(p, target)), None)
            if proof:
                self.settled[key] = proof["resolved_by"]
                if proof.get("requires_source_ack") is True:
                    self.acknowledged_resolutions[key] = proof
        # Capture passive evidence before the authority owner below releases a
        # positively resolved retained row. These are not new completion needs.
        self.enrichment = result
        self._refresh_step_displays(changed)
        # Resolution (c) is session-only across native epochs, never a step/phase join.
        for key in changed:
            row = self.retained.get(key)
            if row is None or self.retirement_needs is not None and key not in self.retirement_needs:
                continue
            if not row.get("unresolved"):
                continue
            execution = self.execution_witnesses.get((None, row["session_id"]), {})
            execution = execution if execution.get("created", 0) > row["started_at_ms"] else None
            returned = None
            bound = row.get("native_step")
            attempt = row.get("native_attempt")
            conflicts = any(len(wire_index.get((row.get("native_epoch"), row["session_id"], row["route"], field, value), ())) > 1
                for plural, field in (("provider_call_ids", "provider_call_id"), ("item_ids", "item_id"), ("response_ids", "response_id"))
                for value in row.get("semantic", {}).get(plural, []))
            if conflicts:
                row = {**row, "coverage": sorted(set(row.get("coverage", [])) | {"native_binding_ambiguous"}),
                       "native_step": None, "native_attempt": None, "provider_phase": "unknown", "step_phase": "unknown",
                       "tools": {"phase": "unknown"}}
                if key in self.retained:
                    self.retained[key] = row
            if bound and attempt and not conflicts:
                matched = self.attempt_map.get((bound["native_epoch"], bound["session_id"], bound["assistant_message_id"], attempt["start_event_id"]))
                matching = [matched] if matched else []
                qualifications = self._native_coverage(bound["native_epoch"],
                    {row.get("plugin_generation")} | {e["plugin_generation"] for a in matching for e in a["events"]})
                if self.tail_work is not None or key in self.recoveries:
                    qualifications.append("native_recovering")
                    self.deferred_bindings.add(key)
                if qualifications:
                    row = {**row, "coverage": sorted(set(row.get("coverage", [])) | set(qualifications) |
                        {"native_binding_coverage_gap"}), "provider_phase": "unknown", "step_phase": "unknown",
                        "tools": {**(row.get("tools") or {}), "phase": "unknown"}}
                    if key in self.retained:
                        self.retained[key] = row
                returned = next((e for a in matching if not qualifications for e in a["events"]
                    if e["type"] in ("session.step.streamed", "session.step.ended", "session.step.failed")), None)
            if execution or returned:
                witness = execution or returned
                proof = {"exchange_id": key[0], "proxy_attempt": key[1],
                    "resolved_by": "native_execution_end" if execution else "native_provider_return",
                    "native_epoch": witness["native_epoch"], "plugin_generation": witness["plugin_generation"],
                    "event_id": witness["event_id"], "session_id": witness["session_id"], "type": witness["type"]}
                proof.update((name, witness[name]) for name in ("created", "observed_at_ms") if name in witness)
                if returned and not execution:
                    proof["native_step"] = native_step_identity(row["native_step"])
                    proof["native_attempt"] = native_attempt_identity(row["native_attempt"])
                self.foreign_resolutions[key] = proof
                self.retained.pop(key, None)
        self.enrichment = result
        self.enrichment_revision += bool(changed)
        self.dirty.clear()
        self.changed_assistants.clear()
        self.changed_sessions.clear()
        self.changed_generations.clear()
        self.reduced_native_revision = self.native_revision

    # @beacon[
    #   id=opc-stream@refresh_step_displays,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Maintains passive displays independently of unresolved authority; exact step endings, session-wide execution ends and generation retirement close them, with closure masks released only after all open sources are corrected.,
    # ]
    def _refresh_step_displays(self, changed):
        """Keep passive displays and needed closure masks, never new recovery obligations."""
        candidates = {}
        for key in changed:
            cell = self.transport.get(key)
            row = self._project(cell, self.enrichment.get(key), self.clock()) if cell else self.retained.get(key)
            if (row and row.get("relay_end_at_ms") is not None and row.get("kind") not in ("title", "generate", "compaction") and
                    row.get("semantic", {}).get("terminal_type") == "response.completed" and
                    row.get("native_step") and row.get("native_attempt") and row.get("step_phase") == "open"):
                candidates[key] = row
        keys = set(candidates) | {key for key, row in self.step_displays.items() if
            (row.get("native_epoch"), row["session_id"]) in self.changed_sessions or
            (None, row["session_id"]) in self.changed_sessions or
            (row.get("native_epoch"), row.get("plugin_generation")) in self.changed_generations}
        for key in keys:
            row = candidates.get(key) or self.step_displays.get(key)
            if row is None or key in self.step_display_ends:
                continue
            bound, attempt = row["native_step"], row["native_attempt"]
            matched = self.attempt_map.get((bound["native_epoch"], bound["session_id"], bound["assistant_message_id"], attempt["start_event_id"]))
            generations = {row.get("plugin_generation")} | {e["plugin_generation"] for e in matched["events"]} if matched else {row.get("plugin_generation")}
            retired = any(self.native_generations.get((bound["native_epoch"], gen), {}).get("state") == "retired" for gen in generations)
            ended = bool(matched and matched["types"] & {"session.step.ended", "session.step.failed"})
            execution = self.execution_ends.get((None, row["session_id"]), 0) > row["started_at_ms"]
            if ended or retired or execution:
                self.step_displays.pop(key, None)
                self.step_display_ends.add(key)
                self.native_revision += 1
                continue
            codes = self._native_coverage(bound["native_epoch"], generations)
            if matched and not codes:
                tools = {name: sum(s == name for s in matched["tools"].values()) for name in ("streaming", "running", "completed", "error")}
                tools["phase"] = "pending" if tools["streaming"] + tools["running"] else "settled" if matched["tools"] else "none"
                since = max([row["relay_end_at_ms"]] + [e.get("observed_at_ms", e.get("created", 0))
                    for e in matched["events"] if e["type"] in ("session.step.streamed", "session.tool.success", "session.tool.failed")])
                row = {**row, "step_phase": "open", "tools": tools, "native_as_of_ms": matched["as_of_ms"],
                    "provider_phase": "returned" if "session.step.streamed" in matched["types"] else "open",
                    "step_unresolved": tools["phase"] in ("settled", "none"), "step_unresolved_since_ms": since}
            # These copies do not become stream authorities. The ordinary row
            # still overrides them while its original transport is available.
            display = {**row, "unresolved": False, "coverage": sorted(set(row.get("coverage", [])) | set(codes))}
            display.pop("observer", None)
            if self.step_displays.get(key) != display:
                self.step_displays[key] = display
                self.native_revision += 1

    # @beacon[
    #   id=opc-stream@step_display_sources,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Finds every still-mergeable open display by reading whole epoch snapshots without locks or timestamp checks; unknown or unread disk sources retain masks, and only positive absence permits their release.,
    # ]
    def _step_display_sources(self, *, replacement=None, snapshots=None):
        """Return open source keys, or unknown when any snapshot cannot be read whole."""
        keys = set(self.step_displays)
        def add_rows(rows):
            for row in rows:
                key = need_key(row)
                if key and row.get("resolved_by") != "native_execution_end" and (
                        row.get("step_unresolved") or row.get("step_phase") == "open" and
                        row.get("native_step") and row.get("native_attempt") and
                        row.get("semantic", {}).get("terminal_type") == "response.completed"):
                    keys.add(key)
        add_rows(self._project(cell, self.enrichment.get(key), self.clock()) for key, cell in list(self.transport.items()))
        add_rows(self.retained.values())
        if snapshots is None:
            if self.seed_files:
                return None  # immutable birth descriptors have not been consumed
            snapshots = {}
            try:
                for path in self._snapshot_paths():
                    if replacement is not None and path == self.persist_path:
                        continue
                    snapshots[path] = _read_epoch_snapshot_file(path)
            except (OSError, ValueError, TypeError):
                return None
        else:
            snapshots = dict(snapshots)
        if replacement is not None:
            snapshots[self.persist_path] = replacement
        for data in snapshots.values():
            add_rows(data.get("streams", []))
            keys.update(key for row in data.get("native_checkpoint", {}).get("step_displays", [])
                        if (key := need_key(row)))
        return keys

    def _snapshot_paths(self):
        paths = list(self.epoch_dir.glob("*.json"))
        if self.legacy_path.exists():
            paths.append(self.legacy_path)
        return paths

    def _merge_checkpoint_facts(self, checkpoint):
        """Merge source facts; imported closure masks await a coherent positive-absence check."""
        if not checkpoint or checkpoint.get("root") != str(self.native_root):
            return
        if checkpoint.get("version") == 1 and set(checkpoint.get("coverage", [])) & {"native_file_gap", "native_file_invalid"}:
            return  # unscoped legacy facts need our own qualified full read
        for item in checkpoint.get("step_display_ends", []):
            key = step_display_end_key(item)
            if key and key not in self.step_display_ends:
                self.step_display_ends.add(key)
                self.step_displays.pop(key, None)
                self.native_revision += 1
        for row in checkpoint.get("step_displays", []):
            key = need_key(row)
            if (key and key not in self.step_display_ends and native_step_identity(row.get("native_step")) and
                    native_attempt_identity(row.get("native_attempt"))):
                self.step_displays[key] = {**row, "unresolved": False}
                self.changed_generations.add((row.get("native_epoch"), row.get("plugin_generation")))
                self.native_revision += 1
        for item in checkpoint.get("wire_witnesses", []):
            key = need_key(item)
            witness = wire_identity_witness(item, item, self.wire_witnesses.get(key))
            if key and witness and self.wire_witnesses.get(key) != witness:
                self.foreign_dirty.update(self._index_wire(key, witness))
                self.native_revision += 1
        for fact in checkpoint.get("events", []):
            if (fact.get("native_epoch"), fact.get("event_id")) not in self.native_events:
                self.native_fact(fact)
        for epoch, generation, observed in checkpoint.get("generations", []):
            if not scalar_id(epoch) or not scalar_id(generation) or not isinstance(observed, dict):
                raise ValueError("native_generation")
            state = self.native_generations.setdefault((epoch, generation), {"state": "observing", "coverage": [], "as_of_ms": None})
            merged = {"state": "retired" if "retired" in (state.get("state"), observed.get("state")) else "observing",
                "coverage": sorted((set(state.get("coverage", [])) | set(observed.get("coverage", []))) & NATIVE_COVERAGE_CODES),
                "as_of_ms": max(state.get("as_of_ms") or 0, number(observed.get("as_of_ms")) or 0) or None}
            proofs = [proof for source in (state, observed) if (proof := native_prefix_proof(source.get("revalidated_prefix")))]
            if proofs:
                merged["revalidated_prefix"] = max(proofs, key=lambda p: (p["offset"], p["seq"], p["prefix_digest"]))
            identities = {tuple(source["legacy_gap_identity"]) for source in (state, observed)
                if source.get("legacy_gap_identity") is not None}
            confirmed = state.get("evidence_gap_confirmed") or observed.get("evidence_gap_confirmed")
            for source, files in ((state, self.native_files.values()), (observed, checkpoint.get("files", []))):
                if source.get("evidence_gap") and not source.get("evidence_gap_confirmed") and source.get("legacy_gap_identity") is None:
                    if source is state:
                        cursor = self.native_files.get(self.native_root / epoch / (generation + ".jsonl"))
                    else:
                        cursor = next((f for f in files if f.get("path") == str(Path(epoch) / (generation + ".jsonl"))), None)
                    if cursor and cursor.get("identity") is not None:
                        identities.add(tuple(cursor["identity"]))
                    else:
                        confirmed = True  # missing evidence is confirmed loss
            if len(identities) == 1:
                merged["legacy_gap_identity"] = list(next(iter(identities)))
            elif identities:
                confirmed = True
            if confirmed:
                merged["evidence_gap_confirmed"] = True
            proof = merged.get("revalidated_prefix")
            if confirmed or identities and (not proof or identities != {tuple(proof["identity"])}):
                merged["evidence_gap"] = True
            if merged != state:
                self.native_generations[(epoch, generation)] = merged
                self.changed_generations.add((epoch, generation))
                self.native_revision += 1
        # Import qualifications with witnesses, but never the foreign cursor.
        # Otherwise a foreign gapped return could resolve queued local work in
        # the interval before this consumer's next native tail.
        for item in checkpoint.get("files", []):
            relative = Path(item.get("path", ""))
            if len(relative.parts) == 2 and set(item.get("coverage", [])) & {"native_file_gap", "native_file_invalid"}:
                state = self.native_generations.setdefault((relative.parent.name, relative.stem),
                    {"state": "observing", "coverage": [], "as_of_ms": None})
                if not state.get("evidence_gap_confirmed"):
                    state["evidence_gap"] = True
                    state["evidence_gap_confirmed"] = True
                    self.changed_generations.add((relative.parent.name, relative.stem))
                    self.native_revision += 1

    def _certificate(self, data):
        """Decode each source checkpoint once, not once per need per native file."""
        checkpoint = data.get("native_checkpoint")
        epoch = data.get("proxy_epoch") or id(data)
        cached = self.checkpoint_cache.get(epoch)
        if cached is not None and (checkpoint is cached[0] or checkpoint == cached[0]):
            return cached[1:]
        same_files = (cached is not None and checkpoint and cached[0] and
            checkpoint.get("root") == cached[0].get("root") and checkpoint.get("version") == cached[0].get("version") and
            checkpoint.get("coverage") == cached[0].get("coverage") and checkpoint.get("files") == cached[0].get("files"))
        files = cached[1] if same_files else checkpoint_files(checkpoint, self.native_root)
        needs = {key for need in (checkpoint or {}).get("needs", []) if (key := need_key(need))}
        if files is not None:
            same_facts = same_files and all(checkpoint.get(name) == cached[0].get(name) for name in
                ("events", "generations", "wire_witnesses", "step_displays", "step_display_ends"))
            if not same_facts:
                self._merge_checkpoint_facts(checkpoint)
            if checkpoint.get("version") == 3:
                for key in needs & self.recoveries.keys():
                    task = self.recoveries[key]
                    if all((cursor := files.get(path)) and cursor["identity"] == frontier["identity"] and
                           cursor["offset"] >= frontier["offset"] for path, frontier in task["files"].items()):
                        self.recoveries.pop(key)
                        self.native_obligations.add(key)
                        self.foreign_dirty.add(key)
                        self.recovery_revision += 1
        self.checkpoint_cache[epoch] = (checkpoint, files, needs)
        return files, needs

    def _restore_checkpoint(self, snapshots):
        """Freeze local birth frontiers; recover foreign needs separately from their certificates.

        No later owner's EOF can advance the local birth frontier. A primary EOF
        without a need's witnesses is explicitly NOT that need's certificate.
        At an equal frontier, prefer a checkpointed positive prefix witness to
        an obsolete unwitnessed cursor; confirmed source loss remains qualified.
        """
        candidates = []
        for data in snapshots:
            checkpoint = data.get("native_checkpoint")
            files, obligations = self._certificate(data)
            if files is not None:
                candidates.append((checkpoint, files, obligations))
        paths = {path for _, files, _ in candidates for path in files}
        needs = set(self.retained) | set(self.pending_native_needs)
        files = {}
        for path in paths:
            available = [cursor for _, cursors, _ in candidates if (cursor := cursors.get(path))]
            try:
                observed = path.stat()
            except OSError:
                observed = None
            current = [c for c in available if observed is not None and
                c["identity"] == (observed.st_dev, observed.st_ino) and c["offset"] <= observed.st_size]
            cursor = dict(max(current or available, key=lambda c: (c["offset"], bool(c.get("prefix_digest")))))
            cursor["coverage"] = sorted({code for c in available for code in c["coverage"]})
            if len({c["identity"] for c in available}) > 1:
                if not current:
                    cursor.update(offset=0, seq=0)
                state = self.native_generations.setdefault((path.parent.name, path.stem), {"state": "observing", "coverage": [], "as_of_ms": None})
                state["evidence_gap"] = True
                state["evidence_gap_confirmed"] = True
            files[path] = cursor
        self.native_files = files
        for path in list(files):
            if not path.exists():
                self._forget_native_file(path)
        self.health = {**self.health, "native_state": "observed" if self.native_generations else "unavailable"}
        self.native_revision += 1
        self.checkpoint_version = max((checkpoint["version"] for checkpoint, _, _ in candidates), default=None)
        self.native_obligations = set()
        self.recoveries = {}
        sources = {key: {} for key in needs}
        self._rewind_new_needs(sources, {**self.retained, **self.pending_native_needs})

    def _rewind_new_needs(self, sources, needs=None):
        """Register scoped recovery, never rewind a primary cursor or wait for an old owner.

        The historical method name is retained for callers. Certificates carry
        exact witnesses plus a lower recovery frontier; no certificate means a
        real durable read. All needs share the ephemeral session-byte index.
        """
        sources = {key: data for key, data in sources.items() if key not in self.native_obligations and
            key not in self.recoveries and key not in self.transport and
            (self.retirement_needs is None or key in self.retirement_needs)}
        if not sources:
            return
        certificates = []
        transferred = defaultdict(list)
        for data in self.epoch_snapshots.values():
            files, keys = self._certificate(data)
            if files is not None and data.get("native_checkpoint", {}).get("version") == 3:
                certificates.append((files, keys))
            checkpoint = data.get("native_checkpoint", {})
            if checkpoint.get("root") == str(self.native_root):
                for task in checkpoint.get("recovering", []):
                    if need_key(task) in sources:
                        transferred[need_key(task)].append(task)
        needs = needs or {**self.retained, **self.pending_native_needs}
        for key, data in sources.items():
            if key in self.native_obligations or key in self.recoveries or key in self.transport:
                continue
            if self.retirement_needs is not None and key not in self.retirement_needs:
                continue
            need = needs.get(key)
            if need is None or not need_key(need):
                continue
            bases = [files for files, keys in certificates if key in keys]
            frontier = {}
            for path, cursor in self.native_files.items():
                lower = max((prior["offset"] for files in bases if (prior := files.get(path)) and
                    prior["identity"] == cursor["identity"] and prior["offset"] <= cursor["offset"]), default=0)
                if cursor["offset"] > lower:
                    frontier[path] = {"identity": cursor["identity"], "offset": cursor["offset"], "lower": lower}
            # Unfinished coverage is not lost merely because its raw source has
            # disappeared before this reader starts. These are recovery bounds,
            # never certified primary cursors or a second row authority.
            unavailable = False
            for task in transferred.get(key, ()):
                if (task.get("session_id"), task.get("native_epoch")) != (need["session_id"], need.get("native_epoch")):
                    continue
                unavailable |= task.get("coverage") == "unavailable"
                for item in task.get("files", []):
                    relative = Path(item.get("path", ""))
                    if relative.is_absolute() or len(relative.parts) != 2 or ".." in relative.parts:
                        raise ValueError("native_recovery_path")
                    if (type(item.get("offset")) is not int or type(item.get("lower")) is not int or
                        not 0 <= item["lower"] <= item["offset"] or len(item.get("identity", [])) != 2 or
                        not all(type(v) is int for v in item["identity"])):
                        raise ValueError("native_recovery_frontier")
                    path = self.native_root / relative
                    prior = frontier.get(path)
                    if prior is None:
                        frontier[path] = {"identity": tuple(item["identity"]), "offset": item["offset"], "lower": item["lower"]}
                    elif prior["identity"] == tuple(item["identity"]):
                        prior["lower"] = min(prior["lower"], item["lower"])
                        prior["offset"] = max(prior["offset"], item["offset"])
                    else:
                        unavailable = True
            if frontier:
                self.recoveries[key] = {"need": {"exchange_id": key[0], "proxy_attempt": key[1],
                    "native_epoch": need.get("native_epoch"), "session_id": need["session_id"],
                    "pending": need.get("pending", need.get("relay_end_at_ms") is None)}, "files": frontier}
                if unavailable:
                    self.recoveries[key]["unavailable"] = True
            else:
                self.native_obligations.add(key)
            self.recovery_revision += 1

    def _recover_native(self):
        available = {key: task for key, task in self.recoveries.items() if not task.get("unavailable")}
        if self.recovery_work is None and available:
            self.recovery_work = self._recovery_slices(available)
        while self.recovery_work is not None:
            try:
                next(self.recovery_work)
            except StopIteration:
                self.recovery_work = None
                break
            if self.cooperative:
                break

    # @beacon[
    #   id=opc-stream@recovery_slices,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Coalesced recovery indexes missing spans once and rereads exact session evidence; unavailable sources carry confirmed loss rather than a healable legacy latch, without monopolizing FIFO or retirement.,
    # ]
    def _recovery_slices(self, tasks):
        paths = {path for task in tasks.values() for path in task["files"]}
        failed = set()
        for path in paths:
            relevant = {key: task for key, task in tasks.items() if path in task["files"]}
            by_session = defaultdict(list)
            for task in relevant.values():
                by_session[task["need"]["session_id"]].append(task)
            target = max(task["files"][path]["offset"] for task in relevant.values())
            try:
                stat = path.stat()
                identity = (stat.st_dev, stat.st_ino)
                if any(task["files"][path]["identity"] != identity for task in relevant.values()) or stat.st_size < target:
                    raise OSError("recovery_source_changed")
                index = self.history_indexes.get(path)
                if index is None or index["identity"] != identity:
                    index = {"identity": identity, "offset": 0, "sessions": defaultdict(lambda: array("Q"))}
                    self.history_indexes[path] = index
                lower = min(task["files"][path]["lower"] for task in relevant.values())
                # A usable exact certificate needs only its uncovered suffix,
                # not an index of unrelated older bytes. Uncertified prefixes
                # share one index pass, and that pass also consumes their facts.
                scan_start = max(index["offset"], lower)
                def accept(fact, start):
                    if not isinstance(fact, dict):
                        return
                    if fact.get("native_epoch") != path.parent.name or fact.get("plugin_generation") != path.stem:
                        self._file_error(path, "native_file_invalid")
                        return
                    for task in by_session.get(fact.get("session_id"), ()):
                        need, cursor = task["need"], task["files"][path]
                        if (cursor["lower"] <= start < cursor["offset"] and fact.get("session_id") == need["session_id"] and
                            (fact.get("type") in EXECUTION_ENDS or need["native_epoch"] in (None, fact.get("native_epoch")))):
                            self.native_fact(fact)
                            break
                if scan_start < target:
                    with path.open("rb") as file:
                        file.seek(scan_start)
                        count = 0
                        while file.tell() < target:
                            start = file.tell()
                            line = file.readline()
                            if not line or not line.endswith(b"\n"):
                                raise OSError("recovery_prefix_unavailable")
                            try:
                                fact = json.loads(line)
                            except (ValueError, TypeError):
                                fact = {}
                                self._file_error(path, "native_file_invalid")
                            self._history_span(path, identity, start, file.tell(), fact)
                            accept(fact, start)
                            count += 1
                            if count % 128 == 0:
                                yield
                for key, task in relevant.items():
                    need, cursor = task["need"], task["files"][path]
                    spans = index["sessions"].get(need["session_id"], ())
                    ranges = [(max(start, cursor["lower"]), min(end, cursor["offset"], scan_start))
                              for start, end in zip(spans[::2], spans[1::2])]
                    ranges = [(start, end) for start, end in ranges if start < end]
                    if not ranges:
                        continue
                    with path.open("rb") as file:
                        count = 0
                        for start, end in ranges:
                            file.seek(start)
                            while file.tell() < end:
                                start = file.tell()
                                line = file.readline()
                                try:
                                    fact = json.loads(line)
                                    accept(fact, start)
                                except (ValueError, TypeError, AttributeError):
                                    self._file_error(path, "native_file_invalid")
                                count += 1
                                if count % 128 == 0:
                                    yield
                    yield
            except OSError:
                failed.update(relevant)
                for task in relevant.values():
                    generation = (path.parent.name, path.stem)
                    state = self.native_generations.setdefault(generation, {"state": "observing", "coverage": [], "as_of_ms": None})
                    state["evidence_gap"] = True
                    state["evidence_gap_confirmed"] = True
                    self.changed_generations.add(generation)
                self.native_revision += 1
            yield
        for key, task in tasks.items():
            if key not in failed and self.recoveries.get(key) is task:
                self.native_obligations.add(key)
                self.recoveries.pop(key)
                self.recovery_revision += 1
                self.foreign_dirty.add(key)
        # Lost evidence is explicit and transferable; it is not a retry loop or
        # a reason to block the local FIFO/finalization indefinitely.
        for key in failed:
            if key in self.recoveries:
                self.recoveries[key]["unavailable"] = True

    # @beacon[
    #   id=opc-stream@sync_epochs,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Reads peer worker epoch snapshots strictly from the supervisor.json record of the invocation the supervisor handed this worker (--invocation-id; no systemctl per tick) and I-9 read_process liveness without locks, mtime checks, or a live observation socket.,
    # ]
    def _sync_epochs(self):
        live_view = read_live_epochs(
            self.state_dir,
            current_invocation_id=self.current_invocation_id,
            invocation_reader=self.invocation_reader,
            process_reader=self.process_reader,
        )
        record_status = live_view["status"]
        workers = live_view["workers"]
        unavailable = False
        snapshots = {}
        alive = {}
        worker_meta = {}
        sources = []

        if record_status == "current":
            for entry in workers:
                epoch = entry.get("epoch")
                liveness = entry.get("liveness")
                recorded_state = entry.get("recorded_state")
                source = {
                    "proxy_epoch": epoch,
                    "proxy_pid": entry.get("pid"),
                    "witness": entry.get("witness"),
                    "commit": entry.get("commit"),
                    "started_for": entry.get("started_for"),
                    "recorded_state": recorded_state,
                    "liveness": liveness,
                    "live": entry.get("live", False),
                    "coverage": [],
                }
                if entry.get("snapshot_state") == "unavailable":
                    unavailable = True
                    source["coverage"].append("epoch_snapshot_unavailable")
                if epoch == self.epoch:
                    source["worker_state"] = self.health["worker_state"]
                    source["session_ids"] = sorted({cell["session_id"] for cell in list(self.transport.values())})
                    sources.append(source)
                    continue
                if liveness == "alive" and epoch in live_view["epochs"]:
                    data = live_view["epochs"][epoch]
                    path = self.epoch_dir / f"{epoch}.json"
                    snapshots[path] = data
                    alive[path] = "alive"
                    worker_meta[path] = (recorded_state, liveness, source)
                    owner = data.get("writer", {})
                    source["worker_state"] = owner.get("state")
                    if owner.get("state") == "failed":
                        source["coverage"].append("observer_worker_error")
                    if isinstance(owner.get("failure"), dict):
                        source["worker_failure"] = owner["failure"]
                    if isinstance(owner.get("job_failure"), dict):
                        source["job_failure"] = owner["job_failure"]
                    source["session_ids"] = sorted({
                        r["session_id"] for r in data.get("streams", [])
                        if isinstance(r, dict) and isinstance(r.get("session_id"), str)
                    })
                    self._certificate(data)
                sources.append(source)

        changed = snapshots != self.epoch_snapshots
        self.epoch_snapshots = snapshots
        if changed and self.step_display_ends:
            self.native_revision += 1
        token = (record_status, alive, self.foreign_resolutions.copy())
        if changed or token != getattr(self, "epoch_union_token", None):
            unavailable |= self._reconcile_epochs(alive, worker_meta=worker_meta)
            self.epoch_union_token = (record_status, alive, self.foreign_resolutions.copy())

        other_failed = any(
            data.get("writer", {}).get("state") == "failed" and not data.get("final") and alive.get(path) == "alive"
            for path, data in self.epoch_snapshots.items()
        )
        coverage = set(self.health["coverage"]) - {"epoch_snapshot_unavailable", "other_observer_failed"}
        if unavailable:
            coverage.add("epoch_snapshot_unavailable")
        if other_failed:
            coverage.add("other_observer_failed")
        self.health = {
            **self.health,
            "supervisor_record": record_status,
            "sources": sources,
            "coverage": sorted(coverage),
        }

    def _reconcile_epochs(self, alive, *, worker_meta=None):
        """Merge peer snapshots listed by systemd's current supervisor.json whose I-9 witness reads alive."""
        worker_meta = worker_meta or {}
        rows, sources, pending = {}, {}, {}
        transferred = set()
        authorities = {}
        candidates = {key: [proof] for key, proof in self.foreign_resolutions.items()}
        unavailable = False
        for path, data in self.epoch_snapshots.items():
            owner = data.get("writer", {})
            proc_state = alive.get(path, "not known")
            is_live = proc_state == "alive" and not data.get("final")
            continuous = owner.get("state") == "observing" and is_live
            recorded_state, liveness, source_summary = worker_meta.get(path, (None, proc_state, None))
            authorities[data.get("proxy_epoch")] = (data, proc_state)
            checkpoint = data.get("native_checkpoint", {})
            recovery = [(need, True) for need in checkpoint.get("recovering", [])]
            original_needs = [(need, False) for need in checkpoint.get("needs", [])] if is_live else []
            for need, recovering in recovery + original_needs:
                key = need_key(need)
                if key and (recovering or need.get("pending") is True and key[0].startswith(str(data.get("proxy_epoch")) + ":")):
                    pending[key] = {name: need[name] for name in ("exchange_id", "proxy_attempt", "native_epoch", "session_id", "pending") if name in need}
                    sources[key] = data
                    if recovering:
                        transferred.add(key)
            for proof in data.get("resolutions", []):
                key = resolution_key(proof)
                if key:
                    candidates.setdefault(key, []).append(proof)
            for original in data.get("streams", []):
                route_path = original.get("path", "" if original.get("semantic", {}).get("coverage") == "outside_route_coverage" else RESPONSES_PATH_PREFIX)
                key = need_key(original)
                in_flight = original.get("relay_end_at_ms") is None
                if not key or (not original.get("unresolved") and not in_flight):
                    continue
                if not in_flight and not responses_route(original.get("route"), route_path):
                    continue
                if data.get("persistence") == 3 and original.get("proxy_epoch") != data.get("proxy_epoch"):
                    unavailable = True
                    continue
                qualification = {"proxy_other_epoch"} if is_live else {"proxy_restart", "native_generation_gap"}
                if owner.get("state") == "failed":
                    qualification.add("observer_worker_error")
                row = {
                    **original,
                    "coverage": sorted(set(original.get("coverage", [])) | qualification),
                    "worker_recorded_state": recorded_state,
                    "worker_liveness": liveness,
                }
                if source_summary is not None:
                    row["observer"] = source_summary
                if not continuous and not in_flight:
                    row.update(provider_phase="unknown", step_phase="unknown")
                rows[key], sources[key] = row, data
        for key in (transferred | self.recoveries.keys()) - rows.keys():
            original = authorities.get(key[0].split(":", 1)[0])
            if original and (original[0].get("final") or original[1] == "gone") and not any(
                    need_key(need) == key for need in original[0].get("native_checkpoint", {}).get("needs", [])
                    if need.get("pending") and not original[0].get("final") and original[1] != "gone"):
                pending.pop(key, None)
                if self.recoveries.pop(key, None) is not None:
                    self.recovery_revision += 1
        self.proof_index = candidates
        self.foreign_resolutions = {key: proof for key, proof in self.foreign_resolutions.items()
            if key in rows or key in pending or proof.get("requires_source_ack") is True and
            not resolution_acknowledged(proof, self.epoch_snapshots.values())}
        self.acknowledged_resolutions = {key: proof for key, proof in self.acknowledged_resolutions.items() if proof in candidates.get(key, [])}
        proofs = {}
        for key, choices in candidates.items():
            target = rows.get(key)
            if key in self.transport:
                target = {**self.transport[key], **self.enrichment.get(key, {})}
            proof = next((p for p in choices if target is not None and resolution_applies(p, target)), None)
            if proof:
                proofs[key] = proof
                if key in self.transport:
                    if self.settled.get(key) != proof["resolved_by"]:
                        self.settled[key] = proof["resolved_by"]
                        self.foreign_revision += 1
                    if proof.get("requires_source_ack") is True:
                        self.acknowledged_resolutions[key] = proof
        retained = {key: row for key, row in rows.items() if key not in proofs and key not in self.transport}
        self.pending_native_needs = {key: need for key, need in pending.items() if key not in proofs and key not in self.transport}
        for key in proofs:
            if self.recoveries.pop(key, None) is not None:
                self.recovery_revision += 1
        self._rewind_new_needs({key: data for key, data in sources.items() if key in retained or key in self.pending_native_needs},
                               {**retained, **self.pending_native_needs})
        if retained != self.retained:
            changed = {key for key, row in retained.items() if
                {k: v for k, v in row.items() if k not in ("as_of_ms", "observer")} !=
                {k: v for k, v in self.retained.get(key, {}).items() if k not in ("as_of_ms", "observer")}}
            self.foreign_dirty.update(changed)
            removed = self.retained.keys() - retained.keys()
            self.retained = retained
            self.foreign_revision += bool(changed or removed)
            for key in removed - set(list(self.transport)):
                self._unindex_row(key)
        return unavailable

    def _load(self):
        try:
            if self.seed_error:
                raise OSError("snapshot_seed")
            snapshots = []
            for seed in self.seed_files:
                data = json.load(seed)
                if not isinstance(data, dict) or data.get("schema") != 2:
                    raise ValueError("schema")
                snapshots.append(data)
            self._sync_epochs()
            self._restore_checkpoint(snapshots)
            self.health = {**self.health, "persistence_state": "retained" if self.epoch_snapshots else "new"}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            self.health = {**self.health, "persistence_state": "unavailable"}
            self._health_error("persistence_read_error")
        finally:
            for seed in self.seed_files:
                seed.close()
            self.seed_files = []

    def _checkpoint(self, projected):
        """Certify native needs separately; closure masks are trimmed atomically when written."""
        needed = [r for r in projected if (r["unresolved"] or r.get("relay_end_at_ms") is None) and
                  (r.get("proxy_epoch") == self.epoch or self.retirement_needs is None or need_key(r) in self.retirement_needs)]
        pending = {key: need for key, need in self.pending_native_needs.items()
                   if self.retirement_needs is None or key in self.retirement_needs}
        sessions = {r["session_id"] for r in needed}
        native_sessions = {(r.get("native_epoch"), r["session_id"]) for r in needed}
        native_sessions.update((need.get("native_epoch"), need["session_id"]) for need in pending.values())
        native_sessions.update((task["need"].get("native_epoch"), task["need"]["session_id"]) for task in self.recoveries.values())
        sessions.update(need["session_id"] for need in pending.values())
        sessions.update(task["need"]["session_id"] for task in self.recoveries.values())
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
            if (open_step or (epoch, session) in native_sessions or (*attempt["identity"], attempt["start"]["event_id"]) in starts or
                    any((epoch, session, field, value) in witnesses for field, value in attempt["witnesses"])):
                for event in attempt["events"]:
                    events[(event["native_epoch"], event["event_id"])] = event
        for key, event in self.native_events.items():
            if ((event["native_epoch"], event["session_id"]) in native_sessions or (None, event["session_id"]) in native_sessions or
                    event["type"] in EXECUTION_ENDS and event["session_id"] in sessions):
                events[key] = event
        generations = {(path.parent.name, path.stem) for path in self.native_files}
        generations.update((event["native_epoch"], event["plugin_generation"]) for event in events.values())
        generations.update((r.get("native_epoch"), r.get("plugin_generation")) for r in needed)
        needs = {(r["exchange_id"], r["proxy_attempt"]): {"exchange_id": r["exchange_id"], "proxy_attempt": r["proxy_attempt"],
                 "native_epoch": r.get("native_epoch"), "session_id": r["session_id"], "pending": r.get("relay_end_at_ms") is None} for r in needed}
        needs.update(pending)
        # Completion obligations freeze at retirement; transferable competition
        # witnesses do not. A later observed peer can need these scalars without
        # making us recover its history, certify its need or wait for its work.
        wire_scopes = native_sessions | {(r.get("native_epoch"), r["session_id"]) for r in projected
            if r["unresolved"] or r.get("relay_end_at_ms") is None}
        wire_scopes.update((need.get("native_epoch"), need["session_id"]) for need in self.pending_native_needs.values())
        for key, witness in list(self.wire_witnesses.items()):
            if (witness["native_epoch"], witness["session_id"]) not in wire_scopes and (None, witness["session_id"]) not in wire_scopes:
                self._index_wire(key, None)
        self.native_obligations.intersection_update(needs)
        return {"version": 3, "root": str(self.native_root),
                        "step_displays": list(self.step_displays.values()),
                        "step_display_ends": [{"exchange_id": key[0], "proxy_attempt": key[1]} for key in sorted(self.step_display_ends)],
                        "needs": [need for key, need in needs.items() if key not in self.recoveries],
                        "recovering": [{**task["need"], "coverage": "unavailable" if task.get("unavailable") else "recovering",
                            "files": [{"path": str(path.relative_to(self.native_root)), **cursor} for path, cursor in task["files"].items()]}
                            for task in self.recoveries.values()],
                        "wire_witnesses": list(self.wire_witnesses.values()),
                       "files": [{"path": str(path.relative_to(self.native_root)), **cursor}
                                 for path, cursor in self.native_files.items() if cursor["identity"] is not None],
                       "events": list(events.values()),
                       "generations": [[*key, state] for key, state in self.native_generations.items() if key in generations]}

    def _snapshot_payload(self, projected, checkpoint, *, final=False):
        # Each worker owns only its own epoch's snapshot, carrying both unresolved
        # and still-in-flight streams so draining workers stay observable until exit.
        rows = [
            r for r in projected
            if (r["unresolved"] or r.get("relay_end_at_ms") is None) and r.get("proxy_epoch") == self.epoch
        ]
        stable = [{**r, "as_of_ms": max(r.get("observed_at_ms", 0), r.get("native_as_of_ms") or 0)} for r in rows]
        return {"schema": 2, "persistence": 3, "source": "proxy", "proxy_epoch": self.epoch,
                "created_at": self.created_at, "writer": self._writer(),
                "final": final, "streams": stable, "resolutions": list(self.foreign_resolutions.values()),
                "acknowledgements": list(self.acknowledged_resolutions.values()),
                "native_checkpoint": checkpoint}

    def _write_snapshot(self, payload):
        """Atomically publish this worker's whole epoch snapshot without locks."""
        stable = json.dumps(payload, sort_keys=True)
        if stable == self.last_persisted and not self.step_display_ends:
            return
        temp = self.persist_path.with_name(f".{self.persist_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            kept = set(self.step_display_ends)
            if kept:
                sources = self._step_display_sources(replacement=payload)
                if sources is not None:
                    kept.intersection_update(sources)
                    payload = {**payload, "native_checkpoint": {**payload["native_checkpoint"],
                        "step_display_ends": [{"exchange_id": key[0], "proxy_attempt": key[1]} for key in sorted(kept)]}}
                    stable = json.dumps(payload, sort_keys=True)
            if stable != self.last_persisted:
                self.epoch_dir.mkdir(parents=True, exist_ok=True)
                self.write_sequence += 1
                text = json.dumps({**payload, "write_seq": self.write_sequence}, sort_keys=True)
                atomic_snapshot_write(self.persist_path, temp, text)
            if self.step_display_ends - kept:
                self.step_display_ends.intersection_update(kept)
                self.native_revision += 1
            self.last_persisted = stable
            self.committed_checkpoint = payload["native_checkpoint"]
            self.health = {**self.health, "persistence_state": "written"}
        except OSError:
            self.health = {**self.health, "persistence_state": "unavailable"}
            self._health_error("persistence_writer_error")

    def _persist(self, *, final=False):
        # Cursors never get ahead of reduction in the same atomic checkpoint.
        self._reduce()
        token = (self.transport_revision, self.native_revision, self.native_cursor_revision, self.foreign_revision, self.recovery_revision,
            self.enrichment_revision, self.health["worker_state"], final,
            self.foreign_resolutions.copy(), self.acknowledged_resolutions.copy())
        if token == self.persist_token:
            return
        projected = self.snapshot()["streams"]
        self._write_snapshot(self._snapshot_payload(projected, self._checkpoint(projected), final=final))
        if self.health["persistence_state"] == "written":
            self.persist_token = token

    def _persist_failed(self, *, final=False):
        """Publish birth/failed-worker physical facts using only the last committed native bundle."""
        checkpoint = self.committed_checkpoint or {"version": 3, "root": str(self.native_root),
            "files": [], "events": [], "generations": [], "needs": []}
        try:
            self._write_snapshot(self._snapshot_payload(self.snapshot()["streams"], checkpoint, final=final))
        except (OSError, TypeError, ValueError, RuntimeError):
            self.health = {**self.health, "persistence_state": "unavailable"}
            self._health_error("persistence_writer_error")

    def _prune(self):
        """Snapshot relay membership; release input only after its terminal FIFO job was consumed.

        Needed native/session witnesses and unfinished recovery outlive display
        history. Separate passive step records retain only their scalar native
        evidence, not transport cells or completion obligations. Their closure
        masks release at a successful snapshot write only by positive absence
        of every mergeable open source, never by this retention clock. Positive
        execution resolution is never parser-input completion.
        """
        now = self.clock()
        removed = set()
        for key, cell in list(self.transport.items()):
            row = self._project(cell, self.enrichment.get(key), now)
            if key in self.completed_inputs and (cell["relay_end_at_ms"] is not None or (cell.get("retry") or {}).get("phase") == "retried") and not row["unresolved"] and (cell["relay_end_at_ms"] or cell["observed_at_ms"]) < now - 3600_000:
                self.transport.pop(key, None)
                self.enrichment.pop(key, None)
                self.parsers.pop(key, None)
                self.semantic.pop(key, None)
                self.response_headers.pop(key, None)
                self.settled.pop(key, None)
                self.completed_inputs.discard(key)
                self._unindex_row(key)
                removed.add(key[0])
        exchanges = {k[0] for k in list(self.transport)}
        for eid in removed - exchanges:
            self.requests.pop(eid, None)
        held_sessions = {(c.get("native_epoch"), c["session_id"]) for c in list(self.transport.values()) + list(self.retained.values())}
        held_sessions.update((c.get("native_epoch"), c["session_id"]) for c in self.step_displays.values())
        held_sessions.update((task["need"].get("native_epoch"), task["need"]["session_id"]) for task in self.recoveries.values())
        held_sessions.update((need.get("native_epoch"), need["session_id"]) for need in self.pending_native_needs.values())
        execution_sessions = {sid for _, sid in held_sessions}
        old_events = [key for key, event in self.native_events.items() if
                       (event["native_epoch"], event["session_id"]) not in held_sessions and
                       (None, event["session_id"]) not in held_sessions and
                       not (event["type"] in EXECUTION_ENDS and event["session_id"] in execution_sessions) and
                       event.get("created", now) < now - 3600_000]
        for key in old_events:
            self._drop_native_event(key)
        if old_events:
            self.native_revision += 1
        if removed:
            self.foreign_revision += 1

    # Closed-epoch (stream-epochs/) and closed native-tap (stream-native/) disk
    # retention acts are implemented by prune_closed_epochs and prune_closed_native_epochs (Design §3.9.7).

    def _run(self):
        location = "_run.birth_publication"
        try:
            self._persist_failed()
            location = "_run.load"
            self._load()
            self.health = {**self.health, "worker_state": "observing"}
            self.cooperative = True
            next_native = time.monotonic()
            while True:
                stopped = False
                for _ in range(64):
                    try:
                        location = "_run.queue"
                        active = self.tail_work is not None or self.recovery_work is not None
                        kind, value = self.jobs.get(timeout=0 if active or _ else .05)
                    except queue.Empty:
                        break
                    if kind == "stop":
                        self.jobs.complete()
                        stopped = True
                        break
                    try:
                        location = "_run.consume"
                        self._consume(kind, value)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, LookupError, RuntimeError) as exc:
                        self._health_error("observer_processing_error")
                        previous = self.health.get("job_failure", {})
                        self.health = {**self.health, "job_failure": {"exception_type": type(exc).__name__,
                            "location": "_consume." + kind if kind in ("request", "response", "chunk", "end", "native", "attempt_done") else "_consume.unknown",
                            "failed_at_ms": self.clock(), "count": previous.get("count", 0) + 1}}
                        if kind in ("end", "attempt_done"):
                            self.completed_inputs.add(value)
                    finally:
                        self.jobs.complete()
                if stopped:
                    break
                due = time.monotonic() >= next_native
                if due or self.tail_work is not None or self.recovery_work is not None:
                    if due:
                        location = "_run.snapshots"
                        self._sync_epochs()
                    location = "_run.native_read"
                    self._tail_native()
                    location = "_run.native_reduce"
                    self._reduce()
                    if due:
                        location = "_run.persist"
                        self._persist()
                        next_native = time.monotonic() + 0.25  # display transport, never a silence detector
                        location = "_run.prune"
                        self._prune()
                location = "_run.job_reduce"
                self._reduce()
            location = "_run.final_snapshots"
            self._sync_epochs()
            location = "_run.final_native_read"
            if self.tail_work is not None:
                self.tail_work.close()
                self.tail_work = None
            self.cooperative = False
            self.finalizing = True
            self._tail_native()
            location = "_run.final_reduce"
            self._reduce()
            location = "_run.final_persist"
            self._persist(final=True)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, LookupError, RuntimeError) as exc:
            # Never stringify an exception or traceback: either may carry a
            # request, native event, response body or local variable. These three
            # facts identify a failing owner without retaining any such content.
            failure = {"exception_type": type(exc).__name__, "location": location,
                       "failed_at_ms": int(time.time() * 1000)}
            self.health = {**self.health, "worker_state": "failed", "worker_failure": failure}
            self._health_error("observer_worker_error")
            self.health = {**self.health, "abandoned_progress": self.jobs.snapshot()}
            self.jobs = ObservationQueue(self.clock)  # release the failed consumer's ephemeral byte backlog
            self.changed_transport = queue.SimpleQueue()
            self._persist_failed()
            try:
                print(json.dumps({"schema": 2, "source": "proxy", "proxy_epoch": self.epoch, "proxy_pid": self.pid,
                    "coverage_code": "observer_worker_error", **failure}), file=sys.stderr, flush=True)
            except OSError:
                pass  # status still carries the failure; replies never join this logger
        finally:
            for work in (self.tail_work, self.recovery_work):
                if work is not None:
                    work.close()
            self.tail_work = self.recovery_work = None
            if self.health["worker_state"] != "failed":
                self.health = {**self.health, "worker_state": "retired"}
            for seed in self.seed_files:
                seed.close()
            self.seed_files = []


def _read_epoch_snapshot_file(path: Path) -> dict:
    """Read one atomically-replaced schema-2 epoch snapshot whole with no lock."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 2:
        raise ValueError("snapshot_schema")
    return data


# @beacon[
#   id=opc-stream@read_live_epochs,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Reads live proxy worker epochs strictly from supervisor.json when its invocation_id matches systemd's current InvocationID (record_not_current otherwise) and only while I-9 read_process on each listed worker's whole witness reads alive (gone ends live display; not known is shown beside recorded_state).,
# ]
def read_live_epochs(
    state_dir,
    *,
    current_invocation_id=None,
    invocation_reader=None,
    process_reader=read_process,
) -> dict:
    """Read live epoch snapshots gated on systemd's current InvocationID and I-9 read_process."""
    root = Path(state_dir)
    status, record = _read_current_supervisor_record(
        root,
        current_invocation_id=current_invocation_id,
        invocation_reader=invocation_reader,
    )
    if status != "current" or record is None:
        return {
            "status": "record_not_current",
            "invocation_id": current_invocation_id,
            "workers": [],
            "epochs": {},
            "streams": [],
        }

    epoch_dir = root / "stream-epochs"
    workers = []
    epochs = {}
    streams = []
    for entry in record.get("workers") or []:
        if not isinstance(entry, dict):
            continue
        epoch = entry.get("epoch")
        recorded_state = entry.get("state")
        witness = entry.get("witness") if isinstance(entry.get("witness"), dict) else {}
        liveness = process_reader(witness.get("pid"), witness.get("pid_start"), witness.get("boot_id"))
        row = {
            "epoch": epoch,
            "pid": witness.get("pid"),
            "witness": dict(witness) if witness else None,
            "commit": entry.get("commit"),
            "started_for": entry.get("started_for"),
            "recorded_state": recorded_state,
            "liveness": liveness,
            "live": False,
        }
        if liveness == "alive" and isinstance(epoch, str) and epoch:
            snap_path = epoch_dir / f"{epoch}.json"
            try:
                data = _read_epoch_snapshot_file(snap_path)
            except (OSError, ValueError, TypeError):
                row["snapshot_state"] = "unavailable"
            else:
                if data.get("final"):
                    row["snapshot_state"] = "final"
                else:
                    row["live"] = True
                    row["snapshot_state"] = "loaded"
                    epochs[epoch] = data
                    for stream in data.get("streams") or []:
                        if isinstance(stream, dict):
                            streams.append({
                                **stream,
                                "worker_recorded_state": recorded_state,
                                "worker_liveness": liveness,
                            })
        workers.append(row)
    return {
        "status": "current",
        "invocation_id": record.get("invocation_id"),
        "workers": workers,
        "epochs": epochs,
        "streams": streams,
    }


DEFAULT_OC_CONFIG_PATH = Path(__file__).resolve().parent.parent / "scripts" / ".oc_config.json"
STREAM_EPOCHS_KEEP_CLOSED_KEY = "stream_epochs_keep_closed"
STREAM_NATIVE_KEEP_CLOSED_KEY = "stream_native_keep_closed"


def default_state_dir() -> Path:
    """Canonical live state directory holding supervisor.json and stream-epochs/."""
    return Path.home() / ".local" / "state" / "opencode-payload-proxy"


def default_native_root() -> Path:
    """Canonical live directory holding stream-native/<nativeEpoch>/ folders."""
    return Path.home() / ".local" / "state" / "opencode-companion" / "stream-native"


class RetentionConfigError(ValueError):
    """Fail-closed configuration refusal for §3.9.7 stream disk retention (zero code defaults, zero env overrides)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def read_keep_closed_config(key: str, *, config_path: str | Path | None = None) -> int:
    """Read one non-negative integer keep-closed count from scripts/.oc_config.json (fail-closed, zero default/env)."""
    path = DEFAULT_OC_CONFIG_PATH if config_path is None else Path(config_path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RetentionConfigError(
            "config_file_missing",
            f"stream retention config file {path} does not exist; no code default is permitted",
        ) from None
    except (OSError, ValueError) as exc:
        raise RetentionConfigError(
            "config_file_unreadable",
            f"stream retention config file {path} could not be read: {exc}",
        ) from None
    if not isinstance(raw, dict):
        raise RetentionConfigError(
            "config_file_invalid",
            f"stream retention config file {path} must hold a JSON object",
        )
    if key not in raw:
        raise RetentionConfigError("config_key_missing", f"config key {key!r} is missing from {path}")
    val = raw[key]
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise RetentionConfigError(
            "config_key_invalid",
            f"config key {key!r} in {path} must be a non-negative integer, got {val!r}",
        )
    return val


def _resolve_keep_closed(key: str, keep_closed: int | None, config_path: str | Path | None) -> int:
    if keep_closed is None:
        return read_keep_closed_config(key, config_path=config_path)
    if isinstance(keep_closed, bool) or not isinstance(keep_closed, int) or keep_closed < 0:
        raise RetentionConfigError(
            "config_key_invalid",
            f"keep_closed for {key!r} must be a non-negative integer, got {keep_closed!r}",
        )
    return keep_closed


def _normalize_created_at(value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _extract_i9_witness(obj) -> tuple[int, int, str] | None:
    if not isinstance(obj, dict):
        return None
    pid = obj.get("pid")
    pid_start = obj.get("pid_start")
    boot_id = obj.get("boot_id")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if isinstance(pid_start, bool) or not isinstance(pid_start, int) or pid_start < 0:
        return None
    if not isinstance(boot_id, str) or not boot_id.strip():
        return None
    return pid, pid_start, boot_id.strip()


def _referenced_native_epochs(live_view: dict) -> set[str]:
    referenced: set[str] = set()
    for stream in live_view.get("streams") or []:
        if isinstance(stream, dict):
            ne = stream.get("native_epoch")
            if isinstance(ne, str) and ne:
                referenced.add(ne)
    for data in (live_view.get("epochs") or {}).values():
        if not isinstance(data, dict):
            continue
        for section in ("streams", "resolutions"):
            for item in data.get(section) or []:
                if isinstance(item, dict):
                    ne = item.get("native_epoch")
                    if isinstance(ne, str) and ne:
                        referenced.add(ne)
        ck = data.get("native_checkpoint")
        if not isinstance(ck, dict):
            continue
        for item in ck.get("files") or []:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]:
                parts = Path(item["path"]).parts
                if parts:
                    referenced.add(parts[0])
        for section in ("events", "needs", "recovering", "wire_witnesses", "step_displays"):
            for item in ck.get(section) or []:
                if isinstance(item, dict):
                    ne = item.get("native_epoch")
                    if isinstance(ne, str) and ne:
                        referenced.add(ne)
        for gen in ck.get("generations") or []:
            if isinstance(gen, (list, tuple)) and gen and isinstance(gen[0], str) and gen[0]:
                referenced.add(gen[0])
    return referenced


# @beacon[
#   id=opc-stream@prune_closed_epochs,
#   slice_labels=opc-basic,opc-proxy-plugins,opc-stores,
#   kind=ast,
#   comment=Design §3.9.7 first-class retention over stream-epochs/: reads fail-closed stream_epochs_keep_closed from scripts/.oc_config.json, holds on record_not_current, protects active supervisor workers and non-gone I-9 witnesses, orders closed epochs strictly by recorded created_at, keeps newest N, and unlinks older snapshots.,
# ]
def prune_closed_epochs(
    state_dir,
    *,
    config_path: str | Path | None = None,
    keep_closed: int | None = None,
    current_invocation_id=None,
    invocation_reader=None,
    process_reader=read_process,
) -> dict:
    """Prune closed stream-epochs/<epoch>.json snapshots strictly via supervisor record, I-9, and recorded created_at."""
    keep = _resolve_keep_closed(STREAM_EPOCHS_KEEP_CLOSED_KEY, keep_closed, config_path)
    root = Path(state_dir)
    status, record = _read_current_supervisor_record(
        root,
        current_invocation_id=current_invocation_id,
        invocation_reader=invocation_reader,
    )
    if status != "current" or record is None:
        return {
            "status": "held_record_not_current",
            "keep_closed": keep,
            "kept_live": [],
            "kept_closed": [],
            "deleted": [],
            "held_invalid": [],
            "errors": [],
        }

    active_epochs = {
        w["epoch"]
        for w in (record.get("workers") or [])
        if isinstance(w, dict) and isinstance(w.get("epoch"), str) and w["epoch"]
    }
    epoch_dir = root / "stream-epochs"
    kept_live: list[str] = []
    held_invalid: list[str] = []
    closed_candidates: list[tuple[str, str, Path]] = []
    if epoch_dir.is_dir():
        for path in sorted(epoch_dir.iterdir(), key=lambda p: p.name):
            if not path.is_file() or path.name.startswith(".") or path.suffix != ".json":
                continue
            epoch_name = path.stem
            if epoch_name in active_epochs:
                kept_live.append(epoch_name)
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                held_invalid.append(epoch_name)
                continue
            if not isinstance(data, dict):
                held_invalid.append(epoch_name)
                continue
            created_iso = _normalize_created_at(data.get("created_at"))
            writer = data.get("writer") if isinstance(data.get("writer"), dict) else {}
            witness = _extract_i9_witness(writer.get("witness")) or _extract_i9_witness(writer)
            if created_iso is None or witness is None:
                held_invalid.append(epoch_name)
                continue
            liveness = process_reader(*witness)
            if liveness != "gone":
                kept_live.append(epoch_name)
                continue
            closed_candidates.append((created_iso, epoch_name, path))

    closed_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept_closed = [epoch_name for _, epoch_name, _ in closed_candidates[:keep]]
    deleted: list[str] = []
    errors: list[dict] = []
    for _, epoch_name, path in closed_candidates[keep:]:
        try:
            path.unlink()
            deleted.append(epoch_name)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append({"epoch": epoch_name, "error": f"{type(exc).__name__}: {exc}"})
            print(f"[stream-retention] failed to unlink epoch {epoch_name}: {exc}", file=sys.stderr, flush=True)
    return {
        "status": "ok" if not errors else "unlink_error",
        "keep_closed": keep,
        "kept_live": sorted(kept_live),
        "kept_closed": kept_closed,
        "deleted": deleted,
        "held_invalid": sorted(held_invalid),
        "errors": errors,
    }


# @beacon[
#   id=opc-stream@prune_closed_native_epochs,
#   slice_labels=opc-basic,opc-proxy-plugins,opc-stores,
#   kind=ast,
#   comment=Design §3.9.7 first-class retention over stream-native/: reads fail-closed stream_native_keep_closed from scripts/.oc_config.json, requires valid owner.json I-9 witness + created_at (holding missing/invalid owner folders untouched with held_missing_owner + native_owner_missing status/stderr alert and zero Mail), protects live-referenced or non-gone folders, holds when live worker state is uncertain, and removes older closed folders by created_at.,
# ]
def prune_closed_native_epochs(
    state_dir,
    native_root,
    *,
    config_path: str | Path | None = None,
    keep_closed: int | None = None,
    current_invocation_id=None,
    invocation_reader=None,
    process_reader=read_process,
    observation_store: ObservationStore | None = None,
) -> dict:
    """Prune closed stream-native/<nativeEpoch>/ folders strictly via owner.json I-9 witness and live worker refs."""
    keep = _resolve_keep_closed(STREAM_NATIVE_KEEP_CLOSED_KEY, keep_closed, config_path)
    live_view = read_live_epochs(
        state_dir,
        current_invocation_id=current_invocation_id,
        invocation_reader=invocation_reader,
        process_reader=process_reader,
    )
    root = Path(native_root)
    held_missing_owner: list[str] = []
    valid_folders: list[tuple[str, Path, tuple[int, int, str], str]] = []
    if root.is_dir():
        for folder in sorted(root.iterdir(), key=lambda p: p.name):
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            owner_path = folder / "owner.json"
            try:
                owner_data = json.loads(owner_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                held_missing_owner.append(folder.name)
                print(
                    f"[stream-retention] native_owner_missing: holding stream-native/{folder.name} (missing/unreadable owner.json)",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if not isinstance(owner_data, dict):
                held_missing_owner.append(folder.name)
                print(
                    f"[stream-retention] native_owner_missing: holding stream-native/{folder.name} (owner.json not object)",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            witness = _extract_i9_witness(owner_data)
            created_iso = _normalize_created_at(owner_data.get("created_at"))
            if owner_data.get("schema") != 1 or owner_data.get("native_epoch") != folder.name or witness is None or created_iso is None:
                held_missing_owner.append(folder.name)
                print(
                    f"[stream-retention] native_owner_missing: holding stream-native/{folder.name} (invalid owner.json witness/metadata)",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            valid_folders.append((folder.name, folder, witness, created_iso))

    held_sorted = sorted(held_missing_owner)
    coverage = ["native_owner_missing"] if held_sorted else []
    if observation_store is not None:
        observation_store.set_held_missing_owner(held_sorted)

    live_uncertain = live_view.get("status") != "current" or any(
        w.get("liveness") == "not known"
        or (w.get("liveness") == "alive" and w.get("snapshot_state") == "unavailable")
        for w in (live_view.get("workers") or [])
    )
    if live_uncertain:
        return {
            "status": "held_live_state_uncertain",
            "keep_closed": keep,
            "kept_referenced": [],
            "kept_live": [],
            "kept_closed": [],
            "deleted": [],
            "held_missing_owner": held_sorted,
            "coverage": coverage,
            "errors": [],
        }

    referenced = _referenced_native_epochs(live_view)
    kept_referenced: list[str] = []
    kept_live: list[str] = []
    closed_candidates: list[tuple[str, str, Path]] = []
    for native_epoch, folder, witness, created_iso in valid_folders:
        if native_epoch in referenced:
            kept_referenced.append(native_epoch)
            continue
        if process_reader(*witness) != "gone":
            kept_live.append(native_epoch)
            continue
        closed_candidates.append((created_iso, native_epoch, folder))

    closed_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept_closed = [native_epoch for _, native_epoch, _ in closed_candidates[:keep]]
    deleted: list[str] = []
    errors: list[dict] = []
    for _, native_epoch, folder in closed_candidates[keep:]:
        try:
            shutil.rmtree(folder)
            deleted.append(native_epoch)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append({"native_epoch": native_epoch, "error": f"{type(exc).__name__}: {exc}"})
            print(f"[stream-retention] failed to remove stream-native/{native_epoch}: {exc}", file=sys.stderr, flush=True)
    return {
        "status": "ok" if not errors else "rmtree_error",
        "keep_closed": keep,
        "kept_referenced": sorted(kept_referenced),
        "kept_live": sorted(kept_live),
        "kept_closed": kept_closed,
        "deleted": deleted,
        "held_missing_owner": held_sorted,
        "coverage": coverage,
        "errors": errors,
    }


def snapshot_cursor(data, root, path):
    checkpoint = data.get("native_checkpoint", {})
    if checkpoint.get("version") != 3 or checkpoint.get("root") != str(root):
        return None
    relative = str(path.relative_to(root))
    return next((item for item in checkpoint.get("files", []) if item.get("path") == relative), None)


def need_key(need):
    if (isinstance(need, dict) and scalar_id(need.get("exchange_id")) and type(need.get("proxy_attempt")) is int and
            need["proxy_attempt"] > 0 and scalar_id(need.get("session_id")) and
            (need.get("native_epoch") is None or scalar_id(need.get("native_epoch")))):
        return need["exchange_id"], need["proxy_attempt"]
    return None


def step_display_end_key(item):
    """Decode the exact exchange/attempt key of a passive display closure."""
    if (isinstance(item, dict) and scalar_id(item.get("exchange_id")) and
            type(item.get("proxy_attempt")) is int and item["proxy_attempt"] > 0):
        return item["exchange_id"], item["proxy_attempt"]
    return None


def wire_identity_witness(row, semantic, previous=None):
    """Content-free competition dependency, never a retained/re-owned display row."""
    key = need_key(row)
    if not key or not scalar_id(row.get("native_epoch")) or not scalar_id(row.get("route")):
        return None
    witness = {"exchange_id": key[0], "proxy_attempt": key[1], "native_epoch": row["native_epoch"],
               "session_id": row["session_id"], "route": row["route"]}
    previous = previous if previous and all(previous.get(k) == v for k, v in witness.items()) else {}
    for field in ("provider_call_ids", "item_ids", "response_ids"):
        values = semantic.get(field, [])
        witness[field] = sorted(set(previous.get(field, [])) | ({v for v in values if scalar_id(v)} if isinstance(values, list) else set()))
    return witness if any(witness[field] for field in ("provider_call_ids", "item_ids", "response_ids")) else None


def checkpoint_files(checkpoint, root):
    """Decode file geometry ((st_dev, st_ino) + offset) and incremental byte witnesses."""
    if (not checkpoint or checkpoint.get("version") not in (1, 2, 3) or checkpoint.get("root") != str(root) or
            checkpoint["version"] == 1 and set(checkpoint.get("coverage", [])) & {"native_file_gap", "native_file_invalid"}):
        return None
    files = {}
    for item in checkpoint["files"]:
        relative = Path(item["path"])
        if relative.is_absolute() or len(relative.parts) != 2 or ".." in relative.parts:
            raise ValueError("native_cursor_path")
        if (not all(isinstance(item[k], int) and item[k] >= 0 for k in ("offset", "seq")) or
                len(item["identity"]) != 2 or not all(isinstance(v, int) for v in item["identity"])):
            raise ValueError("native_cursor")
        files[root / relative] = {**{k: item[k] for k in ("offset", "seq")},
            "identity": tuple(item["identity"]), "coverage": [code for code in item.get("coverage", [])
                if code in ("native_file_gap", "native_file_invalid")]}
        cursor = files[root / relative]
        if "prefix_digest" in item:
            proof = native_prefix_proof(item)
            if proof is None:
                raise ValueError("native_prefix_witness")
            cursor["prefix_digest"] = proof["prefix_digest"]
        if "prefix_rebuild" in item:
            rebuild = item["prefix_rebuild"]
            if not isinstance(rebuild, dict) or not all(type(rebuild.get(k)) is int and rebuild[k] >= 0 for k in ("offset", "seq")):
                raise ValueError("native_prefix_rebuild")
            cursor["prefix_rebuild"] = {k: rebuild[k] for k in ("offset", "seq")}
    return files


def native_prefix_proof(value):
    """Decode only content-free prefix geometry and its chained SHA-256 digest."""
    if (not isinstance(value, dict) or not all(type(value.get(k)) is int and value[k] >= 0 for k in ("offset", "seq")) or
            not isinstance(value.get("identity"), (list, tuple)) or len(value["identity"]) != 2 or
            not all(type(v) is int for v in value["identity"]) or
            not isinstance(value.get("prefix_digest"), str) or len(value["prefix_digest"]) != 64 or
            any(c not in "0123456789abcdef" for c in value["prefix_digest"])):
        return None
    return {**{k: value[k] for k in ("offset", "seq", "prefix_digest")}, "identity": list(value["identity"])}


def resolution_key(proof):
    if (isinstance(proof, dict) and scalar_id(proof.get("exchange_id")) and type(proof.get("proxy_attempt")) is int and
            proof["proxy_attempt"] > 0 and scalar_id(proof.get("event_id")) and scalar_id(proof.get("native_epoch")) and
            proof.get("resolved_by") in ("native_execution_end", "native_provider_return")):
        return proof["exchange_id"], proof["proxy_attempt"]
    return None


def resolution_applies(proof, row):
    if resolution_key(proof) != (row.get("exchange_id"), row.get("proxy_attempt")) or proof.get("session_id") != row.get("session_id"):
        return False
    if proof.get("resolved_by") == "native_execution_end":
        return proof.get("type") in EXECUTION_ENDS and number(proof.get("created")) is not None and proof["created"] > row["started_at_ms"]
    step, attempt = native_step_identity(row.get("native_step")), native_attempt_identity(row.get("native_attempt"))
    return (proof.get("type") in ("session.step.streamed", "session.step.ended", "session.step.failed") and
            len(step) == 3 and len(attempt) == 2 and native_step_identity(proof.get("native_step")) == step and
            native_attempt_identity(proof.get("native_attempt")) == attempt)


def resolution_acknowledged(proof, snapshots):
    """Only the exact original authority can acknowledge a live-discovered proof."""
    key = resolution_key(proof)
    return bool(key and any(key[0].startswith(str(data.get("proxy_epoch")) + ":") and
                            proof in data.get("acknowledgements", []) for data in snapshots))


def native_step_identity(value):
    if not isinstance(value, dict):
        return {}
    return {name: value[name] for name in ("native_epoch", "session_id", "assistant_message_id") if scalar_id(value.get(name))}


def native_attempt_identity(value):
    if not isinstance(value, dict):
        return {}
    return {**({"start_event_id": value["start_event_id"]} if scalar_id(value.get("start_event_id")) else {}),
            **({"start_seq": value["start_seq"]} if number(value.get("start_seq")) is not None else {})}


def atomic_snapshot_write(path, temp, text):
    try:
        with temp.open("w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
