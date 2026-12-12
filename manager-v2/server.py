#!/usr/bin/env python3
"""Manager App v2 HTTP server (127.0.0.1:9912) — standalone or behind V1's /v2 reverse proxy."""
from __future__ import annotations

import argparse
import gzip
import json
import mimetypes
import os
import signal
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import db as v2db
import reader as v2reader
import tool_fetch
import updater as v2updater

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9912
GZIP_MIN_BYTES = 1024
ALLOWED_STATIC = frozenset(("index.html", "app.js", "markdown.js", "style.css"))


def detect_source_identity() -> dict[str, Any]:
    """Read running commit/root from .published-source.json (opc-runtime-code), else git HEAD."""
    manifest = HERE.parent / ".published-source.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            return {
                "commit": str(data.get("commit") or ""),
                "root": str(HERE.parent),
                "published": True,
                "repository": data.get("repository", "opencode-companion"),
            }
        except (OSError, ValueError):
            pass
    commit = ""
    try:
        out = subprocess.run(
            ["git", "-C", str(HERE.parent), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if out.returncode == 0:
            commit = out.stdout.strip()
    except OSError:
        pass
    return {"commit": commit, "root": str(HERE.parent), "published": False, "repository": "opencode-companion"}


def inspect_process_fds() -> dict[str, int]:
    """Count open FDs and verify 0 idle engine.sqlite3 FDs via /proc/self/fd."""
    fd_dir = Path("/proc/self/fd")
    total = 0
    engine_fds = 0
    v2_fds = 0
    opencode_fds = 0
    if not fd_dir.is_dir():
        return {"open_fds": 0, "engine_fds": 0, "v2_db_fds": 0, "opencode_db_fds": 0}
    try:
        for entry in os.scandir(fd_dir):
            total += 1
            try:
                target = os.readlink(entry.path)
            except OSError:
                continue
            if "engine.sqlite3" in target:
                engine_fds += 1
            elif "v2.sqlite3" in target:
                v2_fds += 1
            elif "opencode.db" in target:
                opencode_fds += 1
    except OSError:
        pass
    return {
        "open_fds": total,
        "engine_fds": engine_fds,
        "v2_db_fds": v2_fds,
        "opencode_db_fds": opencode_fds,
    }


# @beacon[
#   id=opc-v2@V2Handler,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=HTTP handler for Manager App v2 serving / and /v2/ static UI plus /api/v2/{health,programs,sessions/<id>,sessions/<id>/turns,sessions/<id>/tools/<call_id>} through the single V2Reader and on-demand tool_fetch.,
# ]
class V2Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet_logs", False):
            return
        sys.stderr.write(f"[v2] {self.command} {self.path} - {fmt % args}\n")

    def _send_bytes(self, status: int, body: bytes, content_type: str, *, cache_control: str = "no-store") -> None:
        ae = self.headers.get("Accept-Encoding") or ""
        gzipped = False
        if len(body) >= GZIP_MIN_BYTES and "gzip" in ae.lower():
            body = gzip.compress(body, compresslevel=5)
            gzipped = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def do_HEAD(self) -> None:
        self._dispatch()

    def do_GET(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)

        if path == "/v2":
            loc = "/v2/" + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/v2/health":
            return self._handle_health()
        if path == "/api/v2/programs":
            return self._handle_programs()
        if path.startswith("/api/v2/sessions/"):
            return self._handle_sessions(path[len("/api/v2/sessions/"):], query)

        # Static assets: support both /<asset> (standalone :9912) and /v2/<asset> (proxied :9911/v2/...).
        rel = path
        if rel.startswith("/v2/"):
            rel = rel[len("/v2/"):]
        else:
            rel = rel.lstrip("/")
        if rel == "":
            rel = "index.html"
        if rel in ALLOWED_STATIC:
            fpath = STATIC_DIR / rel
            if fpath.is_file():
                ctype, _ = mimetypes.guess_type(str(fpath))
                ctype = ctype or "application/octet-stream"
                if ctype.startswith(("text/", "application/javascript")):
                    ctype += "; charset=utf-8"
                self._send_bytes(200, fpath.read_bytes(), ctype, cache_control="no-cache")
                return

        self._json(404, {"ok": False, "error": "not found"})

    def _handle_health(self) -> None:
        srv = self.server
        reader: v2reader.V2Reader = srv.v2_reader
        updater: v2updater.V2Updater | None = srv.v2_updater
        counts = reader.db_counts()
        cstats = reader.cache_stats()
        fds = inspect_process_fds()
        self._json(
            200,
            {
                "ok": True,
                "pid": os.getpid(),
                "host": srv.server_address[0],
                "port": srv.server_address[1],
                "uptime_s": round(time.monotonic() - srv.started_mono, 2),
                "source": srv.source_info,
                "db_path": str(reader.db_path),
                **counts,
                **cstats,
                **fds,
                "updater": updater.metrics() if updater is not None else None,
            },
        )

    def _handle_programs(self) -> None:
        self._json(200, self.server.v2_reader.get_programs())

    def _handle_sessions(self, tail: str, query: dict[str, list[str]]) -> None:
        parts = [unquote(p) for p in tail.split("/") if p != ""]
        if not parts:
            self._json(400, {"ok": False, "error": "missing session id"})
            return
        raw_id = parts[0]
        reader: v2reader.V2Reader = self.server.v2_reader
        updater: v2updater.V2Updater | None = self.server.v2_updater
        on_demand = updater.request_ingest if updater is not None else None

        if len(parts) == 1:
            res = reader.get_session(raw_id, on_demand_ingest=on_demand)
            if res is None:
                self._json(404, {"ok": False, "error": f"session not found: {raw_id}"})
                return
            self._json(200, res)
            return

        if len(parts) == 2 and parts[1] == "turns":
            after_seq = _qint(query, "after_seq", -1)
            rev = _qint(query, "rev", 0)
            limit = _qint(query, "limit", 500)
            wait_s = _qfloat(query, "wait", 0.0)
            res = reader.get_turns(
                raw_id,
                after_seq=after_seq,
                rev=rev,
                limit=limit,
                wait_s=wait_s,
                on_demand_ingest=on_demand,
            )
            if res is None:
                self._json(404, {"ok": False, "error": f"session not found: {raw_id}"})
                return
            self._json(200, res)
            return

        if len(parts) == 3 and parts[1] == "tools":
            call_id = parts[2]
            found = reader.get_tool_ref(raw_id, call_id, on_demand_ingest=on_demand)
            if found is None:
                self._json(404, {"ok": False, "error": f"tool call not found: {call_id}"})
                return
            _meta, tool_entry = found
            detail = tool_fetch.fetch_tool_detail(
                tool_entry,
                opencode_db_path=getattr(self.server, "opencode_db_path", tool_fetch.DEFAULT_OPENCODE_DB),
            )
            self._json(200, {"ok": True, "tool": detail})
            return

        self._json(404, {"ok": False, "error": "unknown session route"})


def _qint(query: dict[str, list[str]], key: str, default: int) -> int:
    vals = query.get(key)
    if not vals:
        return default
    try:
        return int(vals[0])
    except ValueError:
        return default


def _qfloat(query: dict[str, list[str]], key: str, default: float) -> float:
    vals = query.get(key)
    if not vals:
        return default
    try:
        return float(vals[0])
    except ValueError:
        return default


# @beacon[
#   id=opc-v2@build_server,
#   slice_labels=opc-v2,opc-v2-reader,
#   kind=ast,
#   comment=Wires one V2Reader, one optional V2Updater, and one ThreadingHTTPServer bound strictly to host:port (default 127.0.0.1:9912).,
# ]
def build_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: Path | str = v2db.DEFAULT_DB_PATH,
    tick_seconds: float = 3.0,
    start_updater: bool = True,
    updater_kwargs: dict[str, Any] | None = None,
    history_db_path: Path | str | None = v2reader.DEFAULT_HISTORY_DB,
    quiet_logs: bool = False,
) -> ThreadingHTTPServer:
    # Ensure DB schema exists before V2Reader opens its mode=ro connection.
    init_conn = v2db.open_rw(db_path)
    init_conn.close()

    rdr = v2reader.V2Reader(db_path, history_db_path=history_db_path)
    ukw = dict(updater_kwargs or {})
    upd = v2updater.V2Updater(db_path, reader=rdr, tick_seconds=tick_seconds, **ukw) if start_updater else None

    httpd = ThreadingHTTPServer((host, int(port)), V2Handler)
    httpd.daemon_threads = True
    httpd.v2_reader = rdr
    httpd.v2_updater = upd
    httpd.opencode_db_path = Path(ukw.get("opencode_db_path", tool_fetch.DEFAULT_OPENCODE_DB))
    httpd.source_info = detect_source_identity()
    httpd.started_mono = time.monotonic()
    httpd.quiet_logs = quiet_logs
    if upd is not None:
        upd.start()
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manager App v2 server")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--db", default=str(v2db.DEFAULT_DB_PATH))
    parser.add_argument("--tick", type=float, default=3.0)
    parser.add_argument("--no-updater", action="store_true")
    args = parser.parse_args(argv)

    httpd = build_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        tick_seconds=args.tick,
        start_updater=not args.no_updater,
    )

    def _shutdown(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    sys.stderr.write(
        f"[v2] listening on http://{args.host}:{args.port} "
        f"(commit={httpd.source_info.get('commit', '')[:8]} db={args.db} tick={args.tick}s)\n"
    )
    sys.stderr.flush()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if httpd.v2_updater is not None:
            httpd.v2_updater.stop()
        httpd.v2_reader.close()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
