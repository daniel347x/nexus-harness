#!/usr/bin/env python3
"""The Manager App: one attested system service and direct clients of the core.

V2 is mounted here, not proxied. Credential verification proves the request door;
the core records every consequential act. Conversation decoding belongs to the
three engine readers, never to HTTP routing or a background App follower.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
from contextlib import contextmanager
import datetime
from email.utils import formatdate, parsedate_to_datetime
import glob
import gzip
import hashlib
import hmac
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import ipaddress
import json
import logging
import math
import mimetypes
import os
import pathlib
import re
import select
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from typing import NamedTuple
from urllib.parse import quote, unquote, urlencode, urlsplit, parse_qs
import uuid

HERE = pathlib.Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE.parent))
import app_metadata
import backup_status
import bookmarks
import boom_bridge
import chatgpt_switch
import claude_accounts
import claude_renewal
import claude_launch
import claude_live
import claude_reader
import claude_records
import agy_records
from claude_reader import ClaudeReader, ReaderError, envelope
from cloudflare_access import AccessDenied, AccessVerifier
import desk_history
import dictation
from engine.app import pairings
from engine.identity import IdentityRefused
from engine.mark import MarkMigrationPendingError
from engine.msg.vocab import InvalidEnvelope, InvalidRecipient, STANDING_SEATS, parse_recipient
from engine.room import Room
from engine.state import StateRefused, reopen_write_modules
from engine.state import sessions, programs
from engine.store import Store, StoreError, StaleBuildError
from glimpse_client import GlimpseClient, GlimpseError, unavailable_refresh_activity
from claude_live import HistoryRequestGone
from history_archive import HistoryArchive, encode_answer
import item_keys
import item_reader
import mark_document
from item_stars import CaptureError, ItemStars, capture_item, locate_item
import marks
import model_catalog
import native_status
import note_context
import view_writer
import note_saves
import note_writer
import oc_client
from oc_client import auth_header
from oc_pins import PinsReadError, SessionPins
import transport_routes
from opencode_conversation import OpenCodeConversation
import pane_program_cards
from pane_sampler import PaneSampler
import pane_telemetry
import pane_tokens
import published_source
from read_aloud import VOICE_ID, ReadAloudError, ReadAloudSettings, ReadAloudStore
from session_notes import SessionNotes
from showcase import Showcase
import standing_agents
from view_roots import BODY_LIMIT as VIEW_ROOTS_BODY_LIMIT, Missing as ViewRootMissing, ViewRoots
from view_roots import _description as view_root_description
from view_writer import resolve_writer

HOST, PORT = "127.0.0.1", 9911
TOOL_UPSTREAM_LIMIT = 16 * 1024 * 1024
TOOL_PART_LIMIT = 8 * 1024 * 1024
GZIP_MIN_BYTES = 1024
PAIRING_COOKIE = "oc_manager_pairing"

CLASS_A = frozenset((
    "/api/program-seal", "/api/launch-manager", "/api/session/close",
    "/api/claude/control", "/api/claude/reconnect",
    "/api/claude/account-default", "/api/claude/account-switch",
    "/api/claude/account-renewal",
    "/api/neon/gate",
    "/api/chatgpt/account-switch", "/api/opencode/model", "/api/desk/explain",
    "/api/boom", "/api/note-writer", "/api/dictation",
    "/api/read-aloud/audio", "/api/read-aloud/cue", "/api/read-aloud/settings",
    "/api/read-aloud/settings/test", "/api/read-aloud/settings/catalog",
    "/api/glimpse/writer", "/api/glimpse/cache-refresh",
    "/api/pairing/approve", "/api/pairing/revoke",
    "/api/away/set", "/api/away/retry",
))
CLASS_C = frozenset((
    "/api/item-stars", "/api/pins", "/api/showcase", "/api/bookmarks",
    "/api/session-notes", "/api/view/roots", "/api/claude/first-messages",
    "/api/claude/rename", "/api/read-aloud/item", "/api/v2/marks",
))
CLASS_D = frozenset(("/api/claude/inspect", "/api/opencode/inspect"))
CLASS_E = frozenset((
    "/api/tokens", "/api/files/meta", "/api/files/list",
    "/api/glimpse/render", "/api/glimpse/docks", "/api/glimpse/ancestors",
))
CLASS_G = frozenset(("/api/pairing/request", "/api/pairing/finish"))
MUTATION_PATHS = CLASS_A | CLASS_C | CLASS_G | {"/api/send"}


def write_class(path):
    if path in CLASS_A:
        return "A"
    if path == "/api/send":
        return "B"
    if path in CLASS_C or path.startswith("/api/marks/"):
        return "C"
    if path in CLASS_D:
        return "D"
    if path in CLASS_E:
        return "E"
    if path in CLASS_G:
        return "G"
    return None


def room_error_code(answer):
    """The facade's named refusal, preserving either published envelope field."""
    if not isinstance(answer, dict):
        return None
    error = answer.get("error")
    return answer.get("code") or (error.get("code") if isinstance(error, dict) else None)


def _state_refused_status(code):
    """Map core/F4 refusal codes to exact HTTP status codes without swallowing or widening."""
    if code in ("cloudflare_access_required", "dan_door_required", "door_required",
                "not_attested", "no_authority", "act_not_listed"):
        return 403
    if code in ("pairing_code_unknown", "not_found", "no_session_row"):
        return 404
    if code in ("invalid_argument", "invalid_door"):
        return 400
    return 409


def _seat_error_to_reader(error):
    """Translate an oc_backend.SeatError into a named ReaderError preserving its exact code."""
    code = getattr(error, "code", None) or "seat_error"
    if code in ("cloudflare_access_required", "dan_door_required", "door_required",
                "not_attested", "no_authority", "act_not_listed"):
        http_code = 403
    elif code in ("not_found", "no_session_row"):
        http_code = 404
    elif code in ("invalid_argument", "invalid_door"):
        http_code = 400
    elif code in ("primary_already_seated", "number_required", "number_refused",
                  "stale_holder", "stale_generation", "session_deleted",
                  "session_stopped", "already_stopped", "label_in_use"):
        http_code = 409
    else:
        http_code = 502
    return ReaderError(http_code, code, str(error))


def room_value(answer, *, missing="not_found"):
    """Unwrap one Room response, refusing unavailable coverage without a default."""
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        error = answer.get("error") if isinstance(answer, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        code = code or (answer.get("code") if isinstance(answer, dict) else None)
        message = error.get("message") if isinstance(error, dict) else None
        message = message or (answer.get("message") if isinstance(answer, dict) else None)
        status = 404 if code in ("not_found", "no_session_row") else 400 if code == "invalid_argument" else 503
        raise ReaderError(status, code or "unknown_coverage", message or "Room coverage not known")
    if isinstance(answer.get("items"), list):
        return answer["items"]
    if "data" in answer:
        return answer["data"]
    raise ReaderError(503, "unknown_coverage", "Room returned neither data nor items")


@contextmanager
def request_store(handler=None):
    injected = getattr(getattr(handler, "server", None), "store", None)
    if injected is not None:
        yield injected
        return
    store = Store.open()
    try:
        yield store
    finally:
        store.close()


@contextmanager
def request_room(handler=None):
    """Borrow explicit test injections, otherwise use the App's operation-serialized owned Room door."""
    server_obj = getattr(handler, "server", None)
    injected = getattr(server_obj, "room", None)
    if injected is not None:
        yield injected
        return
    injected_store = getattr(server_obj, "store", None)
    if injected_store is not None:
        yield Room.over(injected_store)
        return
    import app_room_hub
    with app_room_hub.open_room() as room:
        yield room


SENDER_MESSAGE_STATES = ("passed", "not known", "returned")
"""The message states whose rows name a delivered message's native id (its sender label in a conversation)."""


def room_items(room, method, **kwargs):
    """Drain exactly the facade's bounded keyset, with no count-based truncation."""
    if method == "running_sessions":
        return room_value(room.running_sessions(**kwargs))
    items, cursor = [], None
    while True:
        reply = getattr(room, method)(**kwargs, cursor=cursor)
        batch = room_value(reply)
        if not isinstance(batch, list):
            raise ReaderError(503, "unknown_coverage", f"Room.{method} did not return items")
        items.extend(batch)
        if not reply["has_more"]:
            return items
        cursor = reply["next_cursor"]
        if cursor is None:
            raise ReaderError(503, "unknown_coverage", "Room page is missing its cursor")


# @beacon[
#   id=opc-pane@PaneActivity,
#   slice_labels=opc-pane,opc-app-surface,
#   kind=ast,
#   comment=Tracks only this process's own in-flight mutation requests; no browser lease or session-state projection.,
# ]
class PaneActivity:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = {}

    def begin(self, path):
        with self.lock:
            self.requests[path] = self.requests.get(path, 0) + 1

    def end(self, path):
        with self.lock:
            count = self.requests[path] - 1
            if count:
                self.requests[path] = count
            else:
                del self.requests[path]

    def snapshot(self):
        with self.lock:
            busy = [f"{path} request in flight ({count})"
                    for path, count in sorted(self.requests.items())]
        return {"quiet": not busy, "busy": busy}


_activity = PaneActivity()


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def structured_http_error(code, payload):
    """Normalize an HTTP failure without discarding its existing status, receipts or diagnostic fields."""
    if not isinstance(payload, dict) or "error" not in payload or (not payload["error"] and code < 400):
        return payload
    error = payload["error"]
    if isinstance(error, dict):
        error = {**error, "code": str(error.get("code") or payload.get("code") or payload.get("status") or f"http_{code}"),
                 "severity": error.get("severity") if error.get("severity") in ("error", "warning") else "error",
                 "message": str(error.get("message") or "Request failed"),
                 "details": error.get("details") if isinstance(error.get("details"), dict) else {}}
    else:
        error = {"code": str(payload.get("code") or payload.get("status") or f"http_{code}"),
                 "severity": "error", "message": str(error or "Request failed"), "details": {}}
    return {**payload, "ok": False, "message": error["message"], "error": error}


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON field")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("non-finite JSON number")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)


def _https_origin(origin):
    """One configured HTTPS origin's serialized form and Host authority, or ValueError."""
    if any(c.isspace() or ord(c) < 32 for c in origin) or any(c in origin for c in "\\?#"):
        raise ValueError("origin must be an HTTPS origin, without whitespace, query or fragment")
    parsed = urlsplit(origin)
    host, port = parsed.hostname, parsed.port
    if (parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None or
            parsed.path not in ("", "/") or parsed.netloc.endswith(":")):
        raise ValueError("origin must be HTTPS with a hostname and optional port, not credentials or a path")
    if ":" in host:
        ipaddress.IPv6Address(host)
        if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parsed.netloc):
            raise ValueError("origin has an invalid IPv6 authority")
        authority = "[" + host + "]"
    else:
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.?", host):
            raise ValueError("origin has an invalid hostname")
        authority = host
    if port is not None and port != 443:
        authority += ":" + str(port)
    return "https://" + authority, authority


# @beacon[
#   id=opc-pane@load_remote_policy,
#   slice_labels=opc-pane,opc-app-surface,
#   kind=ast,
#   comment=Reads the declared Cloudflare verifier configuration directly; transport origin and login declarations prove no identity.,
# ]
def load_remote_policy(path=None):
    path = pathlib.Path(path) if path is not None else pathlib.Path.home() / ".config/opencode-companion/pane-remote.json"
    try:
        config = strict_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(config, dict):
        raise ValueError("invalid Cloudflare configuration")
    door = config.get("cloudflare")
    if door is None:
        return None
    if not isinstance(door, dict) or not all(isinstance(door.get(k), str) and door[k]
            for k in ("team_domain", "aud", "email")):
        raise ValueError("Cloudflare configuration requires team_domain, aud and email")
    team = door["team_domain"].removeprefix("https://").rstrip("/")
    return AccessVerifier(team, door["aud"], door["email"])


NEXUS_MD_FILES = frozenset(("glimpse-md-render.js", "glimpse-md-render.css", "marked.min.js",
                          "marked-katex-init.js", "katex-overrides.css", "katex/katex.min.js", "katex/katex.min.css",
                          # the image lightbox beside the renderer, and its vendored PhotoSwipe 5
                          "glimpse-lightbox.js", "glimpse-lightbox.css", "photoswipe/photoswipe.umd.min.js", "photoswipe/photoswipe.css"))
GLIMPSE_PAGES = ("glimpse.html",)
# 📊 Tokens: its page (also /tokens), behind the same origin policy as the other guarded pages.
TOKENS_PAGES = ("tokens", "tokens.html")
GUARDED_COMPANION_ASSETS = frozenset((
    "sessions.js", "sessions.css", "glimpse.js", "glimpse.css",
    "tokens.js", "tokens-core.js", "tokens.css", "tool-preview-core.js",
))
HTML_ROUTE_MAP = {
    "": "index.html",
    "index.html": "index.html",
    "m": "m.html",
    "m/": "m.html",
    "m.html": "m.html",
    "sessions": "sessions.html",
    "sessions.html": "sessions.html",
    "tokens": "tokens.html",
    "tokens.html": "tokens.html",
    "glimpse.html": "glimpse.html",
}
GUARDED_HTML_ROUTES = frozenset((
    "sessions", "sessions.html", "m", "m/", "m.html",
    "glimpse.html", "tokens", "tokens.html",
))
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"

FILE_CHUNK = 256 * 1024          # /files/ streams in chunks, never a whole file in memory
FILES_META_LIMIT = 4096          # paths per /api/files/meta call (one rendered document's images)
FILES_META_BODY = 2 * 1024 * 1024
FILES_LIST_PATHS = 256           # folder/glob lines per /api/files/list call (one rendered document's live gallery lines)
FILES_LIST_LIMIT = 4096          # files listed per call, all its folders and globs together
# What a live gallery line lists: the image files a browser shows (a folder's other files, its README say, are left out).
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".jfif", ".pjpeg", ".gif", ".webp", ".avif", ".apng", ".svg", ".bmp", ".ico",
                  ".heic", ".heif", ".tif", ".tiff")

NO_GLIMPSE_TAB = ("Open a Workflowy tab with the NEXUS extension on the PC; groups/Docks/symbols need its settings. "
                  "Raw node/subtree works without it.")
UNKNOWN_GLIMPSE_TARGET = "The requested Workflowy tab target or alias did not match a connected tab."


class _ServerCompat(NamedTuple):
    compatible: bool
    changed_server_files: tuple[str, ...]
    companion_browser_changed: bool


def _files_equal(a: pathlib.Path, b: pathlib.Path) -> bool:
    """Zero-Git comparison using hard-link (st_dev, st_ino) identity before falling back to size + bytes."""
    try:
        st_a = a.stat()
        a_is_file = stat.S_ISREG(st_a.st_mode)
    except FileNotFoundError:
        st_a = None
        a_is_file = False
    try:
        st_b = b.stat()
        b_is_file = stat.S_ISREG(st_b.st_mode)
    except FileNotFoundError:
        st_b = None
        b_is_file = False
    if not a_is_file and not b_is_file:
        return True
    if a_is_file != b_is_file:
        return False
    assert st_a is not None and st_b is not None
    if (st_a.st_dev, st_a.st_ino) == (st_b.st_dev, st_b.st_ino):
        return True
    if st_a.st_size != st_b.st_size:
        return False
    return a.read_bytes() == b.read_bytes()


def _dir_trees_differ(dir_a: pathlib.Path, dir_b: pathlib.Path) -> bool:
    """Return True iff any regular file under dir_a and dir_b was added, removed, or changed."""
    def _collect(root: pathlib.Path) -> dict[str, pathlib.Path]:
        out: dict[str, pathlib.Path] = {}
        try:
            root.stat()
        except FileNotFoundError:
            return out
        def failed(error):
            raise error
        for base, _dirs, filenames in os.walk(root, onerror=failed):
            base_path = pathlib.Path(base)
            for name in filenames:
                full = base_path / name
                rel = full.relative_to(root).as_posix()
                out[rel] = full
        return out

    files_a = _collect(dir_a)
    files_b = _collect(dir_b)
    if files_a.keys() != files_b.keys():
        return True
    for rel, path_a in files_a.items():
        if not _files_equal(path_a, files_b[rel]):
            return True
    return False


def _companion_browser_changed(c0_root: pathlib.Path, c1_root: pathlib.Path) -> bool:
    if _dir_trees_differ(c0_root / "transcription-pane" / "static", c1_root / "transcription-pane" / "static"):
        return True
    return _dir_trees_differ(c0_root / "manager-v2" / "static", c1_root / "manager-v2" / "static")


def _resolve_companion_module_files(c0_root: pathlib.Path, top_dir: str, parts: tuple[str, ...]) -> list[str]:
    if not parts:
        return []
    if top_dir in ("transcription-pane", "manager-v2") and len(parts) != 1:
        return []
    if top_dir not in ("scripts", "transcription-pane", "manager-v2"):
        return []
    found: list[str] = []
    base = c0_root / top_dir / pathlib.Path(*parts)
    py_file = base.with_suffix(".py")
    if py_file.is_file():
        found.append(py_file.relative_to(c0_root).as_posix())
    pkg_init = base / "__init__.py"
    if pkg_init.is_file():
        found.append(pkg_init.relative_to(c0_root).as_posix())
    return found


_SERVER_CLOSURE_LOCK = threading.Lock()


def _parse_server_python_closure(c0_root: pathlib.Path) -> frozenset[str]:
    """Parse C0's immutable top-level pane/V2 Python files and transitive scripts/ AST imports."""
    visited: set[str] = set()
    queue: list[str] = []

    def _enqueue(rel: str) -> None:
        if rel not in visited:
            visited.add(rel)
            queue.append(rel)

    for package in ("transcription-pane", "manager-v2"):
        pane_dir = c0_root / package
        if pane_dir.is_dir():
            for entry in sorted(pane_dir.glob("*.py")):
                if entry.is_file():
                    _enqueue(f"{package}/{entry.name}")

    while queue:
        rel = queue.pop(0)
        file_path = c0_root / rel
        try:
            src = file_path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=rel)
        except (OSError, SyntaxError) as error:
            raise ReaderError(503, "source_read_failed", f"{rel}: {error}") from error

        rel_parts = pathlib.PurePosixPath(rel).parts
        cur_top = rel_parts[0]
        cur_pkg = rel_parts[1:-1]

        def _add_dotted(top_dir: str, parts: tuple[str, ...]) -> None:
            for i in range(1, len(parts) + 1):
                for found_rel in _resolve_companion_module_files(c0_root, top_dir, parts[:i]):
                    _enqueue(found_rel)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = tuple(p for p in alias.name.split(".") if p)
                    _add_dotted("scripts", parts)
                    if len(parts) == 1:
                        _add_dotted("transcription-pane", parts)
                        _add_dotted("manager-v2", parts)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    if not node.module:
                        continue
                    parts = tuple(p for p in node.module.split(".") if p)
                    _add_dotted("scripts", parts)
                    if len(parts) == 1:
                        _add_dotted("transcription-pane", parts)
                        _add_dotted("manager-v2", parts)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            _add_dotted("scripts", parts + (alias.name,))
                else:
                    up = node.level - 1
                    if up > len(cur_pkg):
                        continue
                    base = cur_pkg[: len(cur_pkg) - up] if up else cur_pkg
                    mod_parts = tuple(p for p in (node.module or "").split(".") if p)
                    target = base + mod_parts
                    _add_dotted(cur_top, target)
                    for alias in node.names:
                        if alias.name and alias.name != "*":
                            _add_dotted(cur_top, target + (alias.name,))

    return frozenset(visited)


# @beacon[
#   id=opc-pane@server_python_closure,
#   slice_labels=opc-pane,opc-runtime-code,
#   kind=ast,
#   comment=Returns the running C0 snapshot's server-executing Python closure: parses C0's immutable pane/V2/scripts AST import graph once per server/process (bound to httpd) and unions live sys.modules per request, failing visibly on unreadable source; no cache of changing state or filesystem-time witness.,
# ]
def _compute_server_python_closure(c0_root: pathlib.Path, httpd=None) -> frozenset[str]:
    """Compute the exact server-executing companion Python closure of C0:
    top-level pane and V2 Python + transitive eager/lazy AST imports under scripts/**/*.py
    + loaded sys.modules under C0 (explicitly excluding tests, tools, static, agents, docs, config,
    and unimported CLI scripts).

    C0 is this process's one immutable published snapshot, so its static AST import closure
    cannot change while the process lives and is parsed once per server instance (bound to
    httpd) rather than re-parsed on every request. Loaded sys.modules can still grow while
    the App runs and are read live on each request.
    """
    c0_resolved = c0_root.resolve()
    if httpd is None:
        parsed = _parse_server_python_closure(c0_root)
    else:
        bound = getattr(httpd, "_server_python_parsed_closure", None)
        if bound is not None and bound[0] == c0_resolved:
            parsed = bound[1]
        else:
            with _SERVER_CLOSURE_LOCK:
                bound = getattr(httpd, "_server_python_parsed_closure", None)
                if bound is not None and bound[0] == c0_resolved:
                    parsed = bound[1]
                else:
                    parsed = _parse_server_python_closure(c0_root)
                    httpd._server_python_parsed_closure = (c0_resolved, parsed)

    loaded: set[str] = set()
    for mod in list(sys.modules.values()):
        mod_file = getattr(mod, "__file__", None)
        if not isinstance(mod_file, str) or not mod_file:
            continue
        try:
            rel_path = pathlib.Path(mod_file).resolve().relative_to(c0_resolved)
        except (OSError, ValueError):
            continue
        if rel_path.suffix != ".py":
            continue
        if (len(rel_path.parts) == 2 and rel_path.parts[0] in ("transcription-pane", "manager-v2")) or (
            len(rel_path.parts) >= 2 and rel_path.parts[0] == "scripts"
        ):
            loaded.add(rel_path.as_posix())

    return parsed | loaded


def files_path(raw: str, *, encoded: bool) -> str:
    """The absolute WSL path a /files/ URL (encoded) or a meta request names: X:/… is /mnt/x/…, nothing relative."""
    path = unquote(raw, errors="strict") if encoded else raw
    path = path.replace("\\", "/")
    drive = re.fullmatch(r"/?([A-Za-z]):/(.*)", path, re.S)
    if drive:
        path = f"/mnt/{drive[1].lower()}/{drive[2]}"
    elif encoded and not path.startswith("/"):
        path = "/" + path  # /files/mnt/e/… carries the path without its leading slash
    if not path.startswith("/") or "\x00" in path:
        raise ValueError("not an absolute path")
    return path


def _exif_orientation(data: bytes):
    """The EXIF orientation (1-8) in a JPEG APP1 segment's body, else None."""
    if data[:6] != b"Exif\x00\x00":
        return None
    tiff = data[6:]
    order = {b"II": "little", b"MM": "big"}.get(tiff[:2])
    if not order or len(tiff) < 8:
        return None
    ifd = int.from_bytes(tiff[4:8], order)
    if ifd + 2 > len(tiff):
        return None
    for i in range(int.from_bytes(tiff[ifd:ifd + 2], order)):
        entry = ifd + 2 + 12 * i
        if entry + 12 > len(tiff):
            break
        if int.from_bytes(tiff[entry:entry + 2], order) == 0x0112:
            return int.from_bytes(tiff[entry + 8:entry + 10], order)
    return None


