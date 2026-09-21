#!/usr/bin/env python3
"""openrouter_tee_proxy.py — a localhost reverse proxy that TEES OpenRouter traffic to disk.

Purpose (Manager-Session-027, Kimi argument-loss investigation): capture the RAW provider
request body and the RAW SSE response bytes exactly as OpenCode sends/receives them, so the
four boundaries can be compared — raw provider bytes → adapter-parsed tool call → outbound MCP
body → stored input. OpenCode's session API only ever shows the parsed side.

Wiring: in opencode.json set  provider.openrouter.options.baseURL = "http://127.0.0.1:4097/api/v1"
(OpenCode's own timeout/SSE wrapper still sits in front; this proxy is transparent to it).

Guarantees:
  * Binds 127.0.0.1 only. Forwards to https://openrouter.ai (or --upstream).
  * Streams: upstream bytes are relayed to the client as they arrive (chunked), and appended
    to the capture file with a flush per chunk — SSE latency is not buffered away.
  * Never writes the Authorization header value anywhere. Request headers are logged redacted.
  * Forces Accept-Encoding: identity upstream so the capture is plaintext, not gzip/br.
  * Observation only: it never rewrites a request body or a response byte.

Files, per request, under --log-dir:
  NNNN_<utc>_request.json      exact request body bytes
  NNNN_<utc>_response.bin      exact response body bytes (SSE text for streaming calls)
  index.jsonl                  one line per request: paths, status, redacted headers, summary

Stdlib only. Python 3.10+.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "transfer-encoding", "upgrade", "host", "accept-encoding", "content-length",
}
REDACT = {"authorization", "x-api-key", "cookie", "set-cookie", "proxy-authorization"}
CHUNK = 4096

_lock = threading.Lock()
_counter = 0


def _next_id() -> int:
    global _counter
    with _lock:
        _counter += 1
        return _counter


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


def _redact(headers) -> dict:
    out = {}
    for k, v in headers.items():
        out[k] = "<redacted>" if k.lower() in REDACT else v
    return out


def _summarize_request(body: bytes) -> dict:
    """Best-effort JSON summary for the index line. Never raises."""
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return {"json": False, "bytes": len(body)}
    if not isinstance(data, dict):
        return {"json": True, "bytes": len(body), "type": type(data).__name__}
    tools = data.get("tools") or []
    wf = []
    for t in tools:
        fn = (t or {}).get("function") or {}
        name = fn.get("name", "")
        if name.startswith("workflowy_"):
            params = ((fn.get("parameters") or {}).get("properties") or {}).get("params")
            wf.append({"name": name, "required": (fn.get("parameters") or {}).get("required"),
                       "params_schema": params})
    return {
        "json": True,
        "bytes": len(body),
        "model": data.get("model"),
        "stream": data.get("stream"),
        "max_tokens": data.get("max_tokens"),
        "provider": data.get("provider"),
        "reasoning": data.get("reasoning"),
        "message_count": len(data.get("messages") or []),
        "tool_count": len(tools),
        "tool_choice": data.get("tool_choice"),
        "workflowy_tools": wf,
    }


class Tee(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream: str = "https://openrouter.ai"
    log_dir: str = "."
    verbose: bool = False

    def log_message(self, fmt, *args):  # quiet default logging; we write our own index
        if self.verbose:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _relay(self):
        rid = _next_id()
        stamp = _utc()
        base = os.path.join(self.log_dir, f"{rid:04d}_{stamp}")
        started = time.time()

        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with open(base + "_request.json", "wb") as f:
            f.write(body)

        up = urlsplit(self.upstream)
        ctx = ssl.create_default_context()
        conn_cls = http.client.HTTPSConnection if up.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(up.hostname, up.port, timeout=600, context=ctx) if up.scheme == "https" \
            else conn_cls(up.hostname, up.port, timeout=600)

        fwd_headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        fwd_headers["Host"] = up.hostname
        fwd_headers["Accept-Encoding"] = "identity"
        if body:
            fwd_headers["Content-Length"] = str(len(body))

        entry = {
            "id": rid, "utc": stamp, "method": self.command, "path": self.path,
            "request_file": base + "_request.json", "response_file": base + "_response.bin",
            "request_headers": _redact(self.headers), "request_summary": _summarize_request(body),
        }

        try:
            conn.request(self.command, self.path, body=body if body else None, headers=fwd_headers)
            resp = conn.getresponse()
        except Exception as e:  # upstream unreachable: tell the client honestly
            entry.update({"status": 502, "error": f"upstream: {e!r}"})
            self._index(entry)
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            msg = json.dumps({"error": {"message": f"tee-proxy upstream failure: {e}"}}).encode()
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return

        entry["status"] = resp.status
        entry["response_headers"] = _redact(dict(resp.getheaders()))

        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            kl = k.lower()
            if kl in HOP_BY_HOP or kl == "content-encoding":
                continue
            self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        total = 0
        chunks = 0
        first_byte_at = None
        client_gone = False
        with open(base + "_response.bin", "wb") as cap:
            while True:
                data = resp.read(CHUNK)
                if not data:
                    break
                if first_byte_at is None:
                    first_byte_at = time.time()
                cap.write(data)
                cap.flush()
                total += len(data)
                chunks += 1
                if not client_gone:
                    try:
                        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        client_gone = True  # keep capturing what upstream sends
        if not client_gone:
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                client_gone = True
        conn.close()

        entry.update({
            "response_bytes": total, "response_chunks": chunks,
            "seconds_to_first_byte": None if first_byte_at is None else round(first_byte_at - started, 3),
            "seconds_total": round(time.time() - started, 3),
            "client_disconnected_early": client_gone,
        })
        self._index(entry)

    def _index(self, entry: dict):
        line = json.dumps(entry, ensure_ascii=False)
        with _lock:
            with open(os.path.join(self.log_dir, "index.jsonl"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        sys.stderr.write(f"[tee] #{entry['id']} {entry['method']} {entry['path']} -> {entry.get('status')}"
                         f" {entry.get('response_bytes', 0)}B\n")
        sys.stderr.flush()

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _relay


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=4097)
    ap.add_argument("--upstream", default="https://openrouter.ai")
    ap.add_argument("--log-dir", required=True)
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()

    os.makedirs(a.log_dir, exist_ok=True)
    Tee.upstream = a.upstream.rstrip("/")
    Tee.log_dir = a.log_dir
    Tee.verbose = a.verbose

    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Tee)
    srv.daemon_threads = True
    sys.stderr.write(f"[tee] listening on http://127.0.0.1:{a.port} -> {Tee.upstream} ; captures in {a.log_dir}\n")
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
