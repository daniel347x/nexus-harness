#!/usr/bin/env python3
"""oc_engage.py — one look at each program before a fork acts on it ([ap:NO3P6I] §2.8; the fork reads it as
PROGRAM ENGAGEMENT [ap:FWSV8B] §2).

    oc.sh engage "[ap:A]" ["[ap:B]" …] [--json]

Read by code, never by a model: no model call, no write, nothing sent to anyone. Seconds. For each program:

    [ap:ROOT] · ‹title› · quick|full
    state: running | waiting on Dan: ‹question› | done | sealed | archived   (· ‹why›, when it helps)
    conductor: ‹id› · -NNN · mid-turn | background | idle | gone | unknown · ‹room, or why›
    workers: one line each: ‹id› · ‹socket› · askable now yes|no (why) · ‹room›
    card: its 📇 Card: Purpose, Result, Owed
    asked: the newest five questions, each in the row `oc.sh view --asked` prints
    company-facing: yes|no
    You can, now: one line per open move with its exact command; `closed · ‹move› · ‹what would open it›` for the rest.
                  The moves: read · ask · boom · tell · follow-up · offer · resume · reopen · new.

Each source is read once; one that cannot be read shows `unknown` with its reason, never a guess.
  root      one cache-only node.scry (oc_seal_status.read_root): title, note, UUID and whether it is archived; the
            note's live registry rows, quick_state, seal pointer and policy.job (oc_seal_status.parse_root).
  seal      oc_seal_status.sealed_now: the seal index, else the note the root pointer names.
  card      typed Room.card and Dan-owned open Room.owed rows, never the Workflowy or JSON mirror.
  docket    the program's open formal decisions (Room.decisions, read-only, cache-free): its first decision is the
             question a halted state names, ahead of typed Owed; an unreadable docket says unknown.
  sessions  which sessions are the program's: Meta's members (program(p).members, from its index, as the Conductor
            below), each read from the NOW inventory, once for every program (oc_view_now.window_inventory: both
            backends, any age, one fast Claude host attempt). Workers are the members still there other than its
            Conductors, newest first; Meta unread: unknown.
  conductor Meta's one answer, from its index (engage only shows; each command it prints decides again when it runs):
            the newest bound registry row, if its session is live, never an older row; UNKNOWN while its backend
            cannot be read (engine.meta.rules.acting_conductor, R9 as amended in [ap:S0QDQS]: a row closed at a HALT
            or a finished program's last stop still names its Conductor while it lives). On the host or the server it
            is mid-turn, background or idle (oc_steer.claude_gate on the host record; OpenCode's busy list). With
            nobody home the newest bound row reads gone, even while its row still says running.
  room      oc_ask.context_reading, the reading `oc.sh ask` guards on: the Claude host's context report (one fast
            attempt per session) or the OpenCode session's newest messages. Past its land-by line a session is not
            askable without --force-context.
  asked     oc_view_cache.Cache(uuid).questions(limit=5), each by asked_row ([ap:NO3P6I] §1.2).
  company   oc_view_research.company_facing: every boom on it carries --no-chinese.

Which moves are open (round 1's B4 and B7, [ap:FBXR55]; PROGRAM ENGAGEMENT §3–§5): read, the boom and new always;
ask with a live Conductor inside its land-by line, else a live worker by its id; tell, follow-up and offer only on a
live, unsealed root, tell and offer only with a live Conductor (a follow-up with none goes through the resume);
resume only on a live, unsealed root with no live Conductor (UNKNOWN is not none); reopen only while sealed with the
root live. A dead Conductor (its row says running, its session is gone) closes ask, tell and offer and opens resume.
Every printed command is the launcher's, checked
against its script's own parser by test_oc_engage.py; ‹…› marks what the fork fills in. `[ap:PROG]` reaches the
program's current Conductor (the same rule, decided again when the command runs), so it is printed only while that
Conductor is live; every other case prints the session id.

Exit: 0 every program printed · 1 one or more handles could not be read as a program root (each prints one line
saying why; the others print whole) · 2 bad use (argparse).
"""
from __future__ import annotations

import argparse
import asyncio
import html
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oc_ask import OC_SH, RECENT, context_reading  # noqa: E402

WORKERS_SHOWN = 8
TEXT_WORKERS_SHOWN = 5
ASKED_SHOWN = 5
TEXT_ASKED_SHOWN = 3
LIVE = ("mid-turn", "background", "idle", "attention", "live")
MOVES = ("read", "ask", "boom", "tell", "follow-up", "offer", "resume", "reopen", "new")
_AP = re.compile(r"\[ap:([A-Za-z0-9]+)\]")