def _jpeg_size(f):
    """A JPEG's displayed size from its first SOF segment, turned by an EXIF orientation of 5-8 (as browsers show it)."""
    f.seek(2)
    orientation, scanned = 1, 0
    while scanned < 16 * 1024 * 1024:
        marker = f.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return None
        code = marker[1]
        while code == 0xFF:  # fill bytes
            byte = f.read(1)
            if not byte:
                return None
            code = byte[0]
        if code in (0x01, 0xD8) or 0xD0 <= code <= 0xD7:
            continue  # markers without a length
        length = int.from_bytes(f.read(2), "big")
        if length < 2:
            return None
        scanned += length
        if code == 0xE1 and orientation == 1:
            orientation = _exif_orientation(f.read(length - 2)) or 1
            continue
        if 0xC0 <= code <= 0xCF and code not in (0xC4, 0xC8, 0xCC):
            data = f.read(5)
            if len(data) < 5:
                return None
            height, width = int.from_bytes(data[1:3], "big"), int.from_bytes(data[3:5], "big")
            return (height, width) if orientation in (5, 6, 7, 8) else (width, height)
        f.seek(length - 2, 1)
    return None


# @beacon[
#   id=opc-pane@image_size,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=An image file's width and height from its header alone (PNG IHDR, GIF, WebP VP8/VP8L/VP8X, BMP, JPEG SOF turned by its EXIF orientation), standard library only; None for anything else (an SVG: View measures it once loaded).,
# ]
def image_size(path):
    """(width, height) from the file's header, or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head.startswith(b"\x89PNG\r\n\x1a\n") and head[12:16] == b"IHDR":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP" and len(head) >= 30:
                chunk = head[12:16]
                if chunk == b"VP8 " and head[23:26] == b"\x9d\x01\x2a":
                    return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
                if chunk == b"VP8L" and head[20] == 0x2F:
                    bits = int.from_bytes(head[21:25], "little")
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
                if chunk == b"VP8X":
                    return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
                return None
            if head[:2] == b"BM" and len(head) >= 26:
                return int.from_bytes(head[18:22], "little", signed=True), abs(int.from_bytes(head[22:26], "little", signed=True))
            if head[:2] == b"\xff\xd8":
                return _jpeg_size(f)
    except (OSError, IndexError, ValueError):
        return None
    return None


def file_meta(path: str) -> dict:
    """One file as View needs it before showing it: exists, bytes, mtime, type, width/height, or why not."""
    entry = {"path": path, "url": "/files" + quote(path), "exists": False}
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return {**entry, "error": "no such file"}
    except OSError as error:
        return {**entry, "error": "not readable: " + (error.strerror or type(error).__name__)}
    if stat.S_ISDIR(st.st_mode):
        return {**entry, "error": "is a directory"}
    if not stat.S_ISREG(st.st_mode):
        return {**entry, "error": "not a regular file"}
    if not os.access(path, os.R_OK):
        return {**entry, "error": "not readable"}
    size = image_size(path)
    entry.update(exists=True, bytes=st.st_size, mtime=st.st_mtime, type=mimetypes.guess_type(path)[0] or "application/octet-stream")
    if size and size[0] > 0 and size[1] > 0:
        entry.update(width=size[0], height=size[1])
    return entry


def natural_key(text: str):
    """Names as people read them: digit runs compare as numbers (shot-2 before shot-10), letters case-folded; exact ties
    then by the name as written."""
    parts = [part for part in re.split(r"([0-9]+)", text) if part]
    return [(0, int(part)) if part[0] in "0123456789" else (1, part.casefold()) for part in parts], text


# @beacon[
#   id=opc-pane@list_images,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The files one live gallery line names: the images directly in a folder (a path ending in /, or naming a folder), or every image a glob matches (* and ? in any segment, ** across folders, [ literal), dot-files left out, in natural name order (shot-2 before shot-10; a glob's by whole path, so by folder); no folder allowlist. Raises ValueError naming why (no such folder, not a folder, not readable, not a folder or a glob).,
# ]
def list_images(path: str):
    """(kind, paths) for a folder or glob path; ValueError with the reason a gallery tile shows."""
    image = lambda name: not name.startswith(".") and name.lower().endswith(IMAGE_SUFFIXES)
    if "*" in path or "?" in path:
        segments = path.split("/")
        fixed = next(i for i, segment in enumerate(segments) if "*" in segment or "?" in segment)
        base = "/".join(segments[:fixed]) or "/"
        if not os.path.isdir(base):
            raise ValueError(("no such folder: " if not os.path.exists(base) else "not a folder: ") + base)
        found = [p for p in glob.glob(path.replace("[", "[[]"), recursive=True) if image(os.path.basename(p)) and os.path.isfile(p)]
        return "glob", sorted(found, key=natural_key)
    if not path.endswith("/") and not os.path.isdir(path):
        raise ValueError(("not a folder or a glob: " if os.path.exists(path) else "no such folder: ") + path)
    try:
        with os.scandir(path) as entries:
            found = [entry.path for entry in entries if image(entry.name) and entry.is_file()]
    except FileNotFoundError:
        raise ValueError("no such folder: " + path) from None
    except NotADirectoryError:
        raise ValueError("not a folder: " + path.rstrip("/")) from None
    except OSError as error:
        raise ValueError("not readable: " + path + (" (" + error.strerror + ")" if error.strerror else "")) from None
    return "folder", sorted(found, key=lambda p: natural_key(os.path.basename(p)))


def glimpse_options(options):
    """Validate only the public view overrides (plus the row-list and archives opt-ins); never silently drop an option."""
    if not isinstance(options, dict) or set(options) - {"headings_only", "sort_by", "sort_direction", "recent", "recent_by", "ancestor_notes", "include_rows", "include_archives"}:
        raise ToolError(400, "invalid glimpse options")
    for key, value in options.items():
        if key in ("headings_only", "ancestor_notes", "include_rows", "include_archives"):
            valid = isinstance(value, bool)
        elif key == "sort_by":
            valid = value in ("none", "created", "modified")
        elif key == "sort_direction":
            valid = value in ("asc", "desc")
        elif key == "recent_by":
            valid = value in (None, "created", "modified")
        else:
            valid = isinstance(value, str) and bool(value.strip())
        if not valid:
            raise ToolError(400, f"invalid glimpse option: {key}")
    if "sort_direction" in options and options.get("sort_by") not in ("created", "modified"):
        raise ToolError(400, "sort_direction requires explicit created/modified sort_by")
    return options


def validate_glimpse_value(value, *, estate=False):
    """Inspect public parcel/spec structure for read-only scope; daemon composes it.

    JSON-string forms are inspected too, without rewriting the forwarded value.
    This is not a local render-spec interpreter or tree composer.
    """
    forbidden = {"output_file", "push_to_modal", "target_tab", "operation", "operations", "verb", "method", "tool", "tool_name"}

    def inspect(item):
        if isinstance(item, dict):
            for key, child in item.items():
                lens_algebra = (key == "operation" and item.get("kind") == "merge" and
                                child in ("union", "intersection", "difference") and isinstance(item.get("inputs"), list))
                if (key in forbidden and not lens_algebra) or (key == "mode" and child == "tabs"):
                    raise ToolError(400, "write/modal/tool directive is not permitted in a glimpse read")
                if key == "kind" and child in ("dom", "live_dom"):
                    raise ToolError(400, "live-DOM is not an explicit read scope")
                inspect(child)
        elif isinstance(item, list):
            for child in item:
                inspect(child)

    parsed = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ToolError(400, "value must name an explicit parcel or estate")
        if text == "modal":
            raise ToolError(400, "modal/live-DOM mirror is not an explicit read scope")
        if text.startswith(("{", "[", '"')) and not text.startswith("[ap:"):
            try:
                parsed = strict_json(text)
            except ValueError:
                raise ToolError(400, "invalid JSON render specification") from None
        else:
            return  # A group name or handle; the daemon resolves its identity.
    if isinstance(parsed, str) and parsed.strip():
        validate_glimpse_value(parsed, estate=estate)
        return
    inspect(parsed)
    if isinstance(parsed, list):
        if not estate or not parsed:
            raise ToolError(400, "multiple parcels require kind estate and a nonempty JSON array string")
        for entry in parsed:
            validate_glimpse_value(entry)
        return
    if not isinstance(parsed, dict) or not parsed:
        raise ToolError(400, "value must be a parcel, render specification or estate handle")
    simple = {"group", "dock", "node", "subtree", "tags", "symbols", "lens"}.intersection(parsed)
    if simple:
        if len(simple) != 1:
            raise ToolError(400, "parcel must select exactly one scope")
        key = next(iter(simple))
        allowed = {key, "alias", "title"} | ({"root"} if key in ("tags", "symbols") else set()) | ({"descend", "recursive"} if key == "dock" else set())
        if set(parsed) - allowed:
            raise ToolError(400, "unknown parcel fields")
        if key in ("tags", "symbols"):
            if not isinstance(parsed[key], list) or not parsed[key] or not all(isinstance(v, str) and v for v in parsed[key]) or not isinstance(parsed.get("root"), str) or not parsed["root"]:
                raise ToolError(400, "tags/symbols require a nonempty list and explicit root")
        elif key != "lens" and (not isinstance(parsed[key], str) or not parsed[key].strip()):
            raise ToolError(400, "parcel scope must be a nonempty string")
        for field in ("descend", "recursive"):
            if field in parsed and not isinstance(parsed[field], bool):
                raise ToolError(400, f"{field} must be boolean")
        return
    if "ref" in parsed:
        if (set(parsed) - {"ref", "kind", "how", "descend", "alias", "title"} or
                parsed.get("kind") not in ("dock", "node", "slice_group") or not isinstance(parsed["ref"], str) or not parsed["ref"]):
            raise ToolError(400, "invalid qualified parcel")
        if "descend" in parsed and (parsed["kind"] != "dock" or not isinstance(parsed["descend"], bool)):
            raise ToolError(400, "descend requires a Dock and boolean")
        if "how" in parsed and (parsed["kind"] != "node" or parsed["how"] not in ("note", "subtree")):
            raise ToolError(400, "how requires a node and note/subtree")
        return
    if "spec" in parsed:
        if set(parsed) - {"spec", "alias", "title", "url"}:
            raise ToolError(400, "unknown formal entry fields")
        validate_glimpse_value(parsed["spec"])
        return
    # The authoritative serializer's fields (to_render_spec_blob), so an echoed spec with a row focus round-trips.
    fields = {"kind", "root_uuid", "group_id", "group_name", "lightning", "focus", "match_scope", "descend_policy", "recursive", "sort_by", "sort_direction",
              "since", "recent_by", "headings_only", "ancestor_notes", "full_uuids", "as_markdown", "content_format", "tree_mode"}
    if set(parsed) - fields:
        raise ToolError(400, "unknown render specification fields")
    scoped = bool(parsed.get("root_uuid") or parsed.get("group_id") or parsed.get("group_name") or parsed.get("lightning"))
    if not scoped or parsed.get("kind") not in (None, "raw_root", "slice", "slice_override", "lightning_rod"):
        raise ToolError(400, "render specification requires an explicit scope")


# @beacon[
#   id=opc-pane@dock_depths,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Each listed Dock's depth among the listed Docks, as the extension's Dock tree nests them: dock.list rows come in Workflowy visual (depth-first) order, each with its ancestor path ending in its own name, so a Dock sits under the nearest earlier Dock whose path is a proper prefix of its own; a row without a usable path is a top-level Dock.,
# ]
def dock_depths(items):
    """Depth of each Dock row among the listed Docks, from the rows' visual order and ancestor paths."""
    stack, depths = [], []
    for item in items:
        path = item.get("path") if isinstance(item, dict) else None
        path = tuple(str(part).strip() for part in path) if isinstance(path, list) and path else None
        while stack and not (path and len(stack[-1]) < len(path) and path[:len(stack[-1])] == stack[-1]):
            stack.pop()
        depths.append(len(stack))
        if path:
            stack.append(path)
    return depths


def glimpse_catalog_rows(result, key):
    """Normalize daemon inventories without changing their visual order; a Dock row also carries its depth and its
    favorite/local marks (when the daemon gives them)."""
    if isinstance(result, str):
        result = strict_json(result)
    if isinstance(result, dict) and result.get("success") is False:
        raise GlimpseError(str(result.get("error") or "Workflowy inventory failed"))
    source_key = "slice_groups" if key == "groups" else "docks"
    if not isinstance(result, dict) or not isinstance(result.get(source_key), list):
        raise GlimpseError(f"Workflowy {key} inventory has an unexpected shape")
    rows = []
    for item in result[source_key]:
        if not isinstance(item, dict):
            raise GlimpseError(f"Workflowy {key} inventory row has an unexpected shape")
        handle = item.get("id") or item.get("dock_handle")
        name = item.get("name") or item.get("topic")
        if not isinstance(handle, str) or not isinstance(name, str):
            raise GlimpseError(f"Workflowy {key} inventory row lacks handle/name")
        row = {"handle": handle, "name": name}
        if isinstance(item.get("description"), str):
            row["description"] = view_root_description(item["description"])
        # dock.list detail=full marks each Dock favorite and/or local: the pickers show ⭐ / Ⓛ from these.
        for mark, field in (("favorite", "is_favorite"), ("local", "is_local")):
            if key == "docks" and isinstance(item.get(field), bool):
                row[mark] = item[field]
        rows.append(row)
    if key == "docks":
        for row, depth in zip(rows, dock_depths(result[source_key])):
            row["depth"] = depth
    return rows


def glimpse_notices(reply):
    """Preserve explicit notices plus finalizer status lines beside the exact row-envelope Markdown."""
    lines = list(reply["notices"]) if isinstance(reply.get("notices"), list) else []
    warning = reply.get("archive_warning")
    if isinstance(warning, str):
        lines += [line for line in warning.split("\n") if line.strip()]
    corrections = reply.get("resolved_corrections")
    for entry in corrections if isinstance(corrections, list) else []:
        if isinstance(entry, dict):
            lines.append(f"resolved: {entry.get('short', '')} {entry.get('name', '')} (corrected from {entry.get('supplied', '')})")
    left_out = reply.get("archives_left_out")
    if isinstance(left_out, dict) and isinstance(left_out.get("line"), str) and left_out["line"].strip():
        lines.append(left_out["line"])
    return lines


def glimpse_archives_left_out(reply):
    """How many archived subtrees the daemon left out (a typed count or the row envelope's footer count), else None:
    View offers include_archives in one tap from it."""
    left_out = reply.get("archives_left_out")
    count = left_out.get("count") if isinstance(left_out, dict) else left_out
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else None


def _server_compat(httpd, c0, c1):
    """Compare immutable source snapshots per request, reusing C0's once-per-process parsed import closure.

    C0's static AST import closure is an immutable property of the running process's bound
    published snapshot (not a cache of changing state); loaded sys.modules and the file
    comparison against C1 are read live on each request without App state caches.
    """
    if c0["commit"] == c1["commit"]:
        return _ServerCompat(True, (), False)
    root0, root1 = pathlib.Path(c0["root"]), pathlib.Path(c1["root"])
    files = _compute_server_python_closure(root0, httpd=httpd)
    files |= frozenset("transcription-pane/" + path.name
                       for path in (root1 / "transcription-pane").glob("*.py"))
    files |= frozenset("manager-v2/" + path.name
                       for root in (root0, root1)
                       for path in (root / "manager-v2").glob("*.py"))
    changed = tuple(sorted(rel for rel in files if not _files_equal(root0 / rel, root1 / rel)))
    return _ServerCompat(not changed, changed,
                         _companion_browser_changed(root0, root1) if changed else False)


def _nexus_renderer_changed(httpd, n0, n1):
    return n0["commit"] != n1["commit"] and _dir_trees_differ(
        pathlib.Path(n0["root"]) / "workflowy-glimpse-cache",
        pathlib.Path(n1["root"]) / "workflowy-glimpse-cache")


def _view_root_metadata(factory):
    def metadata(kind, handle):
        client = factory()
        if kind == "node":
            reply = client.call("node", "scry", {"root_handle": handle, "depth": 0,
                "size_limit": 1, "allow_anchor_dock": True})
        else:
            reply = client.call("slice_group", "get", {"group_handle": handle})
        data = strict_json(reply) if isinstance(reply, str) else reply
        if not isinstance(data, dict) or data.get("error") or data.get("success") is False:
            raise GlimpseError("root metadata read failed")
        node = data.get("root" if kind == "node" else "slice_group")
        if not isinstance(node, dict) or not isinstance(node.get("name"), str):
            raise GlimpseError("root metadata not recorded")
        return node["name"], node.get("note" if kind == "node" else "description") or ""
    return metadata


def _project_opencode_models(raw):
    """Project live OpenCode GET /api/model entries into exact native identity + variants; fail closed on bad shape."""
    if not isinstance(raw, list):
        raise ValueError("OpenCode /api/model payload must be a list")
    out = []
    seen = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("OpenCode /api/model entry must be an object")
        if entry.get("enabled") is False:
            continue
        raw_prov = entry.get("providerID")
        raw_id = entry.get("id")
        if not isinstance(raw_prov, str) or not isinstance(raw_id, str):
            raise ValueError("OpenCode /api/model entry missing string providerID or id")
        provider_id = raw_prov.strip()
        model_id = raw_id.strip()
        if not provider_id or "/" in provider_id or "#" in provider_id or not model_id or "#" in model_id:
            raise ValueError(f"OpenCode /api/model entry has invalid providerID/id: {raw_prov!r}/{raw_id!r}")
        ref = f"{provider_id}/{model_id}"
        # Confirm exact round-trip through the one shared Model.Ref parser.
        oc_client.parse_model_ref(ref)
        if ref in seen:
            continue
        seen.add(ref)
        raw_name = entry.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else model_id
        raw_variants = entry.get("variants")
        variants = []
        if raw_variants is not None:
            if not isinstance(raw_variants, list):
                raise ValueError(f"OpenCode /api/model entry {ref!r} has non-list variants")
            seen_v = set()
            for v in raw_variants:
                if not isinstance(v, dict) or not isinstance(v.get("id"), str) or not v["id"].strip():
                    raise ValueError(f"OpenCode /api/model entry {ref!r} has invalid variant entry")
                vid = v["id"].strip()
                if vid not in seen_v:
                    seen_v.add(vid)
                    variants.append(vid)
        out.append({
            "providerID": provider_id,
            "id": model_id,
            "ref": ref,
            "name": name,
            "variants": variants,
        })
    return out


