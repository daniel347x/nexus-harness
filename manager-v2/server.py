"""Manager App v2 in-process dispatcher, called from transcription-pane/server.py's own route table.

`dispatch(handler, path, query)` answers the V2 namespace — `/v2`, `/v2/<asset>`, `/api/v2/*` — through the
main handler's `_json`, `_bounded_json` and `_send`: one HTTP endpoint, one verified door (the handler's
`_request_door` / `_admit_write` did that before this module is reached), one process. There is no second
HTTP service, no private SQLite store, no proxy, no follower thread, no cache and no long-poll hold; every
route is one live Room / MarkStore / engine-decoder request (see `reader` and `marks_bridge`).

Returns True when the path belongs to the V2 namespace and was answered here (an unknown V2 path answers
404 `not_found`, never silence), False for anything outside it.
"""
from __future__ import annotations

import mimetypes
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

_HERE = Path(__file__).resolve().parent
from . import marks_bridge, reader
from .marks_bridge import MarkBridgeError

STATIC_DIR = _HERE / "static"
TAG_FILTER_CORE = _HERE.parent / "transcription-pane" / "static" / "tag-filter.js"
MARK_BODY_LIMIT = 256 * 1024


def _json(handler: Any, code: int, payload: dict[str, Any]) -> None:
    handler._json(code, payload)


def _fail(handler: Any, error: MarkBridgeError) -> None:
    _json(handler, error.code, {"ok": False, "status": error.status, "error": str(error)})


def _query_dict(handler: Any, query: Any) -> dict[str, str]:
    """One value per field, through the main handler's own strict parser when it has one."""
    if isinstance(query, dict):
        return {str(key): str(value) for key, value in query.items()}
    text = "" if query is None else str(query)
    if not text:
        return {}
    strict = getattr(handler, "_query", None)
    if callable(strict):
        return strict(text)
    try:
        values = parse_qs(text, strict_parsing=True, keep_blank_values=True)
    except ValueError:
        raise MarkBridgeError(400, "schema", "invalid query") from None
    if any(len(value) != 1 for value in values.values()):
        raise MarkBridgeError(400, "schema", "one value per query field required")
    return {key: value[0] for key, value in values.items()}


def _int_field(query: dict[str, str], key: str, default: int | None) -> int | None:
    raw = query.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise MarkBridgeError(400, "schema", f"{key} must be an integer") from None


def _normalize(handle: str | None) -> str | None:
    """An AP handle in its canonical `[ap:CORE]` form; a bare core is accepted, nothing else is guessed."""
    if handle is None or not handle.strip():
        return None
    raw = handle.strip()
    if raw.startswith("[ap:") and raw.endswith("]"):
        return raw
    matched = marks_bridge.CORE_RE.fullmatch(raw)
    if not matched:
        raise MarkBridgeError(400, "schema", f"invalid program handle: {handle!r}")
    return f"[ap:{matched.group(1)}]"


def _method(handler: Any) -> str:
    return str(getattr(handler, "command", "GET") or "GET")


def _source_info(handler: Any) -> dict[str, Any]:
    """The served unit's own recorded source identity, or an honest 'not recorded'."""
    info = getattr(getattr(handler, "server", None), "companion_source", None)
    if isinstance(info, dict):
        return {"commit": info.get("commit"), "root": info.get("root")}
    try:
        import published_source  # the one published-source identity reader

        identity = published_source.identity_from_file(_HERE / "server.py")
    except ImportError:
        return {"commit": "not recorded"}
    return identity if isinstance(identity, dict) else {"commit": "not recorded"}


def _health(handler: Any) -> None:
    import standing_agents  # the one owner of the oc-engine systemctl read (Desk D-585 Note 1)

    with _request_room(handler) as room:
        probe = reader.probe_room(room)
    _json(handler, 200, {
        "ok": True,
        "pid": os.getpid(),
        "source": _source_info(handler),
        "engine": standing_agents.engine_reading(),
        "room": probe,
    })


def _request_room(handler: Any):
    """Borrow explicit test Room injections, otherwise use the App's per-operation serialized owned door."""
    from contextlib import contextmanager

    @contextmanager
    def scope():
        injected = getattr(getattr(handler, "server", None), "room", None)
        if injected is not None:
            yield injected
            return
        import app_room_hub
        path = marks_bridge.resolve_engine_db_path()
        if path is None or not path.is_file():
            raise MarkBridgeError(503, "engine_store_unavailable", f"engine store not found: {path}")
        with app_room_hub.open_room(path) as room:
            yield room

    return scope()


