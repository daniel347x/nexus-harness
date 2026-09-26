#!/usr/bin/env python3
"""oc_payload_proxy.py — the PAYLOAD EXTENSION FOR OPENCODE: a local, transparent, rewriting proxy
between OpenCode and api.anthropic.com. Stdlib only (runs on WSL's python3). Docs: [ap:NN279Q] (this proxy) ·
[ap:MCC7MG] (the package manager it serves). ⚠️ When something misbehaves, check Dan's TypingMind Payload Extension
(docs + source) first — it has solved the same class of problems (key order, cache hygiene, headers, keep-alive).

Why it exists: OpenCode hardcodes parts of the request it sends to Anthropic that its plugin hooks cannot
change (first case: `cache_control: {type:"ephemeral"}` with no `ttl`, assigned AFTER conversion, so the
1-hour prompt-cache TTL the package system [ap:AOHAS5] needs could not be requested from a plugin —
verified 2026-09-25 05:17: a base expired between 5 and 12 minutes with the plugin installed). A proxy is
the one place that sees the FINAL bytes. It is also the instrument: every request's shape (blocks,
breakpoints, sizes, key order) is logged, so no more guessing at what OpenCode sends.

Wire-up: OpenCode's `provider.anthropic.options.baseURL` = http://127.0.0.1:4097 (config/opencode.json,
installed by the restart script). The SDK appends /v1/messages etc.; headers (x-api-key, anthropic-version,
anthropic-beta) pass through untouched; responses — including SSE streams — are relayed byte-for-byte.

FEATURES (each independently switchable; defaults in FEATURES below, overridden by proxy/features.json):
  cache_ttl           "5m" (default since Manager-Session-064) | "1h" | "off": every cache_control block in
                      /v1/messages bodies gets that explicit "ttl" (uniform, so Anthropic's mixed-TTL ordering rule never
                      applies; OUR setting, not OpenCode's). 5m writes cost 1.25× base input, 1h writes 2×; reads are the
                      same. "1h" served the talk-to-a-warm-seat idea (Manager-Session-054); Dan returned it to 5 minutes
                      once runs became sequenced seats (Manager-Session-064). "off" forwards OpenCode's blocks untouched.
                      Legacy key `cache_ttl_1h: true|false` is still honoured (= "1h" | "5m"). The package scripts read
                      the same file (oc_pack.proxy_cache_ttl) to set their warmth belief and keeper interval.
  log_summary         one JSON line per request in $XDG_STATE/opencode-payload-proxy/requests.jsonl:
                      time, path, model, stream, system/tools/messages counts, every breakpoint (where, ttl),
                      per-block char sizes of the LAST user message, status, latency. Rotates at 20 MB.
  dump_bodies         (off) also write each full request body to dumps/<ts>.json — for deep debugging only.

Never modifies a body it cannot parse; on any transform error the ORIGINAL bytes are forwarded. If the proxy
is down, Anthropic calls fail loudly in OpenCode (connection refused) — nothing silent.

Run:   python3 proxy/oc_payload_proxy.py [--port 4097] [--upstream https://api.anthropic.com]
       (normally via proxy/oc_payload_proxy.sh start|stop|status|log — detached, pid file, log file)
"""
from __future__ import annotations

import argparse, json, os, ssl, sys, threading, time
from http.client import HTTPSConnection, HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "opencode-payload-proxy"
LOG_PATH = STATE_DIR / "requests.jsonl"
DUMP_DIR = STATE_DIR / "dumps"
LOG_ROTATE_BYTES = 20 * 1024 * 1024

FEATURES = {"cache_ttl": "5m", "log_summary": True, "dump_bodies": False}
try:
    _loaded = json.loads((HERE / "features.json").read_text(encoding="utf-8"))
    if "cache_ttl_1h" in _loaded and "cache_ttl" not in _loaded:      # legacy switch
        _loaded["cache_ttl"] = "1h" if _loaded.pop("cache_ttl_1h") else "5m"
    FEATURES.update(_loaded)
except FileNotFoundError:
    pass
except Exception as e:  # noqa: BLE001
    print(f"[proxy] features.json unreadable ({e}); using defaults", file=sys.stderr)
if FEATURES.get("cache_ttl") not in ("5m", "1h", "off"):
    print(f"[proxy] cache_ttl {FEATURES.get('cache_ttl')!r} not one of 5m|1h|off; using 5m", file=sys.stderr)
    FEATURES["cache_ttl"] = "5m"

HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "host", "content-length"}

# ------------------------------------------------------------------------------------ transforms

# @beacon[
#   id=auto-beacon@_walk_cache_control-n2is,
#   role=_walk_cache_control,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def _walk_cache_control(obj, path: str, found: list[dict], rewrite) -> None:
    """Find every cache_control dict; when `rewrite` is a TTL string ("5m" | "1h") set it explicitly. Records (where,
    ttl) for the log."""
    if isinstance(obj, dict):
        cc = obj.get("cache_control")
        if isinstance(cc, dict) and cc.get("type") == "ephemeral":
            if rewrite:
                cc["ttl"] = rewrite
            found.append({"where": path, "ttl": cc.get("ttl", "5m")})
        for k, v in obj.items():
            if k != "cache_control":
                _walk_cache_control(v, f"{path}.{k}", found, rewrite)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk_cache_control(v, f"{path}[{i}]", found, rewrite)

