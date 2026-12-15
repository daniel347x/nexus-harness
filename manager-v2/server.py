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
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
SCRIPTS_DIR = HERE.parent / "scripts"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import db as v2db
import marks_bridge
import reader as v2reader
import tool_fetch
import updater as v2updater
from engine.store import StaleBuildError  # noqa: E402  (the W5-B.6 breaking-epoch gate; marks_bridge put scripts/ on sys.path)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9912
DEFAULT_REQUEST_QUEUE_SIZE = 128
DEFAULT_SOCKET_TIMEOUT = 30.0
GZIP_MIN_BYTES = 1024
MARK_BODY_LIMIT = 256 * 1024
ALLOWED_STATIC = frozenset((
    "index.html",
    "app.js",
    "markdown.js",
    "style.css",
    "v2-marks-client.js",
    "v2-conversation-core.js",
    "v2-rounds-pane.js",
    "tag-filter.js",
    "v2-programs-pane.js",
    "v2-widgets.css",
))
_CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


def _format_log_msg(fmt: str, args: tuple[Any, ...]) -> str:
    if not args:
        return str(fmt)
    try:
        return fmt % args
    except Exception:  # noqa: BLE001
        return f"{fmt} {args!r}"


class _ServerLog:
    """Durable, pipe-safe logger: writes bounded DiagnosticLog directly when log_path is set, else guarded stderr.

    Logging MUST NEVER raise to an HTTP handler or server accept/error path (a broken stderr pipe must
    never abort HTTP responses or silence error diagnostics).
    """

    def __init__(self, log_path: Path | str | None = None, *, quiet_logs: bool = False) -> None:
        self.log_path = Path(log_path) if log_path is not None else None
        self.quiet_logs = bool(quiet_logs)
        self._lock = threading.Lock()
        self._diag_log: Any = None
        self.error_count = 0
        self.file_errors = 0
        self.stderr_errors = 0
        self.last_error: dict[str, Any] | None = None
        if self.log_path is not None:
            self._init_diag_log()

    def _init_diag_log(self) -> None:
        if self.log_path is None:
            return
        try:
            import diagnostic_log  # type: ignore[import-not-found]
            self._diag_log = diagnostic_log.DiagnosticLog(self.log_path)
        except Exception:  # noqa: BLE001
            self._diag_log = None

    def _write_raw(self, payload: str) -> None:
        if self.log_path is not None:
            try:
                if self._diag_log is not None:
                    self._diag_log.write(payload)
                else:
                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.log_path.open("a", encoding="utf-8") as fh:
                        fh.write(payload)
                return
            except OSError:
                self.file_errors += 1
        try:
            sys.stderr.write(payload)
            sys.stderr.flush()
        except (OSError, ValueError):
            self.stderr_errors += 1

    def _emit(self, level: str, msg: str, *, exc_info: bool = False) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        prefix = f"{stamp} [v2] " if level == "INFO" else f"{stamp} [v2] {level}: "
        lines = [prefix + msg]
        if exc_info:
            tb = traceback.format_exc()
            if tb and tb.strip() != "NoneType: None":
                for tb_line in tb.rstrip("\n").splitlines():
                    lines.append(f"{stamp} [v2]   {tb_line}")
        payload = "\n".join(lines) + "\n"
        with self._lock:
            self._write_raw(payload)

    def access(self, msg: str) -> None:
        if self.quiet_logs:
            return
        self._emit("INFO", msg)

    def info(self, msg: str) -> None:
        self._emit("INFO", msg)

    def error(self, msg: str, *, exc_info: bool = False) -> None:
        with self._lock:
            self.error_count += 1
            self.last_error = {"at": v2db.now_ms(), "message": msg[:500]}
        self._emit("ERROR", msg, exc_info=exc_info)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "error_count": self.error_count,
                "file_errors": self.file_errors,
                "stderr_errors": self.stderr_errors,
                "last_error": dict(self.last_error) if self.last_error else None,
            }