def crop(text, width: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


def normal_handle(handle: str) -> str:
    """A bare six-character AP core gets its brackets; anything else (an [ap:…], a UUID or its 8-hex segment) as given."""
    value = str(handle or "").strip().strip("`'\"")
    return f"[ap:{value.upper()}]" if re.fullmatch(r"[A-Za-z0-9]{6}", value) else value


# ----------------------------------------------------------------------------- the reads

async def read_card(wf, root: str, core: str | None) -> dict:
    """Typed Card display, Dan-owned Owed and report opening history from one strict reader; no mirror fallback."""
    from engine.room import Room
    from engine.prog.cards import CardsNotMigrated
    from program_cards import room_data, room_items, typed_card
    reader = None
    try:
        reader = Room.open()
        program = f"[ap:{core}]" if core else root
        raw = room_data(reader.card(program), missing=True)
        if raw is None:
            return {"parts": None, "source": "none", "error": None}
        owed = room_items(reader.owed(program=program, state="open", actor="dan", limit=2**63 - 1))
        reports = room_items(reader.reports(program=program, include_briefs=True, limit=2**63 - 1))
        return {"parts": typed_card(raw, owed=owed, reports=reports), "source": "room",
                "error": None, "id": raw.get("card_ap")}
    except CardsNotMigrated:
        raise
    except Exception as error:  # noqa: BLE001 — unread truth is unknown, never a mirror read
        return {"parts": None, "source": "unknown", "error": crop(error, 160)}
    finally:
        if reader is not None:
            reader.store.close()


def _tenure_row(item: dict) -> dict:
    """One tenure in the shape the registry-shaped readers consume: Room's projection plus report, execution and
    the legacy opencode_session_id an older reader matches an OpenCode base session by."""
    row = dict(item)
    row["report"] = item.get("report_ap")
    session = item.get("session")
    row["execution"] = {"backend": item.get("backend"), "id": session,
                        "model": item.get("model"), "variant": item.get("variant")}
    row["opencode_session_id"] = session if str(session or "").lower().startswith("ses_") else None
    return row


def _room_tenures(program: str) -> list[dict]:
    """Every tenure of one program, newest first, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        return [_tenure_row(item) for item in all_tenures(room, program, index_only=True)]
    finally:
        room.store.close()


# @beacon[
#   id=oc-engage@read_program,
#   slice_labels=opc-engage,opc-addressing,
#   kind=ast,
#   comment=Read one program's engagement look: fetches Workflowy root note (parse_root for program_interface and quick_state), checks sealed_now and read_card, queries Room.program/Room.policy (swallowing Room errors back to the parsed note), and drains _room_tenures fail-closed.,
# ]
async def read_program(wf, handle: str) -> dict:
    """One program's Workflowy facts → a look: handle, ap, uuid, title, kind, archived, note facts, seal, card; or
    {"handle", "error"} when the handle is not a readable program root."""
    from oc_seal_status import parse_root, read_root, sealed_now
    from program_cards import program_title
    root = await read_root(wf, handle)
    if root.get("error"):
        return {"handle": handle, "error": f"could not be read ({root['error']}: {crop(root.get('detail'), 200)})"}
    parsed = parse_root(root["note"])
    name = root.get("name") or ""
    found = _AP.search(name)
    ap = f"[ap:{found.group(1).upper()}]" if found else None
    if not parsed["program"]:
        return {"handle": handle, "error": f"is not a program root (no program_interface): {crop(name, 120)}"}
    core = ap[4:-1] if ap else None
    try:
        seal = await sealed_now(core, root["note"], wf.read_note) if core else ("unknown", "the root has no AP-ID")
    except Exception as error:  # noqa: BLE001
        seal = ("unknown", crop(error, 160))
    prog_ans = pol_ans = {}
    try:
        from engine.room import Room

        def read_room():
            room = Room.open()
            try:
                return room.program(ap or handle), room.policy(ap or handle)
            finally:
                room.store.close()
        prog_ans, pol_ans = await asyncio.to_thread(read_room)
    except Exception:  # noqa: BLE001 — a look degrades to the parsed note, never a second policy reader
        prog_ans = pol_ans = {}
    pdata = (pol_ans.get("data") or {}) if isinstance(pol_ans, dict) else {}
    prog_data = (prog_ans.get("data") or {}) if isinstance(prog_ans, dict) else {}
    kind = pdata.get("kind") or prog_data.get("kind") or parsed["kind"]
    policy = pdata.get("policy") if isinstance(pdata.get("policy"), dict) else {}
    rows, rows_error = [], None
    try:   # every tenure of the program, from Room: never fall back to the root's mirror YAML
        rows = _room_tenures(ap or handle)
    except Exception as error:  # noqa: BLE001 — fail closed: empty untrusted rows + explicit error
        rows = []
        rows_error = f"its tenure rows could not be read ({crop(error, 120)}); tenure authority unreadable"
    return {"handle": handle, "error": None, "ap": ap or handle, "uuid": root.get("id"),
            "title": program_title(name) or crop(name, 160), "kind": kind,
            "archived": bool(root.get("archived")), "rows": rows, "rows_error": rows_error,
            "quick_state": parsed["quick_state"] or {},
            "job": policy.get("job") if kind == "quick" else None,
            "seal": {"state": seal[0], "why": seal[1]},
            "card": await read_card(wf, root.get("id") or handle, core)}


async def read_programs(handles: list[str]) -> list[dict]:
    from oc_common import WorkflowyHTTP
    async with WorkflowyHTTP() as wf:
        looks = []
        for handle in handles:
            try:
                looks.append(await read_program(wf, handle))
            except Exception as error:  # noqa: BLE001 — one unreadable program never sinks the rest
                looks.append({"handle": handle, "error": f"could not be read ({crop(error, 200)})"})
        return looks


def inventory(aps: list[str]):
    """The NOW inventory for these programs (oc_view_now.window_inventory, nothing older than now but their own
    sessions of any age and what is busy) → (window, None), or (None, why)."""
    try:
        from oc_view_now import window_inventory
        return window_inventory(time.time() * 1000, programs=aps), None
    except Exception as error:  # noqa: BLE001
        return None, f"the session inventory could not be read ({crop(error, 160)})"


class Rooms:
    """Each session's room by oc_ask.context_reading from Room's one stored context projection; no host RPC."""

    # @beacon[
    #   id=oc-engage@Rooms.reading,
    #   slice_labels=opc-engage,opc-addressing,
    #   kind=ast,
    #   comment=Reads one session's context room for oc.sh engage from indexed (non-fresh) Room.session stored context projection through oc_ask.context_reading for Claude and Antigravity, or oc_recent_messages for OpenCode; catches exceptions into (None, error), zero host RPC and strictly room metadata, never liveness.,
    # ]
    def reading(self, session: dict) -> tuple[dict | None, str]:
        """(reading or None, why it is unknown) from Room's single stored context projection; OpenCode keeps its message measure."""
        from engine.meta.rules import backend_of
        sid = session["id"]
        backend = backend_of(sid)
        try:
            if backend in ("claude", "antigravity"):
                from engine.room import Room
                room = Room.open()
                try:
                    ans = room.session(sid)
                finally:
                    room.store.close()
                data = (ans.get("data") or {}) if isinstance(ans, dict) else {}
                ctx = data.get("context") if isinstance(data.get("context"), dict) else None
                sess = {**session, **({"role": data["role"]} if data.get("role") else {})}
                reading = context_reading(report=ctx, session=sess) if ctx is not None else None
                why = ((ctx.get("reason") if isinstance(ctx, dict) else None)
                       or ((ans.get("error") or {}).get("message")
                           if isinstance(ans, dict) and not ans.get("ok") else None)
                       or "no measured model call yet")
                return reading, "" if reading else crop(why, 100)
            from oc_client import oc_recent_messages
            reading = context_reading(messages=list(reversed(oc_recent_messages(sid, n=RECENT))),
                                      model=session.get("model") if isinstance(session.get("model"), dict) else {},
                                      session=session)
            return reading, "" if reading else "no measured model call yet"
        except Exception as error:  # noqa: BLE001
            return None, crop(error, 100)

    def prompt_drift(self, sid: str) -> list[str] | None:
        """Room's neutral prompt-drift notice for one session as a list, or None; never the raw labels map."""
        from engine.room import Room
        try:
            room = Room.open()
            try:
                ans = room.session(sid)
            finally:
                room.store.close()
        except Exception:  # noqa: BLE001 — no notice is not an error
            return None
        data = (ans.get("data") or {}) if isinstance(ans, dict) else {}
        drift = data.get("prompt_drift")
        if isinstance(drift, str):
            drift = [part.strip() for part in drift.split(",")]
        if isinstance(drift, (list, tuple)):
            items = [str(part).strip() for part in drift if str(part).strip()]
            return items or None
        return None


def room_of(reading: dict | None, why: str = "") -> dict:
    """{"used", "land_by", "past", "text"} from a context_reading (fractions), or the unknown room and why."""
    if not reading:
        return {"used": None, "land_by": None, "past": False, "text": f"room unknown ({why or 'no reading'})"}
    used, land_by = reading["used"] / reading["window"], reading["land_by"]
    past = used >= land_by
    return {"used": round(used, 3), "land_by": land_by, "past": past,
            "text": f"{used:.0%} of its window, " + ("past its " if past else "") + f"land-by {land_by:.0%}"}


# ----------------------------------------------------------------------------- the sessions

def _worker_status(window, session: dict) -> tuple[str, str]:
    """Project the NOW phase without making ended or gone workers askable."""
    from engine.meta.rules import backend_of
    from oc_view_now import session_status
    sid = session["id"]
    backend = backend_of(sid)
    observed = getattr(window, "room", None) or {}
    reader = observed.get("room")
    canonical = (reader.session(sid, index_only=True).get("data") or {}) if reader is not None else session
    if session.get("archived") or session.get("forgotten"):
        return "gone", "forgotten or archived"
    if canonical.get("state") == "ended" or canonical.get("lifecycle_state") == "ended":
        return "gone", canonical.get("end_reason") or "its session has ended"
    if reader is not None and canonical.get("phase", "unknown") == "unknown":
        return "unknown", "its current Room observation is unknown"
    if window is None:
        return "unknown", "the session inventory could not be read"
    token = session_status(window, sid)
    if token == "gone":
        return "gone", session.get("end_reason") or "its session is gone"
    if token is None:
        label = "Antigravity host" if backend == "antigravity" else "OpenCode server"
        return "unknown", f"the {label} did not answer in full"
    if token in ("busy", "retry", "starting", "recovering"):
        return "mid-turn", f"mid-turn ({token})"
    if token == "bg-wait":
        return "background", "its turn is closed; a background wait runs"
    if token == "attention":
        return "attention", "needs attention"
    if token == "unknown":
        return "unknown", "its state is not known"
    if canonical.get("state") == "closed":
        return "idle", "its process has ended: a message resumes the same conversation"
    return "idle", "idle"


def _conductor_phase(meta_state: str | None) -> tuple[str, str]:
    """Project Meta's single ProgramView Conductor state into engage's display status without overriding LIVE."""
    state = str(meta_state or "UNKNOWN")
    if state == "busy":
        return "mid-turn", "mid-turn"
    if state == "waiting":
        return "background", "its turn is closed; a background wait runs"
    if state == "idle":
        return "idle", "idle"
    if state == "attention":
        return "attention", "needs attention"
    return "live", "live (turn phase unknown)"


def is_conductor(session: dict, numbers: dict) -> bool:
    from engine.meta.rules import is_conductor_session
    return is_conductor_session(session, numbers)


# @beacon[
#   id=oc-engage@conductor_card,
#   slice_labels=opc-engage,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Project an engage Conductor from the collected Room holder across all three backends, retaining legacy ProgramView inputs. Preserve attention as needs attention, unknown as undecided and closed as current and resumable; context capacity is metadata only.,
# ]
def conductor_card(view, look: dict, window, sessions: list[dict], rooms: Rooms, view_error: str | None = None) -> dict:
    """Project a collected Room holder or legacy ProgramView without erasing attention; NOW and context never override it."""
    from engine.meta.rules import ConductorStatus, acting_conductor, backend_of
    from oc_common import row_session_id
    if view is None:
        return {"status": "unknown", "live": None, "number": None, "session": None,
                "why": f"Meta could not answer ({view_error or 'not read'})"}
    if isinstance(view, dict):
        from engine.meta.rules import ConductorReading
        h = (view.get("data") or {}).get("holder") or {}
        why = (view.get("error") or {}).get("message") or h.get("why") or ""
        status = h.get("status")
        if (view.get("error") or {}).get("code") == "unknown_coverage":
            status = "unknown"
        elif (view.get("error") or {}).get("code") == "not_found":
            status = "not_live"
        if status == "live" and (not h.get("session") or h.get("state") not in ("starting", "open", "closed")):
            status = "unknown"
        current = ({**h, "state": {"running": "busy", "starting": "busy", "recovering": "busy",
                                  "waiting": "waiting", "done": "idle"}.get(h.get("phase"), h.get("phase"))}
                   if status == "live" and h.get("session") else None)
        status = status if status in {s.value for s in ConductorStatus} else "unknown"
        reading = ConductorReading(current, why, ConductorStatus(status))
        sid = h.get("session") or next((row_session_id(r) for r in look.get("rows") or ()
                                        if r.get("number") == h.get("number")), None)
        seat = {**h, "session": sid} if sid else None
        tenures = ()
    else:
        reading = acting_conductor(view)
        current, why = reading
        tenures = view.tenures
        seat = current or max((t for t in tenures if t.get("session")), key=lambda t: int(t.get("number") or 0),
                              default=None)
    if seat is None:
        if reading.status == ConductorStatus.UNKNOWN:
            return {"status": "unknown", "live": None, "number": None, "session": None, "why": why}
        if reading.status in (ConductorStatus.NOT_LIVE, ConductorStatus.SEALED):
            return {"status": "gone", "live": False, "number": None, "session": None, "why": why}
        return {"status": "none", "live": False, "number": None, "session": None,
                "why": why + (f" ({look['rows_error']})" if look.get("rows_error") else "")}
    sid, number = seat["session"], int(seat.get("number") or 0)
    backend = backend_of(sid)
    row = next((r for r in look.get("rows") or [] if row_session_id(r) == sid), {})
    execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
    session = next((s for s in sessions if s["id"] == sid), None)
    if reading.status == ConductorStatus.LIVE and current is not None:
        is_live = True
        status, said = _conductor_phase(current.get("state"))
    elif reading.status == ConductorStatus.UNKNOWN:
        is_live = None
        status, said = "unknown", why
    elif reading.status == ConductorStatus.NO_ROW:
        is_live = False
        status, said = "none", why
    else:   # NOT_LIVE or SEALED: Meta's single answer decides
        is_live = False
        status, said = "gone", why or f"no longer on the {backend} backend"
        state = next((t.get("state") for t in tenures if t.get("session") == sid), None)
        if str(state or "").strip() not in ("", "stopped"):
            said += f" (its row still says {state})"
    room = room_of(*rooms.reading(session or {"id": sid, "backend": backend})) if is_live else None
    out = {"session": sid, "backend": backend, "number": number, "status": status, "live": is_live, "why": said,
           "row_state": seat.get("state"), "model": execution.get("model") or row.get("model"),
           "variant": execution.get("variant") or row.get("variant"), "room": room}
    drift = rooms.prompt_drift(sid)
    if drift:
        out["prompt_drift"] = drift
    return out


# @beacon[
#   id=oc-engage@workers_of,
#   slice_labels=opc-engage,opc-addressing,
#   kind=ast,
#   comment=Project a program's non-Conductor sessions across all three backends from the NOW window newest-first, reading context room via Rooms.reading and prompt_drift for live rows to decide askability and land-by-line refusals.,
# ]
def workers_of(look: dict, window, sessions: list[dict], rooms: Rooms, *, limit: int | None = WORKERS_SHOWN) -> tuple[list[dict], int]:
    """The program's other sessions across all three backends still on the host or the server, newest first:
    (the first `limit` — or all when None — and the count of the rest). Each: session, socket, role, askable
    (True | False | None) and why, room."""
    from oc_common import row_binding
    numbers = {row_binding(r)[1]: r.get("number") for r in look.get("rows") or [] if row_binding(r)}
    others = [s for s in sessions if not is_conductor(s, numbers)]
    others.sort(key=lambda s: -int(((s.get("time") or {}).get("updated")) or 0))
    selected = others if limit is None else others[:limit]
    out = []
    for session in selected:
        md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
        status, why = _worker_status(window, session)
        room = room_of(*rooms.reading(session)) if status in LIVE else None
        if status in ("idle", "background") and room and room["past"]:
            askable, why = False, f"past its land-by line ({room['land_by']:.0%}): --force-context asks it anyway"
        elif status in ("idle", "background"):
            askable = True
        elif status == "unknown":
            askable = None
        else:
            askable = False
            if status == "mid-turn":
                why = f"{why}: --when-idle 300 waits up to 5 minutes for its turn to close"
        entry = {"session": session["id"], "socket": md.get("socket"),
                 "role": "helper" if md.get("kind") == "helper" else None,
                 "status": status, "askable": askable, "why": why, "room": room}
        drift = rooms.prompt_drift(session["id"])
        if drift:
            entry["prompt_drift"] = drift
        out.append(entry)
    return out, max(0, len(others) - len(selected))


# ----------------------------------------------------------------------------- the judgment: state and moves

# @beacon[
#   id=oc-engage@owed_question,
#   slice_labels=opc-cards-reports,opc-engage,
#   kind=ast,
#   comment=Return the first open formal Room decision ahead of open typed Owed items containing Dan; labels and prose never supply ownership or question extraction.,
# ]
def owed_question(card: dict | None, *, decisions: list[dict] | None = None) -> str | None:
    """The first formal decision, otherwise the text of a Dan-owned open typed item."""
    if decisions:
        first = decisions[0]
        summary = first.get("summary") or first.get("body_summary")
        detail = f" · {crop(str(summary), 160)}" if summary else ""
        return f"{first.get('id')} · decider {first.get('decider')}{detail}"
    for item in ((card or {}).get("owed") or {}).get("items") or []:
        if isinstance(item, dict) and item.get("state") == "open" and "dan" in (item.get("owners") or ()):
            return item.get("text") or None
    return None


# @beacon[
#   id=oc-engage@state_of,
#   slice_labels=opc-engage,opc-cards-reports,
#   kind=ast,
#   comment=Keep existing archived sealed quick-state and Conductor status precedence while presenting waiting questions only from formal decisions or Dan-owned open typed Owed; an absent item never authorizes a root-prose question fallback.,
# ]
def state_of(look: dict, conductor: dict, *, decisions: list[dict] | None = None,
              decisions_error: str | None = None) -> dict:
    """Existing state words with formal or typed Owed questions, never a root-prose fallback."""
    seal, card = look["seal"], (look.get("card") or {}).get("parts") or {}
    if look["archived"]:
        return {"word": "archived", "text": "archived" + (" · sealed" if seal["state"] == "sealed" else "")}
    if seal["state"] == "sealed":
        return {"word": "sealed", "text": "sealed"}
    if decisions_error:
        # An unread docket is not an empty one: say so, never fall back to prose that may be stale.
        return {"word": "unknown", "question": None, "decisions_error": decisions_error,
                "text": f"unknown (the formal docket could not be read: {decisions_error})"}
    if (look.get("card") or {}).get("error"):
        return {"word": "unknown", "text": f'unknown (the typed card could not be read: {look["card"]["error"]})'}
    busy = conductor["status"] in ("mid-turn", "background")
    is_live = conductor.get("live") if isinstance(conductor.get("live"), bool) else (conductor["status"] in LIVE)
    stopped = "" if is_live else " · no live Conductor"
    tail = f" · seal unknown ({seal['why']})" if seal["state"] == "unknown" else ""
    result = (card.get("result") or {}).get("state")
    quick = look.get("quick_state") or {}
    word = None
    if look["kind"] == "quick" and quick.get("state"):
        word = {"halted": "waiting", "done": "done", "running": "running", "seeded": "running"}.get(quick["state"])
        question = owed_question(card, decisions=decisions)
    else:
        word = {"halted": "waiting", "done": "done"}.get(result, "running")
        question = owed_question(card, decisions=decisions)
    if word == "done" and busy:
        word = "running"
    if word == "waiting":
        who = decisions[0].get("decider") if decisions else "Dan"
        return {"word": "waiting", "text": f"waiting on {who}: {question or 'its question is on its card'}" + tail,
                "question": question}
    if word in ("done", "running"):
        return {"word": word, "text": word + (stopped if word == "running" else "") + tail}
    return {"word": "unknown", "text": f"unknown (quick_state says {quick.get('state')!r})" + tail}


# @beacon[
#   id=oc-engage@moves_of,
#   slice_labels=opc-engage,
#   kind=ast,
#   comment=Evaluate the nine engagement moves (read, ask, boom, tell, follow-up, offer, resume, reopen, new) from archived, seal, Conductor liveness, context room and worker askability, returning each open move's exact oc.sh command or closed reason.,
# ]
def moves_of(card: dict) -> list[dict]:
    """The nine moves in MOVES order, teaching literal file/stdin forms for prose."""
    P = f'"{card["handle"]}"'
    archived, seal = card["root"] == "archived", card["sealed"]
    c = card["conductor"]
    status, number = c["status"], c.get("number")
    who = f"Conductor -{number:03d}" if number else "its Conductor"
    live = c.get("live") if isinstance(c.get("live"), bool) else (status in LIVE)
    room = c.get("room") or {}
    roomy = not room.get("past")
    target = P if live and not archived else (c.get("session") or P)
    not_live = {"gone": f"{who} is gone: {c.get('why')}", "none": f"no Conductor ({c.get('why')})",
                "unknown": f"UNKNOWN whether {who} is live ({c.get('why')})"}.get(status, "")
    full_room = (f"{who} is past its land-by line ({room.get('land_by') or 0:.0%}): the boom, or `--force-context` asks "
                 "it anyway")
    askable = [w for w in card["workers"] if w["askable"]]
    seal_closed = ("its root is archived: it cannot run again (new)" if archived else
                   "sealed: Dan's words reopen it first (reopen)" if seal["state"] == "sealed" else
                   f"its seal is UNKNOWN ({seal['why']}): look again" if seal["state"] == "unknown" else None)
    halted = "; it waits behind its question unless his words answer it" if card["state"]["word"] == "waiting" else ""
    model = c.get("model") or "‹provider/model›"
    variant = c.get("variant") or "‹level›"
    resume = (f'{OC_SH} launch {P} --resume --authority-file A --model {model} '
              f"--variant {variant}")
    out = []

    def opened(move, command, note="", first=""):
        out.append({"move": move, "open": True, "command": command, **({"first": first} if first else {}),
                    **({"note": note} if note else {})})

    def closed(move, why):
        out.append({"move": move, "open": False, "why": why})

    opened("read", f"{OC_SH} view {P} -v --no-modal --wait 540",
           f"the standing account (what needs Dan opens it); a stored answer: `{OC_SH} view --answer ‹run id›`")
    worker_note = "; a worker, for its own piece: the same with its id (workers:)" if askable else ""
    if live and roomy:
        opened("ask", f"{OC_SH} ask {target} --max 540 --when-idle 300",
               "the question on stdin with a quoted heredoc" + ("; mid-turn: --when-idle waits up to 5 minutes for its turn to close"
                                          if status == "mid-turn" else
                                          "; turn phase unknown: --when-idle waits up to 5 minutes if mid-turn"
                                          if status == "live" else "") + worker_note)
    elif askable:
        opened("ask", f"{OC_SH} ask ‹a worker's id from workers:› --max 540 --when-idle 300",
               f"the question on stdin; {full_room if live else not_live}")
    else:
        closed("ask", (full_room if live else not_live + ": the boom reads its history"))
    opened("boom", f'{OC_SH} view {P} -v --no-modal --hint-file - --wait 3000 --keep-under "[ap:‹socket›]"'
           + (" --no-chinese" if card["company_facing"] else ""),
               "the question on stdin with a quoted heredoc; about 15 minutes, in the background" + (
               "; company-facing: --no-chinese stays" if card["company_facing"] else ""))
    if archived:
        closed("tell", "its root is archived: nothing can be written to it")
    elif seal["state"] == "sealed":
        closed("tell", "sealed: nothing to tell unless Dan reopens it (reopen)")
    elif seal["state"] == "unknown":
        closed("tell", seal_closed)
    elif live:
        opened("tell", f"{OC_SH} steer {P} --rules --record --file -",
               "Dan's ruling in his own words on stdin (a halt answered by its handle); --asks in place of --rules "
               "for anything without his authority")
    else:
        closed("tell", f"{not_live}: write it where the next Conductor starts (a `Ruling` child of the job, or a "
                       "Brief for a full program), and resume only if work waits on it")
    job = card.get("job") or "‹the job›"
    child = (f"the `↪ Follow-up · ‹what›` child of the job {job} (ap_id auto; Dan's words verbatim, the session and "
             "time, one line saying Dan named this program)")
    if seal_closed:
        closed("follow-up", seal_closed)
    elif status == "unknown":
        closed("follow-up", f"{not_live}: look again")
    elif card["kind"] == "quick":
        if live:
            opened("follow-up", f"{OC_SH} steer {P} --rules --file -",
                   f"on stdin: follow-up [ap:‹F›]: ‹his words›{halted}", first=child)
        else:
            opened("follow-up", resume, f"{not_live}: the resume carries it, his words in file A{halted}",
                   first=child)
    elif live:
        opened("follow-up", f"{OC_SH} steer {P} --rules --record --file -", f"his request in his words on stdin{halted}")
    else:
        opened("follow-up", resume, f"{not_live}{halted}", first="a Brief carrying his request")
    if seal_closed:
        closed("offer", seal_closed)
    elif not live:
        closed("offer", f"{not_live}: no offer; a new quick program naming it (new), another program, or back to "
                        "the Manager")
    elif not roomy:
        closed("offer", full_room)
    else:
        opened("offer", f"{OC_SH} ask {P} --max 540 --when-idle 300",
               "on stdin: `Offer from fork ‹your id› (Manager-Session-‹NNN›): Dan did not name your program; I chose "
               "it for his request below. Reply TAKE and I record it as your follow-up, or DECLINE: ‹your reason›.`, "
               f"then Dan's words verbatim. On TAKE: the `↪ Follow-up` child with `Chosen by fork ‹your id›; taken by "
               f"{who} (Q&A [ap:…])`, then the follow-up's steer")
    if seal_closed:
        closed("resume", seal_closed)
    elif live:
        closed("resume", f"{who} is live ({status}): tell it or follow up instead")
    elif status == "unknown":
        closed("resume", f"{not_live}: `oc.sh launch` refuses until that is known")
    else:
        opened("resume", resume, "work Dan asked for, his words in file A; never just to get an answer"
               + (f" (the model and level of row -{number:03d})" if c.get("model") and number else ""))
    if seal["state"] == "sealed" and not archived:
        opened("reopen", f'{OC_SH} seal {P} --reopen --via manager --authority-file A',
               "A holds Dan's words and where he said them; then the follow-up and a resume")
    elif seal["state"] == "sealed":
        closed("reopen", "its root is archived: a sealed program reopens only while its root is live (new)")
    elif seal["state"] == "unknown":
        closed("reopen", seal_closed)
    else:
        closed("reopen", "not sealed")
    opened("new", f'{OC_SH} quick --parent "‹your session Dock›" --title-file T --job ‹job file› '
                  f'--route ‹fresh|fork|scouted› --row ‹CODE› --authority-file A --purpose-file P',
           f"after your launch reads; T holds the title, A Dan's words, P the purpose; the job names "
           f"{card['handle']} under *Materials* as reading")
    return out


def _linked_card_summary(reader, decision: dict) -> str | None:
    """The linked Desk card's question (else its title) for one decision, read-only; None when there is none.

    WO-10: the leading decision's summary is what makes a halt readable as a question rather than a bare D-N. It is
    read from the same Room; any failure leaves the decision unenriched and never turns a good docket into unknown.
    """
    read = getattr(reader, "decision", None)
    if read is None or not isinstance(decision.get("id"), str):
        return None
    try:
        answer = read(decision["id"]) or {}
    except Exception:  # noqa: BLE001 — a summary never fails a docket that answered
        return None
    data = answer.get("data") or {}
    cards = [card for card in data.get("rulings") or [] if isinstance(card, dict)]
    cards.sort(key=lambda card: (card.get("state") != "active",
                                 card.get("outcome") not in ("to-dan", "to-manager")))
    for card in cards:
        text = card.get("question") or card.get("title")
        if isinstance(text, str) and text.strip():
            return crop(text, 160)
    return None


def _open_decisions(look: dict, window) -> tuple[list[dict] | None, str | None]:
    """The program's open formal decisions (W3-A §6.3), read-only: ``(decisions, error)``.

    A NOW window that already carries one opened reader (``window.room["room"]``) is used as is and never closed;
    otherwise one strict reader is opened for this look and closed here. Any failure to open that reader — a
    missing, corrupt or unreadable engine store — is said as ``unknown_coverage`` and never taken as an empty
    docket or as licence to repeat stale prose; only an injected fake reader without docket questions is silent,
    and an envelope error is said too.
    """
    reader = ((getattr(window, "room", None) or {}).get("room") if window is not None else None)
    opened = None
    try:
        if reader is None:
            from engine.room import Room
            from engine.store import StoreError
            try:
                opened = reader = Room.open()
            except (StoreError, OSError, sqlite3.Error) as error:
                return None, f"unknown_coverage: {crop(str(error), 160)}"
        if not hasattr(reader, "decisions"):
            return None, None
        answer = reader.decisions(program=look.get("ap"), open_only=True)
    except Exception as error:  # noqa: BLE001 — an unread docket is said as unknown, never taken as empty
        return None, f"unknown_coverage: {crop(str(error), 160)}"
    finally:
        if opened is not None:
            try:
                opened.store.close()
            except Exception:  # noqa: BLE001 — a failed close never changes an answer already read
                pass
    error = (answer or {}).get("error") or {}
    if error:
        return None, f"{error.get('code') or 'unknown_coverage'}: {error.get('message') or 'docket unread'}"
    items = list(answer.get("items") or [])
    if items:
        summary = _linked_card_summary(reader, items[0])
        if summary:
            items[0]["summary"] = summary
    return items, None


# @beacon[
#   id=oc-engage@build_card,
#   slice_labels=opc-engage,opc-addressing,opc-room-api,opc-cards-reports,
#   kind=ast,
#   comment=Build engagement from the typed Room Card and Dan-owned Owed look plus paged program evidence NOW metadata and formal decisions; decisions keep precedence and existing state moves and worker context rules stay unchanged, with no Card mirror fallback.,
# ]
def build_card(look: dict, window, *, rooms: Rooms | None = None, window_error: str | None = None,
               questions=None, view=None, view_error: str | None = None, all_workers: bool = False) -> dict:
    """The typed Card look from read_program → the --json object; `questions(uuid)` → slim records; `view` is
    a paged Room envelope or legacy ProgramView (None, with `view_error`, when unavailable)."""
    from oc_view_research import company_facing
    rooms = rooms or Rooms()
    # Every session across Claude, Antigravity/Neon, and OpenCode in the NOW inventory; the program's are Meta's members
    every = {s.get("id"): s for s in [*(getattr(window, "claude", None) or []),
                                      *(getattr(window, "agy", None) or []),
                                      *(getattr(window, "sessions", None) or [])]
             if isinstance(s, dict) and s.get("id")}
    members = ({s["id"] for s in view.get("items") or ()} if isinstance(view, dict) else
               set(view.members) if view is not None else set())
    sessions = [s for sid, s in every.items() if sid in members]
    conductor = conductor_card(view, look, window, list(every.values()), rooms, view_error)
    if window is None and window_error and conductor.get("status") == "unknown" and not conductor.get("why"):
        conductor["why"] = window_error
    unknown = window_error if window is None else (None if view is not None else
                                                   f"Meta could not answer ({view_error or 'not read'})")
    workers, more = (workers_of(look, window, sessions, rooms, limit=None if all_workers else WORKERS_SHOWN)
                     if window is not None and view is not None else ([], 0))
    decisions, decisions_error = _open_decisions(look, window)
    card = {"handle": look["ap"], "uuid": look.get("uuid"), "title": look["title"], "kind": look["kind"],
            "root": "archived" if look["archived"] else "live", "sealed": look["seal"], "conductor": conductor,
            "workers": workers, "workers_more": more, "workers_unknown": unknown,
            "card": look.get("card") or {"parts": None, "source": "unknown", "error": "not read"},
            "job": look.get("job"), "company_facing": company_facing(look["ap"], look.get("uuid"))}
    card["state"] = state_of(look, conductor, decisions=decisions, decisions_error=decisions_error)
    try:
        from oc_view_cache import Cache, asked_row
        records = (questions or (lambda uuid: Cache(uuid).questions(limit=ASKED_SHOWN)))(look.get("uuid")) \
            if look.get("uuid") else []
        card["asked"] = [{"runId": r.get("runId"), "row": asked_row(r)} for r in records[:ASKED_SHOWN]]
        card["asked_error"] = None
    except Exception as error:  # noqa: BLE001
        card["asked"], card["asked_error"] = [], crop(error, 160)
    card["moves"] = moves_of(card)
    return card


# ----------------------------------------------------------------------------- the text

def part_line(name: str, part: dict | None) -> str:
    if not part:
        return f"  {name}: none yet"
    from program_cards import EASTERN
    from datetime import datetime
    stamp = datetime.fromtimestamp(part["at"], EASTERN).strftime("%Y-%m-%d %H:%M") if part.get("at") else "?"
    head = f"  {name} · {stamp} · {part.get('by') or '?'}" + (f" · {part['state']}" if part.get("state") else "")
    if name == "Owed":
        from program_cards import owed_line
        items = part.get("items") or []
        return f"{head}: " + ("none" if not items else " | ".join(crop(owed_line(i), 300) for i in items))
    return f"{head}: {crop(part.get('text'), 1400)}"


def _compact_room(room: dict | None, *, keep_unknown_why: bool = False) -> str | None:
    if not room:
        return None
    if room.get("used") is None:
        return room.get("text") if keep_unknown_why else "room ?"
    return f"{room['used']:.0%}/{room['land_by']:.0%}" + (" over" if room.get("past") else "")


def _compact_worker_state(w: dict) -> str:
    if w.get("askable") is True:
        return "askable (bg)" if w.get("status") == "background" else "askable"
    if w.get("status") == "mid-turn":
        return "mid-turn"
    if (w.get("room") or {}).get("past"):
        return "over (--force-context)"
    if w.get("askable") is None:
        return "unknown"
    return str(w.get("status") or "not askable")


def _compact_move_note(card: dict, m: dict) -> str:
    move = m["move"]
    c = card["conductor"]
    if move == "read":
        return "standing account; stored: `oc.sh view --answer ‹run id›`"
    if move == "ask":
        if c.get("live") and not (c.get("room") or {}).get("past"):
            bits = ["stdin"]
            if c.get("status") == "mid-turn":
                bits.append("mid-turn: --when-idle waits")
            elif c.get("status") == "live":
                bits.append("turn phase unknown")
            if any(w.get("askable") for w in card.get("workers") or []):
                bits.append("or worker id")
            return "; ".join(bits)
        return "stdin; worker only (Conductor over land-by)" if c.get("live") else "stdin; worker only (no live Conductor)"
    if move == "boom":
        return "stdin, bg ~15m" + ("; company-facing" if card.get("company_facing") else "")
    if move == "tell":
        return "stdin (--rules Dan's words; --asks otherwise)"
    if move == "follow-up":
        halted = "; behind halt" if (card.get("state") or {}).get("word") == "waiting" else ""
        if c.get("live"):
            return ("stdin: follow-up [ap:‹F›]: ‹words›" if card.get("kind") == "quick" else "stdin") + halted
        return "Dan's words in file A" + halted
    if move == "offer":
        return "stdin Offer → TAKE/DECLINE ([ap:FWSV8B] §5)"
    if move == "resume":
        return "Dan's words in file A (work only, not just an answer)"
    if move == "reopen":
        return "Dan's words in A, then follow-up and resume"
    if move == "new":
        return f"T=title, A=Dan's words, P=purpose; cite {card['handle']} in Materials"
    return m.get("note") or ""


def _compact_move_first(card: dict, m: dict) -> str:
    if not m.get("first"):
        return ""
    if card.get("kind") == "quick":
        job = card.get("job") or "‹the job›"
        return f"`↪ Follow-up · ‹what›` under {job}"
    return str(m["first"])


def _card_part_lines(parts: dict) -> list[str]:
    from datetime import datetime
    from program_cards import EASTERN, owed_line
    out = []
    purpose = parts.get("purpose")
    if purpose and str(purpose.get("text") or "").strip():
        out.append(f"  Purpose: {crop(purpose.get('text'), 180)}")
    result = parts.get("result")
    if result and str(result.get("text") or "").strip():
        stamp = datetime.fromtimestamp(result["at"], EASTERN).strftime("%m-%d") if result.get("at") else None
        meta = " · ".join(x for x in (result.get("state"), stamp) if x)
        out.append("  Result" + (f" ({meta})" if meta else "") + f": {crop(result.get('text'), 220)}")
    owed = parts.get("owed")
    lines = [owed_line(i).strip() for i in (owed.get("items") or [])] if owed else []
    items = [line for line in lines if line and line.lower() != "none"]
    if items:
        out.append("  Owed: " + " | ".join(crop(i, 200) for i in items[:3])
                   + (f" (+{len(items) - 3})" if len(items) > 3 else ""))
    return out or ["  (empty)"]


def card_lines(card: dict, *, show_all: bool = False, show_launcher: bool = True) -> list[str]:
    """Concise text projection of a build_card object (card['moves'] and --json stay untouched)."""
    from oc_common import cap_line, cap_list
    c = card["conductor"]
    lines = [f"{card['handle']} · {crop(card['title'], 160)} · {card['kind']}", f"state: {card['state']['text']}"]
    if c.get("session") is None:   # none, or unknown with no session to name (Meta could not answer)
        lines.append(f"conductor: {c['status']} · {c['why']}")
    else:
        room_s = _compact_room(c.get("room"), keep_unknown_why=True)
        tail = room_s if room_s is not None else c["why"]
        extra = (f" ({crop(c['why'], 120)})"
                 if c.get("room") and c["status"] not in ("idle", "mid-turn", "background")
                 and c.get("why") and c["why"] != c["status"] else "")
        lines.append(f"conductor: {c['session']} · -{c['number']:03d} · {c['status']} · {tail}{extra}")
    if c.get("prompt_drift"):
        lines.append("  ⚠️  DOCTRINE DRIFT at launch (skipped prompt overrides or worker-only marker faults): "
                     + ", ".join(c["prompt_drift"]))
    if card["workers_unknown"]:
        lines.append(f"workers: unknown ({card['workers_unknown']})")
    elif not card["workers"]:
        lines.append("workers: none")
    else:
        shown_w, _ = cap_list(card["workers"], None if show_all else TEXT_WORKERS_SHOWN)
        more_w = card["workers_more"] + (len(card["workers"]) - len(shown_w))
        lines.append("workers:")
        for w in shown_w:
            parts = [w["session"], (w["socket"] or "—") + (f" ({w['role']})" if w.get("role") else ""),
                     _compact_worker_state(w)]
            room_s = _compact_room(w.get("room"), keep_unknown_why=False)
            if room_s:
                parts.append(room_s)
            lines.append("  - " + " · ".join(parts))
        if more_w:
            lines.append("  " + cap_line(more_w, flag="--all", noun="workers"))
    cd = card["card"]
    parts = cd.get("parts")
    if parts is None:
        lines.append("card: none" if cd.get("source") == "none" else f"card: unknown ({cd.get('error')})")
    else:
        lines.append("card:" + (f" (local copy: {cd['error']})" if cd.get("source") == "local copy" else ""))
        lines += _card_part_lines(parts)
    if card["asked_error"]:
        lines.append(f"asked: unknown ({card['asked_error']})")
    elif not card["asked"]:
        lines.append("asked: none")
    else:
        shown_a, cap_a = cap_list(card["asked"], None if show_all else TEXT_ASKED_SHOWN, flag="--all", noun="asked")
        lines.append("asked:")
        lines += [f"  - {row['row']}" for row in shown_a]
        if cap_a:
            lines.append("  " + cap_a)
    lines.append(f"company-facing: {'yes' if card['company_facing'] else 'no'}")
    lines.append("You can, now:")
    if show_launcher:
        lines.append(f"  oc.sh = {OC_SH}")
    for m in card["moves"]:
        if not m["open"]:
            continue
        short_cmd = m["command"].replace(OC_SH, "oc.sh")
        first = _compact_move_first(card, m)
        note = _compact_move_note(card, m)
        lines.append(f"  {m['move']} · " + (f"first {first}; then " if first else "")
                     + f"`{short_cmd}`" + (f" · {note}" if note else ""))
    return lines


# @beacon[
#   id=oc-engage@main,
#   slice_labels=opc-engage,opc-room-api,opc-cards-reports,
#   kind=ast,
#   comment=Read named programs and fully paged fresh Room holder and membership evidence before projecting existing engagement cards. Preserve concise text, JSON, per-handle failures, native context metadata and all open-move behavior without writes.,
# ]
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oc.sh engage", description="One look at each program before you engage it: "
                                 "state, Conductor, workers, card, recent asked, company-facing, and open moves "
                                 "(PROGRAM ENGAGEMENT [ap:FWSV8B] §2). Sends nothing, writes nothing. "
                                 "Exit 0 all printed · 1 unreadable handle · 2 bad use.")
    ap.add_argument("programs", nargs="+", metavar="[ap:PROG]", help="program root handles: [ap:CORE], CORE or UUID")
    ap.add_argument("--all", action="store_true", help="show every worker and fetched asked row")
    ap.add_argument("--json", action="store_true", help="one JSON object per program, in a list")
    a = ap.parse_args(argv)
    handles = list(dict.fromkeys(normal_handle(h) for h in a.programs))
    try:
        looks = asyncio.run(read_programs(handles))
    except Exception as error:  # noqa: BLE001 — no Workflowy at all: every handle says so
        looks = [{"handle": h, "error": f"could not be read (Workflowy: {crop(error, 200)})"} for h in handles]
    resolved = [look for look in looks if not look.get("error")]
    window, window_error = inventory([look["ap"] for look in resolved]) if resolved else (None, None)
    rooms = Rooms()
    out, failed = [], 0
    for look in looks:
        if look.get("error"):
            failed += 1
            out.append({"handle": look["handle"], "resolved": False, "error": look["error"]})
            continue
        view, view_error = None, None
        try:
            import oc_meta
            with oc_meta.open_room() as room:
                items, pages = oc_meta._room_pages(lambda cursor: room.program(
                    look["ap"], sessions=True, fresh=True, index_only=False, cursor=cursor))
                error = next((p["error"] for p in pages
                              if (p.get("error") or {}).get("code") == "unknown_coverage"), None)
                error = error or next((p["error"] for p in pages if p.get("error")), None)
                view = {**pages[0], "items": items, "error": error}
        except Exception as error:  # noqa: BLE001 — this program's Conductor reads unknown, with why
            view_error = crop(error, 160)
        out.append({"resolved": True, **build_card(look, window, rooms=rooms, window_error=window_error, view=view,
                                                   view_error=view_error, all_workers=bool(a.all and not a.json))})
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    else:
        blocks = []
        shown_launcher = False
        for card in out:
            if card["resolved"]:
                blocks.append("\n".join(card_lines(card, show_all=a.all, show_launcher=not shown_launcher)))
                shown_launcher = True
            else:
                blocks.append(f"{card['handle']} · unresolved · {card['error']}")
        print("\n\n".join(blocks))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
