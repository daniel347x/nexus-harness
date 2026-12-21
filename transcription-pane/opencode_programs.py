"""OpenCode program rows and glances for the App, read per request from OpenCode's own session objects.

Membership is Room's: the caller passes the ids of Room's open OpenCode sessions (its one Room read), and a session
the engine no longer lists is simply not displayed. Every display fact comes from OpenCode's own session object
(``GET /api/session``, one read per request) and every glance's conversation from the one OpenCode reader,
``scripts/opencode_records.read_conversation``. There is no follower, no RAM snapshot, no activity cache, no turn
cache, no busy map and no client-side deadline here: one request, one read of each source, and a named failure
(``Unavailable``) when OpenCode does not answer usably.

The universe (Room plus marks, read per request) decides a week/month view's window; `program_rows` and
`opencode_row` attribute managed placement (program, role/kind, manager, parent, Conductor number, socket,
freestanding) strictly from Room's session rows, with zero fallback to native OpenCode launch metadata,
agent or parentID.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from claude_reader import ReaderError, attach_display_projection
from universe import session_key

READ_LIMIT = 16 * 1024 * 1024        # one OpenCode response, bytes
SOCKET_LIMIT = 128                   # characters of a launch socket handle (display only), as on the Claude rows
GLANCE_MESSAGES = 5
GLANCE_TEXT = 1200                   # characters per glance message
TURN_TYPES = ("user", "assistant", "synthetic")  # turns; idle and agent/model-switch markers are not
SESSION_ID = re.compile(r"ses_[A-Za-z0-9]{8,64}")
SHELL_ID = re.compile(r"sh_[A-Za-z0-9]{8,64}")
CLAUDE_ID = re.compile(r"cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
AGY_ID = re.compile(r"agy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CORE = re.compile(r"\[ap:([A-Z0-9]{6})\]")


class Unavailable(Exception):
    """OpenCode did not answer usably (down, refused, malformed or oversized)."""

    def __init__(self, message, *, code=502, status="read-failure"):
        super().__init__(message)
        self.code, self.status = code, status


# @beacon[
#   id=opc-pane@default_request,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One authenticated OpenCode GET with no client-side deadline: the engine's own JSON (or its exact bytes with raw=True) or a named Unavailable carrying the engine's own answer.,
# ]
def default_request(path: str, *, raw=False):
    """GET OpenCode's JSON, or its exact bytes with raw=True, through the same server-held auth."""
    from oc_client import OPENCODE_BASE, auth_header  # the one OpenCode client: base URL + password
    try:
        request = urllib.request.Request(OPENCODE_BASE + path, method="GET",
                                         headers={"Authorization": auth_header(), "Accept": "application/json"})
    except (OSError, ValueError) as error:
        raise Unavailable(f"OpenCode auth unavailable: {error}") from None
    try:
        with urllib.request.urlopen(request) as response:
            body = response.read(READ_LIMIT + 1)
    except urllib.error.HTTPError as error:
        raise Unavailable(f"OpenCode GET {path.split('?', 1)[0]}: HTTP {error.code}",
                          code=404 if error.code == 404 else 502,
                          status="missing" if error.code == 404 else "read-failure") from None
    except (OSError, urllib.error.URLError) as error:
        raise Unavailable(f"OpenCode unreachable: {str(error)[:160]}") from None
    if len(body) > READ_LIMIT:
        raise Unavailable("OpenCode response exceeds 16 MiB; not cropped", code=413, status="response-limit")
    if raw:
        return body
    try:
        return json.loads(body) if body else None
    except ValueError:
        raise Unavailable("OpenCode answered with invalid JSON") from None


# ------------------------------------------------------------------ pure display facts


def _core(value) -> str | None:
    found = CORE.fullmatch(value.strip()) if isinstance(value, str) else None
    return found.group(1) if found else None