class V2HTTPServer(ThreadingHTTPServer):
    """Hardened ThreadingHTTPServer with larger backlog and loud durable accept/request fault logging."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = DEFAULT_REQUEST_QUEUE_SIZE

    def __init__(self, server_address: tuple[str, int], handler_cls: type[BaseHTTPRequestHandler], *, v2_log: _ServerLog) -> None:
        self.v2_log = v2_log
        self._stats_lock = threading.Lock()
        self.http_error_count = 0
        self.accept_error_count = 0
        self.client_disconnect_count = 0
        self.last_http_error: dict[str, Any] | None = None
        self.last_accept_error: dict[str, Any] | None = None
        self._accept_log_count = 0
        self._accept_last_log_mono = 0.0
        self._accept_suppressed = 0
        super().__init__(server_address, handler_cls)

    def record_http_error(self, msg: str, *, exc_info: bool = False) -> None:
        with self._stats_lock:
            self.http_error_count += 1
            self.last_http_error = {"at": v2db.now_ms(), "message": msg[:500]}
        self.v2_log.error(msg, exc_info=exc_info)

    def record_client_disconnect(self) -> None:
        with self._stats_lock:
            self.client_disconnect_count += 1

    def get_request(self) -> tuple[Any, Any]:
        try:
            return super().get_request()
        except OSError as exc:
            now_mono = time.monotonic()
            should_log = False
            suppressed = 0
            with self._stats_lock:
                self.accept_error_count += 1
                self.last_accept_error = {"at": v2db.now_ms(), "message": f"{type(exc).__name__}: {exc}"[:500]}
                if self._accept_log_count < 5 or (now_mono - self._accept_last_log_mono) >= 5.0:
                    should_log = True
                    suppressed = self._accept_suppressed
                    self._accept_suppressed = 0
                    self._accept_log_count += 1
                    self._accept_last_log_mono = now_mono
                else:
                    self._accept_suppressed += 1
            if should_log:
                extra = f" (+{suppressed} suppressed)" if suppressed else ""
                self.v2_log.error(f"accept failed ({type(exc).__name__}: {exc}){extra}", exc_info=True)
            raise

    def process_request(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request(request, client_address)
        except Exception as exc:  # noqa: BLE001
            self.record_http_error(
                f"process_request failed for {client_address} ({type(exc).__name__}: {exc})",
                exc_info=True,
            )
            try:
                self.shutdown_request(request)
            except Exception:  # noqa: BLE001
                pass

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            self.finish_request(request, client_address)
        except _CLIENT_GONE:
            self.record_client_disconnect()
        except Exception:  # noqa: BLE001
            try:
                self.handle_error(request, client_address)
            except Exception as exc:  # noqa: BLE001
                self.v2_log.error(f"handle_error faulted for {client_address}: {exc}", exc_info=True)
        finally:
            try:
                self.shutdown_request(request)
            except _CLIENT_GONE:
                pass
            except Exception as exc:  # noqa: BLE001
                self.v2_log.error(f"shutdown_request faulted for {client_address}: {exc}", exc_info=True)

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, _CLIENT_GONE):
            self.record_client_disconnect()
            return
        self.record_http_error(f"unhandled request exception from {client_address}", exc_info=True)

    def server_health_metrics(self) -> dict[str, Any]:
        with self._stats_lock:
            return {
                "request_queue_size": self.request_queue_size,
                "http_errors": self.http_error_count,
                "accept_errors": self.accept_error_count,
                "client_disconnects": self.client_disconnect_count,
                "last_http_error": dict(self.last_http_error) if self.last_http_error else None,
                "last_accept_error": dict(self.last_accept_error) if self.last_accept_error else None,
                "log_errors": self.v2_log.stats(),
            }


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


def _engine_store_matchers(engine_db_path: Path | str | None = None) -> tuple[tuple[str, ...], str]:
    """Derive engine store path prefixes and basename dynamically from engine.store.default_path()."""
    default_db = marks_bridge.default_engine_db_path()
    paths: list[str] = [str(default_db.expanduser().resolve())]
    if engine_db_path is not None:
        extra = str(Path(engine_db_path).expanduser().resolve())
        if extra not in paths:
            paths.append(extra)
    return tuple(paths), default_db.name


def _is_engine_fd_target(target: str, engine_paths: tuple[str, ...], engine_name: str) -> bool:
    clean = target[:-10] if target.endswith(" (deleted)") else target
    for ep in engine_paths:
        if clean == ep or clean.startswith(ep + "-"):
            return True
    base = Path(clean).name
    return base == engine_name or base.startswith(engine_name + "-")


def inspect_process_fds(engine_db_path: Path | str | None = None) -> dict[str, int]:
    """Count open FDs and verify 0 idle engine store FDs via /proc/self/fd using engine.store.default_path()."""
    fd_dir = Path("/proc/self/fd")
    total = 0
    engine_fds = 0
    v2_fds = 0
    opencode_fds = 0
    if not fd_dir.is_dir():
        return {"open_fds": 0, "engine_fds": 0, "v2_db_fds": 0, "opencode_db_fds": 0}
    engine_paths, engine_name = _engine_store_matchers(engine_db_path)
    try:
        for entry in os.scandir(fd_dir):
            total += 1
            try:
                target = os.readlink(entry.path)
            except OSError:
                continue
            if _is_engine_fd_target(target, engine_paths, engine_name):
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
#   slice_labels=opc-v2,opc-v2-reader,opc-programs,opc-cards-reports,
#   kind=ast,
#   comment=HTTP/1.1 handler for Manager App v2 with bounded socket timeout, pipe-safe durable logging, dynamic engine.store.default_path() FD health checks, and loud 500/error reporting serving universal /v2/<asset> direct-mount JS/CSS modules (tag-filter.js alone comes from the same snapshot's shared transcription-pane/static source) plus /api/v2/{health,programs,programs/<handle>/card,reports,managers,rounds,decisions/<ruling_id>,notes/<kind>/<id>,marks,sessions/<id>,sessions/<id>/turns,sessions/<id>/tools/<call_id>} through V2Reader, on-demand tool_fetch, fail-closed Room lookups (card, reports, tenures, sessions, turns, decision, note, marks, notes), and MarkStore writes. An uncaught breaking-epoch StaleBuildError answers 503 stale_build.,
# ]
class V2Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = DEFAULT_SOCKET_TIMEOUT
    disable_nagle_algorithm = True

    def setup(self) -> None:
        self._requests_handled = 0
        self._awaiting_next_request = False
        self._headers_sent = False
        super().setup()

    def handle_one_request(self) -> None:
        self._awaiting_next_request = self._requests_handled > 0
        self._headers_sent = False
        super().handle_one_request()

    def parse_request(self) -> bool:
        self._awaiting_next_request = False
        ok = super().parse_request()
        if ok:
            self._requests_handled += 1
        return ok

    def log_message(self, fmt: str, *args: Any) -> None:
        cmd = getattr(self, "command", "-") or "-"
        path = getattr(self, "path", "-") or "-"
        msg = _format_log_msg(fmt, args)
        v2_log = getattr(self.server, "v2_log", None)
        if v2_log is not None:
            v2_log.access(f"{cmd} {path} - {msg}")
            return
        if getattr(self.server, "quiet_logs", False):
            return
        try:
            sys.stderr.write(f"[v2] {cmd} {path} - {msg}\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass

    def log_error(self, fmt: str, *args: Any) -> None:
        msg = _format_log_msg(fmt, args)
        # Normal HTTP/1.1 keep-alive idle expiry after a completed request is expected, not a server fault.
        if getattr(self, "_awaiting_next_request", False) and "timed out" in msg.lower():
            return
        cmd = getattr(self, "command", "-") or "-"
        path = getattr(self, "path", "-") or "-"
        v2_log = getattr(self.server, "v2_log", None)
        if v2_log is not None:
            v2_log.error(f"HTTP {cmd} {path} - {msg}")
            return
        try:
            sys.stderr.write(f"[v2] ERROR: HTTP {cmd} {path} - {msg}\n")
            sys.stderr.flush()
        except (OSError, ValueError):
            pass

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache_control: str = "no-store",
        close_connection: bool = False,
    ) -> None:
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
        if close_connection:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Length", str(len(body)))
        self._headers_sent = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any], *, close_connection: bool = False) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8", close_connection=close_connection)

    def do_HEAD(self) -> None:
        self._dispatch()

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        self._headers_sent = False
        try:
            self._dispatch_inner()
        except _CLIENT_GONE:
            self.close_connection = True
            if hasattr(self.server, "record_client_disconnect"):
                self.server.record_client_disconnect()
        except StaleBuildError as exc:
            # W5-B.6: this V2 build is older than a breaking epoch the store records: 503, never a partial answer.
            if not self._headers_sent:
                try:
                    self._json(503, {"ok": False, "error": "stale_build", "detail": str(exc)},
                               close_connection=True)
                except _CLIENT_GONE:
                    self.close_connection = True
            else:
                self.close_connection = True
        except Exception as exc:  # noqa: BLE001
            cmd = getattr(self, "command", "-") or "-"
            path = getattr(self, "path", "-") or "-"
            msg = f"handler error on {cmd} {path} ({type(exc).__name__}: {exc})"
            if hasattr(self.server, "record_http_error"):
                self.server.record_http_error(msg, exc_info=True)
            else:
                self.log_error("%s", msg)
            if not self._headers_sent:
                try:
                    self._json(500, {"ok": False, "error": "internal server error"}, close_connection=True)
                except _CLIENT_GONE:
                    self.close_connection = True
            else:
                self.close_connection = True

    def _dispatch_inner(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)

        if path == "/v2":
            loc = "/v2/" + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self._headers_sent = True
            self.end_headers()
            return

        if path == "/api/v2/marks":
            return self._handle_marks(query)
        if self.command not in ("GET", "HEAD"):
            self._json(405, {"ok": False, "error": "method not allowed"})
            return

        if path == "/api/v2/health":
            return self._handle_health()
        if path == "/api/v2/programs":
            return self._handle_programs()
        if path.startswith("/api/v2/programs/"):
            return self._handle_program_subroute(path[len("/api/v2/programs/"):])
        if path == "/api/v2/reports":
            return self._handle_reports(query)
        if path == "/api/v2/managers":
            return self._handle_managers()
        if path == "/api/v2/rounds":
            return self._handle_rounds(query)
        if path.startswith("/api/v2/decisions/"):
            return self._handle_decision(unquote(path[len("/api/v2/decisions/"):]))
        if path.startswith("/api/v2/notes/"):
            return self._handle_note(path[len("/api/v2/notes/"):], query)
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
            fpath = (HERE.parent / "transcription-pane" / "static" / rel) if rel == "tag-filter.js" else STATIC_DIR / rel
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
        fds = inspect_process_fds(getattr(srv, "engine_db_path", None))
        srv_metrics = srv.server_health_metrics() if hasattr(srv, "server_health_metrics") else {}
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
                **srv_metrics,
                "updater": updater.metrics() if updater is not None else None,
            },
        )

    def _handle_programs(self) -> None:
        self._json(200, self.server.v2_reader.get_programs())

    def _handle_program_subroute(self, tail: str) -> None:
        parts = [unquote(p) for p in tail.split("/") if p != ""]
        if len(parts) != 2 or parts[1] != "card":
            self._json(404, {"ok": False, "error": "unknown program route"})
            return
        engine_db = self._engine_db_arg()
        caps = self.server.v2_reader.room_capabilities()
        try:
            res = marks_bridge.read_program_card(engine_db, parts[0], room_caps=caps)
        except marks_bridge.MarkBridgeError as exc:
            self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
            return
        self._json(200, res)

    def _handle_reports(self, query: dict[str, list[str]]) -> None:
        engine_db = self._engine_db_arg()
        caps = self.server.v2_reader.room_capabilities()
        home_program = (query.get("home_program") or [None])[0]
        program = (query.get("program") or [None])[0]
        state = (query.get("state") or [None])[0]
        limit = _qint(query, "limit", 20)
        try:
            res = marks_bridge.read_reports(
                engine_db,
                home_program=home_program,
                program=program,
                state=state,
                limit=limit,
                room_caps=caps,
            )
        except marks_bridge.MarkBridgeError as exc:
            self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
            return
        self._json(200, res)

    def _handle_managers(self) -> None:
        engine_db = self._engine_db_arg()
        res = self.server.v2_reader.get_managers(
            on_demand_managers=lambda: marks_bridge.read_recent_managers(engine_db),
        )
        self._json(200, res)

    def _handle_rounds(self, query: dict[str, list[str]]) -> None:
        engine_db = self._engine_db_arg()
        scope = (query.get("scope") or ["conversation"])[0]
        if scope not in ("conversation", "all"):
            self._json(400, {"ok": False, "error": "scope must be conversation or all"})
            return
        sid = (query.get("session") or [None])[0]
        updater: v2updater.V2Updater | None = self.server.v2_updater
        on_demand = updater.request_ingest if updater is not None else None
        try:
            res = self.server.v2_reader.get_rounds(
                scope=scope,
                session_id=sid,
                on_demand_ingest=on_demand,
                on_demand_room=self._on_demand_room,
                on_demand_session_marks=lambda s: marks_bridge.read_session_marks(engine_db, s),
                on_demand_turn_items=lambda: marks_bridge.read_turn_items(engine_db),
            )
        except marks_bridge.MarkBridgeError as exc:
            self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
            return
        self._json(200, res)

    def _handle_decision(self, ruling_id: str) -> None:
        engine_db = self._engine_db_arg()
        try:
            res = marks_bridge.read_decision(engine_db, ruling_id)
        except marks_bridge.MarkBridgeError as exc:
            self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
            return
        self._json(200, res)

    def _handle_note(self, tail: str, query: dict[str, list[str]]) -> None:
        engine_db = self._engine_db_arg()
        head, sep, rest = tail.partition("/")
        subject_kind = unquote(head).strip()
        subject_id = unquote(rest).strip() if sep else ""
        if not subject_kind or not subject_id:
            self._json(400, {"ok": False, "status": "schema", "error": "expected /api/v2/notes/<subject_kind>/<subject_id>"})
            return
        inc_parts = (query.get("include_parts") or ["1"])[0] not in ("0", "false", "no")
        inc_cap = (query.get("include_captured") or ["1"])[0] not in ("0", "false", "no")
        try:
            res = marks_bridge.read_note(
                engine_db,
                subject_kind,
                subject_id,
                include_parts=inc_parts,
                include_captured=inc_cap,
            )
        except marks_bridge.MarkBridgeError as exc:
            self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
            return
        self._json(200, res)

    def _check_write_origin(self) -> tuple[int, str] | None:
        """Same-origin JSON guard for standalone :9912 writes (V1's _v2_proxy also enforces _claude_origin)."""
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return 403, "same-origin JSON mark request only"
        site = self.headers.get("Sec-Fetch-Site")
        if site not in (None, "same-origin", "none"):
            return 403, "cross-site mark write refused"
        origin = self.headers.get("Origin")
        if origin is not None:
            port = self.server.server_address[1]
            allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if origin not in allowed:
                return 403, "foreign origin mark write refused"
        return None

    def _read_json_body(self, limit: int = MARK_BODY_LIMIT) -> tuple[dict[str, Any] | None, tuple[int, str] | None]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return None, (400, "Content-Length required")
        try:
            length = int(raw_len)
        except ValueError:
            return None, (400, "invalid Content-Length")
        if length < 0 or length > limit:
            return None, (413, f"request body exceeds {limit} bytes")
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None, (400, "invalid JSON body")
        if not isinstance(parsed, dict):
            return None, (400, "JSON body must be an object")
        return parsed, None

    def _engine_db_arg(self) -> Any:
        return getattr(self.server, "engine_db_arg", getattr(self.server, "engine_db_path", marks_bridge.USE_DEFAULT_ENGINE_DB))

    def _on_demand_room(self, sid: str, *, include_session: bool = True, include_marks: bool = True) -> dict[str, Any]:
        return marks_bridge.read_session_room_info(
            self._engine_db_arg(),
            sid,
            include_session=include_session,
            include_marks=include_marks,
        )

    def _handle_marks(self, query: dict[str, list[str]]) -> None:
        engine_db = self._engine_db_arg()
        if self.command in ("GET", "HEAD"):
            session_vals = query.get("session")
            try:
                if session_vals and session_vals[0]:
                    sid = v2db.extract_session_id(session_vals[0]) or session_vals[0]
                    data = marks_bridge.read_session_marks(engine_db, sid)
                    self.server.v2_reader.overlay_session_turn_notes(
                        sid,
                        data,
                        on_demand_turn_items=lambda: marks_bridge.read_turn_items(engine_db),
                    )
                else:
                    snap = marks_bridge.read_global_marks(engine_db)
                    data = {"ok": True, **{k: v for k, v in snap.items() if k != "witness"}}
            except marks_bridge.MarkBridgeError as exc:
                self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
                return
            self._json(200, data)
            return

        if self.command != "POST":
            self._json(405, {"ok": False, "error": "marks endpoint supports GET and POST only"})
            return

        err = self._check_write_origin()
        if err is not None:
            self._json(err[0], {"ok": False, "status": "origin", "error": err[1]})
            return
        body, berr = self._read_json_body(MARK_BODY_LIMIT)
        if berr is not None:
            self._json(berr[0], {"ok": False, "status": "schema", "error": berr[1]})
            return
        assert body is not None

        try:
            res = marks_bridge.mutate_mark(engine_db, body, reader=self.server.v2_reader)
            if res.get("scope") == "global":
                snap = marks_bridge.read_global_marks(engine_db)
                self.server.v2_reader.set_marks_snapshot(snap)
                res["marks"] = {k: v for k, v in snap.items() if k != "witness"}
                if res.get("action") == "create_tag":
                    ti = marks_bridge.read_turn_items(engine_db)
                    self.server.v2_reader.set_turn_items_snapshot(ti)
            else:
                if res.get("turn_items_changed"):
                    ti = marks_bridge.read_turn_items(engine_db)
                    self.server.v2_reader.set_turn_items_snapshot(ti)
                subj = str(res.get("subject") or "")
                sid = res.get("session")
                if not sid and subj.startswith("turn:"):
                    sid = subj[len("turn:"):].partition("@")[0]
                if sid:
                    smarks = marks_bridge.read_session_marks(engine_db, sid)
                    self.server.v2_reader.overlay_session_turn_notes(
                        sid,
                        smarks,
                        on_demand_turn_items=lambda: marks_bridge.read_turn_items(engine_db),
                    )
                    res["session_marks"] = smarks
        except marks_bridge.MarkBridgeError as exc:
            self._json(exc.code, {"ok": False, "status": exc.status, "error": str(exc)})
            return
        self._json(200, res)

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
            res = reader.get_session(
                raw_id,
                on_demand_ingest=on_demand,
                on_demand_room=self._on_demand_room,
            )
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
            reset_epoch = _qint(query, "reset_epoch", -1) if "reset_epoch" in query else None
            res = reader.get_turns(
                raw_id,
                after_seq=after_seq,
                rev=rev,
                limit=limit,
                wait_s=wait_s,
                reset_epoch=reset_epoch,
                on_demand_ingest=on_demand,
                on_demand_room=self._on_demand_room,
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
#   comment=Takes the next server generation (cursors row server:generation + 1 inside BEGIN IMMEDIATE on its start-up connection) and wires one V2Reader built with that process_generation, one optional V2Updater, one pipe-safe durable _ServerLog, and one hardened V2HTTPServer (128 backlog, loud fault logging) bound strictly to host:port (default 127.0.0.1:9912).,
# ]
def build_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: Path | str = v2db.DEFAULT_DB_PATH,
    tick_seconds: float = 3.0,
    start_updater: bool = True,
    updater_kwargs: dict[str, Any] | None = None,
    quiet_logs: bool = False,
    log_file: Path | str | None = None,
) -> V2HTTPServer:
    # Ensure DB schema exists and take the next server generation before V2Reader opens its mode=ro connection.
    init_conn = v2db.open_rw(db_path)
    try:
        init_conn.execute("BEGIN IMMEDIATE")
        gen_cur = v2db.get_cursor(init_conn, "server:generation") or {}
        generation = int(gen_cur.get("generation") or 0) + 1
        v2db.set_cursor(init_conn, "server:generation", {"generation": generation})
        init_conn.commit()
    except Exception:
        init_conn.rollback()
        raise
    finally:
        init_conn.close()

    v2_log = _ServerLog(log_file, quiet_logs=quiet_logs)
    ukw = dict(updater_kwargs or {})
    ukw.setdefault("log_error", v2_log.error)
    raw_engine_db = ukw["engine_db_path"] if "engine_db_path" in ukw else marks_bridge.USE_DEFAULT_ENGINE_DB
    rdr = v2reader.V2Reader(db_path, engine_db_path=raw_engine_db, process_generation=generation)
    upd = v2updater.V2Updater(db_path, reader=rdr, tick_seconds=tick_seconds, **ukw) if start_updater else None

    httpd = V2HTTPServer((host, int(port)), V2Handler, v2_log=v2_log)
    httpd.v2_reader = rdr
    httpd.v2_updater = upd
    httpd.opencode_db_path = Path(ukw.get("opencode_db_path", tool_fetch.DEFAULT_OPENCODE_DB))
    httpd.engine_db_arg = raw_engine_db
    httpd.engine_db_path = marks_bridge.resolve_engine_db_path(raw_engine_db)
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
    parser.add_argument("--log-file", default=None)
    args = parser.parse_args(argv)

    httpd = build_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        tick_seconds=args.tick,
        start_updater=not args.no_updater,
        log_file=args.log_file,
    )

    def _shutdown(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    bound_host, bound_port = httpd.server_address[0], httpd.server_address[1]
    httpd.v2_log.info(
        f"listening on http://{bound_host}:{bound_port} "
        f"(commit={httpd.source_info.get('commit', '')[:8]} db={args.db} tick={args.tick}s "
        f"backlog={httpd.request_queue_size})"
    )
    exit_code = 0
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        httpd.v2_log.info("shutting down cleanly")
    except Exception as exc:  # noqa: BLE001
        httpd.v2_log.error(f"serve_forever exited unexpectedly ({type(exc).__name__}: {exc})", exc_info=True)
        exit_code = 1
    finally:
        if httpd.v2_updater is not None:
            httpd.v2_updater.stop()
        httpd.v2_reader.close()
        httpd.server_close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