def _asset_path(rel: str) -> Path:
    """The file behind one `/v2/<asset>` path: the shared tag-filter core, else this package's static."""
    if rel == "tag-filter.js":
        return TAG_FILTER_CORE
    target = (STATIC_DIR / rel).resolve()
    if STATIC_DIR.resolve() not in target.parents:
        raise MarkBridgeError(404, "not_found", f"asset not found: {rel}")
    if target.suffix.lower() == ".html" and rel != "index.html":
        raise MarkBridgeError(404, "not_found", f"asset not found: {rel}")
    return target


# @beacon[
#   id=opc-v2@page_document,
#   slice_labels=opc-v2,opc-app-surface,
#   kind=ast,
#   comment=Serves the V2 page through published_source.asset_document with the same served plan the main page uses (or the handler's bound companion/nexus sources), so every asset the page loads keeps its requested snapshot; no bound sources means no snapshot to preserve and the stored page is served unchanged.,
# ]
def _page_document(handler: Any, data: bytes) -> bytes:
    """The V2 page through published_source.asset_document: the same served snapshot, stamped and pinned.

    With the App's SourceStore the served plan is the one the main page uses (so the V2 page and its assets
    come from the same requested snapshot); without it the handler's own bound companion/nexus sources are
    stamped. No bound sources means no snapshot to preserve, and the page is served as stored.
    """
    server = getattr(handler, "server", None)
    store = getattr(server, "source_store", None)
    plan = getattr(handler, "_page_source_plan", None)
    extra_meta = None
    if callable(getattr(store, "latest_published", None)) and callable(plan):
        served = plan("")
        companion, nexus = served["served_companion"], served["served_nexus"]
        extra_meta = served.get("extra_meta")
    else:
        companion = getattr(server, "companion_source", None)
        nexus = getattr(server, "nexus_source", None)
    if not (isinstance(companion, dict) and isinstance(nexus, dict)):
        return data
    import published_source  # the one document stamper and source-asset rewriter

    return published_source.asset_document(data, companion, nexus, extra_meta=extra_meta)


def _serve_asset(handler: Any, rel: str) -> None:
    if _method(handler) not in ("GET", "HEAD"):
        raise MarkBridgeError(405, "method", "assets are GET only")
    target = _asset_path(rel)
    try:
        data = target.read_bytes()
    except FileNotFoundError as error:
        raise MarkBridgeError(404, "not_found", f"asset not found: {rel}") from error
    except OSError as error:
        raise MarkBridgeError(503, "asset_read_failed", f"{target}: {error}") from error
    if rel == "index.html":
        data = _page_document(handler, data)
    ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype == "application/javascript":
        ctype += "; charset=utf-8"
    handler._send(200, data, ctype, cache_control="no-cache")


def _session_marks_payload(handler: Any, session: str | None) -> None:
    with _request_room(handler) as room:
        if session:
            data = marks_bridge.read_session_marks(marks_bridge.USE_DEFAULT_ENGINE_DB, session, room=room)
            turn_items = marks_bridge.read_turn_items(marks_bridge.USE_DEFAULT_ENGINE_DB, room=room)
            noted = turn_items.get("items") if isinstance(turn_items.get("items"), dict) else {}
            prefix = f"turn:{data['session_id']}@"
            for subject, entry in noted.items():
                if not isinstance(subject, str) or not subject.startswith(prefix) or not isinstance(entry, dict):
                    continue
                note = str(entry.get("note") or "")
                if not note.strip():
                    continue
                turn = data["turns"].setdefault(subject, {"read": None, "starred": False, "tags": []})
                turn["note"] = note
                turn["noted_at"] = entry.get("noted_at")
                turn["note_version"] = entry.get("note_version")
        else:
            data = marks_bridge.read_global_marks(marks_bridge.USE_DEFAULT_ENGINE_DB, room=room)
    data.pop("witness", None)
    _json(handler, 200, data)