# @beacon[
#   id=auto-beacon@transform_messages_body-zd5o,
#   role=transform_messages_body,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def transform_messages_body(body: bytes) -> tuple[bytes, dict]:
    """Returns (new_body, summary). Only for /v1/messages JSON. Never raises to the caller."""
    summary: dict = {}
    try:
        j = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return body, {"parse": "not-json"}
    if not isinstance(j, dict):
        return body, {"parse": "not-object"}
    rewrite = FEATURES.get("cache_ttl") if FEATURES.get("cache_ttl") in ("5m", "1h") else None
    breakpoints: list[dict] = []
    _walk_cache_control(j.get("system"), "system", breakpoints, rewrite)
    _walk_cache_control(j.get("tools"), "tools", breakpoints, rewrite)
    _walk_cache_control(j.get("messages"), "messages", breakpoints, rewrite)
    msgs = j.get("messages") or []
    last_user = next((m for m in reversed(msgs) if isinstance(m, dict) and m.get("role") == "user"), None)
    def block_sizes(m):
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(c, str):
            return [{"type": "text", "chars": len(c)}]
        out = []
        for b in c or []:
            if isinstance(b, dict):
                t = b.get("type"); s = b.get("text") if t == "text" else json.dumps(b.get("input") or b.get("content") or "", ensure_ascii=False)
                out.append({"type": t, "chars": len(s) if isinstance(s, str) else 0, "cc": "cache_control" in b})
        return out
    sysv = j.get("system")
    summary = {
        "model": j.get("model"), "stream": bool(j.get("stream")), "max_tokens": j.get("max_tokens"),
        "system_blocks": (len(sysv) if isinstance(sysv, list) else (1 if sysv else 0)),
        "system_chars": (sum(len(b.get("text", "")) for b in sysv if isinstance(b, dict)) if isinstance(sysv, list) else len(sysv or "")),
        "tools": len(j.get("tools") or []), "messages": len(msgs),
        "breakpoints": breakpoints, "ttl_rewritten": rewrite or False,
        "last_user_blocks": block_sizes(last_user) if last_user else [],
        "top_level_keys": list(j.keys()),
    }
    if rewrite and breakpoints:
        body = json.dumps(j, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return body, summary

# ------------------------------------------------------------------------------------ logging

_log_lock = threading.Lock()

def log_line(rec: dict) -> None:
    if not FEATURES.get("log_summary"):
        return
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with _log_lock:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_ROTATE_BYTES:
                LOG_PATH.replace(LOG_PATH.with_suffix(".jsonl.1"))
            with LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        print(f"[proxy] log failed: {e}", file=sys.stderr)

def dump_body(ts: str, body: bytes) -> None:
    if not FEATURES.get("dump_bodies"):
        return
    try:
        DUMP_DIR.mkdir(parents=True, exist_ok=True)
        (DUMP_DIR / f"{ts}.json").write_bytes(body)
    except Exception as e:  # noqa: BLE001
        print(f"[proxy] dump failed: {e}", file=sys.stderr)

# ------------------------------------------------------------------------------------ the relay

# @beacon[
#   id=auto-beacon@Relay-8h6p,
#   role=Relay,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
class Relay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream = urlsplit("https://api.anthropic.com")
    server_version = "oc-payload-proxy/1.0"

    def log_message(self, fmt, *args):  # quiet the default stderr access log; we keep our own
        pass

    def _forward(self):
        t0 = time.time(); ts = time.strftime("%Y%m%dT%H%M%S") + f"{int((t0 % 1) * 1000):03d}"
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        summary: dict = {}
        if self.command == "POST" and self.path.startswith("/v1/messages") and body:
            dump_body(ts, body)
            body, summary = transform_messages_body(body)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["Host"] = self.upstream.netloc
        if body:
            headers["Content-Length"] = str(len(body))
        conn_cls = HTTPSConnection if self.upstream.scheme == "https" else HTTPConnection
        conn = conn_cls(self.upstream.hostname, self.upstream.port, timeout=600,
                        **({"context": ssl.create_default_context()} if self.upstream.scheme == "https" else {}))
        status = None
        try:
            conn.request(self.command, self.path, body=body or None, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() in HOP_BY_HOP or k.lower() == "content-length":
                    continue
                self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = resp.read(4096)            # returns as data arrives → SSE streams flow through
                if not chunk:
                    break
                self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n"); self.wfile.flush()
        except Exception as e:  # noqa: BLE001
            summary["relay_error"] = repr(e)
            try:
                if status is None:
                    self.send_response(502, "proxy relay failed"); self.send_header("Content-Type", "text/plain")
                    msg = f"oc_payload_proxy: upstream relay failed: {e!r}".encode()
                    self.send_header("Content-Length", str(len(msg))); self.send_header("Connection", "close"); self.end_headers()
                    self.wfile.write(msg)
            except Exception:  # noqa: BLE001
                pass
        finally:
            conn.close()
            self.close_connection = True
        rec = {"ts": ts, "method": self.command, "path": self.path.split("?")[0], "status": status,
               "ms": int((time.time() - t0) * 1000), "req_bytes": len(body)}
        rec.update(summary)
        log_line(rec)

    do_POST = _forward
    do_GET = _forward
    do_DELETE = _forward
    do_PUT = _forward

# @beacon[
#   id=auto-beacon@main-8x8g,
#   role=main,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=int(os.environ.get("OC_PROXY_PORT", "4097")))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--upstream", default=os.environ.get("OC_PROXY_UPSTREAM", "https://api.anthropic.com"))
    a = ap.parse_args()
    Relay.upstream = urlsplit(a.upstream)
    srv = ThreadingHTTPServer((a.bind, a.port), Relay)
    srv.daemon_threads = True
    print(f"[proxy] oc_payload_proxy listening on http://{a.bind}:{a.port} → {a.upstream}  features={FEATURES}  log={LOG_PATH}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
