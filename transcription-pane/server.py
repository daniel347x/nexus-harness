#!/usr/bin/env python3
"""Transcription pane server: serves the pane, relays which session CodeNomad has open, and proxies OpenCode.

Runs in WSL on 127.0.0.1:9911; Windows reaches it through WSL's localhost forwarding, like CodeNomad (9899).
Open http://127.0.0.1:9911 in a Chrome split view beside CodeNomad.

  GET  /                          the pane (static/)
  ANY  /oc/<path>                 proxied to the OpenCode service with its Basic auth added (the password never
                                  reaches the page); e.g. /oc/api/session, /oc/api/session/<sid>/prompt
  POST /api/active-session        from the CodeNomad watcher extension: {"sessionId", "title"} as a text/plain body
                                  (a "simple" request, so no CORS preflight)
  GET  /api/active-session        the latest report: {"sessionId", "title", "ts", "age_s"}
"""
from __future__ import annotations

import json
import mimetypes
import pathlib
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE.parent / "scripts"))
from oc_client import OPENCODE_BASE, auth_header  # noqa: E402  (the one OpenCode client: base URL + password)

HOST, PORT = "127.0.0.1", 9911
_active: dict = {"sessionId": None, "title": None, "ts": 0.0}
_lock = threading.Lock()


# @beacon[
#   id=opc-pane@Handler,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The pane server: static files, the /oc proxy to OpenCode (adds Basic auth so the password never reaches the page), and the /api/active-session relay from the CodeNomad watcher.,
# ]
class Handler(BaseHTTPRequestHandler):
    server_version = "transcription-pane/0.1"

    def log_message(self, fmt, *args):  # quiet: only errors reach the log
        pass

    # ---- helpers
    def _send(self, code: int, body: bytes, ctype: str = "application/json", cors: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj, cors: bool = False):
        self._send(code, json.dumps(obj).encode("utf-8"), cors=cors)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    # ---- OpenCode proxy
    def _proxy(self):
        path = self.path[len("/oc"):] or "/"
        data = self._body() if self.command in ("POST", "PUT", "PATCH") else None
        headers = {"Authorization": auth_header(), "Accept": self.headers.get("Accept") or "application/json"}
        if data is not None:
            headers["Content-Type"] = self.headers.get("Content-Type") or "application/json"
        req = urllib.request.Request(OPENCODE_BASE + path, data=data, method=self.command, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                self._send(resp.status, resp.read(), resp.headers.get("Content-Type") or "application/json")
        except urllib.error.HTTPError as e:
            self._send(e.code, e.read(), e.headers.get("Content-Type") or "application/json")
        except Exception as e:  # noqa: BLE001
            self._json(502, {"error": f"OpenCode unreachable: {e}"})

    # ---- routes
    def _route(self):
        if self.path.startswith("/oc/"):
            return self._proxy()
        if self.path.startswith("/api/active-session"):
            if self.command == "POST":
                try:
                    d = json.loads(self._body() or b"{}")
                except json.JSONDecodeError:
                    return self._json(400, {"error": "bad json"}, cors=True)
                sid = d.get("sessionId")
                with _lock:
                    if sid:
                        _active.update(sessionId=sid, title=d.get("title"), ts=time.time())
                return self._json(200, {"ok": True}, cors=True)
            with _lock:
                out = dict(_active)
            out["age_s"] = round(time.time() - out["ts"], 1) if out["ts"] else None
            return self._json(200, out, cors=True)
        if self.command != "GET":
            return self._json(405, {"error": "method not allowed"})
        rel = self.path.split("?", 1)[0].lstrip("/") or "index.html"
        f = (STATIC / rel).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self._json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _route


def main() -> int:
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"transcription pane on http://{HOST}:{PORT}  (OpenCode: {OPENCODE_BASE})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