def _marks_post(handler: Any) -> None:
    if _method(handler) != "POST":
        raise MarkBridgeError(405, "method", "marks take GET or POST")
    if not callable(getattr(handler, "_bounded_json", None)):
        raise MarkBridgeError(500, "internal", "the main handler offers no bounded JSON reader")
    body = handler._bounded_json(MARK_BODY_LIMIT)
    if not isinstance(body, dict):
        raise MarkBridgeError(400, "schema", "mark payload must be a JSON object")
    with _request_room(handler) as room:
        result = marks_bridge.mutate_mark(
            marks_bridge.USE_DEFAULT_ENGINE_DB, body,
            capture=lambda subject: reader.turn_capture(room, subject),
        )
        try:
            if result.get("scope") == "global":
                snapshot = marks_bridge.read_global_marks(marks_bridge.USE_DEFAULT_ENGINE_DB, room=room)
                snapshot.pop("witness", None)
                result["marks"] = snapshot
            else:
                sid = result.get("session")
                subject = str(result.get("subject") or "")
                if subject.startswith("turn:"):
                    sid = sid or subject[len("turn:"):].partition("@")[0]
                if sid:
                    result["session_marks"] = marks_bridge.read_session_marks(
                        marks_bridge.USE_DEFAULT_ENGINE_DB, str(sid), room=room)
        except MarkBridgeError as error:
            result["snapshot_error"] = {"code": error.code, "status": error.status, "error": str(error)}
    _json(handler, 200, result)


def _notes_route(handler: Any, tail: str, query: dict[str, str]) -> None:
    head, separator, rest = tail.partition("/")
    kind = unquote(head).strip()
    subject_id = unquote(rest).strip() if separator else ""
    if not kind or not subject_id:
        raise MarkBridgeError(400, "schema", "expected /api/v2/notes/<subject_kind>/<subject_id>")
    include_parts = query.get("include_parts", "1") not in ("0", "false", "no")
    include_captured = query.get("include_captured", "1") not in ("0", "false", "no")
    with _request_room(handler) as room:
        payload = reader.note_payload(room, kind, subject_id,
                                      include_parts=include_parts, include_captured=include_captured)
    _json(handler, 200, payload)


def _sessions_route(handler: Any, tail: str, query: dict[str, str]) -> None:
    parts = [unquote(part) for part in tail.split("/") if part]
    if not parts:
        raise MarkBridgeError(400, "schema", "missing session id")
    sid = parts[0]
    if len(parts) == 1:
        with _request_room(handler) as room:
            payload = reader.session_payload(room, sid)
        _json(handler, 200, payload)
        return
    if len(parts) == 2 and parts[1] == "turns":
        raw_position = query.get("position")
        position = raw_position if raw_position not in (None, "") else None
        rev = _int_field(query, "rev", None)
        after_seq = _int_field(query, "after_seq", None)
        with _request_room(handler) as room:
            payload = reader.turns_payload(room, sid, position=position, client_rev=rev, after_seq=after_seq)
        _json(handler, 200, payload)
        return
    if len(parts) == 3 and parts[1] == "turns":
        msg_id = parts[2]
        if not msg_id:
            raise MarkBridgeError(400, "schema", "missing turn message id")
        with _request_room(handler) as room:
            payload = reader.turn_payload(room, sid, msg_id)
        _json(handler, 200, payload)
        return
    if len(parts) == 3 and parts[1] == "tools":
        call_id = parts[2]
        if not call_id:
            raise MarkBridgeError(400, "schema", "missing tool call id")
        with _request_room(handler) as room:
            payload = reader.tool_payload(room, sid, call_id)
        _json(handler, 200, payload)
        return
    raise MarkBridgeError(404, "not_found", "unknown session route")