def opencode_json(method, path, body=None):
    request = urllib.request.Request(transport_routes.opencode_base() + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": auth_header(), "Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(request) as response:
        return json.loads(response.read())


import urllib.request
import urllib.error

_session_pins = SessionPins()
_showcase = Showcase()
_bookmarks = bookmarks.Bookmarks()
_session_notes = SessionNotes()
_item_stars = ItemStars()
_view_roots = ViewRoots()
_marks = marks.Registry({
    "stars": marks.StarsKind(_session_pins),
    "showcase": marks.ShowcaseKind(_showcase),
    "bookmarks": marks.BookmarksKind(_bookmarks),
    "session-notes": marks.SessionNotesKind(_session_notes),
    "view-roots": marks.ViewRootsKind(_view_roots, metadata=lambda: _view_root_metadata(GlimpseClient)),
    "item-favorites": marks.ItemFavoritesKind(_item_stars),
})
_first_messages = claude_launch.FirstMessages()
_history_archive = HistoryArchive()
_read_aloud = ReadAloudStore()
_read_aloud_settings = ReadAloudSettings(config=_read_aloud.config)
_opencode_conversation = OpenCodeConversation()
_claude_native_reader = ClaudeReader()
_claude_reader = claude_live.ClaudeFacade(_claude_native_reader, names=claude_launch.SessionNames())
_boom = boom_bridge.BoomBridge()
_tokens = pane_tokens.PaneTokens()
_standing = standing_agents.StandingAgents()
_backup = backup_status.BackupStatus()
_native = native_status.NativeStatus()
_desk = desk_history.DeskHistory()
_accounts_switch = claude_accounts.AccountSwitch()
_chatgpt_switch = chatgpt_switch.ChatGptSwitch()
_renewals = claude_renewal.LoginRenewals()


class Handler(BaseHTTPRequestHandler):
    server_version = "manager-app/2"


    def log_message(self, fmt, *args):  # quiet: only errors reach the log
        pass


    def log_request(self, code="-", size="-"):  # send_response's hook, quiet: every reply's status for _route's timing
        self._reply_status = int(code) if isinstance(code, int) else None


    def _send(self, code: int, body: bytes, ctype: str = "application/json", cors: bool | str = False,
              cache_control: str = "no-store", headers: dict | None = None):
        gzipped = self._gzip_accepted(ctype, body)
        if gzipped:
            body = gzip.compress(body, compresslevel=6, mtime=0)
        # Cloudflare replaces an origin 502 or 504 with its own HTML page, so the App's JSON (the actual
        # cause) never reaches the browser. Every reply passes here: send those as 503, which passes through.
        if code in (502, 504):
            code = 503
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        if getattr(self, "_view_timing_trace", None):
            self.send_header("X-View-Trace", self._view_timing_trace)
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors if isinstance(cors, str) else "*")
        vary = ", ".join(name for name, on in (("Origin", bool(cors) and isinstance(cors, str)), ("Accept-Encoding", gzipped)) if on)
        if vary:
            self.send_header("Vary", vary)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
            self._reply_bytes = (getattr(self, "_reply_bytes", None) or 0) + len(body)


    def _gzip_accepted(self, ctype: str, body: bytes) -> bool:
        """An ordinary pane JSON answer worth compressing, to a request whose Accept-Encoding takes gzip."""
        route = urlsplit(getattr(self, "path", "") or "").path
        if (len(body) < GZIP_MIN_BYTES or ctype.split(";")[0].strip().lower() != "application/json"
                or not route.startswith("/api/") or route.endswith("/events")):
            return False
        headers = getattr(self, "headers", None)
        for item in ((headers.get("Accept-Encoding") if headers is not None else None) or "").split(","):
            name, _, params = item.partition(";")
            if name.strip().lower() in ("gzip", "x-gzip"):
                q = re.search(r"\bq\s*=\s*([0-9.]+)", params)
                try:
                    return q is None or float(q.group(1)) > 0
                except ValueError:
                    return False
        return False


    def _bounded_json(self, limit):
        length = self.headers.get("Content-Length", "")
        duplicate_lengths = hasattr(self.headers, "get_all") and len(self.headers.get_all("Content-Length", [])) != 1
        if self.headers.get("Transfer-Encoding") or duplicate_lengths or not re.fullmatch(r"[0-9]{1,10}", length):
            raise ToolError(400, "a bounded Content-Length JSON body is required")
        n = int(length)
        if limit is not None and n > limit:
            raise ToolError(413, "request body exceeds size bound")
        raw = self.rfile.read(n)
        if len(raw) != n:
            raise ToolError(400, "incomplete JSON body")
        try:
            return strict_json(raw)
        except (ValueError, UnicodeError, RecursionError) as e:
            raise ToolError(400, "invalid JSON body") from e


    def _showcase_route(self, query):
        """Set/unset a visual-only 📌 pin in the Library showcase store with its WSL lock."""
        store = getattr(self.server, 'showcase', None) or _showcase
        try:
            self._request_door()
            if self.command == 'GET':
                if query:
                    raise ReaderError(400, 'schema', 'showcase takes no query')
                return self._json(200, {'schemaVersion': 1, 'showcase': store.all()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'showcase is GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON showcase request only')
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)
                    or set(args) != {'schemaVersion', 'key', 'pinned'} or type(args['pinned']) is not bool):
                raise ReaderError(400, 'schema', 'a showcase pin needs exactly schemaVersion 1, key and pinned true|false')
            try:
                store.set(args['key'], args['pinned'])
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, {'schemaVersion': 1, 'showcase': store.all()})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'showcase store write failed'})


    def _bookmarks_route(self, query):
        """Shared live/History 🔖 marks; all persistence belongs to Bookmarks."""
        store = getattr(self.server, 'bookmarks', None) or _bookmarks
        try:
            self._request_door()
            if self.command == 'GET':
                if query:
                    raise ReaderError(400, 'schema', 'bookmarks takes no query')
                return self._json(200, {'schemaVersion': 1, 'bookmarks': store.all()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'bookmarks is GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON bookmark request only')
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)
                    or set(args) != {'schemaVersion', 'key', 'pinned'} or type(args['pinned']) is not bool):
                raise ReaderError(400, 'schema', 'a bookmark needs exactly schemaVersion 1, key and pinned true|false')
            try:
                store.set(args['key'], args['pinned'])
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, {'schemaVersion': 1, 'bookmarks': store.all()})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'bookmark store write failed'})


    def _session_notes_route(self, query):
        """Shared live/History session notes; all persistence belongs to SessionNotes."""
        store = getattr(self.server, 'session_notes', None) or _session_notes
        try:
            self._request_door()
            if self.command == 'GET':
                if query:
                    try:
                        q = parse_qs(query, strict_parsing=True, keep_blank_values=True)
                        if set(q) != {'key', 'versions'} or q['versions'] != ['1'] or len(q['key']) != 1:
                            raise ValueError('session notes take no query, or key= with versions=1')
                        return self._json(200, store.note_versions(q['key'][0]))
                    except ValueError as error:
                        raise ReaderError(400, 'schema', str(error)) from None
                return self._json(200, {'schemaVersion': 1, 'notes': store.all()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'session notes are GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON session note request only')
            args = self._bounded_json(128 * 1024)
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)):
                raise ReaderError(400, 'schema', 'a session note needs schemaVersion 1, key and note or text')
            try:
                reply = store.save_note(args['key'], {f: v for f, v in args.items() if f not in ('schemaVersion', 'key')})
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, reply)
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'session note store write failed'})


    def _item_favorites(self):
        """The one item-favorites kind this server writes through. Never constructs a second ItemStars."""
        injected = getattr(self.server, 'item_stars', None)
        registry = getattr(self.server, 'marks', None) or _marks
        kind = None
        try:
            kind = registry.kind('item-favorites')
        except marks.MarkError:
            kind = None
        if injected is not None and (kind is None or kind.store is not injected):
            bound = getattr(self.server, '_item_favorites_bound', None)
            if bound is None or bound.store is not injected:
                bound = marks.ItemFavoritesKind(injected)
                self.server._item_favorites_bound = bound
            return bound
        if kind is not None:
            return kind
        return marks.ItemFavoritesKind(_item_stars)


    def _item_stars_route(self, path, query):
        """☆ items: one saved copy and star/unstar/note (including atomic unstar + empty note), plus read-only lookup."""
        store = self._item_favorites().store
        try:
            self._request_door()
            if self.command == 'GET' and path.endswith('/note-context'):
                return self._item_note_context(store, query)
            if self.command == 'GET':
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
                    allowed = ({'key'}, {'key', 'reader'}) if path.endswith('/resolve') else (
                        {'key'}, {'key', 'versions'}, {'rev'}, {'uncached'}, {'rev', 'uncached'}, set())
                    if set(q) not in allowed or any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                    if 'key' in q:
                        item_keys.parse(q['key'][0])
                    if 'versions' in q and q['versions'] != ['1']:
                        raise ValueError()
                    reader = json.loads(q['reader'][0]) if 'reader' in q else None
                    if reader is not None:
                        if not isinstance(reader, dict) or set(reader) != {'backend', 'address'}:
                            raise ValueError()
                        backend, address = reader['backend'], reader['address']
                        if not isinstance(address, list):
                            raise ValueError()
                        item_keys.read_ref(item_keys.make_ref(backend, address, 0))
                        if len(address) != (2 if backend in ('claude', 'antigravity') else 1):
                            raise ValueError()
                except (ValueError, TypeError):
                    raise ReaderError(400, 'schema', 'item stars take one key=, one rev= or no query; resolve also takes a destination reader') from None
                if path.endswith('/resolve'):
                    return self._json(200, self._item_resolve(store, q['key'][0], reader))
                if 'versions' in q:
                    return self._json(200, store.note_versions(q['key'][0]))
                if 'key' in q:
                    entry, state = store.get(q['key'][0])
                    if entry is None:
                        raise ReaderError(404, 'missing', 'no saved item for that key')
                    try:
                        saved = store.body(q['key'][0])
                    except CaptureError as error:
                        payload = {'schemaVersion': 1, 'status': error.status, 'error': str(error)}
                        live = self._labelled_live(q['key'][0])
                        if live:
                            payload['liveCopy'] = live
                        return self._json(error.code, payload)
                    return self._json(200, {'schemaVersion': 1, 'key': q['key'][0], 'starred': state == 'active',
                                            'entry': entry, 'body': saved})
                try:
                    revision, stars, notes, noted = store.snapshot()
                except OSError as error:
                    raise ReaderError(502, 'read-failure', str(error)) from None
                if q.get('uncached') != ['1'] and q.get('rev') == [revision]:
                    return self._json(200, {'schemaVersion': 1, 'revision': revision, 'unchanged': True})
                return self._json(200, {'schemaVersion': 1, 'revision': revision, 'stars': stars,
                                        'retainedNotes': notes, 'retainedNoted': noted})
            if self.command != 'POST' or path.endswith(('/resolve', '/note-context')):
                raise ReaderError(405, 'method', 'item stars is GET or POST only; resolve and note-context are GET only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON item-star request only')
            args = self._bounded_json(128 * 1024)  # a 16,000-character note, whatever its script
            if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int or args['schemaVersion'] != 1
                    or not isinstance(args.get('key'), str)):
                raise ReaderError(400, 'schema', 'an item star needs schemaVersion 1 and key')
            fields = set(args) - {'schemaVersion', 'key'}
            try:
                if fields in ({'ref', 'starred'}, {'ref', 'starred', 'label'}) and args['starred'] is True and isinstance(args['ref'], str):
                    entry, saved = store.star(args['key'], lambda: self._item_capture(args['key'], args['ref'], args.get('label')))
                    reply = {'entry': entry, 'saved': saved}
                elif fields == {'starred'} and args['starred'] is True:
                    # The ★ list's Star again: no row to read, so only a retained (or active) star comes back.
                    def never_saved():
                        raise CaptureError(404, 'missing', 'that item is not in the ★ history; star it in its conversation')
                    entry, saved = store.star(args['key'], never_saved)
                    reply = {'entry': entry, 'saved': saved}
                elif fields in ({'starred'}, {'ref', 'starred'}, {'starred', 'note'}) and args['starred'] is False:
                    if 'note' in fields and args['note'] != '':
                        raise ValueError('combined unstar only takes an empty note')
                    if 'note' in fields:
                        reply = store.unstar(args['key'], delete_note=True, snapshot=True)
                        reply['entry'] = None  # the established combined-unstar envelope
                        return self._json(200, reply)
                    store.unstar(args['key'])
                    reply = {'entry': None}
                elif fields & {'note', 'text'} and fields <= note_saves.FIELDS:
                    # An active or a retained (unstarred) entry; a key never saved needs its star first.
                    return self._json(200, store.save_note(args['key'], {f: args[f] for f in fields}))
                else:
                    raise ValueError('an item star is {key, ref, starred: true[, label]}, {key, starred: true} (restore), '
                                     '{key, starred: false[, note: ""]} or {key, note}')
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
            return self._json(200, {'schemaVersion': 1, 'key': args['key'], **reply,
                                    'revision': store.revision(), 'stars': store.all(),
                                    'retainedNotes': store.retained_notes(), 'retainedNoted': store.retained_noted()})
        except CaptureError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': 'item store write failed'})


    def _marks_route(self, kind, query):
        """One route for every mark kind; the kind (marks.py) addresses, reads, validates and writes its documents."""
        registry = getattr(self.server, 'marks', None) or _marks
        try:
            self._request_door()
            handler = self._item_favorites() if kind == 'item-favorites' else registry.kind(kind)
            if self.command == 'GET':
                try:
                    q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
                    if any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, 'schema', 'marks take single-valued query fields') from None
                args = marks.Query({name: values[0] for name, values in q.items()})
                if 'versions' in args:
                    if set(args) != {'key', 'versions'} or args['versions'] != '1' or not hasattr(handler, 'note_versions'):
                        raise ReaderError(400, 'schema', 'note versions take exactly key= and versions=1 on a note kind')
                    return self._json(200, handler.note_versions(args['key']))
                uncached = args.get('uncached') == '1'
                paging = {name: args[name] for name in ('after', 'limit') if name in args} if kind == 'item-favorites' else {}
                revision = args.get('rev') if kind == 'item-favorites' or not uncached else None
                return self._json(200, handler.read(handler.shard_of(args), revision,
                                                    uncached=uncached, **paging))
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'marks are GET or POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON mark request only')
            body = self._bounded_json(handler.body_limit)
            if kind == 'item-favorites':
                marks.bind_item_capture(lambda key, ref, label: self._item_capture(key, ref, label))
            try:
                return self._json(200, handler.write(handler.shard_of(body), body))
            finally:
                if kind == 'item-favorites':
                    marks.bind_item_capture(None)
        except MarkMigrationPendingError as error:
            return self._json(503, {'schemaVersion': 1, 'status': 'mark_migration_pending', 'error': str(error)},
                              headers={'Retry-After': '5'})
        except marks.MarkError as error:
            body = {'schemaVersion': 1, 'status': error.status, 'error': str(error)}
            extra = getattr(error, 'payload', None)
            if extra:
                body.update(extra)
            headers = None
            return self._json(error.code, body, headers=headers)
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'read-failure', 'error': f'{kind} store write failed'})


    def _dictation_trace(self):
        """The page recorder's own trace riding on a chunk (X-Dictation-Trace: URI-encoded JSON object, at most 16 KiB),
        or None. Diagnostics only (Leg 3: the recorder writes its own trace to the server, Dan is never asked): an absent,
        oversized or unreadable one is ignored and never stops a transcription."""
        raw = self.headers.get('X-Dictation-Trace')
        if not raw or len(raw) > 16384:
            return None
        try:
            value = json.loads(unquote(raw))
        except (ValueError, TypeError):
            return None
        return value if isinstance(value, dict) else None


    def _dictation_route(self, query):
        """🎙: the page's recording in, its words out; ElevenLabs and its key belong to dictation.py."""
        engine = getattr(self.server, 'dictation', None) or dictation
        try:
            self._request_door()
            if query:
                raise ReaderError(400, 'schema', '/api/dictation takes no query')
            if self.command == 'GET':
                return self._json(200, {'schemaVersion': 1, **engine.status()})
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'dictation is GET or POST only')
            if self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'audio/wav':
                raise ReaderError(403, 'origin', 'same-origin audio/wav dictation only')
            length = self.headers.get('Content-Length', '')
            if (self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1
                    or not re.fullmatch(r'[0-9]{1,10}', length)):
                raise ReaderError(400, 'schema', 'a bounded Content-Length audio body is required')
            if int(length) > engine.BODY_LIMIT:
                raise ReaderError(413, 'body-limit', 'the recording is too large to transcribe in one go')
            data = self.rfile.read(int(length))
            if len(data) != int(length):
                raise ReaderError(400, 'schema', 'incomplete audio body')
            trace = self._dictation_trace()
            return self._json(200, {'schemaVersion': 1, **engine.transcribe(data, **({'trace': trace} if trace else {}))})
        except dictation.DictationError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error),
                                           'saved': error.saved})
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error), 'saved': None})


    def _boom_route(self, query):
        """💥 Boom keeps its bridge ownership and returns the shared structured HTTP failure envelope."""
        try:
            self._request_door()
            if self.command != 'POST':
                raise ToolError(405, 'Boom is POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ToolError(403, 'same-origin JSON Boom request only')
            bridge = getattr(self.server, 'boom', None) or _boom
            reply = bridge.answer(self._bounded_json(boom_bridge.BODY_LIMIT))
            if reply is None:
                return None  # nobody is listening any more; the child keeps its payload for the next ask
            return self._glimpse_json(*reply)
        except boom_bridge.BoomError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})


    def _tokens_route(self, query):
        """📊 Tokens: the browser's body only; the ledger, its path and every query belong to pane_tokens."""
        try:
            self._request_door()
            if self.command != 'POST':
                raise ToolError(405, 'Tokens is POST only')
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ToolError(403, 'same-origin JSON Tokens request only')
            owner = getattr(self.server, 'tokens', None) or _tokens
            reply = owner.answer(self._bounded_json(pane_tokens.BODY_LIMIT))
            if reply is None:
                return None  # nobody is listening any more; the read finishes and is kept for the next ask
            return self._glimpse_json(*reply)
        except pane_tokens.TokensError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': 'error', 'error': str(error)})


    # @beacon[
    #   id=opc-read-aloud@Handler._read_aloud_route,
    #   slice_labels=opc-pane,opc-read-aloud,
    #   kind=ast,
    #   comment=HTTP router for Read Aloud API routes: GET settings/item/context and POST settings/test/catalog, item, cue, audio. Today /context accepts only backend=claude&targetRef or backend=opencode&id (+ before) and returns 400 for phone Claude id and all antigravity (Neon) calls before reaching self._source(sid) and note_context.before.,
    # ]
    def _read_aloud_route(self, path, query):
        def fail(code, status, error):
            return self._json(code, {"schemaVersion": 1, "backend": "read-aloud", "status": status, "error": error})
        try:
            self._request_door()
            store = getattr(self.server, "read_aloud", _read_aloud)
            settings = getattr(self.server, "read_aloud_settings", _read_aloud_settings)
            if self.command == "GET" and path == "/api/read-aloud/settings":
                if query:
                    return fail(400, "schema", "settings takes no query")
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud", **settings.view()})
            if self.command == "GET" and path in ("/api/read-aloud/context", "/api/read-aloud/item"):
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=8)
                    if any(len(v) != 1 or not v[0] or len(v[0]) > 4096 for v in q.values()):
                        raise ValueError()
                    q = {k: v[0] for k, v in q.items()}
                except ValueError:
                    return fail(400, "schema", "one value per read-aloud query field")
                if path == "/api/read-aloud/item":
                    since = q.pop("since", None)
                    if since is not None and not re.fullmatch(r"[0-9]+", since):
                        return fail(400, "schema", "since must be a nonnegative integer part count")
                    if set(q) != {"backend", "conversation", "message", "part"}:
                        return fail(400, "schema", "item needs backend, conversation, message and part")
                    return self._json(200, {"schemaVersion": 1, "backend": "read-aloud",
                                            **store.get(q, since=int(since) if since is not None else None)})
                mode = q.get("historyMode", "whole")
                budget = q.get("budgetBytes", "51200")
                if mode not in ("whole", "budgeted") or not re.fullmatch(r"[0-9]{1,7}", budget):
                    return fail(400, "schema", "historyMode whole|budgeted and an integer budgetBytes")
                budget = int(budget)
                req_backend = q.get("backend")
                if req_backend == "claude":
                    if set(q) - {"backend", "targetRef", "before", "historyMode", "budgetBytes"} or "targetRef" not in q or "before" not in q:
                        return fail(400, "schema", "context needs backend=claude&targetRef or backend=opencode&id, and before")
                    sid = q["targetRef"]
                elif req_backend == "opencode":
                    if set(q) - {"backend", "id", "before", "historyMode", "budgetBytes"} or "id" not in q or "before" not in q:
                        return fail(400, "schema", "context needs backend=claude&targetRef or backend=opencode&id, and before")
                    sid = q["id"]
                else:
                    return fail(400, "schema", "context needs backend=claude&targetRef or backend=opencode&id, and before")
                backend, address, facts = self._source(sid)
                context_key = (address[0] if backend == "history" else facts["engine"] + ":" + facts["id"])
                key = item_keys.message_key(context_key, q["before"])
                if key is None:
                    return fail(400, "schema", "invalid message key")
                span = note_context.find(key, backend, address, self._item_read_page)
                if span is None:
                    return fail(404, "not_found", "message not in conversation")
                text, boundaries, users = note_context.before(
                    self._item_read_page, backend, address, span[0], mode, budget)
                excluded = 0
                body = json.dumps({"schemaVersion": 1, "backend": "read-aloud", "source": q["backend"], "status": "stored",
                                   "text": text, "historyBoundaries": boundaries, "turns": len(boundaries), "users": users,
                                   "bytes": len(text.encode("utf-8")), "historyMode": mode, "excluded": excluded,
                                   "readAt": int(time.time() * 1000)}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(body) > TOOL_UPSTREAM_LIMIT:
                    return fail(413, "response-limit", "this conversation's context exceeds 16 MiB; not cropped")
                return self._send(200, body)
            posts = ("/api/read-aloud/item", "/api/read-aloud/audio", "/api/read-aloud/cue", "/api/read-aloud/settings",
                     "/api/read-aloud/settings/test", "/api/read-aloud/settings/catalog")
            if self.command != "POST" or path not in posts:
                return fail(405 if path in posts + ("/api/read-aloud/context",) else 404,
                            "method", "read aloud: GET context/item/settings, POST item/audio/cue/settings[/test|/catalog]")
            if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                return fail(403, "origin", "same-origin JSON read-aloud request only")
            body = self._bounded_json(2 * 1024 * 1024)
            if not isinstance(body, dict) or body.get("schemaVersion") != 1 or type(body.get("schemaVersion")) is not int:
                return fail(400, "schema", "schemaVersion 1 required")
            if path == "/api/read-aloud/settings":
                if not set(body) - {"schemaVersion"} or set(body) - {"schemaVersion", "apiKey", "voiceId", "voiceName", "modelId",
                                                                    "rewriteProvider", "rewriteModel", "rewriteThinking"}:
                    return fail(400, "schema", "settings saves apiKey, voiceId (+voiceName), modelId, rewriteProvider (+rewriteModel) or rewriteThinking")
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud", **settings.update(body)})
            if path in ("/api/read-aloud/settings/test", "/api/read-aloud/settings/catalog"):
                if set(body) != {"schemaVersion"}:
                    return fail(400, "schema", "test and catalog take only schemaVersion")
                result = settings.test() if path.endswith("/test") else settings.refresh()
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud", **result})
            if path == "/api/read-aloud/item":
                if set(body) - {"schemaVersion", "key", "sourceHash", "text", "meta", "run", "segment", "done", "since"} or \
                        not {"key", "sourceHash", "text"} <= set(body):
                    return fail(400, "schema", "save needs key, sourceHash, text, optional meta, and run/segment/done for one pass")
                return self._json(200, {"schemaVersion": 1, "backend": "read-aloud",
                                        **store.save(body["key"], body["sourceHash"], body["text"], body.get("meta"),
                                                     run=body.get("run"), segment=body.get("segment"),
                                                      done=body.get("done", True), since=body.get("since"))})
            if path == "/api/read-aloud/cue":
                if set(body) != {"schemaVersion", "text"}:
                    return fail(400, "schema", "cue needs exactly schemaVersion and text (at most 240 characters)")
                data, cached, seconds = store.cue(body["text"])
            else:
                if set(body) - {"schemaVersion", "id", "chunk", "generation", "voiceId"} or not {"id", "chunk"} <= set(body):
                    return fail(400, "schema", "audio needs schemaVersion, id, chunk and optional generation or voiceId")
                if "voiceId" in body and (not isinstance(body["voiceId"], str) or not VOICE_ID.fullmatch(body["voiceId"])):
                    return fail(400, "schema", "audio voiceId is an ElevenLabs voice id")
                if "generation" in body:
                    if not isinstance(body["generation"], dict):
                        return fail(400, "schema", "audio generation needs createdAt and sourceHash")
                    data, cached, seconds = store.audio(body["id"], body["chunk"], generation=body["generation"],
                                                        voice_id=body.get("voiceId"))
                else:
                    data, cached, seconds = store.audio(body["id"], body["chunk"], voice_id=body.get("voiceId"))
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Read-Aloud-Cached", "1" if cached else "0")
            self.send_header("X-Read-Aloud-Seconds", str(seconds))
            self.end_headers()
            self.wfile.write(data)
        except HistoryRequestGone:
            self.close_connection = True
            return
        except ReadAloudError as e:
            return fail(e.code, e.status, str(e))
        except ReaderError as e:
            return fail(e.code, e.status, str(e))
        except ToolError as e:
            return fail(e.code, "schema", str(e))
        except (OSError, ValueError, UnicodeError) as e:
            return fail(502, "read-failure", "read aloud failed: " + type(e).__name__)


    def _standing_agents_route(self, path, query):
        """🎛️ 📥 Standing agents: fixed readings only; the commands and children belong to standing_agents."""
        try:
            self._request_door()
            log = path == "/api/standing-agents/inbox-log"
            if path != "/api/standing-agents" and not log:
                raise ToolError(404, "unknown standing-agents route")
            if self.command != "GET":
                raise ToolError(405, "standing agents are GET only")
            try:
                q = parse_qs(query, strict_parsing=True, max_num_fields=4) if query else {}
            except ValueError:
                raise ToolError(400, "invalid standing-agents query") from None
            allowed = {"refresh", "since"} if log else {"refresh"}
            if set(q) - allowed or any(len(v) != 1 for v in q.values()) or q.get("refresh", ["1"]) != ["1"]:
                raise ToolError(400, "standing agents take only refresh=1" + (" and since=24h|7d|all" if log else ""))
            owner = getattr(self.server, "standing_agents", None) or _standing
            if log:
                reply = owner.inbox_log(q.get("since", ["24h"])[0])
            else:
                reply = owner.status()
            if reply is None:
                return None  # nobody is listening any more; the reading is kept for the next ask
            return self._glimpse_json(*reply)
        except standing_agents.StandingError as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})


    def _desk_history_route(self, query):
        """⚖️ The Desk's decisions: one window or one ruling; the child belongs to desk_history."""
        try:
            self._request_door()
            if self.command != "GET":
                raise ToolError(405, "the Desk's history is GET only")
            try:
                q = parse_qs(query, strict_parsing=True, max_num_fields=4) if query else {}
            except ValueError:
                raise ToolError(400, "invalid Desk history query") from None
            if (set(q) - {"since", "id", "refresh"} or any(len(v) != 1 for v in q.values())
                    or q.get("refresh", ["1"]) != ["1"] or ("id" in q and "since" in q)):
                raise ToolError(400, "the Desk's history takes since=1h|6h|24h|7d|all or id=DR-YYYYMMDD-NNN, and refresh=1")
            owner = getattr(self.server, "desk_history", None) or _desk
            if "id" in q:
                reply = owner.history(id=q["id"][0], refresh="refresh" in q)
            else:
                reply = owner.history(q.get("since", ["24h"])[0], refresh="refresh" in q)
            if reply is None:
                return None  # nobody is listening any more; the reading is kept for the next ask
            return self._glimpse_json(*reply)
        except desk_history.DeskHistoryError as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})


    def _desk_explain_route(self, query):
        """Ask the Desk for a report, never for an arbitrary command or a ruling change."""
        try:
            self._request_door()
            if self.command != 'POST':
                raise ToolError(405, "the Desk's report action is POST only")
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ToolError(403, "same-origin JSON Desk report request only")
            body = self._bounded_json(None)
            if (not isinstance(body, dict) or set(body) != {'schemaVersion', 'id', 'socket'}
                    or type(body.get('schemaVersion')) is not int or body['schemaVersion'] != 1
                    or not isinstance(body.get('id'), str) or not isinstance(body.get('socket'), str)):
                raise ToolError(400, "the Desk's report action takes schemaVersion 1, ruling id and socket")
            from published_source import stable_entry
            command = ["/bin/bash", str(stable_entry("scripts/oc.sh", origin=__file__)),
                       "desk", "explain", body["id"], "--start", "--socket", body["socket"], "--json"]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise ReaderError(503, "desk_explain_failed", result.stderr.strip() or result.stdout.strip())
            return self._glimpse_json(200, strict_json(result.stdout))
        except desk_history.DeskHistoryError as error:
            return self._json(error.code, {'schemaVersion': 1, 'ok': False, 'error': str(error)})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {'schemaVersion': 1, 'ok': False, 'error': str(error)})


    def _backup_status_route(self, query):
        """💾 The backup's state for the warning box: one fixed reading; the children belong to backup_status."""
        try:
            self._request_door()
            if self.command != "GET":
                raise ToolError(405, "the backup status is GET only")
            if query:
                raise ToolError(400, "the backup status takes no query")
            owner = getattr(self.server, "backup_status", None) or _backup
            reply = owner.status()
            if reply is None:
                return None  # nobody is listening any more; a good reading is kept for the next ask
            return self._json(*reply)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})


    def _native_status_route(self, query):
        """🧬 Runtime compatibility for the title-bar item: one fixed reading; the child belongs to native_status."""
        try:
            self._request_door()
            if self.command != "GET":
                raise ToolError(405, "the native status is GET only")
            if query:
                raise ToolError(400, "the native status takes no query")
            owner = getattr(self.server, "native_status", None) or _native
            reply = owner.status()
            if reply is None:
                return None  # nobody is listening any more; a good reading is kept for the next ask
            return self._json(*reply)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False, "error": str(error)})


    def _claude_accounts_route(self, path, query):
        accounts = getattr(self.server, 'claude_accounts', _accounts_switch)
        if path not in ('/api/claude/accounts', '/api/claude/account-default',
                        '/api/claude/account-switch', '/api/claude/account-renewal'):
            raise ReaderError(404, 'not_found', 'unknown Claude account route')
        if path == '/api/claude/accounts':
            if self.command != 'GET':
                raise ReaderError(405, 'method', 'the account status is read-only')
            if query not in ('', 'refresh=1'):
                raise ReaderError(400, 'schema', 'the account status takes no query, or refresh=1')
            return self._json(200, accounts.status())
        if self.command == 'POST':
            if query or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'pane same-origin JSON account action only')
            args = self._bounded_json(4096)
            if path == '/api/claude/account-renewal':
                return self._json(200, _renewals.request(args))
            if path == '/api/claude/account-default':
                if (not isinstance(args, dict) or type(args.get('schemaVersion')) is not int
                        or args.get('schemaVersion') != 1 or args.get('backend') != 'claude'
                        or set(args) != {'schemaVersion', 'backend', 'account'}):
                    raise ReaderError(400, 'schema', 'default selection needs exactly schemaVersion, backend, account')
                return self._json(200, accounts.use(args['account']))
            if path == '/api/claude/account-switch':
                if (not isinstance(args, dict) or args.get('schemaVersion') != 1 or type(args.get('schemaVersion')) is not int
                        or args.get('backend') != 'claude'
                        or set(args) != {'schemaVersion', 'backend', 'account', 'operationId'}):
                    raise ReaderError(400, 'schema', 'a switch needs exactly schemaVersion, backend, account, operationId')
                body, code = accounts.switch(args['account'], args['operationId'])
                return self._json(code, body)
            raise ReaderError(405, 'method', 'wrong account route method')
        if self.command == 'GET' and path == '/api/claude/account-switch':
            try:
                q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=2)
                if query and (set(q) != {'operationId'} or len(q['operationId']) != 1 or not q['operationId'][0]):
                    raise ValueError('invalid query')
            except ValueError as error:
                raise ReaderError(400, 'schema', 'the switch status takes at most one operationId') from error
            return self._json(200, accounts.operation(q['operationId'][0] if query else None))
        raise ReaderError(405, 'method', 'wrong account route method')


    def _client_gone(self):
        """Nonblocking poll/peek at any descriptor: True if the page's connection has EOF or the check fails."""
        try:
            readable = select.POLLIN | select.POLLRDNORM | select.POLLRDBAND | select.POLLHUP | select.POLLERR
            poller = select.poll()
            poller.register(self.connection, readable)
            events = poller.poll(0)
            ready = events[0][1] if events else 0
            if ready & select.POLLNVAL:
                return True
            return bool(ready & readable) and self.connection.recv(1, socket.MSG_PEEK) == b''
        except (OSError, ValueError):
            return True


    def _command_read(self, reader, method, *args, **kwargs):
        """Run one item read as a command, not an observation (CV-150).

        Binds start_check to stay, so a departed viewer does not skip a star (its pages and a
        Claude call's snapshot), a note-context read or a Show locate. Does not take reader.lock:
        History's lock is non-reentrant and is taken inside the read. Ordinary viewer routes
        still use _observation.
        """
        operation = getattr(reader, '_operation', None)
        previous = getattr(operation, 'start_check', None) if operation is not None else None
        if operation is not None:
            operation.start_check = lambda: True
        try:
            return method(*args, **kwargs)
        finally:
            if operation is not None:
                operation.start_check = previous


    def _note_context_reply(self, key, reply):
        data = json.dumps({'schemaVersion': 1, 'key': key, **reply, 'readAt': int(time.time() * 1000)},
                          ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(data) > TOOL_UPSTREAM_LIMIT:
            raise ReaderError(413, 'response-limit', "this note's conversation exceeds 16 MiB; choose Budgeted history")
        return self._send(200, data)


    def _view_roots_route(self, query):
        """View's recent roots: one shared list for every View page, read whole, changed one op at a time."""
        store = getattr(self.server, 'view_roots', None) or _view_roots
        try:
            self._request_door()
            if self.command == 'GET' and query:
                try:
                    q = parse_qs(query, strict_parsing=True, keep_blank_values=True)
                    if set(q) not in ({'key'}, {'key', 'versions'}) or len(q['key']) != 1 or ('versions' in q and q['versions'] != ['1']):
                        raise ValueError()
                except ValueError:
                    raise ReaderError(400, 'schema', 'recent roots take no query, or one key=<root key>') from None
                try:
                    if 'versions' in q:
                        return self._json(200, store.note_versions(q['key'][0]))
                    return self._json(200, store.read(q['key'][0]))
                except ViewRootMissing as error:
                    return self._json(404, {**store.read(), 'status': 'missing', 'error': str(error)})
                except ValueError as error:
                    raise ReaderError(400, 'schema', str(error)) from error
            if query:
                raise ReaderError(400, 'schema', 'recent roots take no query')
            if self.command == 'GET':
                return self._json(200, store.read())
            if self.command != 'POST':
                raise ReaderError(405, 'method', 'recent roots are GET or POST only')
            if self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
                raise ReaderError(403, 'origin', 'same-origin JSON change only')
            args = self._bounded_json(VIEW_ROOTS_BODY_LIMIT)
            try:
                if isinstance(args, dict) and args.get('op') == 'describe':
                    metadata = _view_root_metadata(getattr(self.server, 'glimpse_client_factory', GlimpseClient))
                    return self._json(200, store.describe(args, metadata))
                return self._json(200, store.apply(args))
            except ViewRootMissing as error:
                return self._json(404, {**store.read(), 'status': 'missing', 'error': str(error)})
            except ValueError as error:
                raise ReaderError(400, 'schema', str(error)) from error
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1,
                                           'status': {400: 'schema', 413: 'body-limit'}.get(error.code, 'request'),
                                           'error': str(error)})
        except (OSError, UnicodeError):
            return self._json(502, {'schemaVersion': 1, 'status': 'write-failure', 'error': 'recent roots could not be saved'})


    def _chatgpt_route(self, path, query):
        try:
            self._request_door()
            switch = getattr(self.server, 'chatgpt_switch', _chatgpt_switch)
            if path == '/api/chatgpt/accounts':
                if self.command != 'GET':
                    raise ReaderError(405, 'method', 'account inventory is GET only')
                if query:
                    raise ReaderError(400, 'schema', 'account inventory takes no query')
                return self._json(200, switch.status())
            if path == '/api/chatgpt/account-switch' and self.command == 'POST':
                if (query or len(self.headers.get_all('Content-Type', [])) != 1
                        or self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json'):
                    raise ReaderError(400, 'schema', 'switch takes same-origin JSON only, without a query')
                data = self._bounded_json(4096)
                if (not isinstance(data, dict) or type(data.get('schemaVersion')) is not int or data.get('schemaVersion') != 1
                        or data.get('backend') != 'chatgpt'
                        or set(data) != {'schemaVersion', 'backend', 'credentialId', 'operationId', 'expectedActiveCredentialId'}):
                    raise ReaderError(400, 'schema', 'switch needs exactly schemaVersion 1, backend chatgpt, credentialId, operationId, expectedActiveCredentialId')
                result, code = switch.switch(data['credentialId'], data['operationId'], data['expectedActiveCredentialId'])
                return self._json(code, result)
            if path != '/api/chatgpt/account-switch':
                raise ReaderError(404, 'route', 'unknown GPT account route')
            if self.command != 'GET':
                raise ReaderError(405, 'method', 'account receipt and quota reads are GET only')
            try:
                q = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True, max_num_fields=2)
                if any(len(v) != 1 or not v[0] for v in q.values()):
                    raise ValueError()
                if set(q) - {'operationId'}:
                    raise ValueError()
            except ValueError:
                raise ReaderError(400, 'schema', 'receipt takes optional operationId') from None
            return self._json(200, switch.status())
        except ReaderError as error:
            return self._json(error.code, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': error.status, 'error': str(error)})
        except ToolError as error:
            return self._json(error.code, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': 'schema', 'error': str(error)})
        except (OSError, sqlite3.Error) as error:
            return self._json(503, {'schemaVersion': 1, 'backend': 'chatgpt-accounts', 'status': 'unavailable',
                                    'error': 'GPT operation storage unavailable (' + type(error).__name__ + ')'})


    def _app_metadata_route(self, query):
        """Serve the authoritative metadata representation, or a source-specific structured failure."""
        try:
            self._request_door()
            if self.command not in ("GET", "HEAD"):
                raise ToolError(405, "App metadata is GET only")
            if query:
                raise ToolError(400, "App metadata takes no query parameters")
            source = getattr(self.server, "companion_source", None)
            commit = source.get("commit") if isinstance(source, dict) else None
            payload = app_metadata.build_metadata(commit=commit)
            etag = app_metadata.etag_for(payload)
            validators = [value.strip().removeprefix("W/").strip()
                          for value in self.headers.get("If-None-Match", "").split(",")]
            headers = {"ETag": etag}
            if etag in validators or "*" in validators:
                return self._send(304, b"", cache_control="no-cache", headers=headers)
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return self._send(200, body, cache_control="no-cache", headers=headers)
        except (ReaderError, ToolError) as error:
            return self._json(error.code, structured_http_error(error.code, {
                "status": getattr(error, "status", "request"), "error": str(error)}))
        except Exception as error:
            if isinstance(error, model_catalog.InvalidModelsConfig) or isinstance(
                    getattr(error, "__cause__", None), model_catalog.InvalidModelsConfig):
                cause = error if isinstance(error, model_catalog.InvalidModelsConfig) else error.__cause__
                failure = json.dumps({"schema_version": 1,
                                      "error": {"code": "models_catalog_unavailable", "message": str(cause)}},
                                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                return self._send(503, failure, cache_control="no-store")
            return self._json(500, {"ok": False, "error": {
                "code": "metadata_unavailable", "severity": "error", "message": str(error),
                "details": {"source": getattr(error, "source", "app_metadata"),
                            "reason": getattr(error, "reason", str(error))}}})


    def _glimpse_route(self, path, query):
        """Typed View reads retain the existing render owner and independent broker observation."""
        from glimpse_client import (view_timing,
                                    validate_render_request, normalize_view_resolution)

        timing = view_timing(path)
        self._view_timing_trace = timing.__enter__()
        try:
            self._request_door()
            methods = {"/api/glimpse/render": "POST", "/api/glimpse/catalog": "GET", "/api/glimpse/cache-refresh": "POST",
                       "/api/glimpse/docks": "POST", "/api/glimpse/ancestors": "POST", "/api/glimpse/writer": "POST",
                       "/api/glimpse/refresh-activity": "GET"}
            if path not in methods:
                raise ToolError(404, "unknown glimpse route")
            if self.command != methods[path]:
                raise ToolError(405, "method not allowed for glimpse route")
            if query:
                raise ToolError(400, "glimpse routes take no query parameters")
            factory = getattr(self.server, "glimpse_client_factory", GlimpseClient)
            glimpse_override = getattr(self.server, "glimpse", None)
            if path == "/api/glimpse/refresh-activity":
                try:
                    response = factory().read_refresh_activity()
                except (GlimpseError, OSError, ValueError, TypeError):
                    response = unavailable_refresh_activity()
                return self._glimpse_json(200, response)
            now = lambda: datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
            if path.endswith("catalog"):
                if glimpse_override is not None:
                    return self._glimpse_json(200, glimpse_override.catalog())
                response = {"schemaVersion": 1, "ok": True, "groups": [], "docks": [], "errors": [], "notices": []}
                for key, family, verb, params in (("groups", "slice_group", "list", {"detail": "full"}),
                                                 ("docks", "anchor", "dock.list", {"detail": "full", "favorites_only": True})):
                    try:
                        if "client" not in locals():
                            client = factory()
                        response[key] = glimpse_catalog_rows(client.call(family, verb, params), key)
                    except (GlimpseError, ValueError, TypeError) as error:
                        detail = str(error) if isinstance(error, GlimpseError) else "Malformed Workflowy inventory reply"
                        if "client" in locals() and hasattr(client, "safe_error"):
                            detail = client.safe_error(detail)
                        response["errors"].append({"source": key, "error": NO_GLIMPSE_TAB + " " + detail})
                        response["notices"].append({"code": "catalog_unavailable", "severity": "warning",
                                                    "message": NO_GLIMPSE_TAB + " " + detail})
                response["readAt"] = now()
                return self._glimpse_json(200, response)
            if self.headers.get_content_type() != "application/json":
                raise ToolError(400, "glimpse POST requires application/json")
            data = self._bounded_json(TOOL_PART_LIMIT)
            render_request = None
            if path.endswith("/render") and isinstance(data, dict) and "render_request" in data:
                if set(data) != {"render_request"}:
                    raise ToolError(400, "render takes one render_request")
                render_request = validate_render_request(data["render_request"])
                options = glimpse_options(render_request.get("options", {}))
                if glimpse_override is not None:
                    return self._glimpse_json(200, glimpse_override.render(render_request))
                kind = render_request["kind"]
                if kind == "estate":
                    # A single parcel is also an estate. include_rows selects its existing run funnel,
                    # preserving formal specs and focused row occurrences without a second wire grammar.
                    data = {"kind": "parcel" if options.get("include_rows") else "estate",
                            "value": render_request["ref"], "options": options}
                elif kind in ("tags", "symbols"):
                    data = {"kind": "parcel", "value": {kind: render_request[kind], "root": render_request["root"]},
                            "options": options}
                else:
                    value = "modal" if kind == "modal" else {kind: render_request["ref"]}
                    data = {"kind": "parcel", "value": value, "options": options}
            if path.endswith("cache-refresh"):
                if data != {}:
                    raise ToolError(400, "cache-refresh requires an empty JSON object")
                monotonic = time.monotonic()
                last = getattr(self.server, "glimpse_refresh_attempt", None)
                if last is not None and monotonic - last < 30:
                    return self._glimpse_json(429, {"schemaVersion": 1, "status": "throttled",
                                                    "error": "Cache refresh was attempted within the last 30 seconds",
                                                    "retryAfterSeconds": math.ceil(30 - (monotonic - last))})
                self.server.glimpse_refresh_attempt = monotonic
                attempted = now()
                try:
                    factory().call("system", "cache.refresh", {})
                except GlimpseError as error:
                    return self._glimpse_json(502, {"schemaVersion": 1, "status": "daemon", "error": str(error), "attemptedAt": attempted})
                return self._glimpse_json(200, {"schemaVersion": 1, "attemptedAt": attempted, "completedAt": now()})
            if path.endswith("/docks"):
                # View's Dock picker: every Dock (not just favorites) and/or the local Docks, as dock.list lists them;
                # {} is exactly the catalog's favorites call. A failure is reported beside an empty list, never a 5xx.
                if not isinstance(data, dict) or set(data) - {"all", "local"} or not all(isinstance(v, bool) for v in data.values()):
                    raise ToolError(400, "docks takes only boolean all and local")
                params = {"detail": "full", "favorites_only": not data.get("all", False)}
                if data.get("local"):
                    params["include_local"] = True
                response = {"schemaVersion": 1, "all": data.get("all", False), "local": data.get("local", False), "docks": [], "errors": []}
                client = None
                try:
                    client = factory()
                    response["docks"] = glimpse_catalog_rows(client.call("anchor", "dock.list", params), "docks")
                except (GlimpseError, ValueError, TypeError) as error:
                    detail = str(error) if isinstance(error, GlimpseError) else "Malformed Workflowy inventory reply"
                    if client is not None and hasattr(client, "safe_error"):
                        detail = client.safe_error(detail)
                    response["errors"].append({"source": "docks", "error": NO_GLIMPSE_TAB + " " + detail})
                response["readAt"] = now()
                return self._glimpse_json(200, response)
            if path.endswith("/writer"):
                if (not isinstance(data, dict) or set(data) - {"handle", "candidate", "call"} or
                        not isinstance(data.get("handle"), str) or
                        any(not isinstance(data[k], str) or not data[k].strip() or len(data[k]) > 512 for k in ("candidate", "call") if k in data) or
                        ("call" in data and "candidate" not in data)):
                    raise ToolError(400, "writer takes a handle, optional candidate id and optional call key for that candidate")
                handle = data['handle'].strip()
                if not handle or len(handle) > 200 or '\n' in handle or '\r' in handle:
                    raise ToolError(400, "writer needs one handle")
                sources = getattr(self.server, 'view_writer_sources', None)
                sources = sources() if sources else view_writer.RoomWriterSources(
                    getattr(self.server, "claude_reader", _claude_reader),
                    getattr(self.server, "history_archive", _history_archive))
                return self._glimpse_json(200, resolve_writer(handle, factory(), sources, data.get('candidate'), data.get('call')))
            if path.endswith("ancestors"):
                # Where one node lives: the daemon's own F3 ancestor chain (H1 = root, ⚓ ⭐ Ⓛ 🗺️ 📄 markers), as Markdown.
                if not isinstance(data, dict) or set(data) - {"handle", "uuids"} or not isinstance(data.get("handle"), str):
                    raise ToolError(400, "ancestors takes a handle and optional uuids")
                handle, uuids = data["handle"].strip(), data.get("uuids", "leaf")
                if not handle or len(handle) > 200 or "\n" in handle or "\r" in handle or uuids not in ("leaf", "every-level", "none"):
                    raise ToolError(400, "ancestors needs one handle and uuids leaf, every-level or none")
                markdown = factory().call("node", "ancestors", {"node_handle": handle, "uuids": uuids})
                if not isinstance(markdown, str):
                    raise GlimpseError("Workflowy ancestors did not return Markdown text")
                return self._glimpse_json(200, {"schemaVersion": 1, "handle": handle, "uuids": uuids, "markdown": markdown,
                                                "bytes": len(markdown.encode("utf-8")), "renderedAt": now()})
            if not isinstance(data, dict) or set(data) - {"kind", "value", "options"} or data.get("kind") not in ("parcel", "estate") or "value" not in data:
                raise ToolError(400, "expected kind parcel/estate, value, and optional options")
            options = glimpse_options(data.get("options", {}))
            value = data["value"]
            if not isinstance(value, (str, dict)):
                raise ToolError(400, "value must be a string or object; estate arrays use a JSON string")
            if not (render_request is not None and render_request["kind"] == "modal"):
                validate_glimpse_value(value, estate=data["kind"] == "estate")
            # Arrays are an estate JSON-string form in the daemon's public handle grammar.
            if data["kind"] == "estate":
                if "include_rows" in options:
                    raise ToolError(400, "include_rows applies to parcel renders only, never an estate")
                family, verb = "glimpse", "estate"
                params = {"handle": value, "mode": "output", "as_markdown": True, **options}
            else:
                parcel = value
                if isinstance(value, str) and value.lstrip().startswith("{"):
                    parcel = strict_json(value)
                explicit_dock = isinstance(parcel, dict) and ("dock" in parcel or (parcel.get("kind") == "dock" and "ref" in parcel))
                if explicit_dock:
                    family, verb = "anchor", "dock.render"
                    params = {"dock_handle": parcel.get("dock", parcel.get("ref")), "as_markdown": True,
                              "descend_policy": "all" if parcel.get("descend", False) else "stop_at_child_anchors", **options}
                    if "recursive" in parcel:
                        params["recursive"] = parcel["recursive"]
                else:
                    family, verb = "glimpse", "run"
                    params = {"render_spec": value, "as_markdown": True, **options}
            try:
                client = factory()
                try:
                    reply = client.call(family, verb, params)
                except GlimpseError as error:
                    fault = getattr(error, "error", None) or {}
                    extra = fault.get("extra") if isinstance(fault, dict) else None
                    forbidden = extra.get("parameters") if isinstance(extra, dict) else None
                    if not ("include_rows" in params and isinstance(fault, dict)
                            and fault.get("code") == "forbidden_parameter"
                            and isinstance(forbidden, list) and "include_rows" in forbidden):
                        raise
                    params = {key: item for key, item in params.items() if key != "include_rows"}
                    reply = client.call(family, verb, params)
            except GlimpseError as error:
                from workflowy_invocation import tool_error_code
                message = str(error)
                code = tool_error_code(error)
                if code in ("no_live_workflowy_tab", "no_browser_connected"):
                    message = NO_GLIMPSE_TAB + " " + message
                elif code == "unknown_target_tab":
                    message = UNKNOWN_GLIMPSE_TARGET + " " + message
                raise GlimpseError(message, getattr(error, "error", None)) from None
            rows = spec = left_out = None
            notices = []
            if params.get("include_rows") is True and isinstance(reply, dict):
                # The daemon's {markdown, rows, render_spec?} envelope: rows and spec are forwarded as they came, and the
                # finalizer's status lines beside them as notices (never spliced into the Markdown).
                markdown, rows, spec = reply.get("markdown"), reply.get("rows"), reply.get("render_spec")
                if not isinstance(rows, list) or not (spec is None or isinstance(spec, dict)):
                    raise GlimpseError("Workflowy render returned a malformed row-list envelope")
                notices = glimpse_notices(reply)
                left_out = glimpse_archives_left_out(reply)
            else:
                markdown = reply
            if not isinstance(markdown, str):
                raise GlimpseError("Workflowy render did not return Markdown text")
            response = {"schemaVersion": 1, "markdown": markdown, "bytes": len(markdown.encode("utf-8")),
                        "renderedAt": now(), "request": {"kind": data["kind"], "value": value, "options": options}}
            if rows is not None:
                response["rows"] = rows
            if spec is not None:
                response["render_spec"] = spec
            if notices:
                response["notices"] = notices
            if left_out:
                response["archivesLeftOut"] = left_out
            if render_request is not None:
                response.update(ok=True, view_resolution=normalize_view_resolution(render_request, reply),
                                rows=rows, root_summary=reply.get("root_summary", rows[0] if rows else None)
                                if isinstance(reply, dict) else None,
                                archives_left_out=left_out or 0,
                                notices=[line if isinstance(line, dict) else {
                                            "code": "render_notice", "severity": "warning", "message": line}
                                         for line in notices])
            return self._glimpse_json(200, response)
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "request", "error": str(error)})
        except GlimpseError as error:
            return self._glimpse_json(502, {"schemaVersion": 1, "status": "daemon", "error": str(error)})
        except (ValueError, TypeError, UnicodeError, RecursionError) as error:
            return self._glimpse_json(400, {"schemaVersion": 1, "status": "request",
                                          "error": str(error) or "invalid glimpse request or UTF-8 text"})
        finally:
            timing.__exit__(*sys.exc_info())
            self._view_timing_trace = None


    def _glimpse_json(self, code, response):
        """Apply typed failures and the existing 16 MiB final-wire convention without altering _json's splice."""
        from glimpse_client import _view_timing_event

        _view_timing_event("App response encoding start", status=code)
        path = urlsplit(getattr(self, "path", "")).path
        if path.startswith("/api/glimpse/") or path == "/api/boom":
            response = structured_http_error(code, response)
        raw = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        _view_timing_event("App response encoding end", status=code, wire_bytes=len(raw))
        if len(raw) > TOOL_UPSTREAM_LIMIT:
            return self._json(413, {"schemaVersion": 1, "status": "size", "error": "glimpse response exceeds 16 MiB wire limit"})
        return self._send(code, raw)


    def _page_source_plan(self, query: str = "") -> dict:
        store = getattr(self.server, "source_store", None)
        c0 = getattr(self.server, "companion_source", None)
        n0 = getattr(self.server, "nexus_source", None)
        if not callable(getattr(store, "latest_published", None)):
            raise ValueError("SourceStore with latest_published is required")
        if not isinstance(c0, dict) or not isinstance(n0, dict) or not c0.get("commit") or not n0.get("commit"):
            raise ValueError("companion_source and nexus_source must be bound dicts")

        c1 = store.latest_published("opencode-companion").to_dict()
        n1 = store.latest_published("workflowy-nexus-mcp-tools").to_dict()
        compat = _server_compat(self.server, c0, c1)

        if compat.compatible:
            served_companion = c1
            served_nexus = n1
            restart_required = False
            extra_meta: dict[str, str] | None = None
        else:
            nexus_changed = _nexus_renderer_changed(self.server, n0, n1)
            served_companion = c0
            served_nexus = n0
            restart_required = bool(compat.companion_browser_changed or nexus_changed)
            if restart_required:
                extra_meta = {
                    "opc-page-restart-required": "1",
                    "opc-latest-companion-commit": c1["commit"],
                    "opc-changed-server-files": ",".join(compat.changed_server_files),
                }
                if n1["commit"] != n0["commit"]:
                    extra_meta["opc-latest-nexus-commit"] = n1["commit"]
            else:
                extra_meta = None

        if query:
            qs = parse_qs(query, keep_blank_values=False)
            raw_c = (qs.get("_c") or [None])[0]
            raw_n = (qs.get("_n") or [None])[0]
            pin_c = raw_c if isinstance(raw_c, str) and re.fullmatch(r"[0-9a-f]{40}", raw_c) else None
            pin_n = raw_n if isinstance(raw_n, str) and re.fullmatch(r"[0-9a-f]{40}", raw_n) else None
            if pin_c is not None:
                pin_c_root = self._resolve_commit_root("opencode-companion", pin_c, "companion_source", rematerialize=False)
                if pin_c_root is not None:
                    pin_c_dict = c0 if pin_c == c0["commit"] else {"commit": pin_c, "root": str(pin_c_root)}
                    if _server_compat(self.server, c0, pin_c_dict).compatible:
                        served_companion = pin_c_dict
                        if pin_n is not None:
                            pin_n_root = self._resolve_commit_root("workflowy-nexus-mcp-tools", pin_n, "nexus_source", rematerialize=False)
                            if pin_n_root is not None:
                                served_nexus = n0 if pin_n == n0["commit"] else {"commit": pin_n, "root": str(pin_n_root)}
                            elif pin_c == c0["commit"] and not compat.compatible:
                                served_nexus = n0
                        elif pin_c == c0["commit"] and not compat.compatible:
                            served_nexus = n0

        return {
            "served_companion": served_companion,
            "served_nexus": served_nexus,
            "latest_companion": c1,
            "latest_nexus": n1,
            "restart_required": restart_required,
            "changed_server_files": compat.changed_server_files,
            "extra_meta": extra_meta,
        }


    def _is_on_origin_main(self, store, repository: str, commit: str) -> bool:
        """Return True iff *commit* is an ancestor of local refs/remotes/origin/main for *repository*."""
        repos = getattr(store, "repositories", None)
        checkout = repos.get(repository) if isinstance(repos, dict) else None
        if checkout is None:
            return False
        cmd = ["git", "-C", str(checkout), "merge-base", "--is-ancestor", commit, "refs/remotes/origin/main"]
        runner = getattr(store, "_runner", subprocess.run)
        try:
            if runner is subprocess.run:
                result = subprocess.run(cmd, capture_output=True, check=False)
            else:
                result = runner(cmd, capture_output=True, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise ReaderError(503, 'source_read_failed', str(error)) from error
        return getattr(result, "returncode", 1) == 0


    def _resolve_commit_root(
        self,
        repository: str,
        commit: str,
        pinned_attr: str,
        *,
        rematerialize: bool = True,
    ) -> pathlib.Path | None:
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            return None
        pinned = getattr(self.server, pinned_attr, None)
        if isinstance(pinned, dict) and pinned.get("commit") == commit and pinned.get("root"):
            candidate = pathlib.Path(pinned["root"]).resolve()
            if candidate.is_dir():
                return candidate
        store = getattr(self.server, "source_store", None)
        if store is None:
            return None
        existing = store.materialized_root(repository, commit)
        if existing is not None:
            return existing
        if not rematerialize:
            return None
        materialize = getattr(store, "materialize", None)
        if not callable(materialize) or not self._is_on_origin_main(store, repository, commit):
            return None
        try:
            published = materialize(repository, commit)
        except (published_source.SourceError, OSError) as error:
            raise ReaderError(503, 'source_read_failed', str(error)) from error
        root = getattr(published, "root", None)
        if root is None:
            return None
        resolved = pathlib.Path(root).resolve()
        return resolved if resolved.is_dir() else None


    def _tree_vanished(self, repository: str, commit: str, repo_root: pathlib.Path) -> bool:
        """True when a resolved commit tree was pruned (removed or lost its manifest) before file open."""
        if not repo_root.is_dir():
            return True
        store = getattr(getattr(self, "server", None), "source_store", None)
        if store is not None and callable(getattr(store, "materialized_root", None)):
            store_root = getattr(store, "root", None)
            if store_root is not None:
                try:
                    resolved_store = pathlib.Path(store_root).resolve()
                    if resolved_store in repo_root.parents:
                        return store.materialized_root(repository, commit) is None
                except OSError:
                    pass
        return False


    def _read_published_asset(self, repository: str, commit: str, pinned_attr: str, locate):
        """Resolve and read one commit-addressed asset; rematerialize once if its tree vanished mid-open."""
        repo_root = self._resolve_commit_root(repository, commit, pinned_attr)
        if repo_root is None:
            return None
        target = locate(repo_root)
        if target is None:
            return False
        try:
            return target, target.read_bytes()
        except FileNotFoundError:
            if not (Handler._tree_vanished(self, repository, commit, repo_root) or target.is_file()):
                return False
        except IsADirectoryError:
            return False
        repo_root = self._resolve_commit_root(repository, commit, pinned_attr)
        if repo_root is None:
            return None
        target = locate(repo_root)
        if target is None:
            return False
        try:
            return target, target.read_bytes()
        except (FileNotFoundError, IsADirectoryError):
            return False


    def _nexus_md_file(self, path):
        try:
            self._request_door()
            if self.command != "GET":
                raise ToolError(405, "NEXUS files are GET only")
            rest = path.removeprefix("/src/nexus/")
            commit, sep, rel = rest.partition("/")
            if not sep or not re.fullmatch(r"[0-9a-f]{40}", commit) or not rel:
                raise ToolError(404, "NEXUS commit asset path not found")
            font = re.fullmatch(r"katex/fonts/[^/\\%]+", rel)
            if rel not in NEXUS_MD_FILES and not font:
                raise ToolError(404, "NEXUS file not allowlisted")

            def locate(repo_root):
                root = (repo_root / "workflowy-glimpse-cache").resolve()
                file = (root / rel).resolve()
                return file if root in file.parents else None

            loaded = Handler._read_published_asset(self, "workflowy-nexus-mcp-tools", commit, "nexus_source", locate)
            if loaded is None:
                raise ToolError(404, f"NEXUS commit {commit} is not materialized")
            if loaded is False:
                raise ToolError(404, f"Missing NEXUS asset {rel} in commit {commit}")
            file, data = loaded
            ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, data, ctype, cache_control=IMMUTABLE_CACHE_CONTROL)
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "request", "error": str(error)})
        except OSError:
            return self._glimpse_json(404, {"schemaVersion": 1, "status": "file", "error": "Cannot read NEXUS asset from published snapshot"})


    def _not_modified(self, etag, mtime):
        """A conditional GET this file version already answers: If-None-Match first, else If-Modified-Since."""
        match = self.headers.get("If-None-Match")
        if match is not None:
            tags = {tag.strip() for tag in match.split(",")}
            return "*" in tags or etag in tags or "W/" + etag in tags
        since = self.headers.get("If-Modified-Since")
        if since:
            try:
                return int(mtime) <= parsedate_to_datetime(since).timestamp()
            except (TypeError, ValueError, IndexError, OverflowError):
                return False
        return False


    def _files_route(self, path):
        try:
            self._request_door()
            if self.command not in ("GET", "HEAD"):
                raise ToolError(405, "files are GET or HEAD only")
            try:
                target = files_path(path.removeprefix("/files/"), encoded=True)
            except (ValueError, UnicodeError):
                raise ToolError(400, "invalid file path") from None
            try:
                st = os.stat(target)
            except FileNotFoundError:
                raise ToolError(404, f"no such file: {target}") from None
            except OSError:
                raise ToolError(404, f"not readable: {target}") from None
            if stat.S_ISDIR(st.st_mode):
                raise ToolError(404, f"is a directory: {target}")
            if not stat.S_ISREG(st.st_mode):
                raise ToolError(404, f"not a regular file: {target}")
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            headers = {"ETag": etag, "Last-Modified": formatdate(st.st_mtime, usegmt=True), "Cache-Control": "no-cache"}
            if self._not_modified(etag, st.st_mtime):
                self.send_response(304)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                return
            try:
                handle = open(target, "rb")
            except OSError:
                raise ToolError(404, f"not readable: {target}") from None
            with handle:
                ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(st.st_size))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                if self.command == "HEAD":
                    return
                remaining = st.st_size
                while remaining > 0:
                    chunk = handle.read(min(FILE_CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "file", "error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            return  # the page went on (a swipe past the image) mid-stream


    def _files_api_route(self, path, query):
        try:
            self._request_door()
            if path not in ("/api/files/meta", "/api/files/list"):
                raise ToolError(404, "unknown files route")
            if self.command != "POST":
                raise ToolError(405, "files routes are POST only")
            if query:
                raise ToolError(400, "files routes take no query parameters")
            if self.headers.get_content_type() != "application/json":
                raise ToolError(400, "files POST requires application/json")
            data = self._bounded_json(FILES_META_BODY)
            if path == "/api/files/list":
                return self._files_list_route(data)
            paths = data.get("paths") if isinstance(data, dict) and set(data) == {"paths"} else None
            if not isinstance(paths, list) or len(paths) > FILES_META_LIMIT or not all(isinstance(p, str) and p for p in paths):
                raise ToolError(400, f"meta takes paths: a list of up to {FILES_META_LIMIT} absolute paths")
            files = []
            for raw in paths:
                try:
                    target = files_path(raw, encoded=False)
                except ValueError:
                    files.append({"path": raw, "exists": False, "error": "not an absolute path"})
                    continue
                files.append({**file_meta(target), "path": raw})
            return self._glimpse_json(200, {"schemaVersion": 1, "files": files})
        except ReaderError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._glimpse_json(error.code, {"schemaVersion": 1, "status": "request", "error": str(error)})


    def _files_list_route(self, data):
        paths = data.get("paths") if isinstance(data, dict) and set(data) == {"paths"} else None
        if not isinstance(paths, list) or len(paths) > FILES_LIST_PATHS or not all(isinstance(p, str) and p for p in paths):
            raise ToolError(400, f"list takes paths: a list of up to {FILES_LIST_PATHS} folder or glob paths")
        budget, lists = FILES_LIST_LIMIT, []
        for raw in paths:
            try:
                kind, found = list_images(files_path(raw, encoded=False))
            except ValueError as error:
                lists.append({"path": raw, "files": [], "total": 0, "error": str(error)})
                continue
            shown = found[:budget]
            budget -= len(shown)
            row = {"path": raw, "kind": kind, "total": len(found), "files": [file_meta(p) for p in shown]}
            if len(shown) < len(found):
                row["truncated"] = True
            lists.append(row)
        return self._glimpse_json(200, {"schemaVersion": 1, "lists": lists})


    def _json(self, code, obj, cors=False, headers=None):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace")
        return self._send(code, body, headers=headers)

    def _query(self, query):
        try:
            values = parse_qs(query, strict_parsing=bool(query), keep_blank_values=True)
        except ValueError as error:
            raise ReaderError(400, "schema", "invalid query") from error
        if any(len(value) != 1 for value in values.values()):
            raise ReaderError(400, "schema", "one value per query field required")
        return {key: value[0] for key, value in values.items()}

    def _json_args(self, query, limit=TOOL_PART_LIMIT):
        if query or self.headers.get("Content-Type", "").split(";", 1)[0].lower().strip() != "application/json":
            raise ReaderError(400, "schema", "JSON body without a query required")
        value = self._bounded_json(limit)
        if not isinstance(value, dict):
            raise ReaderError(400, "schema", "JSON object required")
        return value

    # @beacon[
    #   id=opc-pane@door,
    #   slice_labels=opc-pane,opc-app-surface,
    #   kind=ast,
    #   comment=Resolves a request's identity strictly through F4's engine.app.pairings validators from a verified Cloudflare RS256 token or a paired cookie verified via Room.app_pairing_by_credential and verify_credential_secret; bare loopback proves no person.,
    # ]
    def _request_door(self):
        verified = getattr(self, "_verified_door", None)
        if verified is not None:
            return verified
        token = self.headers.get("Cf-Access-Jwt-Assertion")
        if token is not None:
            verifier = getattr(self.server, "access_verifier", None)
            if verifier is None:
                raise ReaderError(403, "cloudflare_access_not_configured", "Cloudflare verifier not configured")
            try:
                claims = verifier.verify(token)
            except AccessDenied as error:
                raise ReaderError(403, "access_denied", str(error)) from error
            email = claims.get("email")
            candidate = ("cloudflare_access:" + email) if isinstance(email, str) else ""
            if not pairings.is_cloudflare_door(candidate):
                raise ReaderError(403, "access_denied", "verified email not recorded")
            verified = candidate
        else:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except CookieError as error:
                raise ReaderError(403, "pairing_invalid", "paired cookie malformed") from error
            if PAIRING_COOKIE in cookie:
                credential_id, separator, secret = cookie[PAIRING_COOKIE].value.partition(".")
                if not separator or not credential_id or not secret:
                    raise ReaderError(403, "pairing_invalid", "paired credential malformed")
                candidate = "paired:" + credential_id
                if not pairings.is_paired_door(candidate):
                    raise ReaderError(403, "pairing_invalid", "paired credential malformed")
                with request_room(self) as room:
                    answer = room.app_pairing_by_credential(credential_id)
                    if not isinstance(answer, dict) or answer.get("ok") is not True:
                        if room_error_code(answer) == "not_found":
                            raise ReaderError(403, "pairing_invalid", "paired credential not recorded")
                        room_value(answer)
                    row = answer["data"]
                if not isinstance(row, dict):
                    raise ReaderError(403, "pairing_invalid", "paired credential not recorded")
                if row["state"] == "revoked":
                    raise ReaderError(403, "pairing_revoked", "paired credential revoked")
                expected = row.get("credential_sha256")
                if row["state"] != "issued" or not pairings.verify_credential_secret(expected, secret):
                    raise ReaderError(403, "pairing_invalid", "paired credential refused")
                verified = candidate
            elif self.client_address[0] == "127.0.0.1":
                verified = "loopback"
            else:
                raise ReaderError(403, "verified_door_required", "no verified request door")
        if not pairings.is_any_door(verified):
            raise ReaderError(403, "verified_door_required", "no verified request door")
        self._verified_door = verified
        return verified

    # @beacon[
    #   id=opc-pane@Handler._admit_write,
    #   slice_labels=opc-away,opc-app-surface,
    #   kind=ast,
    #   comment=Preserve the existing request-door and write-class admission; only the contract-named away set/retry CLASS_A routes also admit desktop loopback. Other CLASS_A/CLASS_C Dan-door requirements and pairing approval remain unchanged.,
    # ]
    def _admit_write(self, path):
        category = write_class(path)
        if category is None:
            raise ReaderError(404, "not_found", "write route not found")
        door = self._request_door()
        if path == "/api/pairing/approve" and not pairings.is_cloudflare_door(door):
            raise ReaderError(403, "cloudflare_access_required", "pairing approval requires Cloudflare Access")
        away_loopback = path in ("/api/away/set", "/api/away/retry") and door == "loopback"
        if category in ("A", "C") and not pairings.is_dan_door(door) and not away_loopback:
            raise ReaderError(403, "dan_door_required", "this act requires a Dan door")
        return door

    def _activity_route(self, path, query):
        if self.command != "GET" or query:
            raise ReaderError(400, "schema", "pane quiet takes one GET without a query")
        payload = {**_activity.snapshot(),
            "companion_source": getattr(self.server, "companion_source", None),
            "nexus_source": getattr(self.server, "nexus_source", None)}
        store = getattr(self.server, "source_store", None)
        if store is not None and callable(getattr(store, "latest_published", None)):
            try:
                plan = self._page_source_plan()
                payload["page_source"] = {
                    "served_companion_commit": plan["served_companion"]["commit"],
                    "latest_companion_commit": plan["latest_companion"]["commit"],
                    "served_nexus_commit": plan["served_nexus"]["commit"],
                    "latest_nexus_commit": plan["latest_nexus"]["commit"],
                    "restart_required": plan["restart_required"],
                    "changed_server_files": list(plan["changed_server_files"]),
                }
            except published_source.SourceError as error:
                payload["page_source"] = {"error": str(error), "code": error.code}
        return self._json(200, payload)

    # @beacon[
    #   id=opc-pane@Handler._note_writer_route,
    #   slice_labels=opc-pane,opc-app-surface,
    #   kind=ast,
    #   comment=Preserves Refine's exact schemaVersion 1 prompt with one typed user field (plain string or validated semantic text-block list with <=1 cache mark, zero sibling userBlocks) and optional positive outputTokens through the one admitted writer, minting operationId at receipt and forwarding the verified Dan door via ONE declared signature with in-flight restart accounting; no second transport.,
    # ]
    def _note_writer_route(self, query):
        try:
            door = self._admit_write("/api/note-writer")
            if self.command != "POST":
                raise ReaderError(405, "method", "the note writer is POST only")
            args = self._json_args(query, note_writer.BODY_LIMIT)
            required = {"schemaVersion", "system", "user", "model", "effort"}
            if (not required <= set(args) or set(args) - required - {"outputTokens"}
                    or type(args["schemaVersion"]) is not int or args["schemaVersion"] != 1
                    or not all(isinstance(args[key], str) for key in ("system", "model", "effort"))
                    or ("outputTokens" in args and (type(args["outputTokens"]) is not int or args["outputTokens"] <= 0))):
                raise ReaderError(400, "schema", "the note writer takes schemaVersion 1, system, user, model and effort, with optional positive integer outputTokens")
            try:
                validated_user = note_writer.validate_user(args["user"])
            except ValueError as error:
                raise ReaderError(400, "schema", str(error)) from None
            operation_id = str(uuid.uuid4())
            write = getattr(self.server, "note_writer", None) or note_writer.write
            reply = write(args["system"], validated_user, args["model"], args["effort"],
                          gone=self._client_gone, output_tokens=args.get("outputTokens"),
                          operation_id=operation_id, door=door)
            return self._json(200, {"schemaVersion": 1, **reply})
        except note_writer.WriterError as error:
            if error.status == "gone":
                return None
            return self._json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})

    # @beacon[
    #   id=opc-pane@Handler._away_status_route,
    #   slice_labels=opc-away,opc-app-surface,
    #   kind=ast,
    #   comment=Read-only GET /api/away/status delegates to the single oc_away.status adapter inside app_room_hub.open_room; preserve its base and diagnostic envelopes without counting, parsing writer keys or inventing a mode. A Room open/read failure is named away_status_unavailable.,
    # ]
    def _away_status_route(self, query):
        if self.command != "GET":
            raise ReaderError(405, "method", "away status is GET only")
        answer = self._away_reading()
        return self._json(200 if answer.get("ok") is True else 503, answer)

    def _away_reading(self):
        import app_room_hub
        import oc_away
        try:
            with app_room_hub.open_room() as room:
                return oc_away.status(room)
        except app_room_hub.RoomUnavailableError as error:
            raise ReaderError(503, "away_status_unavailable", str(error)) from error

    @staticmethod
    def _away_error(error):
        code = error.code if isinstance(error, StateRefused) else (
            "stale_build" if isinstance(error, StaleBuildError) else
            getattr(error, "status", None) or "away_status_unavailable")
        return {"ok": False, "error": {"code": code, "message": str(error)}}

    def _away_after_act(self, control):
        try:
            status = self._away_reading()
        except Exception as error:
            status = self._away_error(error)
        return {"ok": True, "control": control, "status": status}

    # @beacon[
    #   id=opc-pane@Handler._away_set_route,
    #   slice_labels=opc-away,opc-app-surface,
    #   kind=ast,
    #   comment=CLASS_A Hold/Release canonicalizes hold requestId to lowercase hyphenated 36-char UUID text before ManagerAway.set_hold (refusing invalid_argument without writing) and forwards the existing verified request door to the sole ManagerAway acts. Read the current operation fresh through request-scoped Room on release; preserve a committed control separately from any failed later status read. No unit start or App state writer.,
    # ]
    def _away_set_route(self, query):
        """CLASS_A Hold/Release: canonicalize hold requestId to lowercase hyphenated 36-char UUID text before ManagerAway.set_hold."""
        door = self._admit_write("/api/away/set")
        args = self._json_args(query)
        if (set(args) != {"hold", "requestId"} or not isinstance(args["hold"], bool)
                or not isinstance(args["requestId"], str) or not args["requestId"]):
            raise ReaderError(400, "schema", "away set takes exactly hold boolean and requestId string")
        from engine.msg.away import ManagerAway
        control = None
        if args["hold"]:
            try:
                operation = str(uuid.UUID(args["requestId"]))
            except (ValueError, TypeError, AttributeError):
                raise StateRefused("invalid_argument", "operation must be UUID text") from None
            with request_store(self) as store:
                control = ManagerAway(store).set_hold(operation, attested_actor=True, door=door,
                    env=getattr(self.server, "attestation_env", None))
        else:
            import app_room_hub
            try:
                with app_room_hub.open_room() as room:
                    current = room_value(room.manager_away())
            except app_room_hub.RoomUnavailableError as error:
                raise ReaderError(503, "away_status_unavailable", str(error)) from error
            if current["mode"] != "not_holding":
                with request_store(self) as store:
                    control = ManagerAway(store).begin_catch_up(current["operation"], attested_actor=True,
                        door=door, env=getattr(self.server, "attestation_env", None))
        return self._json(200, self._away_after_act(control))

    # @beacon[
    #   id=opc-pane@Handler._away_retry_route,
    #   slice_labels=opc-away,opc-app-surface,
    #   kind=ast,
    #   comment=CLASS_A genuine Retry forwards operation, the shown expected revision, actual verified door and attested environment to the one oc_away.retry adapter. Preserve its act receipt and later status separately and let shared CAS/refusal semantics surface unchanged.,
    # ]
    def _away_retry_route(self, query):
        door = self._admit_write("/api/away/retry")
        args = self._json_args(query)
        if (set(args) != {"operation", "expectedRevision"} or not isinstance(args["operation"], str)
                or not args["operation"] or type(args["expectedRevision"]) is not int
                or args["expectedRevision"] < 1):
            raise ReaderError(400, "schema", "away retry takes exactly operation string and positive expectedRevision integer")
        import oc_away
        with request_store(self) as store:
            answer = oc_away.retry(store, operation=args["operation"], expected_revision=args["expectedRevision"],
                attested_actor=True, door=door, env=getattr(self.server, "attestation_env", None))
        return self._json(200, answer)

    # @beacon[
    #   id=opc-pane@Handler._release_after_send,
    #   slice_labels=opc-away,opc-app-surface,
    #   kind=ast,
    #   comment=After committed ordinary Mail, evaluate the real stored row through the shared hold predicate and Room in the same transaction, then call the sole release act with the actual request door. Report post-fence and batch-pending facts without another batch; preserve the committed M-id and exact release/read error on failure.,
    # ]
    def _release_after_send(self, store, row, door):
        from engine.msg.away import ManagerAway
        try:
            room = Room.over(store)
            with store.write("state") as tx:
                stored = room_value(room.message(row["id"], tx=tx))
                if stored["state"] != "waiting":
                    return None
                hold = ManagerAway.delivery_hold(tx, stored)
                if hold == "none":
                    return None
                current = room_value(room.manager_away(tx=tx))
            if hold == "batch_alias_pending":
                return {"ok": True, "disposition": "batch_pending"}
            if current["mode"] == "catching_up":
                return {"ok": True, "disposition": ("after_release"
                        if current["through"] is not None and row["id"] > current["through"]
                        else "held_during_catch_up"), "operation": current["operation"],
                        "through": current["through"]}
            control = ManagerAway(store).begin_catch_up(current["operation"], attested_actor=True, door=door,
                env=getattr(self.server, "attestation_env", None))
            answer = self._away_after_act(control)
            later = answer["status"].get("data") if answer["status"].get("ok") is True else None
            answer["disposition"] = ("after_release" if later and later["operation"] == current["operation"]
                and later["through"] is not None and row["id"] > later["through"] else "release_accepted")
            return answer
        except Exception as error:
            return self._away_error(error)

    # @beacon[
    #   id=opc-pane@Handler._send_route,
    #   slice_labels=opc-pane,opc-app-surface,opc-mail,opc-session-lifecycle,opc-away,
    #   kind=ast,
    #   comment=POST /api/send preserves target, messageUuid, provenance and lifecycle handling. Explicit emergency delegates its key/bypass to Mail without release; ordinary committed current-primary Mail uses the shared predicate/release act with the actual door. Keep the M-id plus exact release error, batch-pending or post-fence outcome; explicit null delivery stays steer.,
    # ]
    def _send_route(self, query):
        args = self._json_args(query)
        target, key = args.get("target"), args.get("messageUuid")
        if not isinstance(target, str) or not target:
            raise ReaderError(400, "missing_target", "explicit target required")
        if target in ("role:primary", "role:inbox", "role:desk"):
            mail_to = target
        elif target.startswith("session:"):
            sid = target.removeprefix("session:")
            if not sid or ":" in sid or sid in STANDING_SEATS:
                raise ReaderError(400, "invalid_target", "target must name a standing role or exact session")
            try:
                mail_to = parse_recipient(sid)
            except InvalidRecipient as error:
                raise ReaderError(400, "invalid_target", str(error)) from error
        else:
            raise ReaderError(400, "invalid_target", "target must name a standing role or exact session")
        if not isinstance(key, str) or not key:
            raise ReaderError(400, "missing_message_uuid", "messageUuid required")
        submitted = args.get("submitted")
        if not isinstance(submitted, str):
            raise ReaderError(400, "schema", "submitted must be a string")
        emergency = args.get("emergency", False)
        if not isinstance(emergency, bool):
            raise ReaderError(400, "schema", "emergency must be a boolean")
        door = self._request_door()
        if target.startswith("session:"):
            with request_room(self) as room:
                row = room_value(room.session(mail_to))
            # Only a purged session is deleted (§5.1, §6.2); any stopped session (all three engines)
            # or gone Claude/Neon session resumes synchronously through Dan's door before Mail insert (§4.3).
            if row.get("purge_state") == "purged":
                raise ReaderError(409, "target_deleted", f"session {mail_to} is deleted")
            stopped = row.get("live_state") == "stopped"
            if stopped or (row.get("process") == "gone" and row.get("engine") in ("claude", "antigravity")):
                import oc_backend
                import oc_seat
                resumer = getattr(self.server, "resume_session", None) or oc_seat.resume_session
                with request_store(self) as resume_store:
                    resume_room = getattr(self.server, "room", None) or Room.over(resume_store)
                    try:
                        resumer(mail_to, expect_generation=row["generation"], live_replacement=False,
                                attested_actor=True, door=door, store=resume_store, room=resume_room,
                                host=getattr(self.server, "host", None),
                                env=getattr(self.server, "attestation_env", None))
                    except oc_backend.SeatError as error:
                        raise _seat_error_to_reader(error) from error
        from engine.msg.store import Mail
        delivery = "steer" if args.get("delivery") is None else args.get("delivery")
        with request_store(self) as store:
            original = args.get("original") if pairings.is_dan_door(door) else None
            segments = args.get("reply_segments") if pairings.is_dan_door(door) else None
            owner = getattr(self.server, "mail", None) or Mail(store)
            row, created = owner.send(kind="steer", to=mail_to, key=key, body=submitted,
                delivery=delivery, door=door, attested_actor=True, act="mail",
                emergency=emergency,
                original_text=original,
                reply_segments_json=json.dumps(segments, ensure_ascii=False) if segments is not None else None,
                author_kind="dan_app" if pairings.is_dan_door(door) else "author_not_recorded")
            release = (self._release_after_send(store, row, door)
                       if not emergency and row.get("state") == "waiting" else None)
            return self._json(200, {"schemaVersion": 1, "message": row, "created": created,
                                    "door": door, "release": release})

    # @beacon[
    #   id=opc-pane@close_press,
    #   slice_labels=opc-pane,opc-app-surface,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Dan's explicit administrative close press forwards explicit_close=True and its app.close_press origin to the shared stop door with the verified Dan door, own-process attestation and injected transport seam. Return the independent close and native receipts without changing coverage, and preserve HTTP refusal mapping including 409 session_deleted.,
    # ]
    def _close_press(self, query):
        door = self._admit_write("/api/session/close")
        args = self._json_args(query)
        sid = args.get("targetRef")
        if not isinstance(sid, str) or not sid:
            raise ReaderError(400, "schema", "targetRef required")
        with request_room(self) as room:
            room_value(room.session(sid))
        import oc_backend
        import oc_seat
        stopper = getattr(self.server, "stop_session", None) or oc_seat.stop_session
        with request_store(self) as store:
            room = getattr(self.server, "room", None) or Room.over(store)
            try:
                result = stopper(sid, store=store, room=room,
                                 host=getattr(self.server, "host", None),
                                 env=getattr(self.server, "attestation_env", None),
                                 attested_actor=True, door=door, explicit_close=True,
                                 entry_point="app.close_press")
            except oc_backend.SeatError as error:
                raise _seat_error_to_reader(error) from error
        return self._json(200, {"schemaVersion": 1, "status": "stopped", **result})

    # @beacon[
    #   id=opc-pane@Handler._neon_gate_route,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Admits the Dan door for POST /api/neon/gate and calls set_gate with the Room-read CAS version and attested App env; transport only, never writes the row itself or calls status().,
    # ]
    def _neon_gate_route(self, query):
        """Forward one admitted open press to the existing gate writer without a surrounding transaction."""
        door = self._admit_write("/api/neon/gate")
        if self.command != "POST":
            raise ReaderError(405, "method", "the Neon gate act is POST only")
        args = self._json_args(query)
        if args != {"action": "open"}:
            raise StateRefused("invalid_argument", "the Neon gate act requires action open")
        from engine.neon_gate.store import set_gate

        with request_store(self) as store:
            current = room_value(Room.over(store).neon_gate())
            saved = set_gate(
                store, state="open", expected_version=0 if current is None else current["version"],
                attested_actor=True, door=door, env=getattr(self.server, "attestation_env", None),
            )
        return self._json(200, saved)

    def _program_seal_route(self, query):
        if self.command == "GET":
            with request_room(self) as room:
                return self._json(200, {"schemaVersion": 1, "programs": room_items(room, "programs", include_sealed=True)})
        door = self._admit_write("/api/program-seal")
        args = self._json_args(query)
        action, program = args.get("action"), args.get("program")
        if not isinstance(program, str):
            raise ReaderError(400, "schema", "program required")
        if action == "seal":
            import oc_seal
            result = asyncio.run(oc_seal.seal(program=program, attested_actor=True, door=door,
                                            clear_star=args.get("clear_star", False)))
        elif action in ("pause", "unpause", "unseal", "reopen"):
            store = Store.open()
            try:
                modules = reopen_write_modules() if action in ("unseal", "reopen") else "state"
                with store.write(modules) as tx:
                    if action in ("unseal", "reopen"):
                        result = programs.reopen(tx, id=program, attested_actor=True)
                    else:
                        result = programs.set_pause(tx, id=program, attested_actor=True,
                            paused_until=args.get("paused_until") if action == "pause" else None,
                            pause_why=args.get("pause_why"), pause_ref=args.get("pause_ref"))
            finally:
                store.close()
        elif action in ("release", "release_revoke"):
            result = GlimpseClient().call("node", "freeze.release" if action == "release" else "freeze.release_revoked",
                                          {"program_handle": program})
        else:
            raise ReaderError(400, "schema", "unknown program act")
        return self._json(200, {"schemaVersion": 1, "result": result})

    # @beacon[
    #   id=opc-pane@opencode_model_route,
    #   slice_labels=opc-pane,opc-opencode-sessions,
    #   kind=ast,
    #   comment=Desktop OpenCode model/thinking switch (POST /api/opencode/model): validates provider/id[#variant] and optional canonical variant pre-Tx1 via oc_client.parse_model_ref and model_catalog.canonical_efforts(), clears requested_* and effort in Tx1, invokes shared oc_client.oc_switch_model(sid, Model.Ref) outside SQLite write lock (accepting genuine empty 204 No Content cleanly), records canonical requested_model and effort strictly on 2xx in Tx2, and maps non-2xx native rejections to 404/400/503 opencode_switch_failed (503 request_failed on transport failure).,
    # ]
    def _opencode_model_route(self, query):
        self._admit_write("/api/opencode/model")
        args = self._json_args(query)
        sid, model = args.get("targetRef"), args.get("model")
        if not isinstance(sid, str) or not sid.strip() or not isinstance(model, str) or not model.strip():
            raise ReaderError(400, "schema", "targetRef and model required")
        sid = sid.strip()
        try:
            ref = oc_client.parse_model_ref(model)
        except ValueError as err:
            raise ReaderError(400, "invalid_argument", str(err)) from None
        base_model = f"{ref['providerID']}/{ref['id']}"
        raw_variant = args.get("variant")
        if raw_variant is not None and not isinstance(raw_variant, str):
            raise ReaderError(400, "schema", "variant must be a string when supplied")
        explicit_variant = raw_variant.strip() if isinstance(raw_variant, str) and raw_variant.strip() else None
        inline_variant = ref.get("variant")
        if inline_variant and explicit_variant and inline_variant != explicit_variant:
            raise ReaderError(400, "invalid_argument", "conflicting variant in model and variant fields")
        parsed_effort = explicit_variant or inline_variant or None
        if parsed_effort is not None:
            canonical = model_catalog.canonical_efforts()
            if parsed_effort not in canonical:
                raise ReaderError(
                    400,
                    "invalid_argument",
                    f"variant must be one of {list(canonical)}, got {parsed_effort!r}",
                )
        model_ref = {"providerID": ref["providerID"], "id": ref["id"]}
        if parsed_effort is not None:
            model_ref["variant"] = parsed_effort

        store = Store.open()
        succeeded = False
        switcher = getattr(self.server, "opencode_switch_model", None) or oc_client.oc_switch_model
        try:
            with store.write("state") as tx:
                sessions.begin_opencode_model_switch(tx, session=sid, requested_model=base_model)
            # Dan accepts midway outside switches and internal tool models; no switch journal or extra guard.
            try:
                status, reply = switcher(sid, model_ref)
                succeeded = isinstance(status, int) and 200 <= status < 300
            finally:
                with store.write("state") as tx:
                    sessions.complete_opencode_model_switch(
                        tx,
                        session=sid,
                        succeeded=succeeded,
                        requested_model=base_model if succeeded else None,
                        effort=parsed_effort if succeeded else None,
                    )
            if not succeeded:
                http_code = 404 if status == 404 else 400 if (isinstance(status, int) and 400 <= status < 500) else 503
                if isinstance(reply, dict):
                    tag = reply.get("_tag") or ""
                    msg = reply.get("message") or reply.get("error") or ""
                    detail = f"OpenCode HTTP {status}" + (f" ({tag})" if tag else "") + (f": {msg}" if msg else "")
                else:
                    detail = f"OpenCode HTTP {status}" + (f": {reply}" if reply else "")
                raise ReaderError(http_code, "opencode_switch_failed", detail)
            return self._json(200, {
                "schemaVersion": 1,
                "ok": True,
                "status": "switched",
                "model": base_model,
                "effort": parsed_effort,
                "nativeStatus": status,
                "result": reply,
            })
        finally:
            store.close()

    # @beacon[
    #   id=opc-pane@pairing_route,
    #   slice_labels=opc-pane,opc-app-surface,
    #   kind=ast,
    #   comment=Delegates POST /api/pairing/{request,approve,finish,revoke} directly to F4 engine.app.pairings transitions, keeps GET /api/pairing/requests 404 (Desk D-447 no-picker), and hands the raw credential ONCE solely via an HttpOnly SameSite=Strict cookie (never in JSON body).,
    # ]
    def _pairing_route(self, path, query):
        if path not in ("/api/pairing/request", "/api/pairing/approve", "/api/pairing/finish", "/api/pairing/revoke"):
            raise ReaderError(404, "not_found", "pairing route not found")
        if self.command != "POST":
            raise ReaderError(405, "method", "pairing transitions are POST only")
        door = self._admit_write(path)
        args = self._json_args(query)
        env = getattr(self.server, "attestation_env", None)
        with request_store(self) as store:
            try:
                if path == "/api/pairing/request":
                    label = args.get("device_label") if "device_label" in args else args.get("deviceLabel")
                    res = pairings.request_pairing(store, device_label=label, door=door, env=env)
                    return self._json(200, {"schemaVersion": 1, **res})
                if path == "/api/pairing/approve":
                    res = pairings.approve_pairing(store, code=args.get("code"), door=door, env=env)
                    return self._json(200, {"schemaVersion": 1, **res})
                if path == "/api/pairing/finish":
                    pid = args.get("pairing_id") if "pairing_id" in args else args.get("id")
                    res = pairings.finish_pairing(store, code=args.get("code"), pairing_id=pid, door=door, env=env)
                    cookie_parts = [f"{PAIRING_COOKIE}={res['cookie_value']}", "Path=/", "HttpOnly", "SameSite=Strict"]
                    forwarded_proto = (self.headers.get("X-Forwarded-Proto") or "").strip().lower()
                    if pairings.is_cloudflare_door(door) or forwarded_proto == "https":
                        cookie_parts.append("Secure")
                    body = {
                        "schemaVersion": 1,
                        "id": res["id"],
                        "device_label": res["device_label"],
                        "state": res["state"],
                        "credential_id": res["credential_id"],
                        "issued_at": res["issued_at"],
                        "approved_by": res["approved_by"],
                    }
                    return self._json(200, body, headers={"Set-Cookie": "; ".join(cookie_parts)})
                pid = args.get("id") if "id" in args else args.get("pairing_id")
                res = pairings.revoke_pairing(store, pairing_id=pid, door=door, env=env)
                return self._json(200, {"schemaVersion": 1, **res})
            except StateRefused as error:
                raise ReaderError(_state_refused_status(error.code), error.code, error.message) from error

    # @beacon[
    #   id=opc-pane@Handler._pins_route,
    #   slice_labels=opc-pane,opc-marks,
    #   kind=ast,
    #   comment=GET/POST /api/pins over the shared SessionPins instance: reads active stars per request through Room.marks, and writes via I-3 attested SessionPins.set/mark (attested_actor=True) so program unstar retains, session unstar does not retain, and Keep on an unstarred/retained subject is an HTTP 200 no-op.,
    # ]
    def _pins_route(self, query):
        """Active ★ replies; SessionPins owns I-3 attestation, program-only retention, and active-only Keep."""
        store = getattr(self.server, "session_pins", None) or _session_pins
        try:
            self._request_door()
            if self.command == "GET":
                if query:
                    raise ReaderError(400, "schema", "pins takes no query")
                return self._json(200, {"schemaVersion": 1, "pins": store.all()})
            if self.command != "POST":
                raise ReaderError(405, "method", "pins takes GET or POST")
            if query or self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise ReaderError(403, "origin", "same-origin JSON pin request only")
            args = self._bounded_json(64 * 1024)
            if (not isinstance(args, dict) or type(args.get("schemaVersion")) is not int or args["schemaVersion"] != 1
                    or not isinstance(args.get("key"), str)
                    or not ((set(args) == {"schemaVersion", "key", "pinned"} and type(args["pinned"]) is bool)
                            or (set(args) == {"schemaVersion", "key", "mark"} and args["mark"] in ("keep", None)))):
                raise ReaderError(400, "schema", "a pin needs schemaVersion 1, key and pinned true|false or mark keep|null")
            try:
                if "mark" in args:
                    store.mark(args["key"], args["mark"], attested_actor=True)
                else:
                    store.set(args["key"], args["pinned"], attested_actor=True)
            except ValueError as error:
                raise ReaderError(400, "schema", str(error)) from error
            except IdentityRefused as error:
                raise ReaderError(_state_refused_status(error.code), error.code, error.message) from error
            return self._json(200, {"schemaVersion": 1, "pins": store.all()})
        except ReaderError as error:
            return self._json(error.code, {"schemaVersion": 1, "status": error.status, "error": str(error)})
        except ToolError as error:
            return self._json(error.code, {"schemaVersion": 1,
                                           "status": {400: "schema", 413: "body-limit"}.get(error.code, "request"),
                                           "error": str(error)})
        except (OSError, UnicodeError, PinsReadError, StoreError) as error:
            return self._json(502, {"schemaVersion": 1, "status": "read-failure", "error": str(error)})

    def _history_copy(self, session):
        """The archived row's recorded role and known program, from HistoryArchive.sessions(keys=). None when absent."""
        found = getattr(self.server, "history_archive", _history_archive).sessions(keys=[session])
        rows = [r for r in (found.get("claude") or []) + (found.get("opencode") or [])
                if isinstance(r, dict) and (r.get("archived") or {}).get("key") == session]
        if not rows:
            return None
        row = rows[0]
        lineage = row.get("lineage") if isinstance(row.get("lineage"), dict) else {}
        program = row.get("program") if isinstance(row.get("program"), str) else lineage.get("program")
        if not (isinstance(program, str) and len(program) == 6 and program.isalnum() and program == program.upper()):
            program = None

        def recorded(name):
            value = row.get(name)
            return value if isinstance(value, str) and value else None

        return {"key": session, "sessionRef": row.get("sessionRef"),
                "scopeRef": ((row.get("scopes") or [{}])[0]).get("scopeRef"),
                "fileEpoch": recorded("fileEpoch"), "title": row.get("title"), "program": program,
                "role": recorded("role"), "displayRole": recorded("displayRole"),
                "roleSource": recorded("roleSource"), "kind": recorded("kind"),
                "ocRole": recorded("ocRole"),
                "archivedBackend": "opencode" if session.startswith("opencode:") else "claude"}

    @staticmethod
    def _known_program(value):
        if not isinstance(value, str):
            return None
        text = value.strip()
        if re.fullmatch(r"[A-Z0-9]{6}", text):
            return text
        prefixed = re.fullmatch(r"program:([A-Z0-9]{6})", text)
        if prefixed:
            return prefixed.group(1)
        bracket = re.fullmatch(r"\[ap:([A-Z0-9]{6})\]", text)
        return bracket.group(1) if bracket else None

    @staticmethod
    def _binding_identity(session):
        if not item_keys.SESSION.fullmatch(session):
            return None
        if session.startswith("opencode:"):
            return {"kind": "opencode", "id": session.split(":", 1)[1]}
        if session.startswith("antigravity:agy-"):
            uid = session[len("antigravity:agy-"):]
            return {"kind": "antigravity", "uuid": uid, "execution": "agy-" + uid, "agent": None}
        uuid, _, agent = session[len("claude:cc-"):].partition("/agent-")
        return {"kind": "claude", "uuid": uuid, "execution": "cc-" + uuid, "agent": agent or None}

    def _binding_reply(self, code, outcome, descriptor=None, binding=None, error=None, status=None):
        return self._json(code, {"schemaVersion": 1, "backend": "conversation", "outcome": outcome,
                                 "descriptor": descriptor, "binding": binding, "error": error,
                                 "status": status or outcome})

    def _binding_descriptor(self, projection, session, scope, leaf, role, provenance, program, title, is_main):
        role = role if isinstance(role, str) and role else "unknown"
        return {"viewId": projection + ":" + session + ":" + (scope or "") + ":" + (leaf or ""),
                "sessionKey": session,
                "roleFacts": {"role": role, "provenance": provenance, "isManager": role.lower() == "manager", "isMain": bool(is_main)},
                "program": self._known_program(program), "title": title if isinstance(title, str) else None,
                "label": title if isinstance(title, str) else None}

    def _binding_history(self, session, scope, leaf, file_epoch):
        copy = self._history_copy(session)
        if copy is None:
            return self._binding_reply(404, "missing", error="no archived conversation for that key", status="missing")
        if file_epoch and copy.get("fileEpoch") and file_epoch != copy["fileEpoch"]:
            return self._binding_reply(409, "changedBinding", error="epoch does not match this archived conversation", status="stale-epoch")
        descriptor = self._binding_descriptor("history", session, scope, leaf, copy.get("role"), copy.get("roleSource"),
                                              copy.get("program"), copy.get("title"), scope in (None, "main"))
        binding = {"projection": "history", "sessionKey": session, "sessionRef": copy.get("sessionRef"),
                   "scopeRef": copy.get("scopeRef"), "fileEpoch": copy.get("fileEpoch"), "leaf": leaf}
        return self._binding_reply(200, "ok", descriptor, binding)

    def _conversation_binding(self, query):
        if self.command != "GET":
            return self._binding_reply(405, "unavailable", error="read-only binding route", status="method")
        try:
            parsed = parse_qs(query, strict_parsing=True, keep_blank_values=False, max_num_fields=8)
        except ValueError:
            return self._binding_reply(400, "unavailable", error="binding query is malformed", status="schema")
        if "projection" in parsed or "sessionKey" in parsed:
            try:
                if (set(parsed) - {"projection", "sessionKey", "scope", "leaf", "fileEpoch"}
                        or any(len(v) != 1 or not v[0] or len(v[0]) > 512 for v in parsed.values())
                        or "projection" not in parsed or "sessionKey" not in parsed):
                    raise ReaderError(400, "schema", "binding takes projection, sessionKey, and optional scope, leaf, fileEpoch")
                projection, session = parsed["projection"][0], parsed["sessionKey"][0]
                scope = parsed.get("scope", [None])[0]
                leaf = parsed.get("leaf", [None])[0]
                file_epoch = parsed.get("fileEpoch", [None])[0]
                if projection not in ("host", "native", "opencode", "history"):
                    raise ReaderError(400, "schema", "projection must be host, native, opencode or history")
                identity = self._binding_identity(session)
                if (identity is None
                        or (projection == "opencode" and identity["kind"] != "opencode")
                        or (projection == "native" and identity["kind"] != "claude")
                        or (projection == "host" and identity["kind"] not in ("claude", "antigravity"))):
                    raise ReaderError(400, "schema", "projection does not match that session key")
                if projection == "history":
                    return self._binding_history(session, scope, leaf, file_epoch)
                sid = identity["id"] if identity["kind"] == "opencode" else identity["execution"]
                with request_room(self) as room:
                    ans = room.session(sid)
                if not ans.get("ok"):
                    if ans.get("code") == "not_found":
                        return self._binding_reply(404, "missing", error="no live conversation for that identity", status="missing")
                    raise ReaderError(503, ans.get("code") or "unavailable", ans.get("message") or "room read failed")
                row = ans["data"]
                semantic = scope or ("agent:" + identity["agent"] if identity.get("agent") else "main")
                descriptor = self._binding_descriptor(
                    projection, session, semantic, leaf, row.get("role"), "room",
                    row.get("program"), row.get("title") or sid, semantic == "main")
                binding = {"projection": projection, "sessionKey": session, "sessionRef": sid,
                           "scopeRef": semantic, "fileEpoch": None, "leaf": leaf}
                return self._binding_reply(200, "ok", descriptor, binding)
            except ReaderError as error:
                outcome = ("missing" if error.code == 404 or error.status == "missing" else
                           "changedBinding" if error.code == 409 or error.status in ("stale", "stale-epoch", "changed-index")
                           else "unavailable")
                return self._binding_reply(error.code, outcome, error=str(error), status=error.status)
        args = self._query(query)
        sid = args.get("session") or args.get("id")
        if not sid:
            raise ReaderError(400, "schema", "session required")
        with request_room(self) as room:
            row = room_value(room.session(sid))
        return self._json(200, {"schemaVersion": 1, "session": sid, "binding": row})

    # @beacon[
    #   id=opc-pane@Handler._claude_open_sessions_route,
    #   slice_labels=opc-pane,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=GET /api/claude/open-sessions reads Room.running_sessions(engine='claude') and returns {schemaVersion, ok, readAt, sessions, count}; read-only without cache.,
    # ]
    def _claude_open_sessions_route(self, query):
        if query or self.command != "GET":
            raise ReaderError(400, "schema", "open sessions takes GET without a query")
        with request_room(self) as room:
            rows = room_items(room, "running_sessions", engine="claude")
        return self._json(200, {"schemaVersion": 1, "ok": True, "readAt": int(time.time() * 1000),
                                "sessions": rows, "count": len(rows)})

    # @beacon[
    #   id=opc-pane@Handler._stopped_sessions_route,
    #   slice_labels=opc-pane,opc-app-surface,opc-session-lifecycle,
    #   kind=ast,
    #   comment=The App's stopped view (spec [ap:40QKKD] §2.2): GET /api/sessions/stopped[?engine=claude|opencode|antigravity] drains Room.stopped_sessions' bounded keyset as Room projects it with no reason filter and no closed field. Read-only; resume and close stay with their own doors.,
    # ]
    def _stopped_sessions_route(self, query):
        if self.command != "GET":
            raise ReaderError(405, "method", "stopped sessions are read-only")
        args = self._query(query)
        engine = args.get("engine") or None
        if engine not in (None, "claude", "opencode", "antigravity"):
            raise ReaderError(400, "schema", "engine must be claude, opencode or antigravity")
        with request_room(self) as room:
            rows = room_items(room, "stopped_sessions", engine=engine)
        return self._json(200, {"schemaVersion": 1, "engine": engine,
                                "sessions": rows, "count": len(rows)})

    # @beacon[
    #   id=opc-pane@Handler._neon_sessions_route,
    #   slice_labels=opc-pane,opc-neon-host,
    #   kind=ast,
    #   comment=GET /api/neon/sessions joins Room.running_sessions(engine='antigravity') with antigravity_processes() (os_probes.list_processes filtered to agy) and alone decides safeToSignIn fail-closed: true only when every running Neon row has process == 'gone' and no agy process is alive.,
    # ]
    def _neon_sessions_route(self, query):
        if query or self.command != "GET":
            raise ReaderError(400, "schema", "Neon sessions takes GET without a query")
        with request_room(self) as room:
            rows = room_items(room, "running_sessions", engine="antigravity")
        processes = getattr(self.server, "antigravity_processes", antigravity_processes)()
        safe = all(isinstance(row, dict) and row.get("process") == "gone" for row in rows) and not processes
        return self._json(200, {"schemaVersion": 1, "ok": True, "readAt": int(time.time() * 1000),
                                "sessions": rows, "count": len(rows), "processes": processes,
                                "safeToSignIn": safe})

    def _program_cards_route(self, path, query):
        if self.command != "GET":
            raise ReaderError(405, "method", "program cards are read-only")
        args = self._query(query)
        with request_room(self) as room:
            if path == "/api/program-cards/progress":
                cores = args.get("cores", "").split(",") if args.get("cores") else []
                return self._json(200, pane_program_cards.progress(room, cores))
            if "core" in args:
                return self._json(200, pane_program_cards.program_card(room, args["core"]))
            return self._json(200, pane_program_cards.snapshot(room))

    def _history_connected(self):
        """Nonblocking viewer-only poll/peek at any descriptor; never consumes bytes or cancels native work."""
        try:
            readable = select.POLLIN | select.POLLRDNORM | select.POLLRDBAND | select.POLLHUP | select.POLLERR
            poller = select.poll()
            poller.register(self.connection, readable | select.POLLPRI)
            events = poller.poll(0)
            ready = events[0][1] if events else 0
            if ready & (select.POLLNVAL | select.POLLPRI):
                return False
            return not (ready & readable) or self.connection.recv(1, socket.MSG_PEEK) != b""
        except (OSError, ValueError):
            return False

    @contextmanager
    def _observation(self, reader):
        """Bind this thread's connected-viewer peek without taking reader.lock."""
        if not self._history_connected():
            raise HistoryRequestGone()
        operation = getattr(reader, "_operation", None)
        previous = getattr(operation, "start_check", None) if operation is not None else None
        if operation is not None:
            operation.start_check = self._history_connected
        try:
            yield
        finally:
            if operation is not None:
                operation.start_check = previous

    def _history_route(self, path, query):
        try:
            if self.command != "GET":
                raise ReaderError(405, "method", "read-only History route")
            owner = getattr(self.server, "history_archive", _history_archive)
            try:
                with self._observation(owner):
                    answer = owner.route(path, query)
                if not self._history_connected():
                    raise HistoryRequestGone()
            except HistoryRequestGone:
                self.close_connection = True
                return
            body = encode_answer(answer)
            if path == "/api/history/events" and len(body) > TOOL_PART_LIMIT:
                raise ReaderError(413, "response-limit", "History events exceed 8 MiB; not cropped")
            return self._send(200, body)
        except ReaderError as error:
            return self._json(error.code, {"schemaVersion": 1, "backend": "history",
                                           "status": error.status, "error": str(error)})

    def _source(self, session):
        """Choose this request's conversation copy once from Room and verified History facts; Claude sender lookup selects native_id IS NOT NULL rows at Room."""
        from history_archive import select_copy
        if not isinstance(session, str) or not session:
            raise ReaderError(400, "schema", "exact session required")
        source_key = session
        if ":" in session:
            namespace, sid = session.split(":", 1)
            if namespace not in ("claude", "antigravity", "opencode"):
                raise ReaderError(400, "schema", "canonical session key required")
        else:
            sid = session
            source_key = None
        sources = getattr(self, "_conversation_sources", None)
        if sources is None:
            sources = self._conversation_sources = {}
        if session in sources:
            return sources[session]
        archive = getattr(self.server, "history_archive", _history_archive)
        parent_id, agent_separator, agent_id = sid.partition("/agent-")
        with request_room(self) as room:
            answer = room.session(parent_id if agent_separator else sid)
            if answer.get("ok") is True:
                row = answer["data"]
                engine = row["engine"]
                source_key = engine + ":" + sid
                purge = room.purge(sid)
                if purge.get("ok") is True:
                    row = {**row, "purge": purge["data"]}
                elif room_error_code(purge) != "not_found":
                    room_value(purge)
                decision = select_copy(source_key, row)
                if agent_separator and decision["copy"] == "live":
                    if engine != "claude":
                        raise ReaderError(400, "schema", "subagent identity requires a recorded Claude parent")
                    entries = claude_records.list_subagents(row["transcript_path"])
                    entry = next((value for value in entries if value.get("agent_file_id") == agent_id), None)
                    if entry is None:
                        raise ReaderError(404, "copy_unavailable", "the reported subagent transcript is not available")
                    row = {**row, "id": sid, "transcript_path": entry["path"]}
                # Room.messages(passed_to=) reads one state at a time; delivered messages carry their native_id
                # in "passed" and "not known" (an unconfirmed delivery), returned ones in "returned".
                sender_rows = [message for state in SENDER_MESSAGE_STATES
                               for message in room_items(room, "messages", passed_to=sid, state=state,
                                                         native_id_required="not_null", limit=200)
                               ] if engine == "claude" else []
                by_native = {message["native_id"]: message["sender"] for message in sender_rows
                             if message.get("native_id") is not None}
                row = {**row, "copy": decision["copy"], "sender": by_native.get}
            elif room_error_code(answer) == "not_found":
                if source_key is None:
                    source_key = archive.key_for_id(sid)
                decision = select_copy(source_key, None, exists=archive.has)
                row = {"copy": decision["copy"]}
                engine = None
            else:
                room_value(answer)
        result = ("history", [source_key], row) if row["copy"] == "historical" else (engine, [sid], row)
        sources[session] = sources[source_key] = sources[sid] = result
        return result

    def _item_read_page(self, backend, address, start=None, *, cursor=None, file_epoch=None, position=None):
        source, selected, facts = self._source(address[0])
        if backend != source:
            raise ReaderError(409, "copy_changed", "requested copy differs from the recorded conversation copy")
        if source == "history":
            return getattr(self.server, "history_archive", _history_archive).events(
                selected[0], fileEpoch=file_epoch, fromSeq=start, cursor=cursor)
        if source == "claude":
            if position is not None:
                native_facts = claude_reader.recorded_session(facts)
                include_sidechain = native_facts["agent_id"] is not None
                records = claude_records.read_records(native_facts["transcript_path"])
                changed = {
                    item["id"]
                    for item in claude_records.merge_answer(
                        records, after_uuid=position, include_sidechain=include_sidechain
                    )
                }
                all_items = claude_records.merge_answer(records, include_sidechain=include_sidechain)
                epoch = claude_reader._epoch(records)
                rows = _claude_native_reader._rows(native_facts, all_items, epoch)
                return {"schemaVersion": 1, "backend": "claude", "copy": "live",
                    "events": [row for row in rows if row["uuid"] in changed],
                    "position": records[-1]["uuid"] if records else None,
                    "hasMore": False, "nextCursor": None, "status": "complete"}
            return _claude_native_reader.events(facts, cursor=cursor, from_seq=start)
        if source == "opencode":
            return getattr(self.server, "opencode_conversation", _opencode_conversation).events(
                id=facts["id"], fileEpoch=file_epoch, cursor=cursor, fromSeq=start)
        if source == "antigravity":
            result = agy_records.read_conversation(facts["transcript_path"],
                engine_session_id=facts["engine_session_id"], host_session_id=facts["id"],
                retained=facts["run_dir"], after_step=int(position) if position is not None else None)
            rows = result["rows"]
            return {"schemaVersion": 1, "backend": source, "copy": "live", "events": rows,
                "position": result["position"], "hasMore": False, "nextCursor": None, "status": "complete",
                "retainedOriginal": "not known" if facts["run_dir"] is None else "read through the engine decoder"}
        raise ReaderError(503, "engine_not_known", "session engine not known")

    def _item_capture(self, key, ref, label):
        session, _, _ = item_keys.parse(key)
        backend, address, facts = self._source(session)
        if ref is not None:
            hinted_backend, hinted_address, _ = item_keys.read_ref(ref)
            if hinted_backend != backend or hinted_address != address:
                ref = None  # A location hint never chooses a different copy.

        def snapshot(source, selected, page, call):
            if source == "claude":
                return _claude_native_reader.snapshot(call["callRef"], page["fileEpoch"])
            if source == "opencode":
                return _opencode_conversation.snapshot(id=selected[0], callRef=call["callRef"], fileEpoch=page["fileEpoch"])
            if source == "history":
                return {"input": None, "output": call.get("preview"), "availability": "preview",
                        "outputProvenance": "historical preview"}
            return {"input": call.get("input"), "output": call.get("output"),
                    "outputProvenance": "native transcript"}

        return capture_item(key, ref, self._item_read_page, snapshot, label=label,
                            candidates=[(backend, address)])

    def _labelled_live(self, key):
        backend, address, facts = self._source(item_keys.parse(key)[0])
        if facts["copy"] == "historical":
            return None
        return {"backend": backend, "address": address, "copy": "live"}

    def _item_resolve(self, store, key, reader=None):
        backend, address, facts = self._source(item_keys.parse(key)[0])
        located = locate_item(key, backend, address, self._item_read_page)
        return {"schemaVersion": 1, "key": key, "copy": facts["copy"], "reader": {"backend": backend, "address": address},
                "available": located.get("seq") is not None, **located}

    def _item_note_context(self, store, query):
        args = self._query(query)
        key = args.get("key")
        if not isinstance(key, str):
            raise ReaderError(400, "schema", "key required")
        mode, budget = args.get("historyMode", "whole"), int(args.get("budgetBytes", "51200"))
        if mode not in ("whole", "budgeted"):
            raise ReaderError(400, "schema", "unknown history mode")
        if key.startswith("session:"):
            backend, address, facts = self._source(key.removeprefix("session:"))
            reply = note_context.session((backend, address), self._item_read_page, mode, budget)
        else:
            backend, address, facts = self._source(item_keys.parse(key)[0])
            entry, _ = store.get(key)
            if entry is None:
                entry, body = self._item_capture(key, args.get("ref"), None)
            else:
                body = store.body(key)
            reply = note_context.build(key, entry, body, (backend, address), self._item_read_page,
                mode, budget, args.get("subject") == "whole", whole_conversation=args.get("surroundings") == "whole")
        return self._note_context_reply(key, reply)

    # @beacon[
    #   id=opc-pane@launch_manager_route,
    #   slice_labels=opc-pane,opc-app-surface,opc-manager,
    #   kind=ast,
    #   comment=POST /api/launch-manager (both New Manager forms) delegates to F4's oc_seat.launch_manager_session (I-6 case 6) or, when optional positive integer subSessionOf is given, oc_seat.launch_manager_sub_session (birth role='manager_sub' under primary N, M1 from body/opening/subSession default) across claude, opencode, and antigravity with operationId dedupe key app:new-manager:<id>, forwarding verified Dan-door opener provenance (original, reply_segments -> dan_app, else app_notice for template-only launches) and returning sid and session_id beside session for 9h wire parity. A primary launch then writes the form's name as the returned session's name mark through claude_launch.SessionNames.set (the sidebar Rename's writer; a typed number only when the request carried one); a failed name write is reported in the reply's warnings, never swallowed. The ↳ sub-session branch writes no name mark.,
    # ]
    def _launch_manager_route(self, query):
        door = self._admit_write("/api/launch-manager")
        args = self._json_args(query)
        operation_id = args.get("operationId")
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ReaderError(400, "schema", "operationId required")
        engine = args.get("engine") or "claude"
        if engine not in ("claude", "opencode", "antigravity"):
            raise ReaderError(400, "schema", "engine must be claude, opencode, or antigravity")
        variant = args.get("effort") if "effort" in args else args.get("variant")
        is_dan = pairings.is_dan_door(door)
        raw_original = args.get("original") if is_dan else None
        if raw_original is not None and not isinstance(raw_original, str):
            raise ReaderError(400, "schema", "original must be a string")
        original_text = raw_original if isinstance(raw_original, str) and raw_original.strip() else None
        raw_segments = args.get("reply_segments") if is_dan else None
        if raw_segments is not None:
            if not isinstance(raw_segments, list):
                raise ReaderError(400, "schema", "reply_segments must be a JSON array")
            if original_text is None:
                raise ReaderError(400, "schema", "reply_segments requires original")
        reply_segments_json = json.dumps(raw_segments, ensure_ascii=False) if raw_segments is not None else None
        author_kind = "dan_app" if original_text is not None else "app_notice"
        raw_sub_of = args.get("subSessionOf")
        sub_session_of = None
        if raw_sub_of is not None:
            if isinstance(raw_sub_of, bool):
                raise ReaderError(400, "schema", "subSessionOf must be a positive integer")
            if isinstance(raw_sub_of, int):
                sub_session_of = raw_sub_of
            elif isinstance(raw_sub_of, str) and raw_sub_of.strip().isdigit():
                sub_session_of = int(raw_sub_of.strip())
            else:
                raise ReaderError(400, "schema", "subSessionOf must be a positive integer")
            if sub_session_of <= 0:
                raise ReaderError(400, "schema", "subSessionOf must be a positive integer")
        if sub_session_of is not None:
            sub_start = getattr(self.server, "manager_sub_start", None)
            if sub_start is not None:
                result = sub_start(operation_id=operation_id, engine=engine, model=args.get("model"),
                                   effort=variant, parent_number=sub_session_of, attested_actor=True, door=door)
            else:
                import oc_backend
                import oc_seat
                body = args.get("body") or args.get("opening") or _first_messages.get()["subSession"]
                with request_store(self) as store:
                    room = getattr(self.server, "room", None) or Room.over(store)
                    try:
                        result = oc_seat.launch_manager_sub_session(
                            store=store,
                            room=room,
                            engine=engine,
                            parent_number=sub_session_of,
                            body=body,
                            m1_key=f"app:new-manager:{operation_id}",
                            model=args.get("model"),
                            requested_model=args.get("requestedModel"),
                            variant=variant,
                            cwd=args.get("cwd"),
                            system_prompt=args.get("systemPrompt"),
                            title=args.get("name") or args.get("title"),
                            agent=args.get("agent"),
                            delivery=args.get("delivery") or "steer",
                            no_wait=True,
                            door=door,
                            original_text=original_text,
                            reply_segments_json=reply_segments_json,
                            author_kind=author_kind,
                            env=getattr(self.server, "attestation_env", None),
                            catalog=getattr(self.server, "catalog", None),
                            host=getattr(self.server, "host", None),
                        )
                    except oc_backend.SeatError as error:
                        raise _seat_error_to_reader(error) from error
            sid = result.get("session") if isinstance(result, dict) else None
            reply = {"schemaVersion": 1, **(result if isinstance(result, dict) else {})}
            if isinstance(sid, str) and sid:
                reply.setdefault("sid", sid)
                reply.setdefault("session_id", sid)
            return self._json(200, reply)
        raw_number = args.get("number") if "number" in args else args.get("managerSession")
        number = None
        if raw_number is not None:
            if isinstance(raw_number, bool):
                raise ReaderError(400, "schema", "number must be a positive integer")
            if isinstance(raw_number, int):
                number = raw_number
            elif isinstance(raw_number, str) and raw_number.strip().isdigit():
                number = int(raw_number.strip())
            else:
                raise ReaderError(400, "schema", "number must be a positive integer")
            if number <= 0:
                raise ReaderError(400, "schema", "number must be a positive integer")
        start = getattr(self.server, "manager_start", None)
        if start is not None:
            result = start(operation_id=operation_id, engine=engine, model=args.get("model"),
                           effort=variant, number=number, attested_actor=True, door=door)
        else:
            import oc_backend
            import oc_seat
            body = args.get("body") or args.get("opening") or _first_messages.get()["manager"]
            with request_store(self) as store:
                room = getattr(self.server, "room", None) or Room.over(store)
                try:
                    result = oc_seat.launch_manager_session(
                        store=store,
                        room=room,
                        engine=engine,
                        body=body,
                        m1_key=f"app:new-manager:{operation_id}",
                        model=args.get("model"),
                        requested_model=args.get("requestedModel"),
                        variant=variant,
                        cwd=args.get("cwd"),
                        system_prompt=args.get("systemPrompt"),
                        socket=args.get("socket"),
                        title=args.get("name") or args.get("title"),
                        agent=args.get("agent"),
                        number=number,
                        delivery=args.get("delivery") or "steer",
                        no_wait=True,
                        attested_app_start=True,
                        door=door,
                        original_text=original_text,
                        reply_segments_json=reply_segments_json,
                        author_kind=author_kind,
                        env=getattr(self.server, "attestation_env", None),
                        catalog=getattr(self.server, "catalog", None),
                        host=getattr(self.server, "host", None),
                    )
                except oc_backend.SeatError as error:
                    raise _seat_error_to_reader(error) from error
        sid = result.get("session") if isinstance(result, dict) else None
        reply = {"schemaVersion": 1, **(result if isinstance(result, dict) else {})}
        if isinstance(sid, str) and sid:
            reply.setdefault("sid", sid)
            reply.setdefault("session_id", sid)
            name = args.get("name") or args.get("title")
            if isinstance(name, str) and name.strip():
                # The form's name becomes the started session's name mark, through the one writer the
                # sidebar Rename uses. The launch has already happened, so a failed write is reported in
                # the reply's warnings rather than turned into an error that would invite a second launch.
                try:
                    claude_launch.SessionNames().set(
                        sid, name, **({"manager_session": str(number)} if number is not None else {}))
                except Exception as error:  # noqa: BLE001 - reported to the caller, never swallowed
                    reply["warnings"] = [*(reply.get("warnings") or []),
                                         f"the name {name!r} was not saved for {sid}: {error}"]
        return self._json(200, reply)

    def _claude_route(self, path, query):
        if path in ("/api/claude/control", "/api/claude/reconnect"):
            args = self._json_args(query)
            sid, generation = args.get("targetRef"), args.get("generation")
            if not isinstance(sid, str) or type(generation) is not int:
                raise ReaderError(400, "schema", "targetRef and generation required")
            with request_room(self) as room:
                row = room_value(room.session(sid))
            if row["generation"] != generation:
                raise ReaderError(409, "stale_generation", "generation changed")
            if row.get("purge_state") == "purged":
                raise ReaderError(409, "target_deleted", f"session {sid} is deleted")
            door = self._request_door()
            operation = args.get("operation")
            if path.endswith("reconnect") or operation == "resume_model":
                if row["engine"] not in ("claude", "antigravity"):
                    raise ReaderError(409, "wrong_engine", "resume is Claude or Antigravity only")
                if path.endswith("reconnect") and row["process"] != "gone":
                    raise ReaderError(409, "process_" + row["process"].replace(" ", "_"), "process is not recorded gone")
                import oc_backend
                import oc_seat
                resumer = getattr(self.server, "resume_session", None) or oc_seat.resume_session
                options = {"model": args["model"]} if operation == "resume_model" else {}
                with request_store(self) as store:
                    resume_room = getattr(self.server, "room", None) or Room.over(store)
                    try:
                        result = resumer(sid, expect_generation=generation, live_replacement=False,
                                         attested_actor=True, door=door, store=store, room=resume_room,
                                         host=getattr(self.server, "host", None),
                                         env=getattr(self.server, "attestation_env", None), **options)
                    except oc_backend.SeatError as error:
                        raise _seat_error_to_reader(error) from error
            elif operation in ("interrupt", "apply_effort"):
                if row.get("live_state") == "stopped" or row.get("ended_by_act") is True:
                    raise ReaderError(409, "session_stopped", f"session {sid} is stopped")
                if row["engine"] == "opencode":
                    if operation != "interrupt":
                        raise ReaderError(400, "schema", "OpenCode effort is part of its model choice")
                    transport = getattr(self.server, "opencode_json", opencode_json)
                    result = transport("POST", "/api/session/" + quote(sid, safe="") + "/interrupt")
                elif row["engine"] == "antigravity":
                    raise ReaderError(409, "not_offered", "the Neon host has no " + operation + " operation")
                else:
                    import oc_backend
                    host = getattr(self.server, "host", None) or oc_backend.connect(require_seats=False, wait=False)
                    fields = {"effort": args["effort"]} if operation == "apply_effort" else {}
                    result = host.call(operation, execution_id=sid, generation=generation, **fields)
            else:
                raise ReaderError(400, "schema", "unknown control operation")
            return self._json(200, {"schemaVersion": 1, "result": result})
        if path == "/api/claude/first-messages":
            if self.command == "GET":
                return self._json(200, envelope(**_first_messages.get()))
            args = self._json_args(query)
            return self._json(200, envelope(**_first_messages.set(
                {key: value for key, value in args.items() if key not in ("schemaVersion", "backend")})))
        if path == "/api/claude/rename":
            args = self._json_args(query)
            sid, name = args.get("targetRef"), args.get("name")
            if not isinstance(sid, str) or not isinstance(name, str):
                raise ReaderError(400, "schema", "targetRef and name required")
            with request_room(self) as room:
                row = room_value(room.session(sid))
            names = claude_launch.SessionNames()
            value = names.set(row["id"], name) if name else names.forget(row["id"])
            return self._json(200, {"schemaVersion": 1, "name": value})
        if path == "/api/claude/launch-defaults":
            return self._json(200, {"schemaVersion": 1, **claude_launch.launch_defaults_payload()})
        args = self._query(query)
        if path == "/api/claude/sessions":
            with request_room(self) as room:
                if "since" in args or "until" in args:
                    if not hasattr(room, "sessions_overlapping"):
                        raise ReaderError(503, "sessions_overlapping_not_available", "Room.sessions_overlapping not available")
                    def _opt_float(name):
                        if name not in args:
                            return None
                        try:
                            val = float(args[name])
                        except (TypeError, ValueError) as error:
                            raise ReaderError(400, "schema", f"{name} must be a finite number") from error
                        if not math.isfinite(val):
                            raise ReaderError(400, "schema", f"{name} must be a finite number")
                        return val
                    rows = room_items(room, "sessions_overlapping",
                                      since=_opt_float("since"), until=_opt_float("until"), engine="claude")
                else:
                    rows = room_items(room, "running_sessions", engine="claude")
            return self._json(200, {"schemaVersion": 1, "sessions": rows})
        if self.command == "POST":
            args = self._json_args(query)
        sid = args.get("session") or args.get("id") or args.get("targetRef")
        if path == "/api/claude/subagents":
            backend, address, facts = self._source(sid)
            if facts["copy"] != "live" or backend != "claude":
                raise ReaderError(404, "copy_unavailable", "live Claude subagent source not available")
            return self._json(200, _claude_native_reader.subagents(facts))
        if path == "/api/claude/glance":
            from claude_glance import ClaudeGlance
            backend, address, facts = self._source(sid)
            if facts["copy"] == "historical":
                return self._json(200, _history_archive.glance(address[0]))
            if backend != "claude":
                raise ReaderError(409, "wrong_engine", "Claude glance requires a recorded Claude source")
            return self._json(200, ClaudeGlance().glance(facts))
        if path in ("/api/claude/events", "/api/claude/turns"):
            backend, address, facts = self._source(sid)
            return self._json(200, self._item_read_page(backend, address,
                cursor=args.get("cursor"), file_epoch=args.get("fileEpoch"),
                position=args.get("after_uuid") or args.get("after_step")))
        if path == "/api/claude/context":
            backend, address, facts = self._source(sid)
            reply = note_context.session((backend, address), self._item_read_page,
                args.get("historyMode", "whole"), int(args.get("budgetBytes", "51200")))
            return self._json(200, {"schemaVersion": 1, **reply})
        if path == "/api/claude/inspect":
            reader = getattr(self.server, "claude_reader", _claude_reader)
            return self._json(200, reader.snapshot(args["callRef"], args["fileEpoch"]))
        raise ReaderError(404, "not_found", "Claude route not found")

    # @beacon[
    #   id=opc-pane@opencode_route,
    #   slice_labels=opc-pane,opc-opencode-sessions,opc-app-surface,
    #   kind=ast,
    #   comment=Read-only OpenCode API routes behind existing _request_door(): includes stateless Cache-Control no-store GET /api/opencode/models?id=<sid> requiring exact id query (400 schema on missing/blank/extra keys incl. directory, 405 on HEAD/non-GET), resolving native oc_client.oc_session(sid) location.directory into oc_client.oc_models(directory=...) with zero default-Location fallback (404 opencode_session_not_found / 400 invalid_argument / 503 opencode_location_unavailable / 404 opencode_location_not_found / 503 opencode_models_unavailable) beside programs, glance, events, context, and inspect.,
    # ]
    def _opencode_route(self, path, query):
        if path == "/api/opencode/models":
            if self.command != "GET":
                raise ReaderError(405, "method", "opencode models is GET only")
            if not query:
                raise ReaderError(400, "schema", "opencode models requires exact id query parameter")
            try:
                params = parse_qs(query, strict_parsing=True, keep_blank_values=True)
            except ValueError:
                raise ReaderError(400, "schema", "opencode models requires exact id query parameter") from None
            if set(params.keys()) != {"id"} or len(params["id"]) != 1:
                raise ReaderError(400, "schema", "opencode models requires exact id query parameter")
            sid = params["id"][0].strip()
            if not sid:
                raise ReaderError(400, "schema", "opencode models requires exact id query parameter")
            session_reader = getattr(self.server, "opencode_session", None) or oc_client.oc_session
            try:
                sess = session_reader(sid)
            except oc_client.OpenCodeError as err:
                if err.status == 404:
                    raise ReaderError(404, "opencode_session_not_found", f"OpenCode session not found: {err}") from None
                if err.status == 400:
                    raise ReaderError(400, "invalid_argument", f"Invalid OpenCode session id: {err}") from None
                raise ReaderError(503, "opencode_models_unavailable", f"OpenCode session unavailable: {err}") from None
            except (urllib.error.URLError, OSError, TimeoutError, ValueError, RuntimeError) as err:
                raise ReaderError(503, "opencode_models_unavailable", f"OpenCode session unavailable: {err}") from None
            if not isinstance(sess, dict):
                raise ReaderError(503, "opencode_models_unavailable", "OpenCode session returned non-object payload")
            loc = sess.get("location")
            raw_dir = loc.get("directory") if isinstance(loc, dict) else None
            directory = raw_dir.strip() if isinstance(raw_dir, str) else ""
            if not directory or not directory.startswith("/") or "\x00" in directory:
                raise ReaderError(
                    503,
                    "opencode_location_unavailable",
                    f"OpenCode session {sid} missing valid location.directory",
                )
            models_reader = getattr(self.server, "opencode_models", None) or oc_client.oc_models
            try:
                raw = models_reader(directory=directory)
                models = _project_opencode_models(raw)
            except oc_client.OpenCodeError as err:
                if err.status == 404:
                    raise ReaderError(
                        404,
                        "opencode_location_not_found",
                        f"OpenCode session location unavailable ({directory}): {err}",
                    ) from None
                raise ReaderError(503, "opencode_models_unavailable", f"OpenCode models unavailable: {err}") from None
            except (urllib.error.URLError, OSError, TimeoutError, ValueError, RuntimeError) as err:
                raise ReaderError(503, "opencode_models_unavailable", f"OpenCode models unavailable: {err}") from None
            return self._json(200, {
                "schemaVersion": 1,
                "backend": "opencode",
                "session": sid,
                "directory": directory,
                "models": models,
            })
        if self.command == "POST":
            args = self._json_args(query)
        else:
            args = self._query(query)
        if path == "/api/opencode/programs":
            override = getattr(self.server, "opencode_programs", None)
            if override is not None:
                return self._json(200, override.programs())
            from opencode_programs import OpenCodePrograms, room_places, room_universe
            with request_room(self) as room:
                rows = room_items(room, "running_sessions", engine="opencode")
                payload = OpenCodePrograms(
                    universe_state=room_universe(room),
                    places=room_places(rows),
                ).programs(view=args.get("view", "all"), open_ids=[row["id"] for row in rows])
            return self._json(200, payload)
        sid = args.get("id") or args.get("session")
        if path == "/api/opencode/glance":
            from opencode_programs import OpenCodePrograms
            return self._json(200, OpenCodePrograms().glance(sid))
        if path == "/api/opencode/events":
            backend, address, facts = self._source(sid)
            return self._json(200, self._item_read_page(backend, address))
        if path == "/api/opencode/context":
            backend, address, facts = self._source(sid)
            return self._json(200, note_context.session((backend, address), self._item_read_page,
                args.get("historyMode", "whole"), int(args.get("budgetBytes", "51200"))))
        if path == "/api/opencode/inspect":
            return self._json(200, _opencode_conversation.snapshot(
                id=sid, callRef=args["callRef"], fileEpoch=args["fileEpoch"]))
        raise ReaderError(404, "not_found", "OpenCode route not found")

    # @beacon[
    #   id=opc-pane@Handler._usage_route,
    #   slice_labels=opc-pane,opc-app-surface,opc-host-callers,
    #   kind=ast,
    #   comment=GET /api/usage accepts no query or one provider or registry account filter and runs the published usage JSON child; exit zero returns its object unchanged as 200 and a failed child returns its parsed object as 503 or request_failed for unparsed output. No cache or alternate quota route.,
    # ]
    def _usage_route(self, query):
        if self.command != "GET":
            raise ReaderError(405, "method", "usage is read-only")
        args = self._query(query)
        if (set(args) not in (set(), {"provider"}, {"account"}) or
                any(not value for value in args.values()) or
                ("account" in args and (":" not in args["account"] or not all(args["account"].split(":", 1))))):
            raise ReaderError(400, "schema", "usage takes one provider or P:LABEL account, or no query")
        run = getattr(self.server, "usage_reader", None)
        if run is not None:
            answer = run(args)
        else:
            from published_source import stable_entry
            command = ["/bin/bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "usage", "--json"]
            if args.get("account"):
                command.extend(("--account", args["account"]))
            elif args.get("provider"):
                command.extend(("--provider", args["provider"]))
            result = subprocess.run(command, capture_output=True, text=True)
            try:
                answer = strict_json(result.stdout)
            except (ValueError, TypeError):
                return self._json(503, {"schemaVersion": 1, "backend": "usage", "status": "request_failed",
                                        "error": result.stderr or "usage output was not JSON"})
            if result.returncode:
                return self._json(503, answer)
        return self._json(200, answer)

    def _telemetry_route(self, query):
        args = parse_qs(query, strict_parsing=True, keep_blank_values=True)
        owner = getattr(self.server, "telemetry", None) or pane_telemetry
        if set(args) == {"program"} and len(args["program"]) == 1:
            return self._json(200, owner.program(args["program"][0]))
        if set(args) == {"sid"}:
            return self._json(200, owner.sessions(args["sid"]))
        raise ReaderError(400, "schema", "telemetry takes one program or exact session ids")

    def _companion_asset_file(self, path):
        if self.command != "GET":
            raise ReaderError(405, "method", "assets are GET only")
        commit, separator, rel = path.removeprefix("/src/companion/").partition("/")
        if not separator or not re.fullmatch(r"[0-9a-f]{40}", commit) or not rel:
            raise ReaderError(404, "not_found", "companion asset not found")
        is_v2 = rel.startswith("v2/")
        asset_rel = rel.removeprefix("v2/") if is_v2 else rel

        def locate(repo_root):
            package = "manager-v2" if is_v2 and asset_rel != "tag-filter.js" else "transcription-pane"
            base_root = (repo_root / package / "static").resolve()
            target = (base_root / asset_rel).resolve()
            if base_root not in target.parents or target.suffix.lower() == ".html":
                return None
            return target

        try:
            loaded = Handler._read_published_asset(self, "opencode-companion", commit, "companion_source", locate)
        except OSError as error:
            raise ReaderError(503, "asset_read_failed", str(error)) from error
        if loaded is None:
            raise ReaderError(404, "not_found", f"companion commit {commit} not found")
        if loaded is False:
            raise ReaderError(404, "not_found", "companion asset not found")
        target, data = loaded
        ctype = mimetypes.guess_type(target.name)[0]
        if ctype is None and target.suffix.lower() == ".webmanifest":
            ctype = "application/manifest+json"
        ctype = ctype or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        return self._send(200, data, ctype, cache_control=IMMUTABLE_CACHE_CONTROL)

    def _serve_html(self, parsed):
        if self.command != "GET":
            raise ReaderError(405, "method", "page is GET only")
        relative = parsed.path.lstrip("/")
        if relative not in HTML_ROUTE_MAP:
            raise ReaderError(404, "not_found", "page not found")
        html_name = HTML_ROUTE_MAP[relative]
        store = getattr(self.server, "source_store", None)
        if store is not None:
            try:
                plan = self._page_source_plan(parsed.query)
            except published_source.SourceError as error:
                return self._json(503, {"error": str(error), "code": error.code})
            companion, nexus, extra = plan["served_companion"], plan["served_nexus"], plan["extra_meta"]
            base = (pathlib.Path(companion["root"]) / "transcription-pane" / "static").resolve()
        else:
            companion = getattr(self.server, "companion_source", None)
            nexus = getattr(self.server, "nexus_source", None)
            extra = None
            base = STATIC.resolve()
            if isinstance(companion, dict) and companion.get("root"):
                candidate = (pathlib.Path(companion["root"]) / "transcription-pane" / "static").resolve()
                if (candidate / html_name).is_file():
                    base = candidate
        target = (base / html_name).resolve()
        if base not in target.parents or not target.is_file():
            return self._json(404, {"error": "not found"})
        try:
            document = target.read_bytes()
        except FileNotFoundError:
            return self._json(404, {"error": "not found"})
        try:
            stamped = published_source.asset_document(document, companion, nexus, extra_meta=extra)
        except ValueError as error:
            return self._json(503, {"error": str(error)})
        return self._send(200, stamped, "text/html; charset=utf-8")

    def _dispatch(self):
        parsed = urlsplit(self.path)
        path, query = parsed.path, parsed.query
        if path == "/v2" or path.startswith(("/v2/", "/api/v2/")):
            import importlib
            v2 = importlib.import_module("manager-v2.server")
            return v2.dispatch(self, path, query)
        direct = {
            "/api/app/metadata": self._app_metadata_route,
            "/api/pane-quiet": lambda q: self._activity_route(path, q),
            "/api/pins": self._pins_route, "/api/showcase": self._showcase_route,
            "/api/bookmarks": self._bookmarks_route, "/api/session-notes": self._session_notes_route,
            "/api/note-writer": self._note_writer_route, "/api/dictation": self._dictation_route,
            "/api/boom": self._boom_route, "/api/tokens": self._tokens_route,
            "/api/backup/status": self._backup_status_route, "/api/native/status": self._native_status_route,
            "/api/neon/sessions": self._neon_sessions_route,
            "/api/sessions/stopped": self._stopped_sessions_route,
            "/api/claude/open-sessions": self._claude_open_sessions_route,
            "/api/desk/history": self._desk_history_route, "/api/desk/explain": self._desk_explain_route,
            "/api/program-seal": self._program_seal_route, "/api/view/roots": self._view_roots_route,
            "/api/conversation/binding": self._conversation_binding,
            "/api/send": self._send_route, "/api/session/close": self._close_press,
            "/api/away/status": self._away_status_route,
            "/api/away/set": self._away_set_route, "/api/away/retry": self._away_retry_route,
            "/api/opencode/model": self._opencode_model_route,
            "/api/usage": self._usage_route, "/api/telemetry": self._telemetry_route,
        }
        if path in direct:
            return direct[path](query)
        if path.startswith("/api/pairing/"):
            return self._pairing_route(path, query)
        if path.startswith("/api/glimpse/"):
            return self._glimpse_route(path, query)
        if path.startswith("/src/nexus/"):
            return self._nexus_md_file(path)
        if path.startswith("/src/companion/"):
            return self._companion_asset_file(path)
        if path.startswith("/files/"):
            return self._files_route(path)
        if path.startswith("/api/files/"):
            return self._files_api_route(path, query)
        if path.startswith("/api/read-aloud/"):
            return self._read_aloud_route(path, query)
        if path.startswith("/api/marks/"):
            return self._marks_route(path.removeprefix("/api/marks/"), query)
        if path in ("/api/item-stars", "/api/item-stars/resolve", "/api/item-stars/note-context"):
            return self._item_stars_route(path, query)
        if path.startswith("/api/standing-agents"):
            return self._standing_agents_route(path, query)
        if path.startswith("/api/claude/account"):
            return self._claude_accounts_route(path, query)
        if path.startswith("/api/chatgpt/"):
            return self._chatgpt_route(path, query)
        if path.startswith("/api/program-cards") and self.command == "GET":
            return self._program_cards_route(path, query)
        if path.startswith("/api/history/"):
            return self._history_route(path, query)
        if path == "/api/launch-manager":
            return self._launch_manager_route(query)
        if path == "/api/neon/gate":
            return self._neon_gate_route(query)
        if path.startswith("/api/claude/"):
            return self._claude_route(path, query)
        if path.startswith("/api/opencode/"):
            return self._opencode_route(path, query)
        return self._serve_html(parsed)

    # @beacon[
    #   id=opc-pane@Handler._route,
    #   slice_labels=opc-pane,opc-app-surface,
    #   kind=ast,
    #   comment=The single HTTP entry verifies the credential door and exact write class, counts in-flight mutations, records per-request wall/CPU timing to pane_sampler, dispatches V2 in process, and maps ReaderError, ToolError, InvalidRecipient (400 invalid_target), InvalidEnvelope (400 invalid_argument), StateRefused with its unchanged details, StaleBuildError, and record errors by name before falling through to HTTP 503 request_failed.,
    # ]
    def _route(self):
        started = time.monotonic()
        cpu = time.thread_time()
        self._reply_status = None
        self._reply_bytes = 0
        self._verified_door = None
        self._conversation_sources = {}
        path = urlsplit(self.path).path
        counted = False
        try:
            self._request_door()
            if self.command in ("POST", "PUT", "PATCH", "DELETE") and not path.startswith("/api/history/"):
                self._admit_write(path)
                counted = path in MUTATION_PATHS or path.startswith("/api/marks/")
            if counted:
                _activity.begin(path)
            return self._dispatch()
        except MarkMigrationPendingError as error:
            return self._json(503, {"schemaVersion": 1, "status": "mark_migration_pending", "error": str(error)},
                              headers={"Retry-After": "5"})
        except (ReaderError, ToolError) as error:
            return self._json(error.code, {"schemaVersion": 1, "ok": False,
                "status": getattr(error, "status", "request"), "error": str(error)})
        except InvalidRecipient as error:
            return self._json(400, {"schemaVersion": 1, "ok": False,
                "status": "invalid_target", "error": str(error)})
        except InvalidEnvelope as error:
            return self._json(400, {"schemaVersion": 1, "ok": False,
                "status": "invalid_argument", "error": str(error)})
        except StateRefused as error:
            return self._json(_state_refused_status(error.code),
                              {"schemaVersion": 1, "ok": False, "status": error.code,
                               "error": str(error), "details": error.details})
        except StaleBuildError as error:
            return self._json(503, {"schemaVersion": 1, "ok": False, "status": "stale_build", "error": str(error)})
        except (claude_records.ClaudeRecordError, agy_records.AgyRecordError) as error:
            status = getattr(error, "code", "read_failed")
            code = 409 if status == "position_unknown" else 404 if status == "copy_unavailable" else 503
            return self._json(code, {"schemaVersion": 1, "ok": False, "status": status, "error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as error:
            logging.getLogger(__name__).exception("App request failed: %s %s", self.command, path)
            return self._json(503, {"schemaVersion": 1, "ok": False,
                "status": "request_failed", "error": f"{type(error).__name__}: {error}"})
        finally:
            if counted:
                _activity.end(path)
            sampler = getattr(getattr(self, "server", None), "pane_sampler", None)
            if sampler is not None:
                sampler.record(path, self.command, self._reply_status, time.monotonic() - started,
                               time.thread_time() - cpu, self._reply_bytes,
                               self.headers.get("X-Pane-Tab") or self.headers.get("X-Four-Tab"),
                               threading.active_count())

    def do_OPTIONS(self):
        path = urlsplit(self.path).path
        if path.startswith("/api/history/"):
            return self._json(403, {"schemaVersion": 1, "backend": "history",
                                    "status": "preflight_not_admitted",
                                    "error": "History routes grant no cross-origin preflight"})
        return self._json(403, {"status": "preflight_not_admitted", "error": "no cross-origin preflight"})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _route


def antigravity_processes(proc=pathlib.Path("/proc")):
    """One live OS pass via os_probes.list_processes, not session discovery or state ownership."""
    from adapters import os_probes
    try:
        samples = os_probes.list_processes(proc_root=proc)
    except os_probes.OsProbeUnknown as error:
        raise ReaderError(503, "process_read_failed", str(error)) from error
    rows = []
    for sample in samples:
        if sample.argv is None:
            raise ReaderError(
                503,
                "process_read_failed",
                f"PID {sample.pid} cmdline not known: {sample.field_errors.get('argv', 'unreadable')}",
            )
        if not sample.argv:
            continue
        executable = sample.argv[0]
        if os.path.basename(executable) != "agy":
            continue
        rows.append({"pid": sample.pid, "executable": executable})
    rows.sort(key=lambda row: row["pid"])
    return rows


def sd_notify(payload: str, *, notify_socket: str | None = None) -> bool:
    """Send one systemd sd_notify datagram (READY=1) to NOTIFY_SOCKET; False when unset."""
    addr = os.environ.get("NOTIFY_SOCKET") if notify_socket is None else notify_socket
    if not addr:
        return False
    target = "\0" + addr[1:] if addr.startswith("@") else addr
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload.encode("utf-8"), target)
    return True


# @beacon[
#   id=opc-pane@pane_main,
#   slice_labels=opc-pane,opc-app-surface,opc-runtime-code,
#   kind=ast,
#   comment=Starts the published-snapshot Manager App as one attested Type=notify system service with in-process V2, binding 127.0.0.1:9911 and attaching source/policy state before sending READY=1 over NOTIFY_SOCKET (popping NOTIFY_SOCKET from os.environ afterward) and entering serve_forever; no agent children, followers or private state projections.,
# ]
def main(argv=None, *, notify=sd_notify):
    parser = argparse.ArgumentParser(description="Manager App system service")
    parser.add_argument("--nexus-commit")
    parser.add_argument("--log-file")
    args = parser.parse_args(argv)
    source = published_source.identity_from_file(__file__)
    if source is None:
        raise SystemExit("published source identity not recorded; use transcription-pane/start.sh")
    store = published_source.SourceStore()
    nexus = (store.materialize("workflowy-nexus-mcp-tools", args.nexus_commit)
             if args.nexus_commit else store.select_published("workflowy-nexus-mcp-tools", refresh=False))
    access_verifier = load_remote_policy()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    previous = None
    try:
        httpd.source_store = store
        httpd.companion_source = source
        httpd.nexus_source = nexus.to_dict()
        httpd.access_verifier = access_verifier
        previous = signal.signal(
            signal.SIGTERM,
            lambda *_: threading.Thread(target=httpd.shutdown, name="App shutdown", daemon=True).start(),
        )
        if notify("READY=1"):
            os.environ.pop("NOTIFY_SOCKET", None)
        httpd.serve_forever()
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
