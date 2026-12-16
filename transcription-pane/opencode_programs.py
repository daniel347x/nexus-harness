"""OpenCode program rows and glances for the App, read per request from OpenCode's own session objects.

Membership is Room's: the caller passes the ids of Room's open OpenCode sessions (its one Room read), and a session
the engine no longer lists is simply not displayed. Every display fact comes from OpenCode's own session object
(``GET /api/session``, one read per request) and every glance's conversation from the one OpenCode reader,
``scripts/opencode_records.read_conversation``. There is no follower, no RAM snapshot, no activity cache, no turn
cache, no busy map and no client-side deadline here: one request, one read of each source, and a named failure
(``Unavailable``) when OpenCode does not answer usably.

The universe (Room plus marks, read per request) decides a week/month view's window; `program_rows` and
`opencode_row` attribute a session from its typed launch metadata alone, never from a title or a folder.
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


def _freestanding(metadata):
    """A quick worker/helper launched without a program, from stamped metadata alone."""
    return (metadata.get("quick") is True and metadata.get("kind") in ("seat", "worker", "helper")
            and metadata.get("program") in (None, ""))

# @beacon[
#   id=opc-pane@opencode_row,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=One pure OpenCode attribution/display row before live inclusion or windowing: typed launch metadata alone (no title parsing), genuine Managers through oc_running, and plain children through parentID in by_id; only parked warm bases (metadata kind warm) return None. Each of the tree's three facts (program, conductorN, parent) takes Room's answer where present, else the stamp's own reading and parentID. A Room Conductor (never a fork) carries kind conductor and conductorN; a Conductor fork carries conductorFork. Titles stay whole and typed model providerID travels beside display model; busy is the caller's live augmentation.,
# ]
def opencode_row(info, by_id, placed=None) -> dict | None:
    """Build one display row with its whole stored title, without a live-view filter, clock read or busy state.

    Titles keep their existing whitespace cleanup and id fallback, never a character crop, and are never parsed for
    program, kind or Conductor number. Plain children inherit only their parent's program, not its other launch labels.
    An absent/cyclic ancestor chain is unattributed.
    ``placed`` ({program, conductor_n, parent}: Room's answer) gives each of the tree's three facts where it has
    a well-formed value; each it leaves empty (or no answer at all) falls back to the session's own recorded launch
    metadata (``launched_by``, ``parent_seat``, ``parentID``, ``conductor_sid``).
    """
    from oc_running import is_manager_session  # the scripts' one Manager authority; title/folder never decides
    s, seen, inherited, row = info, {info["id"]}, False, None
    while True:
        sid = s["id"]
        md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
        if md.get("kind") == "warm":
            if not inherited:
                return None
            break
        if is_manager_session(s):
            row = {"id": sid, "kind": "manager", "role": "Manager", "backend": "opencode", "manager": True}
            break
        parent = s.get("parentID") if isinstance(s.get("parentID"), str) and SESSION_ID.fullmatch(s["parentID"]) else None
        freestanding = _freestanding(md)
        plain_child = s.get("parentID") and not (parent and md.get("kind") in ("seat", "worker", "helper")
                                                and (_core(md.get("program")) or freestanding))
        if not plain_child:
            core = _core(md.get("program"))
            kind = md.get("kind") if md.get("kind") in ("conductor", "seat", "worker", "helper") else None
            # A Conductor's fork of itself keeps its base's conductor agent: it sits beneath its base, never in a slot.
            fork = md.get("fork_source") == "conductor"
            if fork:
                kind = "seat"
            elif not kind:
                kind = "conductor" if (s.get("agent") == "conductor" and not parent and md.get("kind") != "fork") else "seat"
            n = _number(md.get("conductor_n"))
            row = {"id": sid, "kind": kind, "program": core}
            if fork:
                row["conductorFork"] = True
            if isinstance(md.get("socket"), str) and 0 < len(md["socket"].strip()) <= SOCKET_LIMIT:
                row["socket"] = md["socket"].strip()
            if parent:
                row["parentId"] = parent
            if n is not None:
                row["conductorN"] = n
            if kind != "conductor":
                for key, value in (("conductorId", md.get("conductor_sid")), ("parentSeat", md.get("parent_seat"))):
                    if _identity(value):
                        row[key] = value
                if md.get("seat_role") in ("lead", "worker"):
                    row["seatRole"] = md["seat_role"]
                elif md.get("fresh") is True and md.get("kind") in ("seat", "worker"):
                    row["seatRole"] = "lead" if md["kind"] == "seat" else "worker"
            for key, label in (("quick", "quick"), ("fresh", "fresh"), ("quickProgram", "quick_program")):
                if isinstance(md.get(label), bool):
                    row[key] = md[label]
            if isinstance(md.get("manager_session"), str) and re.fullmatch(r"[0-9]{1,6}", md["manager_session"]):
                row["managerSession"] = md["manager_session"]
            break
        inherited = True
        if not parent or parent not in by_id or parent in seen:
            break
        seen.add(parent)
        s = by_id[parent]
    if inherited:
        row = {"id": info["id"], "kind": "subagent", "program": row.get("program") if row else None}
        if isinstance(info.get("parentID"), str):
            row["parentId"] = info["parentID"]
        parent = info.get("parentID")
    else:
        own = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
        parent = next(
            (v for v in (own.get("launched_by"), own.get("parent_seat"), info.get("parentID"), own.get("conductor_sid"))
             if _identity(v)),
            None,
        )
    if placed:   # Meta's or Room's answer, field by field where it has a value (spec VXED27 §5 M13); else the stamp's stays
        core, n = _core(placed.get("program")), _number(placed.get("conductor_n"))
        if core:
            row["program"] = core
        if n is not None:
            row["conductorN"] = n
            row.pop("numberSource", None)
        own_meta = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
        if (placed.get("is_conductor") is True and not row.get("conductorFork")
                and own_meta.get("fork_source") != "conductor"):
            # Room's canonical Conductor identity wins over an absent native agent/metadata kind; never a fork.
            row["kind"] = "conductor"
        if _identity(placed.get("parent")):
            parent = placed["parent"]
    if _identity(parent):
        row["parent"] = parent
    times = info.get("time") if isinstance(info.get("time"), dict) else {}
    cost = info.get("cost")
    row.update(title=_text(info.get("title"), None) or info["id"], agent=_text(info.get("agent"), 80),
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
#   comment=Uncapped OpenCode rows through opencode_row's one attribution/display builder: preserve seed/join tie order and sort by creation; no age filter, universe rule, busy fact or cache lives here. Every nonparked session can be reached through Everything live.,
# ]
def program_rows(sessions: list, places: dict | None = None) -> list[dict]:
    """Build every nonparked row with stable join order and creation sort.

    Attribution/display come only from opencode_row; the caller alone decides membership and the view.
    ``places`` ({id: Meta's answer}, wired by server.main) gives each row Meta's program, Conductor number and parent.
    """
    by_id = {s["id"]: s for s in sessions if isinstance(s, dict) and isinstance(s.get("id"), str)
             and SESSION_ID.fullmatch(s["id"])}
    places = places or {}
    attributed = {sid: opencode_row(s, by_id, places.get(sid)) for sid, s in by_id.items()}
    rows: dict[str, dict] = {}
    for sid, s in by_id.items():
        row = attributed[sid]
        if row is not None and row["kind"] != "subagent":
            rows[sid] = row
    # Preserve the old seed-then-join order, including stable ties on createdAt.
    grew = True
    while grew:
        grew = False
        for sid, s in by_id.items():
            parent = s.get("parentID")
            if sid in rows or not isinstance(parent, str) or parent not in rows:
                continue
            row = attributed[sid]
            if row is None:
                continue
            rows[sid] = row
            grew = True
    # An orphan/unattributed child is still a session, not a reason to hide it.
    rows.update((sid, row) for sid, row in attributed.items() if row is not None and sid not in rows)
    out = list(rows.values())
    out.sort(key=lambda r: r.get("createdAt") or 0, reverse=True)
    return out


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
#   comment=The App's OpenCode rows and glances, read per request: membership is Room's open OpenCode session ids (the caller's one Room read), display facts are OpenCode's own session objects from its one session list, and each glance is one opencode_records.read_conversation read of that session. No follower, snapshot, activity cache, turn cache, busy map or deadline.,
# ]
class OpenCodePrograms:
    """OpenCode's own session objects and one session's glance, joined with Room's membership, per request."""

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
    #   comment=Rows for Room's open OpenCode sessions, displayed from OpenCode's own session objects read once per request; a week or month view is the universe's own window projection over the same rows (Room plus marks), never an age filter or a cache here.,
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