# @beacon[
#   id=opc-v2@dispatch,
#   slice_labels=opc-v2,opc-app-surface,
#   kind=ast,
#   comment=The V2 in-process dispatcher behind the main App handler's verified door: serves same-snapshot /v2 assets and Room-backed /api/v2 reads, including Programs view selection (24h default), on-demand program session paging, single-turn full-text reads (/sessions/<sid>/turns/<msg_id>), and include_also boolean filtering on /api/v2/reports. Uses the existing response funnel and names unknown V2 paths with 404 not_found.,
# ]
def dispatch(handler: Any, path: str, query: Any = "") -> bool:
    """Answer one V2 request through the main handler; True when this namespace owns the path."""
    if path != "/v2" and not path.startswith("/v2/") and not path.startswith("/api/v2/"):
        return False
    try:
        if path == "/v2":
            raw = "" if not query else f"?{query}"
            handler.send_response(302)
            handler.send_header("Location", f"/v2/{raw}")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return True
        if path.startswith("/v2/"):
            rel = unquote(path[len("/v2/"):]) or "index.html"
            _serve_asset(handler, rel)
            return True
        if path == "/api/v2/marks":
            if _method(handler) in ("GET", "HEAD"):
                fields = _query_dict(handler, query)
                _session_marks_payload(handler, fields.get("session"))
                return True
            _marks_post(handler)
            return True
        if _method(handler) not in ("GET", "HEAD"):
            raise MarkBridgeError(405, "method", "V2 reads are GET only")
        fields = _query_dict(handler, query)
        if path == "/api/v2/health":
            _health(handler)
            return True
        if path == "/api/v2/programs":
            with _request_room(handler) as room:
                payload = reader.programs_payload(room, view=fields.get("view", "24h"))
            _json(handler, 200, payload)
            return True
        if path.startswith("/api/v2/programs/"):
            tail = path[len("/api/v2/programs/"):]
            parts = [unquote(part) for part in tail.split("/") if part]
            if len(parts) == 2 and parts[1] == "card":
                handle = _normalize(parts[0])
                if not handle:
                    raise MarkBridgeError(400, "schema", "program handle required")
                with _request_room(handler) as room:
                    payload = reader.program_card(room, handle)
                _json(handler, 200, payload)
                return True
            if len(parts) == 2 and parts[1] == "sessions":
                handle = _normalize(parts[0])
                if not handle:
                    raise MarkBridgeError(400, "schema", "program handle required")
                scope = fields.get("scope", "closed")
                limit = _int_field(fields, "limit", 500)
                if limit is None or not (1 <= limit <= 500):
                    raise MarkBridgeError(400, "schema", f"limit must be between 1 and 500, got {limit!r}")
                cursor = fields.get("cursor") or None
                raw_nf = fields.get("newest_first")
                if raw_nf in (None, "", "0", "false", "no"):
                    newest_first = False
                elif raw_nf in ("1", "true", "yes"):
                    newest_first = True
                else:
                    raise MarkBridgeError(400, "schema", f"newest_first must be boolean, got {raw_nf!r}")
                with _request_room(handler) as room:
                    payload = reader.program_sessions_payload(
                        room,
                        handle,
                        scope=scope,
                        limit=limit,
                        cursor=cursor,
                        newest_first=newest_first,
                    )
                _json(handler, 200, payload)
                return True
            raise MarkBridgeError(404, "not_found", f"unknown program route: {tail}")
        if path == "/api/v2/reports":
            raw_ia = fields.get("include_also")
            norm_ia = raw_ia.strip().lower() if isinstance(raw_ia, str) else raw_ia
            if norm_ia in (None, "", "0", "false", "no"):
                include_also = False
            elif norm_ia in ("1", "true", "yes"):
                include_also = True
            else:
                raise MarkBridgeError(400, "schema", f"include_also must be boolean, got {raw_ia!r}")
            with _request_room(handler) as room:
                payload = reader.reports_payload(
                    room,
                    home_program=_normalize(fields.get("home_program") or fields.get("program")),
                    program=_normalize(fields.get("program")),
                    include_also=include_also,
                    state=fields.get("state"),
                    limit=_int_field(fields, "limit", 20),
                )
            _json(handler, 200, payload)
            return True
        if path == "/api/v2/managers":
            with _request_room(handler) as room:
                payload = reader.managers_payload(room)
            _json(handler, 200, payload)
            return True
        if path == "/api/v2/rounds":
            scope = fields.get("scope", "conversation")
            if scope not in ("conversation", "all"):
                raise MarkBridgeError(400, "schema", "scope must be conversation or all")
            with _request_room(handler) as room:
                payload = reader.rounds_payload(room, scope=scope, session_id=fields.get("session"))
            _json(handler, 200, payload)
            return True
        if path.startswith("/api/v2/decisions/"):
            ruling = unquote(path[len("/api/v2/decisions/"):])
            with _request_room(handler) as room:
                payload = reader.decision_payload(room, ruling)
            _json(handler, 200, payload)
            return True
        if path.startswith("/api/v2/notes/"):
            _notes_route(handler, path[len("/api/v2/notes/"):], fields)
            return True
        if path.startswith("/api/v2/sessions/"):
            _sessions_route(handler, path[len("/api/v2/sessions/"):], fields)
            return True
        raise MarkBridgeError(404, "not_found", f"unknown V2 route: {path}")
    except MarkBridgeError as error:
        _fail(handler, error)
        return True
