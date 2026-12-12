"""Room-owned OpenCode inventory for the sidebar, with native display and activity enrichment.

The pane lists the OpenCode sessions that belong to a program (Conductors, seats, helpers, workers and the subagent
children under them), so a mixed program reads as one tree beside its Claude Code sessions, and freestanding sessions
with their children, including genuine Managers (a root session on an actual Manager agent, never a title or
folder). The shared universe decides inclusion, without a second age filter or cap; parked warm forks are not working
sessions and keep their existing exclusion. This module supplies glances (status, outcome, model, cost and
the last few text messages); opencode_conversation supplies the full conversation rows separately.

Room owns inventory membership and placement; native HTTP reads retain their timeouts, size bounds and server-held
Basic auth (never sent to the browser). HTTP outages keep Room rows with `httpDegraded`; failed Room drains retain
a complete cache with `roomDegraded`, or report `unavailable` without one. With no Room store the legacy HTTP-only
inventory remains available, reporting HTTP failure as `unavailable`. Claude rows never wait on these reads.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pane_room
from claude_reader import attach_display_projection, project_opencode_waits, project_row_wake
from universe import UniverseEvidence, session_key

import session_card  # noqa: E402  (universe put scripts/ on sys.path; card/1's phase vocabulary)
from engine.room import SESSION_EVENT_KINDS  # noqa: E402  (the canonical tuple; filtered at use to EVENT_KINDS)
from engine.store import EVENT_KINDS as _ENGINE_EVENT_KINDS  # noqa: E402

READ_LIMIT = 16 * 1024 * 1024        # one OpenCode response, bytes
LIST_TIMEOUT = 10.0                  # seconds for the whole session list while nothing is cached yet
REFRESH_TIMEOUT = 120.0              # a background refresh behind the served list may take this long
GLANCE_TIMEOUT = 5.0
CACHE_SECONDS = 8.0
SOCKET_LIMIT = 128                   # characters of a launch socket handle (display only), as on the Claude rows
GLANCE_MESSAGES = 5
GLANCE_TEXT = 1200                   # characters per glance message
TURN_PAGE = 20                       # messages read from each end for the first/last turn times
TURN_CACHE = 2500                    # sessions whose turn times are kept (8 s each)
TURN_TYPES = ("user", "assistant", "synthetic")  # turns; idle and agent/model-switch markers are not
ACTIVITY_SECONDS = 1.0               # the busy map is served for this long before one background refresh
ACTIVITY_RETRY = 3.0                 # after a failure, do not start another activity read sooner than this
ACTIVITY_TOTAL = 9.0                 # active map + location shell lists + call details, below the browser's 12 s
ACTIVITY_ACTIVE_TIMEOUT = 5.0        # the one /api/session/active read
ACTIVITY_CALL_TIMEOUT = 3.0          # one session's newest message page
ACTIVITY_FANOUT = 8                  # session detail reads in flight at once
ACTIVITY_MESSAGES = 4                # small tail pages; continue past notifications to the newest assistant/idle
SESSION_ID = re.compile(r"ses_[A-Za-z0-9]{8,64}")
SHELL_ID = re.compile(r"sh_[A-Za-z0-9]{8,64}")
CLAUDE_ID = re.compile(r"cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
AGY_ID = re.compile(r"agy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CORE = re.compile(r"\[ap:([A-Z0-9]{6})\]")


def _session_event_kinds() -> tuple[str, ...]:
    """The canonical Room session kinds this store knows (filtered at use to the closed EVENT_KINDS list)."""
    return tuple(kind for kind in SESSION_EVENT_KINDS if kind in _ENGINE_EVENT_KINDS)


class Unavailable(Exception):
    """OpenCode did not answer usably (down, slow, refused, malformed or oversized)."""

    def __init__(self, message, *, code=502, status="read-failure"):
        super().__init__(message)
        self.code, self.status = code, status


# @beacon[
#   id=opc-pane@default_request,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=One authenticated bounded OpenCode GET; parsed callers keep their envelope and raw=True retains the same response bytes for conversation snapshots.,
# ]
def default_request(path: str, timeout: float, *, raw=False):
    """GET bounded JSON, or its exact bytes with raw=True, through the same server-held auth."""
    from oc_client import OPENCODE_BASE, auth_header  # the one OpenCode client: base URL + password
    req = urllib.request.Request(OPENCODE_BASE + path, method="GET",
                                 headers={"Authorization": auth_header(), "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(READ_LIMIT + 1)
    except urllib.error.HTTPError as e:
        raise Unavailable(f"OpenCode GET {path.split('?', 1)[0]}: HTTP {e.code}",
                          code=404 if e.code == 404 else 502,
                          status="missing" if e.code == 404 else "read-failure") from None
    except Exception as e:  # noqa: BLE001
        raise Unavailable(f"OpenCode unreachable: {str(e)[:160]}") from None
    if len(body) > READ_LIMIT:
        raise Unavailable("OpenCode response exceeds 16 MiB; not cropped", code=413, status="response-limit")
    try:
        parsed = json.loads(body) if body else None
    except ValueError:
        raise Unavailable("OpenCode answered with invalid JSON") from None
    return body if raw else parsed


def _core(value) -> str | None:
    found = CORE.fullmatch(value.strip()) if isinstance(value, str) else None
    return found.group(1) if found else None


def _number(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
        value = int(value)
    return value if type(value) is int and 1 <= value <= 999 else None


def _drain_error(answer, error, fallback: str) -> str:
    """One concrete reader message from a failed Room drain: its error message, the exception, or the fallback."""
    if isinstance(answer, dict):
        failure = answer.get('error')
        if isinstance(failure, dict) and isinstance(failure.get('message'), str) and failure['message'].strip():
            return failure['message']
    if error is not None and str(error).strip():
        return str(error)
    return fallback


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
#   comment=One pure OpenCode attribution/display row before live inclusion or windowing: typed launch metadata alone (no title parsing), genuine Managers through oc_running, and plain children through parentID in by_id; only parked warm bases (metadata kind warm) return None. Each of the tree's three facts (program, conductorN, parent) is Meta's or Room's answer where it has a value (placed: oc_meta.places and Room's canonical session data, spec VXED27 §5 M13), else the stamp's own reading, its parent by Meta's rule (rules.started_by; a plain child its parentID), field by field, so a session Meta indexes but cannot place keeps its stamp's place and never drops into the freestanding forest. A Room Conductor (placed.is_conductor, never a fork) carries top-level kind conductor and its Room conductorN even when the native agent and metadata kind are unset. A Conductor fork (fork_source conductor) is a seat row marked conductorFork, never a Conductor. Stored session titles stay whole without a character crop; typed model providerID travels beside display model; other display-field limits and clocks stay separate, busy is the caller's live augmentation.,
# ]
def opencode_row(info, by_id, placed=None) -> dict | None:
    """Build one display row with its whole stored title, without a live-view filter, clock read or busy state.

    Titles keep their existing whitespace cleanup and id fallback, never a character crop, and are never parsed for
    program, kind or Conductor number. Plain children inherit only their parent's program, not its other launch labels.
    An absent/cyclic ancestor chain is unattributed.
    ``placed`` ({program, conductor_n, parent}: Meta's answer, ``oc_meta.places``) gives each of the tree's three facts
    where it has a well-formed value; each it leaves empty (or no answer at all) is the stamp's, ``parent`` by Meta's
    own rule (``rules.started_by``), so a session Meta indexes but cannot place keeps its stamp's place.
    """
    from engine.meta.rules import started_by  # Meta's one "who started it" rule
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
        parent = started_by(info, own.get("launched_by"))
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
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Uncapped OpenCode rows through opencode_row's one attribution/display builder: preserve seed/join tie order, add the existing active-map busy fact and sort by creation; no age filter or universe rule lives here. Every nonparked session can be reached through Everything live.,
# ]
def program_rows(sessions: list, busy: set, now: float | None = None, places: dict | None = None) -> list[dict]:
    """Build every nonparked row with stable join order, busy and creation sort.

    Attribution/display come only from opencode_row; universe() alone decides the
    view. ``now`` remains accepted for existing projection callers, not filtering.
    ``places`` ({id: Meta's answer}, ``oc_meta.places``) gives each row Meta's program, Conductor number and parent.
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
    out = []
    # An orphan/unattributed child is still a session, not a reason to hide it.
    rows.update((sid, row) for sid, row in attributed.items() if row is not None and sid not in rows)
    for sid, row in rows.items():
        row['busy'] = sid in busy
        out.append(row)
    out.sort(key=lambda r: r.get("createdAt") or 0, reverse=True)
    return out


def opencode_evidence(rows, *, unknown_ids=()):
    """Normalize display seconds to evidence ms; Room-unknown sessions are never live.

    The raw OpenCode time.* values are ms. opencode_row's existing display fields
    are seconds (shared with the browser/History); never guess their unit here. Each row's canonical
    ``turn_live`` (Room's assessment, W1-F2 A2) is the liveness verdict when present; the native busy
    fact and owned-shell waiting stay beside it, never over it.
    """
    unknown = frozenset(unknown_ids) if unknown_ids else frozenset()
    return [{'key': 'opencode:' + row['id'], 'program': row.get('program'),
             'parent_key': session_key(row.get('parent') or row.get('parentId') or row.get('parentSeat')),
             'manager': row.get('manager') is True,
             'live': False if row['id'] in unknown else row.get('turn_live'),
             'turn_live': row.get('turn_live'), 'phase': row.get('phase'),
             'settled': row.get('settled'), 'process_kept': row.get('process_kept'),
             'last_at': max(row.get('updatedAt', 0), row.get('idleAt', 0)) * 1000}
            for row in rows]


_ORIG_OPENCODE_EVIDENCE = opencode_evidence


# @beacon[
#   id=opc-pane@opencode_programs.room_live_envelopes,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Read Room's paged running membership and the canonical state of each displayed native id through pane_room.open_room (serialized on SQLITE_READ_LOCK); known done attention and gone are not lost just because the running page excludes them. No native field rescues an unknown Room answer.,
# ]
def room_live_envelopes(ids=()):
    """Read the complete live set and each displayed native row's canonical state, including done and unknown."""
    room = pane_room.open_room()
    if room is None:
        return {}
    out, cursor = {}, None
    try:
        while True:
            page = room.sessions(running=True, limit=100, cursor=cursor)
            for item in page.get('items') or []:
                sid = item.get('id')
                if isinstance(sid, str):
                    out[sid] = dict(item)
            cursor = page.get('next_cursor')
            if not cursor:
                break
        missing = [sid for sid in dict.fromkeys(ids) if sid not in out]
        batched = room.sessions_by_id(missing)
        for sid in missing:
            data = batched.get(sid)
            if isinstance(data, dict):
                out[sid] = data
            else:
                # an id the index does not hold: its own canonical answer (a cold id, never the common path)
                data = (room.session(sid, index_only=True) or {}).get('data')
                if isinstance(data, dict):
                    out[sid] = data
    except Exception:  # noqa: BLE001 — a page that fails mid-walk leaves the rest unknown, never guessed
        pass
    finally:
        pane_room.close_room(room)
    return out


# @beacon[
#   id=opc-pane@opencode_programs.project_turn_truth,
#   slice_labels=opc-pane,opc-programs,
#   kind=ast,
#   comment=Project canonical Room phase turn_live settled and process_kept onto display rows while retaining native busy and waiting only as evidence beside them; unknown Room state never becomes native busy.,
# ]
def project_turn_truth(rows, views):
    """Put Room's canonical turn truth on OpenCode rows without discarding the native evidence.

    ``views`` is Room's canonical envelopes by id (None: no Room reader is wired, so no row is
    marked projected and the native facts remain the only evidence). A row Room does not hold is
    projected unknown: its native busy fact is preserved for display but never read as the verdict.
    """
    if views is None:
        return rows
    for row in rows:
        row['nativeBusy'] = row.get('busy')
        row['nativeWaiting'] = row.get('waiting')
        row['projected'] = True
        data = views.get(row.get('id')) if isinstance(row.get('id'), str) else None
        if not isinstance(data, dict):
            row['phase'] = 'unknown'
            row['turn_live'] = None
            row['settled'] = None
            row['process_kept'] = None
            row['busy'] = row['waiting'] = None
            continue
        assessment = data.get('assessment') if isinstance(data.get('assessment'), dict) else {}
        work = assessment.get('work') if isinstance(assessment.get('work'), dict) else {}
        lifecycle = assessment.get('lifecycle') if isinstance(assessment.get('lifecycle'), dict) else {}
        phase = data.get('phase') or work.get('phase') or 'unknown'
        if phase not in session_card.PHASES or phase == 'unknown':
            row['phase'] = 'unknown'
            row['turn_live'] = None
            row['settled'] = None
            row['process_kept'] = None
            row['busy'] = row['waiting'] = None
            continue
        row['phase'] = phase
        row['turn_live'] = work.get('turn_live')
        row['settled'] = work.get('settled')
        row['process_kept'] = data.get('process_kept')
        if isinstance(row['turn_live'], bool):
            row['busy'] = row['turn_live']
            row['waiting'] = phase == 'waiting'
    return rows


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


class OpenCodePrograms:
    """Coherent Room inventory with optional native enrichment, activity diagnostics and glances."""

    def __init__(self, request=default_request, clock=time.time, spawn=None, *, universe_state=None, places=None,
                 room=None, poll_interval: float = 2.0, cold_wait_timeout: float | None = None):
        self.request, self.clock = request, clock
        # Meta's answers for the tree (ids → {id: {program, conductor_n, parent}}: oc_meta.places, wired by
        # server.main); None: the stamps' own reading only.
        self.places = places
        # Room's canonical envelopes by id; the default reads Room's own live set (no server wiring).
        # A test may inject a focused mapping; the native evidence is kept beside, never over, it.
        self.room = room
        # Runs one background refresh; tests pass a synchronous one.
        self.spawn = spawn or (lambda work: threading.Thread(target=work, daemon=True,
                                                             name="opencode-programs-refresh").start())
        self.lock = threading.Lock()
        self.cached: tuple[float, dict] | None = None
        self._snap_gen: int = 0
        self._programs_cache: dict[str, tuple[tuple, dict]] = {}
        self._ledger_at: float = -float('inf')
        self._ledger_cache: dict | None = None
        self._activity_recent_live: dict[str, float] = {}
        self._room_unknown: frozenset[str] = frozenset()
        self._room_by_id: dict[str, dict] = {}
        self._running_cores: frozenset[str] = frozenset()  # Room programs running=True, for the week unit rule
        self._room_store_id: tuple[str, int, int] | None = None  # the Room store a successful snapshot came from
        self._healthy_observation_at: float | None = None  # the last published status == 'current' observation's asOf
        self.refreshing = False
        # The one persistent Room.changes follower (P4): single-flight inventory refreshes on its own daemon
        # thread, so HTTP request threads never run a Room inventory drain.
        self.inventory_cond = threading.Condition()
        self.inventory_loading = False
        self.universe = universe_state if universe_state is not None else UniverseEvidence()
        self.sessions_by_id = {}
        self.last_full_scan = None
        self._last_list_full = False
        self.turn_cache: dict[str, tuple[float, dict]] = {}
        # The fast busy map lives beside, never inside, the 8 s/120 s inventory.
        self.activity_cond = threading.Condition()
        self.activity_cached: tuple[float, dict] | None = None
        self.activity_refreshing = False
        self.activity_loading = False
        self.activity_attempted_at: float | None = None
        self.activity_last_error: str | None = None
        self._follower_lock = threading.Lock()
        self._follower_thread: threading.Thread | None = None
        self._follower_stop = threading.Event()
        self._follower_wake = threading.Event()
        self._follower_force = threading.Event()
        self._follower_attempts = 0
        self._follower_error: BaseException | None = None
        self._room_cursor: int | None = None
        self._room_seen = False
        self._poll_interval = poll_interval
        self._cold_wait_timeout = cold_wait_timeout
        # The window this reader last served (None for view='all'), the LG-123 wire value on unavailable answers.
        self.window_days: int | None = None

    def _list(self, limit: float = LIST_TIMEOUT, *, full=False) -> list:
        """Read newest-updated pages until an unchanged cached member is reached.

        Cold reads publish their first page, then programs() starts uncapped full
        enumeration in the background. A full read replaces the cache (including
        deletions); incremental reads merge. No session or page count is a bound.
        """
        previous, fresh = self.sessions_by_id, {}
        cursor, deadline = None, time.monotonic() + limit
        self._last_list_full = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Unavailable(f"OpenCode session list took longer than {limit:.0f} s")
            query = {"limit": 500, **({"cursor": cursor} if cursor else {})}
            parsed = self.request("/api/session?" + urllib.parse.urlencode(query), remaining)
            page = parsed.get("data") if isinstance(parsed, dict) else parsed
            if not isinstance(page, list):
                raise Unavailable("OpenCode session list has an unexpected shape")
            unchanged = False
            for info in page:
                if not isinstance(info, dict) or not isinstance(info.get('id'), str):
                    continue
                sid = info['id']
                fresh[sid] = info
                old = previous.get(sid)
                before = old.get('time') if old and isinstance(old.get('time'), dict) else {}
                after = info.get('time') if isinstance(info.get('time'), dict) else {}
                if old is not None and before.get('updated') == after.get('updated'):
                    unchanged = True
            cursor = ((parsed.get("cursor") or {}).get("next") if isinstance(parsed, dict) else None)
            if not cursor:
                self.sessions_by_id = fresh
                self._last_list_full = True
                return list(fresh.values())
            if not full and (not previous or unchanged):
                self.sessions_by_id = {**previous, **fresh}
                return list(self.sessions_by_id.values())

    def _active_map(self, timeout) -> dict:
        """OpenCode's busy sessions, strictly shaped: a malformed map is unavailable, never an empty (idle) one."""
        parsed = self.request("/api/session/active", timeout)
        data = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        if not isinstance(data, dict) or not all(isinstance(sid, str) and SESSION_ID.fullmatch(sid) for sid in data):
            raise Unavailable("OpenCode session activity has an unexpected shape")
        return data

    def _busy(self, timeout) -> set:
        return set(self._active_map(timeout))

    def _placed(self, sessions) -> dict:
        """Meta's answers for these sessions, one batch ask a read (spec VXED27 §5 M13); {} without Meta or when it
        cannot be read, so every row keeps its stamp's reading."""
        if self.places is None:
            return {}
        try:
            return self.places([s["id"] for s in sessions if isinstance(s, dict) and isinstance(s.get("id"), str)]) or {}
        except Exception:  # noqa: BLE001 — Meta unreadable: the stamps' reading, never an empty list
            return {}

    def _room_envelopes(self, ids) -> dict:
        """Room's canonical envelopes for these ids in ONE batched read; the App follower owns inventory
        caching, so this path caches nothing and an injected room reader answers directly."""
        wanted = [sid for sid in dict.fromkeys(ids or ()) if isinstance(sid, str) and sid]
        if not wanted:
            return {}
        if self.room is not None:
            return self.room(wanted) or {}
        room = pane_room.open_room()
        if room is None:
            return {}
        try:
            return dict(room.sessions_by_id(wanted) or {})
        except pane_room.ROOM_READ_ERRORS:
            return {}
        finally:
            pane_room.close_room(room)

    # @beacon[
    #   id=opc-pane@OpenCodePrograms._read_snapshot,
    #   slice_labels=opc-pane,opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=Build an uncapped Room sessions/program snapshot (DRAIN_PAGE) with Conductor tenure slots, running-program union, C6 observation, native display enrichment and unknown precedence; runs only on the persistent opencode-programs-follower or the legacy no-Room cold read, never on an HTTP request thread. HTTP outages degrade Room rows and failed global drains defer cache retention to the locked publisher. Always closes its read-only Room.,
    # ]
    def _read_snapshot(self, limit: float, *, full=False) -> dict:
        """Build rows, unknown IDs and evidence without publishing any inventory state."""
        now, programs_error = float(self.clock()), None
        with self.lock:
            established = self._room_store_id is not None
            prior_running = self._running_cores
        room = None
        try:
            room = pane_room.open_room()
            if room is None:
                if established:
                    return {"result": None, "unknown_ids": frozenset(), "evidence": None, "full_scan": False,
                            "room_error": 'established Room store unavailable',
                            "running_cores": prior_running, "programs_error": None, "room_store_id": None}
                try:
                    sessions = self._list(limit, full=full)
                    busy = self._busy(GLANCE_TIMEOUT)
                    ids = [s['id'] for s in sessions if isinstance(s.get('id'), str)]
                    views = self.room(ids) if self.room is not None else room_live_envelopes(ids)
                    from oc_view_now import _session_from_room
                    sessions += [_session_from_room({**data, "id": sid}) for sid, data in views.items()
                                 if sid.startswith("ses_") and sid not in ids and data.get("turn_live") is True]
                    rows = project_turn_truth(program_rows(sessions, busy, places=self._placed(sessions)), views)
                    return {
                        "result": {"schemaVersion": 1, "backend": "opencode", "status": "complete",
                                   "sessions": rows, "read": len(sessions), "observedAt": self.clock(),
                                   "observation": {"status": 'stale' if rows else 'unknown', "asOf": now,
                                                   "coverage": {"opencode": 'unknown'},
                                                   "reasons": ['Room store unavailable']}},
                        "unknown_ids": frozenset(), "evidence": opencode_evidence(rows),
                        "full_scan": bool(self._last_list_full), "room_error": None,
                        "running_cores": frozenset(), "programs_error": None, "room_store_id": None,
                    }
                except Unavailable as error:
                    return {
                        "result": {"schemaVersion": 1, "backend": "opencode", "status": "unavailable",
                                   "error": str(error), "sessions": [],
                                   "observation": {"status": 'unknown', "asOf": now,
                                                   "coverage": {"opencode": 'unknown'},
                                                   "reasons": list(dict.fromkeys(
                                                       ['Room store unavailable', str(error)]))}},
                        "unknown_ids": frozenset(), "evidence": None, "full_scan": False, "room_error": None,
                        "running_cores": frozenset(), "programs_error": None, "room_store_id": None,
                    }
            store_id = pane_room.store_identity()
            try:
                room_items, oc_ans = pane_room.drain_sessions(
                    room, backend='opencode', page_size=pane_room.DRAIN_PAGE)
                if not pane_room.drain_ok(oc_ans):
                    error = oc_ans.get('error') if isinstance(oc_ans, dict) else None
                    message = error.get('message') if isinstance(error, dict) else str(error) if error else None
                    return {"result": None, "unknown_ids": frozenset(), "evidence": None, "full_scan": False,
                            "room_error": message or "Room OpenCode inventory drain failed",
                            "running_cores": prior_running, "programs_error": None, "room_store_id": None}
            except pane_room.ROOM_READ_ERRORS as error:
                return {"result": None, "unknown_ids": frozenset(), "evidence": None, "full_scan": False,
                        "room_error": str(error) or "Room OpenCode inventory drain failed",
                        "running_cores": prior_running, "programs_error": None, "room_store_id": None}
            oc_obs = {'coverage': dict(oc_ans.get('coverage') or {}),
                      'stale': [r for r in (oc_ans.get('stale') or ()) if isinstance(r, str)]}
            room_by_id = {item['id']: item for item in room_items
                          if isinstance(item, dict) and isinstance(item.get('id'), str)}
            oc_progs = {
                item['program'] for item in room_by_id.values()
                if isinstance(item.get('program'), str) and item['program']
            }
            recent_cutoff = self.clock() - 86400
            progs = {
                item['program'] for item in room_by_id.values()
                if isinstance(item.get('program'), str) and item['program'] and (
                    item.get('turn_live') is True or item.get('phase') in session_card.LIVE_PHASES
                    or (isinstance(ts := (item.get('recency') or item.get('created') or 0), (int, float))
                        and ts >= recent_cutoff)
                )
            }
            running: set[str] = set()
            try:
                prog_items, prog_ans = pane_room.drain_programs(room, running=True, page_size=200)
            except pane_room.ROOM_READ_ERRORS as error:
                programs_error = _drain_error(None, error, 'Room programs drain failed')
            else:
                if (pane_room.drain_ok(prog_ans)
                        and not (prog_ans.get('has_more') and prog_ans.get('next_cursor'))):
                    for item in prog_items:
                        if not isinstance(item, dict):
                            continue
                        handle = item.get('program')
                        if isinstance(handle, str) and handle:
                            if handle in oc_progs:
                                progs.add(handle)
                            core = _core(handle)
                            if core:
                                running.add(core)
                else:
                    programs_error = _drain_error(prog_ans, None, 'Room programs drain failed')
            if programs_error:
                running.update(prior_running)
                progs.update(f'[ap:{core}]' for core in prior_running if f'[ap:{core}]' in oc_progs)
            running.update(core for item in room_by_id.values()
                           if isinstance(item, dict) and item.get('turn_live') is True
                           and (core := _core(item.get('program'))))
            running_cores = frozenset(running)
            for prog in sorted(progs):
                try:
                    _, members, answer = pane_room.drain_program_sessions(
                        room, prog, page_size=pane_room.DRAIN_PAGE, index_only=True)
                except pane_room.ROOM_READ_ERRORS:
                    continue  # The successful global inventory still owns these records.
                if pane_room.drain_ok(answer):
                    for item in members:
                        if (isinstance(item, dict) and isinstance(item.get('id'), str) and
                                (item.get('backend') == 'opencode' or SESSION_ID.fullmatch(item['id']))):
                            room_by_id[item['id']] = item
            native_sessions, native_busy, http_degraded = [], set(), None
            try:
                native_sessions = self._list(limit, full=full)
                native_busy = self._busy(GLANCE_TIMEOUT)
            except Unavailable as error:
                native_busy = set()
                http_degraded = str(error)
            native_by_id = {s['id']: dict(s) for s in native_sessions
                            if isinstance(s, dict) and isinstance(s.get('id'), str)}
            by_id = {}
            for sid, item in room_by_id.items():
                if sid in native_by_id:
                    by_id[sid] = dict(native_by_id[sid])
                else:
                    by_id[sid] = {
                        'id': sid, 'title': item.get('title') or sid,
                        'time': {'created': int(round((item.get('created') or 0) * 1000)),
                                 'updated': int(round((item.get('recency') or item.get('created') or 0) * 1000))},
                        'metadata': {key: value for key, value in (
                            ('program', item.get('program')), ('socket', item.get('socket')),
                            ('kind', item.get('kind')), ('role', item.get('role')),
                            ('parent_seat', item.get('parent'))) if value is not None},
                    }
            # In Room mode room_by_id already carries Room's program/conductor/parent placement for every session;
            # skip the default oc_meta.places batch read (which would re-query all 5,000+ sessions a second time).
            default_places = (getattr(self.places, '__module__', None) == 'oc_meta'
                              and getattr(self.places, '__name__', None) == 'places')
            places = {} if default_places else dict(self._placed(list(by_id.values())))
            for sid, item in room_by_id.items():
                entry = dict(places.get(sid) or {})
                if isinstance(item.get('program'), str) and item['program']:
                    entry['program'] = item['program']
                tenure = item.get('tenure')
                n = _number(item.get('conductor_n'))
                if n is None and isinstance(tenure, dict):
                    n = _number(tenure.get('number'))
                if n is not None:
                    entry['conductor_n'] = n
                if item.get('is_conductor') is True or (
                        isinstance(tenure, dict) and tenure.get('role') == 'conductor'):
                    entry['is_conductor'] = True
                if isinstance(item.get('parent'), str) and item['parent']:
                    entry['parent'] = item['parent']
                if entry:
                    places[sid] = entry
                else:
                    places.pop(sid, None)
            unknown_ids = frozenset(sid for sid, item in room_by_id.items()
                                    if (item.get('state') or 'unknown') == 'unknown')
            views = self.room(list(by_id)) if self.room is not None else room_by_id
            rows = project_turn_truth(program_rows(list(by_id.values()), native_busy - unknown_ids, places=places), views)
            state = (oc_obs.get('coverage') or {}).get('opencode') or 'unknown'
            reasons = []
            if state != 'ok':
                stale = [r for r in (oc_obs.get('stale') or ())
                         if isinstance(r, str) and r.startswith('opencode:')]
                reasons.extend(stale or [f'opencode: {state}'])
            if http_degraded:
                reasons.append(str(http_degraded))
            if programs_error:
                reasons.append(str(programs_error))
            reasons = list(dict.fromkeys(r for r in reasons if isinstance(r, str) and r.strip()))
            if state == 'ok' and not http_degraded and not programs_error:
                status = 'current'
            elif not rows and (state in ('silent', 'unknown') or http_degraded or programs_error):
                status = 'unknown'
            else:
                status = 'stale'
            return {
                "result": {"schemaVersion": 1, "backend": "opencode", "status": "complete", "sessions": rows,
                           "read": len(by_id), "observedAt": self.clock(),
                           **({"httpDegraded": http_degraded} if http_degraded else {}),
                           "observation": {"status": status, "asOf": now,
                                           "coverage": {"opencode": state}, "reasons": reasons}},
                "unknown_ids": unknown_ids, "room_by_id": room_by_id,
                "evidence": opencode_evidence(rows, unknown_ids=unknown_ids),
                "full_scan": True, "room_error": None, "running_cores": running_cores,
                "programs_error": programs_error, "room_store_id": store_id,
            }
        finally:
            pane_room.close_room(room)

    # @beacon[
    #   id=opc-pane@OpenCodePrograms._publish_snapshot,
    #   slice_labels=opc-pane,opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=The sole inventory commit point (the persistent P4 follower's commit, or the legacy no-Room cold read) swaps rows unknown IDs scan time and universe evidence under one lock; failed Room drains retain the complete cache and its evidence or report unavailable without publishing an empty census.,
    # ]
    def _publish_snapshot(self, snap: dict) -> dict:
        """Commit one coherent generation; Room drain failures retain the cache current at commit time."""
        now = self.clock()
        with self.lock:
            if snap['room_error'] is not None:
                if self.cached is not None and self.cached[1].get('status') == 'complete':
                    prev = self.cached[1]
                    prev_obs = prev.get('observation') if isinstance(prev.get('observation'), dict) else {}
                    prev_as_of = prev_obs.get('asOf')
                    prev_coverage = prev_obs.get('coverage')
                    retained = {**prev, 'roomDegraded': snap['room_error'],
                                'observation': {
                                    'status': 'stale',
                                    'asOf': (float(prev_as_of) if isinstance(prev_as_of, (int, float))
                                             and not isinstance(prev_as_of, bool) else float(now)),
                                    'coverage': {'opencode': (prev_coverage or {}).get('opencode', 'unknown')
                                                 if isinstance(prev_coverage, dict) else 'unknown'},
                                    'reasons': list(dict.fromkeys(
                                        [r for r in (prev_obs.get('reasons') or ())
                                         if isinstance(r, str) and r.strip()] + [snap['room_error']]))}}
                    self.cached = (now, retained)
                    return retained
                result = {"schemaVersion": 1, "backend": "opencode", "status": "unavailable",
                          "error": snap['room_error'], "sessions": [],
                          "observation": {'status': 'unknown', 'asOf': float(now),
                                          'coverage': {'opencode': 'unknown'},
                                          'reasons': [snap['room_error']]}}
                self.cached = (now, result)
                self._room_unknown = frozenset()
                self._room_by_id = {}
                self._running_cores = frozenset()
                self._running_key, self._running_handles, self._running_error = None, frozenset(), None
                return result
            result = snap['result']
            self.cached = (now, result)
            self._snap_gen += 1
            self._programs_cache.clear()
            self._ledger_at = -float('inf')
            self._room_unknown = snap['unknown_ids']
            if isinstance(snap.get('room_by_id'), dict):
                self._room_by_id = dict(snap['room_by_id'])
            self._running_error = snap.get('programs_error')
            if not snap.get('programs_error'):
                # Only a clean running-program read replaces the cores and its witness; a failed one keeps the prior
                # set so pre-window running members stay visible in view=week, and retires the witness so the next lap
                # reads again instead of trusting the failed lap's claim.
                self._running_cores = snap.get('running_cores', frozenset())
                self._running_key = snap.get('running_witness')
                self._running_handles = frozenset(snap.get('running_handles') or ())
            if snap.get('room_store_id') is not None:
                if self._room_store_id is not None and self._room_store_id != snap['room_store_id']:
                    # A replaced store's healthy timestamp says nothing about this one.
                    self._healthy_observation_at = None
                self._room_store_id = snap['room_store_id']
            observation = result.get('observation') if isinstance(result, dict) else None
            if isinstance(observation, dict) and observation.get('status') == 'current':
                observed = observation.get('asOf')
                self._healthy_observation_at = (float(observed) if isinstance(observed, (int, float))
                                                and not isinstance(observed, bool) else float(now))
            if result.get('status') != 'complete':
                return result
            self.universe.publish('opencode', snap['evidence'])
            if snap['full_scan'] or self.last_full_scan is None:
                activity = {}
                for row in snap['evidence']:
                    if row.get('program') and not row.get('manager'):
                        core = row['program']
                        activity[core] = max(activity.get(core, 0), row['last_at'])
                self.universe.publish_idle('opencode', activity, now * 1000)
                if snap['full_scan']:
                    self._last_list_full = True
                    self.last_full_scan = now
            return result

    def _read(self, limit: float, *, full=False) -> dict:
        return self._publish_snapshot(self._read_snapshot(limit, full=full))

    def _refresh(self, *, full=False) -> None:
        try:
            self._read(REFRESH_TIMEOUT, full=full)
        finally:
            with self.lock:
                self.refreshing = False

    # @beacon[
    #   id=opc-pane@OpenCodePrograms._follow_once,
    #   slice_labels=opc-pane,opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=One single-flight follower lap: anchor Room.changes(since=0, limit=1, kinds=SESSION_EVENT_KINDS) before a cold drain, poll the incremental cursor while ignoring idle heartbeats and Claude/Neon-only session events (including seat.started/ended, leg.changed, conductor.seated/gone on cc-/agy- sids), refresh running-program cores via Room.programs(handles=...) on program.changed without draining sessions, and run one coalesced _read_snapshot on OpenCode/structural session or tenure events or reset; never on a request thread. When an established Room store becomes unreadable the lap keeps _room_seen True, clears the cursor for one clean anchored refill, and publishes roomDegraded through _publish_snapshot without any legacy native HTTP fallback.,
    # ]
    def _follow_once(self, *, force: bool = False) -> None:
        """One follower lap over the read-only Room: cold anchor, idle cursor advance, or one coalesced refill."""
        room = None
        try:
            room = pane_room.open_room()
            store_id = pane_room.store_identity()
            if room is None:
                if self._room_seen or self._room_store_id is not None:
                    with self.lock:
                        self._room_seen = True
                    self._room_cursor = None  # force one clean anchored refill once the established Room returns
                    self._publish_snapshot({
                        "result": None,
                        "unknown_ids": frozenset(),
                        "evidence": None,
                        "full_scan": False,
                        "room_error": "established Room store unavailable",
                    })
                    return
                if self.cached is None:
                    self._publish_snapshot(self._read_snapshot(LIST_TIMEOUT))
                return
            with self.lock:
                self._room_seen = True
            kinds = _session_event_kinds()
            if self._room_cursor is None or (store_id is not None and store_id != self._room_store_id) or force:
                head = self._room_head(room, kinds)
                pane_room.close_room(room)
                room = None
                snap = self._read_snapshot(LIST_TIMEOUT if self.cached is None else REFRESH_TIMEOUT)
                self._publish_snapshot(snap)
                if head is not None and snap.get("result") is not None and \
                        snap["result"].get("status") == "complete":
                    self._room_cursor = head
                    self._room_store_id = store_id
                return
            since, head = int(self._room_cursor), int(self._room_cursor)
            saw_events = reset = False
            changed_program_status: set[str] = set()
            ignored_other_backend = frozenset({
                "session.context", "session.changed", "steer.arrived",
                "session.closed", "session.captured", "session.forgotten",
                "seat.started", "seat.ended", "leg.changed",
                "conductor.seated", "conductor.gone",
            })
            while True:
                try:
                    answer = room.changes(since=since, limit=200, kinds=kinds)
                except pane_room.ROOM_READ_ERRORS:
                    return  # a transient Room error keeps the cache and retries on the next lap
                data = answer.get("data") if isinstance(answer, dict) else None
                if not isinstance(data, dict) or type(data.get("head")) is not int:
                    return
                head = int(data["head"])
                if data.get("reset") is True or head < since:
                    reset = True
                    break
                for ev in (answer.get("items") or ()):
                    if not isinstance(ev, dict):
                        continue
                    ev_kind = ev.get("kind")
                    ev_sid = ev.get("session")
                    ev_prog = ev.get("program")
                    if ev_kind == "program.changed":
                        if isinstance(ev_prog, str) and ev_prog:
                            changed_program_status.add(ev_prog)
                        continue
                    if (isinstance(ev_sid, str) and ev_sid.startswith(("cc-", "agy-"))
                            and ev_kind in ignored_other_backend):
                        continue  # Claude/Neon-only telemetry cannot alter OpenCode rows
                    saw_events = True
                if not answer.get("has_more"):
                    break
                try:
                    next_since = int(answer.get("next_cursor"))
                except (TypeError, ValueError):
                    return
                if next_since <= since:
                    return
                since = next_since
            # Anchor the cursor at the pre-drain head on every coalesced refresh: commits landing during the
            # drain stay after the cursor and trigger exactly one more lap instead of being skipped.
            if reset or saw_events:
                pane_room.close_room(room)
                room = None
                snap = self._read_snapshot(REFRESH_TIMEOUT, full=True)
                self._publish_snapshot(snap)
                if snap.get("result") is not None and snap["result"].get("status") == "complete":
                    self._room_cursor = head
                    self._room_store_id = store_id
                return
            if changed_program_status:
                handles = sorted(changed_program_status)
                updated_running: set[str] | None = None
                with self.lock:
                    updated_running = set(self._running_cores)
                ok_progs = True
                for start in range(0, len(handles), 200):
                    chunk = handles[start:start + 200]
                    try:
                        p_ans = room.programs(handles=chunk, include_sealed=True, limit=max(len(chunk), 20))
                    except pane_room.ROOM_READ_ERRORS:
                        ok_progs = False
                        break
                    if not pane_room.drain_ok(p_ans):
                        ok_progs = False
                        break
                    found_progs = {
                        it.get("program"): it for it in (p_ans.get("items") or ())
                        if isinstance(it, dict) and isinstance(it.get("program"), str)
                    }
                    for handle in chunk:
                        core = _core(handle)
                        if not core:
                            continue
                        item = found_progs.get(handle)
                        if isinstance(item, dict) and item.get("status") == "running":
                            updated_running.add(core)
                        else:
                            updated_running.discard(core)
                if ok_progs:
                    with self.lock:
                        if frozenset(updated_running) != self._running_cores:
                            self._running_cores = frozenset(updated_running)
                            self._programs_cache.clear()
                        self._ledger_at = -float('inf')
                    self._room_cursor = head
                return
            self._room_cursor = head  # idle heartbeats/desk/mark/non-OpenCode telemetry: cursor only, zero drains
        finally:
            pane_room.close_room(room)

    @staticmethod
    def _room_head(room, kinds: tuple[str, ...]) -> int | None:
        """The pre-drain event head, so a commit racing the drain triggers one more lap instead of vanishing."""
        try:
            answer = room.changes(since=0, limit=1, kinds=kinds)
        except pane_room.ROOM_READ_ERRORS:
            return None
        data = answer.get("data") if isinstance(answer, dict) else None
        head = data.get("head") if isinstance(data, dict) else None
        return head if type(head) is int else None

    def _follow_loop(self) -> None:
        """The one persistent daemon loop: lap, wake the inventory waiters, then sleep until woken or cadence."""
        while not self._follower_stop.is_set():
            force = self._follower_force.is_set()
            self._follower_force.clear()
            self.inventory_loading = True
            self.refreshing = True
            self._follower_error = None
            try:
                self._follow_once(force=force)
            except Exception as error:  # noqa: BLE001 — the follower stays alive; a cold waiter reports the failure
                self._follower_error = error
            finally:
                self.inventory_loading = False
                self.refreshing = False
                self._follower_attempts += 1
                with self.inventory_cond:
                    self.inventory_cond.notify_all()
            self._follower_wake.wait(timeout=self._poll_interval)
            self._follower_wake.clear()

    def start(self) -> "OpenCodePrograms":
        """Start the one persistent follower if it is not already running; idempotent."""
        with self._follower_lock:
            if self._follower_thread is None or not self._follower_thread.is_alive():
                self._follower_stop.clear()
                thread = threading.Thread(target=self._follow_loop, daemon=True,
                                          name="opencode-programs-follower")
                self._follower_thread = thread
                thread.start()
        return self

    def close(self, timeout: float = 5.0) -> None:
        """Stop and join the follower; safe when it was never started."""
        with self._follower_lock:
            thread = self._follower_thread
            self._follower_stop.set()
            self._follower_wake.set()
        with self.inventory_cond:
            self.inventory_cond.notify_all()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, timeout))
        with self._follower_lock:
            if self._follower_thread is thread and (thread is None or not thread.is_alive()):
                self._follower_thread = None

    def _wake_follower(self) -> None:
        self.start()
        self._follower_wake.set()

    def _await_first_snapshot(self) -> dict | None:
        """Wait (bounded) for a completed follower attempt; re-raise only an unexpected attempt failure."""
        timeout = self._cold_wait_timeout if self._cold_wait_timeout is not None else LIST_TIMEOUT + 2.0
        deadline = time.monotonic() + timeout
        with self.inventory_cond:
            before = self._follower_attempts
            while self.cached is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._follower_attempts > before:
                    break
                self.inventory_cond.wait(remaining)
        if self.cached is not None:
            return self.cached[1]
        if self._follower_error is not None and self._follower_attempts > before:
            raise self._follower_error
        return None

    @staticmethod
    def _room_reachable() -> bool:
        """Whether a readable Room exists now (the legacy HTTP-only path is used only when it does not)."""
        room = pane_room.open_room()
        if room is None:
            return False
        pane_room.close_room(room)
        return True

    def _first_read_legacy(self, limit: float) -> dict:
        """The pre-existing no-Room cold read, still single-flight: one caller leads, the others wait, then serve."""
        deadline = time.monotonic() + limit + 2.0
        with self.inventory_cond:
            while self.inventory_loading:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.inventory_cond.wait(remaining)
            if self.cached is not None:
                return self.cached[1]  # a competing cold caller already published the one snapshot
            self.inventory_loading = True
        try:
            return self._read(limit)
        finally:
            with self.inventory_cond:
                self.inventory_loading = False
                self.inventory_cond.notify_all()

    def _unavailable_result(self, window: int | None, now: float) -> dict:
        """The honest cold-start unavailable answer: LG-123 windowDays plus the exact LG-126 observation."""
        return {
            "schemaVersion": 1,
            "backend": "opencode",
            "status": "unavailable",
            "error": "OpenCode inventory is not readable yet",
            "sessions": [],
            "refreshing": bool(self.refreshing or self.inventory_loading),
            "windowDays": window,
            "observation": {"status": "unavailable", "reasons": ["OpenCode inventory is not readable yet"],
                            "observedAt": float(now)},
        }

    def _with_unavailable_observation(self, result: dict, window: int | None, now: float) -> dict:
        """Add LG-123/LG-126 to an unavailable cache answer without touching complete or degraded answers."""
        if result.get("status") != "unavailable":
            return result
        return {**result, "windowDays": window,
                "observation": {"status": "unavailable",
                                "reasons": ["OpenCode inventory is not readable yet"],
                                "observedAt": float(now)}}

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.programs,
    #   slice_labels=opc-pane,opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=Project whole units over uncapped Room membership placement and canonical turn truth from the immutable cached snapshot only; a cold start wakes and wait-bounds the persistent opencode-programs-follower and never drains on the request thread, stale Room caches are served while the follower refreshes, and unavailable answers carry LG-123 windowDays plus the LG-126 observation. In Room mode (a seen Room or an established store id) HTTP reads never force a follower drain and never flip refreshing on CACHE_SECONDS or universe_idle_scan_minutes; timer-spawned native refreshes belong strictly to legacy no-Room mode. Preserve age-window live members HTTP degradation retained cache and native browser IDs; shell evidence never overrides unknown or canonical work.,
    # ]
    def programs(self, view='all') -> dict:
        """Project the immutable cached Room snapshot with unknown precedence; the follower owns every drain."""
        if view not in ('week', 'month', 'all'):
            raise ValueError('view must be week, month or all')
        now = self.clock()
        window = (self.universe.settings.view_window_days if view == 'week' else
                  self.universe.settings.view_wide_window_days if view == 'month' else None)
        self.window_days = window
        with self.lock:
            first = self.cached is None
            room_mode = self._room_seen or self._room_store_id is not None
            full = self.last_full_scan is None or now - self.last_full_scan >= self.universe.settings.universe_idle_scan_minutes * 60
            start = (not first and not room_mode and not self.refreshing
                     and (full or now - self.cached[0] >= CACHE_SECONDS))
            if start:
                self.refreshing = True
        if first:
            # Nothing to serve yet: the persistent follower (or, with no readable Room, the legacy single-flight
            # cold read) builds the one coherent snapshot. This caller only waits, bounded below the browser's 12 s.
            if self._follower_thread is not None and self._follower_thread.is_alive():
                self._follower_wake.set()
                first_result = self._await_first_snapshot()
            elif self._room_reachable():
                with self.lock:
                    self._room_seen = True
                self._wake_follower()
                first_result = self._await_first_snapshot()
            else:
                first_result = self._first_read_legacy(LIST_TIMEOUT)
            # One page is enough to work. Old members and deletions arrive from
            # the background enumeration, never from the other backend's read.
            with self.lock:
                room_mode = self._room_seen or self._room_store_id is not None
                if (not room_mode and first_result is not None
                        and first_result.get('status') == 'complete'
                        and self.last_full_scan is None):
                    start = not self.refreshing
                    if start:
                        self.refreshing = True
                    full = True
        if start:
            self.spawn(lambda: self._refresh(full=full))
        if self.cached is None:
            return self._unavailable_result(window, now)
        # Read activity first, then release its condition before taking the inventory lock.
        with self.activity_cond:
            activity = self.activity_cached[1] if self.activity_cached and not self.activity_last_error else {}
        owners = frozenset(row['id'] for row in activity.get('sessions', []) if row.get('runningShells') and
                           now - row.get('shellObservedAt', 0) <= 15)
        waits_by_id = {}
        for act_row in activity.get('sessions', []):
            if not isinstance(act_row, dict) or not isinstance(act_row.get('id'), str):
                continue
            shells = act_row.get('runningShells') if now - act_row.get('shellObservedAt', 0) <= 15 else ()
            calls = act_row.get('runningCalls') or ()
            waits = act_row.get('wait') if isinstance(act_row.get('wait'), list) else project_opencode_waits(shells, calls)
            if waits:
                waits_by_id[act_row['id']] = waits
        waits_key = tuple(sorted(
            (sid, tuple((w.get('kind'), w.get('target_session_id'), w.get('folder'), w.get('blocking')) for w in ws))
            for sid, ws in waits_by_id.items()
        ))
        can_cache = (
            opencode_evidence is _ORIG_OPENCODE_EVIDENCE
            and type(self.universe) is UniverseEvidence
            and getattr(self.universe.project, '__func__', None) is UniverseEvidence.project
            and self.universe._default_membership_stores()
            and getattr(self.universe.ledger, '__module__', None) == 'oc_seal_ledger'
            and getattr(self.universe.ledger, '__name__', None) == 'read'
        )
        if can_cache:
            with self.lock:
                if self.cached is not None and self.cached[1].get('status') == 'complete':
                    snap_gen = self._snap_gen
                    running_cores = self._running_cores
                    refreshing = self.refreshing
                    cached_entry = self._programs_cache.get(view)
                else:
                    snap_gen = None
                    cached_entry = None
            if snap_gen is not None:
                import mark_document
                store_id = pane_room.store_identity()
                if store_id is not None:
                    with mark_document.open_marks(read_only=True) as marks:
                        m_key = (store_id, marks.revision('stars'), marks.revision('showcase'))
                    with self.universe.lock:
                        u_ids = (id(self.universe._rows['claude']), id(self.universe._rows['opencode']),
                                 id(self.universe._idle['claude']), id(self.universe._idle['opencode']))
                    cache_key = (snap_gen, owners, waits_key, running_cores, int(now // 60), u_ids, m_key, window)
                    if cached_entry is not None and cached_entry[0] == cache_key and now - self._ledger_at < 5.0:
                        return {**cached_entry[1], 'refreshing': refreshing}
        with self.lock:
            if self.cached is None:
                # A leader that could not publish (its own read raised): status unavailable, never stale rows.
                return {"schemaVersion": 1, "backend": "opencode", "status": "unavailable",
                        "error": "OpenCode inventory is not readable yet", "sessions": [], "refreshing": False}
            result = dict(self.cached[1])
            result['refreshing'] = self.refreshing
            unknown_ids = self._room_unknown
            running_cores = self._running_cores
            snap_gen = self._snap_gen
            if result.get('status') == 'complete':
                result['sessions'] = [
                    attach_display_projection({
                        **row, 'nativeWaiting': row['id'] in owners,
                        'waiting': row.get('phase') == 'waiting' if row.get('turn_live') is not None else None,
                        **({'wait': waits_by_id[row['id']]} if row['id'] in waits_by_id else {}),
                    })
                    for row in result['sessions']
                ]
                evidence = opencode_evidence(result['sessions'], unknown_ids=unknown_ids)
                self.universe.publish('opencode', evidence)
            else:
                evidence = None
        result['windowDays'] = window
        if result.get('status') != 'complete':
            result = self._with_unavailable_observation(result, window, now)
        if evidence is not None:
            units, assignment = self.universe.project(view, now * 1000, opencode=evidence)
            if view == 'week' and running_cores:
                units = units | {f'program:{core}' for core in running_cores}
            result['sessions'] = [row for row in result['sessions']
                                  if assignment['opencode:' + row['id']] in units]
            if can_cache:
                import mark_document
                store_id = pane_room.store_identity()
                if store_id is not None:
                    with mark_document.open_marks(read_only=True) as marks:
                        m_key = (store_id, marks.revision('stars'), marks.revision('showcase'))
                    with self.universe.lock:
                        u_ids = (id(self.universe._rows['claude']), id(self.universe._rows['opencode']),
                                 id(self.universe._idle['claude']), id(self.universe._idle['opencode']))
                    cache_key = (snap_gen, owners, waits_key, running_cores, int(now // 60), u_ids, m_key, window)
                    with self.lock:
                        if self._snap_gen == snap_gen:
                            self._programs_cache[view] = (cache_key, dict(result))
                            self._ledger_at = now
        return result

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.activity,
    #   slice_labels=opc-pane,opc-room-api,
    #   kind=ast,
    #   comment=GET /api/opencode/activity: preserve native busy calls shells clocks and stale disclosure beside a fresh index-only Room projection map that updates canonical work without the slow inventory; reads immutable cached evidence only and performs zero Room inventory drains on the request thread. Filter Room-unknown native activity after releasing the raw cache condition using one batched Room.sessions_by_id read for multiple candidates (single Room.session for one candidate); never substitute native busy for unknown truth or boot evicted locations.,
    # ]
    def activity(self) -> dict:
        """Overlay Room-unknown precedence without changing cached native diagnostics or Send."""
        return self._overlay_activity_unknown(self._activity_raw())

    def _overlay_activity_unknown(self, result: dict) -> dict:
        """Suppress unknown activity after the activity condition is released, never nesting the two locks.

        Candidates not already marked unknown by the follower's Room inventory are verified read-only in one
        batched Room.sessions_by_id call when multiple ids are active (or one Room.session call for a single id);
        missing, unreadable or unknown answers are suppressed fail-closed."""
        if not isinstance(result, dict) or result.get('status') != 'complete':
            return result
        candidate_ids = {sid for sid in (result.get('active') or ()) if isinstance(sid, str)} | {
            row['id'] for row in (result.get('sessions') or ())
            if isinstance(row, dict) and isinstance(row.get('id'), str)
        }
        if not candidate_ids:
            return result
        with self.lock:
            unknown_ids = self._room_unknown
        remaining = sorted(candidate_ids - unknown_ids)
        if remaining:
            room, extra = None, set()
            try:
                room = pane_room.open_room()
                if room is not None:
                    if len(remaining) > 1 and callable(getattr(room, 'sessions_by_id', None)):
                        try:
                            found = room.sessions_by_id(remaining)
                        except pane_room.ROOM_READ_ERRORS:
                            extra.update(remaining)
                        else:
                            if not isinstance(found, dict):
                                extra.update(remaining)
                            else:
                                for sid in remaining:
                                    data = found.get(sid)
                                    if not isinstance(data, dict) or (data.get('state') or 'unknown') == 'unknown':
                                        extra.add(sid)
                    else:
                        for sid in remaining:
                            try:
                                answer = room.session(sid, index_only=True)
                                data = answer.get('data') if isinstance(answer, dict) else None
                                if not isinstance(data, dict) or (data.get('state') or 'unknown') == 'unknown':
                                    extra.add(sid)
                            except pane_room.ROOM_READ_ERRORS:
                                extra.add(sid)
            finally:
                pane_room.close_room(room)
            if extra:
                unknown_ids = unknown_ids | frozenset(extra)
        if not unknown_ids:
            return result
        return {**result, 'active': [sid for sid in result.get('active', []) if sid not in unknown_ids],
                'sessions': [row for row in result.get('sessions', [])
                             if not (isinstance(row, dict) and row.get('id') in unknown_ids)]}

    def _activity_raw(self) -> dict:
        """Busy turns and owned running shells (idle owners included), single-flight cached ~1 s."""
        now = self.clock()
        work, result = None, None
        with self.activity_cond:
            cached = self.activity_cached
            if cached is not None:
                if now - cached[0] < ACTIVITY_SECONDS:
                    return dict(cached[1])
                retry = (self.activity_last_error is None or self.activity_attempted_at is None or
                         now - self.activity_attempted_at >= ACTIVITY_RETRY)
                if not self.activity_refreshing and retry:
                    self.activity_refreshing = True
                    work = self._activity_refresh
                result = dict(cached[1])
                if self.activity_refreshing:
                    result["refreshing"] = True
                if self.activity_last_error:
                    result["stale"] = True
                    result["error"] = self.activity_last_error
            else:
                if (self.activity_last_error is not None and self.activity_attempted_at is not None and
                        now - self.activity_attempted_at < ACTIVITY_RETRY):
                    return self._activity_failure(self.activity_last_error)
                while self.activity_loading:
                    # Nothing to serve yet: one first read is in flight; wait for it, bounded.
                    if not self.activity_cond.wait(timeout=ACTIVITY_TOTAL + 1):
                        return self._activity_failure("OpenCode activity read is still in progress")
                    now = self.clock()
                    cached = self.activity_cached
                    if cached is not None:
                        return dict(cached[1])
                    if (self.activity_last_error is not None and self.activity_attempted_at is not None and
                            now - self.activity_attempted_at < ACTIVITY_RETRY):
                        return self._activity_failure(self.activity_last_error)
                self.activity_loading = True
        if work is not None:
            try:
                self.spawn(work)
            except Exception as error:  # noqa: BLE001 -- a failed thread start is a named failure, not a stuck flag
                with self.activity_cond:
                    self.activity_refreshing = False
                    self.activity_last_error = str(error)[:200] or "OpenCode activity refresh did not start"
                    self.activity_attempted_at = self.clock()
                result["refreshing"] = False
                result["stale"] = True
                result["error"] = self.activity_last_error
            return result
        if result is not None:
            return result
        try:
            result = self._activity_read(ACTIVITY_TOTAL)
        except Exception as error:  # noqa: BLE001 -- a first read never takes the pane down
            result = self._activity_failure(str(error)[:200] or "OpenCode activity unavailable")
        with self.activity_cond:
            self.activity_loading = False
            self.activity_attempted_at = self.clock()
            if result.get("status") == "complete":
                self.activity_cached = (self.clock(), result)
                self.activity_last_error = None
            else:
                self.activity_last_error = result.get("error") or "OpenCode activity unavailable"
            self.activity_cond.notify_all()
        return result

    @staticmethod
    def _activity_failure(error: str) -> dict:
        return {"schemaVersion": 1, "backend": "opencode", "status": "unavailable", "error": error}

    def _activity_detail(self, sid: str, timeout: float) -> dict:
        """Newest tool state, paging past queued/synthetic messages to the latest assistant or idle boundary.

        A long foreground wait can outlive many notifications. Do not call its details complete merely
        because the first page held no assistant; finish this tail read within the same deadline or say unavailable.
        """
        from opencode_conversation import page_messages, running_calls  # imports this module: loaded late
        base = "/api/session/" + urllib.parse.quote(sid, safe="") + "/message?"
        query, seen, messages = {"order": "desc", "limit": ACTIVITY_MESSAGES}, set(), []
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Unavailable("OpenCode running-call tail is still unread; activity deadline reached")
            raw = self.request(base + urllib.parse.urlencode(query), remaining, raw=True)
            if not isinstance(raw, (bytes, bytearray)):
                raise Unavailable("OpenCode answered without a raw message page")
            try:
                parsed = json.loads(raw) if raw else None
            except (ValueError, UnicodeError):
                raise Unavailable("OpenCode answered with invalid JSON") from None
            enveloped = isinstance(parsed, dict) and "data" in parsed
            page = parsed.get("data") if enveloped else parsed
            if not isinstance(page, list):
                raise Unavailable("OpenCode message list has an unexpected shape")
            chunk = page_messages(raw, page, enveloped)
            if chunk is None:
                raise Unavailable("OpenCode message page is unreadable")
            messages = chunk  # newer pages held only notifications/queued inputs, never tool evidence
            if any(m.data.get("type") in ("assistant", "idle") for m in chunk):
                break
            cursor = (parsed.get("cursor") or {}).get("next") if enveloped else None
            if not page or not cursor:
                break
            if not isinstance(cursor, str) or cursor in seen:
                raise Unavailable("OpenCode running-call tail cursor did not advance")
            seen.add(cursor)
            query = {"cursor": cursor, "limit": ACTIVITY_MESSAGES}
        return {"id": sid, "toolStatus": "complete",
                "runningCalls": running_calls(sid, messages, True, newest_first=True)}

    # @beacon[
    #   id=opc-pane@OpenCodePrograms._shell_list,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Read one location's live /api/shell registry and retain only session-owned running shell identities commands and start times; no outputs/PIDs or completed launch-part guesses. Location read failure stays unknown rather than empty.,
    # ]
    def _shell_list(self, directory, timeout: float) -> dict:
        """One location's live registry, not retained output files or completed launch tool parts."""
        path = '/api/shell'
        if directory is not None:
            path += '?' + urllib.parse.urlencode({'location[directory]': directory})
        observed = self.clock()
        parsed = self.request(path, timeout)
        data = parsed.get('data') if isinstance(parsed, dict) and 'data' in parsed else parsed
        if not isinstance(data, list):
            raise Unavailable('OpenCode running-shell list has an unexpected shape')
        location = parsed.get('location') if isinstance(parsed, dict) else None
        actual = _directory({'location': location}) or directory
        shells = []
        for shell in data:
            if (not isinstance(shell, dict) or not isinstance(shell.get('id'), str) or
                    not SHELL_ID.fullmatch(shell['id']) or shell.get('status') != 'running' or
                    not isinstance(shell.get('command'), str)):
                raise Unavailable('OpenCode running-shell entry has an unexpected shape')
            metadata = shell.get('metadata') if isinstance(shell.get('metadata'), dict) else {}
            sid = metadata.get('sessionID')
            if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
                continue  # Shells created outside a session have no owner to badge.
            times = shell.get('time') if isinstance(shell.get('time'), dict) else {}
            shells.append({'id': shell['id'], 'sessionID': sid, 'status': 'running',
                           'command': shell['command'], 'time': _ms(times.get('started'))})
        return {'directory': actual, 'status': 'complete', 'observedAt': observed, 'shells': shells}

    def _activity_sessions(self, ids: list, deadline: float) -> dict:
        """Fan out foreground details AND location shell lists within the same observer budget.

        List currently loaded locations without acquiring their services. Stored
        session directories (and an unconditional default) can boot evicted locations.
        Idle shell owners are still observed in loaded locations, even before inventory.
        """
        outcome, tasks, done = {}, queue.Queue(), queue.Queue()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Unavailable('OpenCode loaded locations were not read within the activity deadline')
        parsed = self.request('/api/debug/location', min(ACTIVITY_CALL_TIMEOUT, remaining))
        loaded = parsed.get('data') if isinstance(parsed, dict) and 'data' in parsed else parsed
        if not isinstance(loaded, list) or not all(isinstance(ref, dict) and
                isinstance(ref.get('directory'), str) and ref['directory'] for ref in loaded):
            raise Unavailable('OpenCode loaded-location list has an unexpected shape')
        locations = {ref['directory'] for ref in loaded}
        jobs = [('shells', directory) for directory in sorted(locations)] + [('calls', sid) for sid in ids]
        for job in jobs:
            tasks.put(job)

        def failure(kind, key, error):
            return ({'directory': key, 'status': 'unavailable', 'error': error} if kind == 'shells' else
                    {'id': key, 'toolStatus': 'unavailable', 'error': error, 'runningCalls': []})

        def worker():
            while True:
                try:
                    kind, key = tasks.get_nowait()
                except queue.Empty:
                    return
                remaining = deadline - time.monotonic()
                try:
                    if remaining <= 0:
                        raise Unavailable('OpenCode activity source was not read within the activity deadline')
                    read = self._shell_list if kind == 'shells' else self._activity_detail
                    value = read(key, min(ACTIVITY_CALL_TIMEOUT, remaining))
                except Unavailable as error:
                    value = failure(kind, key, str(error))
                except Exception as error:  # noqa: BLE001 -- detail is display only
                    value = failure(kind, key, str(error)[:200])
                done.put(((kind, key), value))

        for _ in range(min(ACTIVITY_FANOUT, len(jobs))):
            threading.Thread(target=worker, daemon=True, name="opencode-activity-detail").start()
        wanted = len(jobs)
        while len(outcome) < wanted:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                job, value = done.get(timeout=remaining)
            except queue.Empty:
                break
            outcome[job] = value
        for kind, key in jobs:
            outcome.setdefault((kind, key), failure(kind, key, 'OpenCode activity source was not read within the activity deadline'))
        sessions = {sid: outcome[('calls', sid)] for sid in ids}
        scopes, seen = {}, set()
        for kind, key in jobs:
            if kind != 'shells':
                continue
            source = dict(outcome[(kind, key)])
            for shell in source.pop('shells', []):
                sid = shell.pop('sessionID')
                identity = (sid, shell['id'])
                if identity in seen:
                    continue
                seen.add(identity)
                row = sessions.setdefault(sid, {'id': sid, 'toolStatus': 'complete', 'runningCalls': []})
                row.setdefault('runningShells', []).append(shell)
                row['shellObservedAt'] = min(row.get('shellObservedAt', source['observedAt']), source['observedAt'])
            # Default and explicit requests may resolve to the same location.
            # Retain the latest observation, not a duplicated scope or task.
            previous = scopes.get(source['directory'])
            if previous is None or source.get('observedAt', 0) >= previous.get('observedAt', 0):
                scopes[source['directory']] = source
        return {'sessions': list(sessions.values()), 'shellLocations': list(scopes.values())}

    # @beacon[
    #   id=opc-pane@OpenCodePrograms._activity_read,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=Join the fast native activity observation to index-only Room facts: reuse the follower's Room inventory map for quiet cached ids and query Room.sessions_by_id only for active, shell-owning or uncached ids so 1 s activity ticks never re-query thousands of idle sessions; on large inventories (>200 cached sessions) emit projections only for active, shell-owning, live, unknown, or recently-live (300 s) ids rather than thousands of historical settled sessions so idle and unknown transitions reach the sidebar in a bounded ~2 KB payload without a native fallback.,
    # ]
    def _activity_read(self, limit: float) -> dict:
        deadline = time.monotonic() + limit
        try:
            active = self._active_map(min(ACTIVITY_ACTIVE_TIMEOUT, limit))
            ids = sorted(active)
            activity = self._activity_sessions(ids, deadline)
            live_ids = set(ids) | {r['id'] for r in activity['sessions']}
            now = float(self.clock())
            with self.lock:
                cached_ids = [r['id'] for r in (self.cached[1].get('sessions', []) if self.cached else [])]
                follower_views = self._room_by_id
            if self.room is None and follower_views and len(cached_ids) > 200:
                room_interesting = {
                    sid for sid, item in follower_views.items()
                    if isinstance(item, dict) and (
                        item.get('turn_live') is True
                        or item.get('phase') in session_card.LIVE_PHASES
                        or (item.get('state') or 'unknown') == 'unknown'
                    )
                }
                for sid in live_ids | room_interesting:
                    self._activity_recent_live[sid] = now
                cutoff = now - 300.0
                self._activity_recent_live = {
                    sid: ts for sid, ts in self._activity_recent_live.items() if ts >= cutoff
                }
                scope_ids = live_ids | room_interesting | set(self._activity_recent_live)
                trimmed_scope = True
            else:
                scope_ids = live_ids | set(cached_ids)
                trimmed_scope = False
            wanted = sorted(scope_ids)
            if self.room is not None or not follower_views:
                try:
                    views = self._room_envelopes(wanted)
                except Exception:  # noqa: BLE001 — absent Room truth is projected unknown, never native busy
                    views = {}
            else:
                views = {sid: follower_views[sid] for sid in wanted if sid in follower_views}
                fresh_needed = wanted if trimmed_scope else sorted(live_ids | (set(wanted) - set(views)))
                if fresh_needed:
                    try:
                        views.update(self._room_envelopes(fresh_needed))
                    except Exception:  # noqa: BLE001 — absent Room truth stays unknown
                        for sid in fresh_needed:
                            views.pop(sid, None)
            wanted = sorted(set(wanted) | {sid for sid in (views or {}) if sid.startswith('ses_')})
            projections = project_turn_truth([{'id': sid} for sid in wanted], views or {})
            activity_by_id = {
                row['id']: row for row in activity.get('sessions', [])
                if isinstance(row, dict) and isinstance(row.get('id'), str)
            }
            waits_by_id: dict[str, list[dict]] = {}
            for sid, act_row in activity_by_id.items():
                wake = project_row_wake((views or {}).get(sid))
                waits = project_opencode_waits(act_row.get('runningShells') or (), act_row.get('runningCalls') or (), wake=wake)
                if waits:
                    act_row['wait'] = waits
                    waits_by_id[sid] = waits
            projected_map = {}
            for r in projections:
                sid = r['id']
                entry = {key: r[key] for key in ('projected', 'phase', 'turn_live', 'settled', 'process_kept')}
                if sid in waits_by_id:
                    entry['wait'] = waits_by_id[sid]
                wake = project_row_wake((views or {}).get(sid))
                if wake is not None:
                    entry['wake'] = wake
                projected_map[sid] = entry
            return {"schemaVersion": 1, "backend": "opencode", "status": "complete",
                    "observedAt": self.clock(), "active": ids,
                    **activity, "projections": projected_map}
        except Unavailable as error:
            return self._activity_failure(str(error))

    def _activity_refresh(self) -> None:
        try:
            result = self._activity_read(ACTIVITY_TOTAL)
        except Exception as error:  # noqa: BLE001 -- the last good map stays, with the failure named
            result = self._activity_failure(str(error)[:200] or "OpenCode activity unavailable")
        with self.activity_cond:
            self.activity_attempted_at = self.clock()
            if result.get("status") == "complete":
                self.activity_cached = (self.clock(), result)
                self.activity_last_error = None
            else:
                self.activity_last_error = result.get("error") or "OpenCode activity unavailable"
            self.activity_refreshing = False
            self.activity_cond.notify_all()

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.glance,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET /api/opencode/glance?id=ses_…: one OpenCode session's whole stored title without a character crop, busy/idle, outcome, model, cost, its last few text messages (glance_messages: text parts only, each clipped), its running or latest tool call (glance_call: the conversation row's own name, preview data and times) and every still-open call of the same newest-24 page (running_calls, with toolStatus disclosing an unreadable detail page), from one bounded page read server-side; other field limits stay unchanged, never a transcript or write.,
    # ]
    def glance(self, sid: str) -> dict:
        """Read one glance with the whole stored title; message previews and other field limits stay bounded."""
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            raise ValueError("an exact ses_ id is required")
        base = "/api/session/" + urllib.parse.quote(sid, safe="")
        try:
            parsed = self.request(base, GLANCE_TIMEOUT)
            session = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
            if not isinstance(session, dict) or session.get("id") != sid:
                raise Unavailable("OpenCode has no such session")
            busy = sid in self._busy(GLANCE_TIMEOUT)
            # The page's exact bytes: the tool call's preview data comes from its stored wire, as on its conversation row.
            raw = self.request(base + "/message?" + urllib.parse.urlencode({"order": "desc", "limit": 24}),
                               GLANCE_TIMEOUT, raw=True)
            try:
                parsed = json.loads(raw) if raw else None
            except (ValueError, UnicodeError):
                raise Unavailable("OpenCode answered with invalid JSON") from None
        except Unavailable as e:
            return {"schemaVersion": 1, "backend": "opencode", "status": "unavailable", "id": sid, "error": str(e)}
        page = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        page = page if isinstance(page, list) else []
        roles = ("user", "assistant", "synthetic", "system")
        messages = glance_messages(
            (m.get("type") if m.get("type") in roles else "other",
             _ms((m.get("time") if isinstance(m.get("time"), dict) else {}).get("created")), _message_text(m))
            for m in page if isinstance(m, dict))
        times = session.get("time") if isinstance(session.get("time"), dict) else {}
        cost = session.get("cost")
        return {"schemaVersion": 1, "backend": "opencode", "status": "complete", "id": sid,
                "title": _text(session.get("title"), None) or sid, "busy": busy,
                "outcome": _text(session.get("outcome"), 40) if isinstance(session.get("outcome"), str) else None,
                "model": _model(session.get("model")), "agent": _text(session.get("agent"), 80),
                "directory": _directory(session),
                "parentId": session["parentID"] if isinstance(session.get("parentID"), str) and SESSION_ID.fullmatch(session["parentID"]) else None,
                "cost": round(cost, 4) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
                "updatedAt": _ms(times.get("updated")), "idleAt": _ms(times.get("idle")),
                "messages": messages,
                **self._glance_calls(sid, raw, page, isinstance(parsed, dict) and "data" in parsed, busy)}

    @staticmethod
    def _glance_calls(sid: str, raw, page: list, enveloped: bool, busy: bool):
        """The glance's legacy call, every still-open call and the detail read's availability from its page."""
        try:
            from opencode_conversation import glance_call, page_messages, running_calls  # imports this module: loaded late
            messages = page_messages(raw, page, enveloped)
            if messages is None:
                return {"call": None, "runningCalls": [], "toolStatus": "unavailable"}
            return {"call": glance_call(sid, messages),
                    "runningCalls": running_calls(sid, messages, busy, newest_first=True),
                    "toolStatus": "complete"}
        except Exception:  # noqa: BLE001 -- display only
            return {"call": None, "runningCalls": [], "toolStatus": "unavailable"}

    def _turn_page(self, sid: str, order: str, timeout: float) -> list:
        parsed = self.request("/api/session/" + urllib.parse.quote(sid, safe="") + "/message?" +
                              urllib.parse.urlencode({"order": order, "limit": TURN_PAGE}), timeout)
        page = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        if not isinstance(page, list):
            raise Unavailable("OpenCode message list has an unexpected shape")
        return [m for m in page if isinstance(m, dict) and m.get("type") in TURN_TYPES
                and isinstance(m.get("time"), dict)]

    def _session(self, sid: str, timeout: float):
        """One session object (its own creation stamp and launch metadata), or None when it cannot be read.

        Display only: a session read that fails leaves today's turn times, never an outage."""
        try:
            parsed = self.request("/api/session/" + urllib.parse.quote(sid, safe=""), timeout)
        except Unavailable:
            return None
        session = parsed.get("data") if isinstance(parsed, dict) and "data" in parsed else parsed
        return session if isinstance(session, dict) else None

    @staticmethod
    def _own_first(sid: str, page: list, session):
        """The first own turn among a session's oldest messages, or None when the page records none.

        A fork copies its source's conversation, whose messages keep their original stamps: for a session
        the launch labels mark as a fork, its own first turn is the oldest turn at or after its creation
        stamp, else its creation. Anything else keeps today's answer: the page's oldest stamp."""
        legacy = _ms(page[0]["time"].get("created")) if page else None
        if isinstance(session, dict):
            times = session.get("time") if isinstance(session.get("time"), dict) else {}
            created = _ms(times.get("created"))
            if created is not None and _forked(session.get("metadata")):
                own = sorted(s for s in (_ms(m["time"].get("created")) for m in page) if s is not None and s >= created)
                return own[0] if own else created
        return legacy

    # @beacon[
    #   id=opc-pane@OpenCodePrograms.turns,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=GET /api/opencode/turns?id=ses_…: one OpenCode session's first and last OWN turn times for the sidebar row's times line and hover, from its own messages (user/assistant/synthetic; idle and switch markers skipped): for a labelled fork, the first turn is the oldest turn at/after its creation stamp (copied base history keeps its older stamps), else today's oldest stamp; the newest message's latest stamp for the last unless the tail is still copied history. Read once when the row is first drawn, cached 8 s; unknown stays null.,
    # ]
    def turns(self, sid: str) -> dict:
        """The first and last turn times one OpenCode session's own messages recorded (epoch seconds, display only)."""
        if not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            raise ValueError("an exact ses_ id is required")
        now = self.clock()
        with self.lock:
            hit = self.turn_cache.get(sid)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        try:
            session = self._session(sid, GLANCE_TIMEOUT)  # optional: a failed read keeps today's numbers
            first = self._turn_page(sid, "asc", GLANCE_TIMEOUT)
            last = self._turn_page(sid, "desc", GLANCE_TIMEOUT)
        except Unavailable as e:
            return {"schemaVersion": 1, "backend": "opencode", "status": "unavailable", "id": sid, "error": str(e)}
        stamps = [_ms(v) for v in last[0]["time"].values()] if last else []
        stamps = [s for s in stamps if s is not None]
        first_at = self._own_first(sid, first, session)
        last_at = max(stamps) if stamps else None
        # A newly launched fork can still contain only its copied prefix: that prefix's
        # last turn is not this session's last turn (and cannot precede its own first).
        if first_at is not None and last_at is not None and last_at < first_at:
            last_at = None
        result = {"schemaVersion": 1, "backend": "opencode", "status": "complete", "id": sid,
                  "firstAt": first_at, "lastAt": last_at}
        with self.lock:
            self.turn_cache[sid] = (now, result)
            while len(self.turn_cache) > TURN_CACHE:
                self.turn_cache.pop(next(iter(self.turn_cache)))
        return result