def _number(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
        value = int(value)
    return value if type(value) is int and 1 <= value <= 999 else None


def _text(value, limit=4096) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def _ms(value) -> float | None:
    """OpenCode stamps milliseconds; the pane's rows carry seconds."""
    return value / 1000 if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _model(value) -> str | None:
    if not isinstance(value, dict):
        return None
    name = "/".join(str(value[k]) for k in ("providerID", "id") if isinstance(value.get(k), str) and value[k])
    if name and isinstance(value.get("variant"), str) and value["variant"] not in ("", "default"):
        name += "#" + value["variant"]
    return name[:200] or None


def _model_provider(value) -> str | None:
    return _text(value.get("providerID"), 80) if isinstance(value, dict) else None


def _directory(session: dict) -> str | None:
    """The session's working folder (OpenCode's location.directory): what "Open in CodeNomad" matches a workspace tab on."""
    location = session.get("location") if isinstance(session.get("location"), dict) else {}
    value = location.get("directory", session.get("directory"))
    return value if isinstance(value, str) and 0 < len(value) <= 1024 and (
        value.startswith("/") or re.match(r"[A-Za-z]:[\\/]", value)) else None


def _identity(value) -> str | None:
    return value if isinstance(value, str) and (
        SESSION_ID.fullmatch(value) or CLAUDE_ID.fullmatch(value) or AGY_ID.fullmatch(value)) else None


def _forked(metadata) -> bool:
    """A fork of an OpenCode base: the scripts stamp a seat fork's seat_base/warm_sid or a quick
    program's fork/forked_from at launch; a parked warm base (kind warm) is not a fork."""
    md = metadata if isinstance(metadata, dict) else {}
    if md.get("kind") == "warm":
        return False
    return (md.get("fork") is True or isinstance(md.get("forked_from"), str)
            or isinstance(md.get("seat_base"), str) or isinstance(md.get("warm_sid"), str))


# @beacon[
#   id=opc-pane@opencode_row,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=One pure OpenCode display row before live inclusion or windowing: managed attribution (program, kind/role, manager via oc_running.is_manager_session, parent, conductorN, socket, freestanding, turn_live) comes solely from Room's session row (placed) with zero fallback to native OpenCode metadata, agent, or parentID; native session objects supply display-only facts (title, agent label, model/providerID, cost, timestamps, outcome, directory, parked-warm filter). Titles stay whole.,
# ]
def opencode_row(info, by_id=None, placed=None) -> dict | None:
    """Build one display row with its whole stored title, without a live-view filter or clock read.

    Managed attribution comes solely from Room's session row (``placed``), with zero fallback to native OpenCode
    ``metadata``, ``agent`` or ``parentID``. Native OpenCode session objects supply only display facts (title,
    agent label, model/providerID, cost, timestamps, outcome, directory) and the parked-warm filter.
    """
    from oc_running import is_manager_session  # Room role == 'manager' authority; title/folder/metadata never decide
    sid = info["id"]
    md = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
    if md.get("kind") == "warm":
        return None
    room_row = placed if isinstance(placed, dict) else {}
    if is_manager_session(room_row):
        row = {"id": sid, "kind": "manager", "role": "Manager", "backend": "opencode", "manager": True}
        seat_n = _number(room_row.get("seat_number"))
        if seat_n is not None:
            row["managerSession"] = str(seat_n)
    else:
        role = room_row.get("role") if isinstance(room_row.get("role"), str) and room_row.get("role") else None
        core = _core(room_row.get("program"))
        fork = role == "conductor_fork"
        if fork:
            kind = "seat"
        elif role == "conductor" or room_row.get("is_conductor") is True:
            kind = "conductor"
        elif role in ("worker", "helper", "seat"):
            kind = role
        else:
            kind = "seat"
        row = {"id": sid, "kind": kind, "program": core}
        if role is not None:
            row["role"] = role
        elif kind == "conductor":
            row["role"] = "conductor"
        if fork:
            row["conductorFork"] = True
        raw_n = room_row.get("conductor_n") if "conductor_n" in room_row else room_row.get("seat_number")
        n = _number(raw_n)
        if n is not None and (kind == "conductor" or "conductor_n" in room_row):
            row["conductorN"] = n
        if (room_row.get("program_kind") == "freestanding" or room_row.get("freestanding") is True) and core is None:
            row["freestanding"] = True
    raw_socket = room_row.get("socket")
    if isinstance(raw_socket, str) and 0 < len(raw_socket.strip()) <= SOCKET_LIMIT:
        row["socket"] = raw_socket.strip()
    parent = room_row.get("parent")
    if _identity(parent):
        row["parent"] = parent
    if isinstance(room_row.get("turn"), str):
        row["turn_live"] = room_row["turn"] == "running"
    times = info.get("time") if isinstance(info.get("time"), dict) else {}
    cost = info.get("cost")
    row.update(title=_text(info.get("title"), None) or sid, agent=_text(info.get("agent"), 80),
               model=_model(info.get("model")), providerID=_model_provider(info.get("model")),
               cost=round(cost, 4) if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0 else None,
               createdAt=_ms(times.get("created")), updatedAt=_ms(times.get("updated")), idleAt=_ms(times.get("idle")),
               outcome=_text(info.get("outcome"), 40) if isinstance(info.get("outcome"), str) else None,
               directory=_directory(info))
    cleaned = {key: value for key, value in row.items() if value is not None}
    return attach_display_projection(cleaned)


# @beacon[
#   id=opc-pane@program_rows,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Uncapped OpenCode rows through opencode_row's Room-sourced attribution and display builder, sorted by creation descending; zero native parentID walking, age filter, universe rule or cache lives here.,
# ]
def program_rows(sessions: list, places: dict | None = None) -> list[dict]:
    """Build every running row sorted by creation time using Room-sourced placement only.

    Managed attribution comes strictly from ``places`` ({id: Room running_sessions row}); native OpenCode session
    objects supply display facts only.
    """
    by_id = {s["id"]: s for s in sessions if isinstance(s, dict) and isinstance(s.get("id"), str)
             and SESSION_ID.fullmatch(s["id"])}
    places = places or {}
    out = []
    for sid, s in by_id.items():
        row = opencode_row(s, by_id, places.get(sid))
        if row is not None:
            out.append(row)
    out.sort(key=lambda r: r.get("createdAt") or 0, reverse=True)
    return out


def room_places(rows) -> dict[str, dict]:
    """Index Room.running_sessions(engine='opencode') rows by session id for OpenCodePrograms."""
    return {row["id"]: row for row in (rows or ())
            if isinstance(row, dict) and isinstance(row.get("id"), str) and SESSION_ID.fullmatch(row["id"])}


class _RoomUniverse:
    """Stateless per-request adapter over universe.project(room, ...) for week/month OpenCode views."""

    def __init__(self, room, settings=None):
        import oc_history_settings
        self._room = room
        self.settings = settings if settings is not None else oc_history_settings.load()

    def project(self, view, now_ms, *, claude=(), opencode=()):
        import universe as _universe
        return _universe.project(
            self._room, view, now_ms,
            claude_rows=claude, opencode_rows=opencode, settings=self.settings,
        )


def room_universe(room, settings=None) -> _RoomUniverse:
    """Build one request-scoped universe reader over an open Room."""
    return _RoomUniverse(room, settings=settings)


def opencode_evidence(rows, *, unknown_ids=()):
    """Normalize display seconds to evidence ms; an unread Room row has no liveness verdict.

    The raw OpenCode time.* values are ms. opencode_row's existing display fields
    are seconds (shared with the browser/History); never guess their unit here. Each row's canonical
    ``turn_live`` (Room's assessment) is the liveness verdict when present; the native waiting fact stays
    beside it, never over it. Parent keys use the explicit OpenCode source type, not an id prefix.
    """
    unknown = frozenset(unknown_ids) if unknown_ids else frozenset()
    return [{'key': 'opencode:' + row['id'], 'program': row.get('program'),
             'parent_key': session_key(row.get('parent') or row.get('parentId') or row.get('parentSeat'), engine='opencode'),
             'manager': row.get('manager') is True,
             'live': None if row['id'] in unknown else row.get('turn_live'),
             'turn_live': row.get('turn_live'), 'phase': row.get('phase'),
             'settled': row.get('settled'), 'process_kept': row.get('process_kept'),
             'last_at': max(row.get('updatedAt', 0), row.get('idleAt', 0)) * 1000}
            for row in rows]


# @beacon[
#   id=opc-pane@glance_messages,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=The glance's one message rule for both backends (OpenCode glance, Claude glance): from (role, time, text[, chars]) newest first, the newest GLANCE_MESSAGES that carry readable text (empty ones skipped), oldest first, each clipped to GLANCE_TEXT characters with its full length kept.,
# ]
def glance_messages(candidates) -> list[dict]:
    """The newest GLANCE_MESSAGES messages that carry text, oldest first, each clipped (display only).

    `candidates` yields (role, time, text) or (role, time, text, chars) newest first; it is consumed lazily, so a
    reader stops as soon as enough messages were found. `chars` is the text's full length when the caller already
    clipped it."""
    out = []
    for role, stamp, text, *full in candidates:
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            continue
        chars = full[0] if full and isinstance(full[0], int) else len(text)
        out.append({"role": role, "time": stamp, "chars": chars,
                    "text": text[:GLANCE_TEXT] + ("…" if chars > GLANCE_TEXT else "")})
        if len(out) >= GLANCE_MESSAGES:
            break
    return list(reversed(out))


def _message_text(m: dict) -> str:
    """The readable text of one OpenCode message (text parts only; never tool input/output or reasoning)."""
    kind = m.get("type")
    if kind == "assistant":
        return "\n".join(c.get("text", "") for c in (m.get("content") or [])
                         if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str))
    if kind in ("user", "synthetic", "system"):
        if isinstance(m.get("text"), str):
            return m["text"]
        payload = m.get("payload")
        return payload.get("text", "") if isinstance(payload, dict) and isinstance(payload.get("text"), str) else ""
    return ""


