"""Opt-in, bounded function-argument evidence on the existing off-path parser.

No response reader, body wrapper, thread or completion owner. The observation
worker alone calls this writer. See docs/raw-argument-capture.md.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


# @beacon[
#   id=opc-proxy@RawArgumentRecorder,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Opt-in buffered raw function-argument evidence and explicitly selected bounded request witnesses; the existing off-path observer alone writes without changing model bytes or completion.,
# ]
class RawArgumentRecorder:
    """Retain exact UTF-8 SSE data payloads, not reserialized provider objects.

    JSON escaping in the outer envelope is reversible: encode raw_event as UTF-8
    to recover the original event data bytes (SSE framing is not retained).
    Disabled capture performs no filesystem operations. Failures qualify evidence
    through the existing observation health, never affect delivery, and print nothing.
    Buffer writes across token events; only completed-call/end evidence flushes.
    Optional request witnesses preserve exact production inputs for unexecuted
    replays when reconstructed requests do not reproduce the response.
    """

    def __init__(self, config, state_dir, clock, on_error):
        self.config = config if isinstance(config, dict) else {}
        self.enabled = self.config.get("enabled") is True
        self.sessions = self.config.get("sessions", [])
        self.clock = clock
        self.on_error = on_error
        self.path = Path(self.config.get("directory") or Path(state_dir) / "raw-arguments") / "events.jsonl"
        self.max_bytes = self.config.get("max_bytes", 16 * 1024 * 1024)
        self.output = None
        self.size = 0
        self.request_count = 0
        if not isinstance(self.max_bytes, int) or isinstance(self.max_bytes, bool) or self.max_bytes <= 0:
            self.enabled = False
            self.on_error("raw_argument_capture_invalid_config")

    def selected(self, cell):
        model = (cell.get("model") or "").split("/")[-1]
        return (self.enabled and cell.get("route") == "openai" and
                cell.get("path", "").startswith("/openai/v1/responses") and model.startswith("gpt-") and
                isinstance(self.sessions, list) and ("*" in self.sessions or cell.get("session_id") in self.sessions))

    def _write(self, cell, **fields):
        try:
            row = {"schema": 1, "source": "provider-event-data-utf8", "observed_at_ms": self.clock(),
                   **{k: cell.get(k) for k in ("session_id", "exchange_id", "proxy_attempt", "call_id",
                      "started_at_ms", "model", "agent", "proxy_epoch", "proxy_hash")}, **fields}
            line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if len(line) > self.max_bytes:
                self.on_error("raw_argument_capture_record_too_large")
                return
            if self.output is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                for path in (self.path, self.path.with_suffix(".jsonl.1")):
                    if path.exists() and path.stat().st_size > self.max_bytes:
                        path.unlink()  # A deliberately smaller setting also bounds older captures.
                self.size = self.path.stat().st_size if self.path.exists() else 0
                self.output = self.path.open("ab", buffering=65536)
            if self.size + len(line) > self.max_bytes:
                self.close()
                self.path.replace(self.path.with_suffix(".jsonl.1"))
                self.output = self.path.open("ab", buffering=65536)
                self.size = 0
            self.output.write(line)
            self.size += len(line)
            if fields.get("event_type", "").endswith(".done"):
                self.output.flush()
        except (OSError, TypeError, ValueError):
            self.on_error("raw_argument_capture_writer_error")

    def close(self):
        if self.output is not None:
            output, self.output = self.output, None
            try:
                output.close()
            except OSError:
                self.on_error("raw_argument_capture_writer_error")

    def request(self, base, body):
        """Optional finite request sample, on the worker, never on the relay.

        No headers are retained. A slot is at most max_bytes including its JSON
        envelope; max_records is explicit, zero by default. Slots are replaced on
        a later enabled boot, rather than growing by epoch or timestamp.
        """
        config = self.config.get("requests")
        if not self.selected(base) or not isinstance(config, dict):
            return
        limit = config.get("max_records", 0)
        agents = config.get("agents", [])
        sessions = config.get("sessions", [])
        if (not isinstance(limit, int) or isinstance(limit, bool) or self.request_count >= limit or
                not isinstance(agents, list) or not isinstance(sessions, list) or
                (agents and base.get("agent") not in agents) or
                ("*" not in sessions and base.get("session_id") not in sessions)):
            return
        self.request_count += 1
        try:
            row = {"schema": 1, "source": "original-request-entity-utf8", "observed_at_ms": self.clock(),
                   "identity": base, "raw_request": body.decode("utf-8"), "request_bytes": len(body),
                   "request_sha256": hashlib.sha256(body).hexdigest()}
            encoded = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if len(encoded) > self.max_bytes:
                self.on_error("raw_argument_capture_request_too_large")
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            (self.path.parent / f"request-{self.request_count:04d}.json").write_bytes(encoded)
        except (OSError, UnicodeDecodeError, TypeError, ValueError):
            self.on_error("raw_argument_capture_request_writer_error")

    def sink(self, cell):
        """One parser-local identity map; never coalesce or trim argument deltas."""
        response_id = None
        calls = {}

        def record(data, raw):
            nonlocal response_id
            response = data.get("response")
            if isinstance(response, dict) and isinstance(response.get("id"), str):
                response_id = response["id"]
            typ = data.get("type")
            item = data.get("item")
            if typ in ("response.output_item.added", "response.output_item.done"):
                if not isinstance(item, dict) or item.get("type") != "function_call":
                    return
                iid, cid = item.get("id"), item.get("call_id")
                if isinstance(iid, str) and isinstance(cid, str):
                    calls[iid] = cid
            elif typ in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
                iid = data.get("item_id")
                cid = data.get("call_id") or calls.get(iid)
            else:
                return
            encoded = raw.encode("utf-8")
            self._write(cell, event_type=typ, response_id=response_id, item_id=iid, provider_call_id=cid,
                        output_index=data.get("output_index"), sequence_number=data.get("sequence_number"),
                        raw_event=raw, raw_event_bytes=len(encoded), raw_event_sha256=hashlib.sha256(encoded).hexdigest())

        return record if self.selected(cell) else None

    def finish(self, cell, semantic, native_step):
        if self.selected(cell):
            self._write(cell, event_type="capture.end", semantic=semantic, native_step=native_step,
                        relay_phase=cell.get("relay_phase"), delivery=cell.get("delivery"))
            self.close()