# @beacon[
#   id=opc-pane@OpenCodePrograms,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=The App's OpenCode rows and glances, read per request: membership and managed placement come solely from Room's open OpenCode session rows (no native metadata fallback), display facts are OpenCode's own session objects from its one session list, and each glance is one opencode_records.read_conversation read of that session. No follower, snapshot, activity cache, turn cache, busy map or deadline.,
# ]
class OpenCodePrograms:
    """OpenCode's own session objects and one session's glance, joined with Room's membership and placement, per request."""

    def __init__(self, request=None, *, universe_state=None, places=None):
        self.request = request or default_request
        self.universe = universe_state
        self.places = places

    def _sessions(self):
        """OpenCode's own session objects from its one session list (display enrichment, per request)."""
        parsed = self.request("/api/session")
        data = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        if not isinstance(data, list):
            raise Unavailable("OpenCode session list has an unexpected shape")
        return [session for session in data
                if isinstance(session, dict) and isinstance(session.get("id"), str)
                and SESSION_ID.fullmatch(session["id"])]

    def _session(self, sid):
        """One session object (its own title, agent, model and creation stamp), or a named failure."""
        parsed = self.request("/api/session/" + urllib.parse.quote(sid, safe=""))
        session = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        if not isinstance(session, dict) or session.get("id") != sid:
            raise Unavailable("OpenCode has no such session")
        return session

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.programs,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=Rows for Room's open OpenCode sessions with managed placement sourced solely from Room's session rows (places) and display facts from OpenCode's own session objects read once per request; a week or month view projects through the wired Room-backed universe reader, never an age filter or cache here.,
    # ]
    def programs(self, view='all', open_ids=None):
        """Room's open OpenCode sessions as display rows; `open_ids` is that one Room read's answer."""
        if view not in ('week', 'month', 'all'):
            raise ValueError('view must be week, month or all')
        if open_ids is None:
            raise ReaderError(503, 'unknown_coverage', "Room's open OpenCode session ids are required")
        wanted = {sid for sid in open_ids if isinstance(sid, str)}
        native = {session['id']: session for session in self._sessions()}
        rows = program_rows([native[sid] for sid in native if sid in wanted], places=self.places)
        window = None
        if view != 'all':
            if self.universe is None:
                raise ReaderError(503, 'unknown_coverage', 'the OpenCode view window needs the universe reader')
            settings = self.universe.settings
            window = settings.view_window_days if view == 'week' else settings.view_wide_window_days
            units, assignment = self.universe.project(view, time.time() * 1000, opencode=opencode_evidence(rows))
            rows = [row for row in rows if assignment.get('opencode:' + row['id']) in units]
        return {"schemaVersion": 1, "backend": "opencode", "status": "complete",
                "sessions": rows, "windowDays": window}

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.glance,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=GET /api/opencode/glance?id=ses_…: one session's whole stored title and display facts from its own session object plus its newest text messages and latest tool call from one opencode_records.read_conversation read; per request, with no busy fact, running-call list or cache.,
    # ]
    def glance(self, sid: str) -> dict:
        """One session's glance from its own session object and its whole conversation, read per request."""
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            raise ValueError("an exact ses_ id is required")
        from opencode_conversation import Message, _wire, glance_call
        import opencode_records
        session = self._session(sid)
        data = opencode_records.read_conversation(sid)
        messages = [Message(message, _wire(message)) for message in data["messages"]]
        roles = ("user", "assistant", "synthetic", "system")
        previews = glance_messages(
            (message.data.get("type") if message.data.get("type") in roles else "other",
             _ms((message.data.get("time") if isinstance(message.data.get("time"), dict) else {}).get("created")),
             _message_text(message.data))
            for message in reversed(messages))
        times = session.get("time") if isinstance(session.get("time"), dict) else {}
        cost = session.get("cost")
        return {"schemaVersion": 1, "backend": "opencode", "status": "complete", "copy": "live", "id": sid,
                "title": _text(session.get("title"), None) or sid,
                "outcome": _text(session.get("outcome"), 40) if isinstance(session.get("outcome"), str) else None,
                "model": _model(session.get("model")), "agent": _text(session.get("agent"), 80),
                "directory": _directory(session),
                "parentId": session["parentID"] if isinstance(session.get("parentID"), str)
                and SESSION_ID.fullmatch(session["parentID"]) else None,
                "cost": round(cost, 4) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
                "updatedAt": _ms(times.get("updated")), "idleAt": _ms(times.get("idle")),
                "messages": previews, "call": glance_call(sid, list(reversed(messages)))}

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.turns,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=GET /api/opencode/turns?id=ses_…: one session's first and last own turn times from its whole conversation (one opencode_records.read_conversation read) and its own creation stamp: a labelled fork's first turn is its oldest turn at or after its creation, copied base history keeps its older stamps, and an unknown time stays null. Per request, no cache.,
    # ]
    def turns(self, sid: str) -> dict:
        """The first and last turn times one session's own messages recorded (epoch seconds, display only)."""
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            raise ValueError("an exact ses_ id is required")
        import opencode_records
        session = self._session(sid)
        messages = opencode_records.read_conversation(sid)["messages"]
        stamps = [_ms((message.get("time") if isinstance(message.get("time"), dict) else {}).get("created"))
                  for message in messages if message.get("type") in TURN_TYPES]
        stamps = [stamp for stamp in stamps if stamp is not None]
        first_at = min(stamps) if stamps else None
        last_at = max(stamps) if stamps else None
        times = session.get("time") if isinstance(session.get("time"), dict) else {}
        created = _ms(times.get("created"))
        if created is not None and _forked(session.get("metadata")):
            own = sorted(stamp for stamp in stamps if stamp >= created)
            first_at = own[0] if own else created
        # A newly launched fork can still contain only its copied prefix: that prefix's last turn is not this
        # session's last turn (and cannot precede its own first).
        if first_at is not None and last_at is not None and last_at < first_at:
            last_at = None
        return {"schemaVersion": 1, "backend": "opencode", "status": "complete", "copy": "live",
                "id": sid, "firstAt": first_at, "lastAt": last_at}
