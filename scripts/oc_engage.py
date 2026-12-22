#!/usr/bin/env python3
"""oc_engage.py — one first-class Room look at each program before a fork acts on it.

    oc.sh engage "[ap:A]" ["[ap:B]" …] [--all] [--json]

Destination 2 (U9-P1): reads every state fact strictly from Room (`Room.program`, `Room.program_kind`,
`Room.seat`, `Room.running_sessions`, `Room.card`, `Room.owed`, `Room.reports`, `Room.messages`,
`Room.active_answer_for`, `Room.resolve_boom_program`), with zero legacy state readers, zero default
decider fabrication, zero engine-prefix inference, and zero Room/Desk swallows.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_claude  # noqa: E402
from published_source import stable_entry  # noqa: E402

OC_SH = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
EASTERN = ZoneInfo("America/New_York")
WORKERS_SHOWN = 8
TEXT_WORKERS_SHOWN = 5
ASKED_SHOWN = 5
TEXT_ASKED_SHOWN = 3
MOVES = ("read", "ask", "boom", "tell", "follow-up", "offer", "resume", "reopen", "new")
_AP = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")


def crop(text: Any, width: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= width else value[: width - 1].rstrip() + "…"


def normal_handle(handle: str) -> str:
    """A bare six-character AP core gets its brackets; anything else as given."""
    value = str(handle or "").strip().strip("`'\"")
    m = _AP.fullmatch(value)
    if m:
        return f"[ap:{m.group(1).upper()}]"
    return f"[ap:{value.upper()}]" if re.fullmatch(r"[A-Za-z0-9]{6}", value) else value


def _cap_line(omitted: int, *, flag: str = "--all", noun: str = "") -> str | None:
    if omitted <= 0:
        return None
    noun_text = (noun or "").strip()
    head = f"+{omitted} more {noun_text}" if noun_text else f"+{omitted} more"
    return f"{head} · {flag}" if flag else head


def _cap_list(items, limit: int | None, *, flag: str = "--all", noun: str = ""):
    rows = list(items)
    if limit is None or len(rows) <= limit:
        return rows, None
    shown = [] if limit == 0 else rows[:limit]
    return shown, _cap_line(len(rows) - len(shown), flag=flag, noun=noun)


def _check_room(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        if isinstance(err, dict):
            code = err.get("code") or "room_error"
            msg = err.get("message") or str(err)
            raise RuntimeError(f"Room.{verb} failed ({code}): {msg}")
        raise RuntimeError(f"Room.{verb} failed: {err}")
    return answer


# @beacon[
#   id=oc-engage@_guard_context_view,
#   slice_labels=opc-engage,opc-basic,
#   kind=ast,
#   comment=Project one G7 verdict without threshold math: past means state refuse, and refusal text cites the returned refusal_line. A crossed strong-landing or handoff line is explicitly advice and never closes engagement.,
# ]
def _guard_context_view(session: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project the sole verdict and its refusal or advisory line without recomposition."""
    if not isinstance(session, Mapping):
        return {"used": None, "land_by": None, "refusal_line": None, "past": False, "state": "not_known", "text": "room not known"}
    ev = oc_claude.evaluate_context_guard(session)
    state = ev.get("state")
    fraction = ev.get("fraction")
    land_by = ev.get("land_by")
    refusal_line = ev.get("refusal_line")
    if state == "not_known" or not isinstance(fraction, (int, float)):
        return {
            "used": round(float(fraction), 3) if isinstance(fraction, (int, float)) else None,
            "land_by": land_by,
            "refusal_line": refusal_line,
            "past": False,
            "state": "not_known",
            "reason": ev.get("reason"),
            "text": "room not known",
        }
    past = state == "refuse"
    if past:
        text = f"{fraction:.0%} of its window, past its refusal line {refusal_line:.0%}"
    elif state == "warn":
        line_name = "strong-landing" if ev.get("reason") == "land_by_crossed" else "handoff"
        text = f"{fraction:.0%} of its window, at its {line_name} line {ev['crossed_line']:.0%} (advice, not a refusal)"
    else:
        text = f"{fraction:.0%} of its window"
    return {
        "used": round(float(fraction), 3),
        "land_by": land_by,
        "refusal_line": refusal_line,
        "handoff": ev.get("handoff"),
        "past": past,
        "state": state,
        "text": text,
    }


def _status_from_shows(shows: Any) -> tuple[str, bool | None, str]:
    """Map Room's first-class §2.3/§3.3 `shows` string into (status, live_bool, why)."""
    if not isinstance(shows, str) or not shows.strip():
        return "not known", None, "Room shows is not known"
    s = shows.strip()
    if s == "gone":
        return "gone", False, "process is gone"
    if s == "running":
        return "mid-turn", True, "running"
    if s == "prompt open":
        return "mid-turn", True, "prompt open"
    if s == "waiting (requires action)":
        return "attention", True, "waiting (requires action)"
    if s.startswith("waiting on "):
        return "background", True, s
    if s == "not known":
        return "not known", None, "not known"
    return "idle", True, s


def _is_not_found(answer: Any) -> bool:
    """Return True iff `answer` is Room's explicit `not_found` absence envelope."""
    if not isinstance(answer, Mapping) or answer.get("ok") is True:
        return False
    top_code = answer.get("code")
    err = answer.get("error")
    if isinstance(err, Mapping) and err.get("code") is not None:
        return err.get("code") == "not_found" and (top_code is None or top_code == "not_found")
    return answer.get("ok") is False and top_code == "not_found"


def _ask_lines_from_room(room: Any, program_ap: str, lead_id: str | None) -> list[dict[str, Any]]:
    """Read recent ask messages for the program/lead from Room.messages + Room.active_answer_for.

    Maps only Room.active_answer_for `not_found` to `active_answer = None`; every other Room error
    and any malformed `ok=True` non-mapping payload raises RuntimeError.
    """
    targets = [f"program:{program_ap}"]
    if lead_id:
        targets.append(lead_id)
    seen_ids: set[int] = set()
    rows: list[dict[str, Any]] = []
    for target in targets:
        ans = _check_room(room.messages(to=target, kind="ask", newest=True, limit=ASKED_SHOWN), "messages")
        for msg in ans.get("items") or []:
            if not isinstance(msg, dict):
                continue
            mid = msg.get("id")
            if mid in seen_ids:
                continue
            if mid is not None:
                seen_ids.add(mid)
            answer_row: dict[str, Any] | None = None
            if mid is not None:
                raw_ans = room.active_answer_for(mid)
                if not _is_not_found(raw_ans):
                    active_ans = _check_room(raw_ans, "active_answer_for")
                    data = active_ans.get("data")
                    if not isinstance(data, Mapping):
                        raise RuntimeError("Room.active_answer_for returned malformed data")
                    answer_row = dict(data)
            rows.append(
                {
                    "id": mid,
                    "to": msg.get("to"),
                    "sender": msg.get("sender") or "not recorded",
                    "state": msg.get("state") or "not recorded",
                    "created_at": msg.get("created_at"),
                    "replied_at": msg.get("replied_at"),
                    "body": crop(msg.get("body") or "", 160),
                    "active_answer": answer_row,
                }
            )
    rows.sort(key=lambda r: -(float(r.get("created_at") or 0)))
    return rows[:ASKED_SHOWN]


def _format_ask_row(row: Mapping[str, Any]) -> str:
    mid = row.get("id")
    state = row.get("state") or "not recorded"
    ans = row.get("active_answer")
    ans_tag = f" · answer #{ans.get('id')} ({ans.get('state')})" if isinstance(ans, Mapping) else ""
    return f"M-{mid} · {state}{ans_tag} · {row.get('body') or '(empty)'}"


def _read_card_and_owed(room: Any, program_ap: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Read Room.card, Room.owed, and Room.reports directly (failing visibly on Room error)."""
    card_ans = room.card(program_ap)
    card_err = (card_ans or {}).get("error") if isinstance(card_ans, dict) else None
    if isinstance(card_err, dict) and card_err.get("code") == "not_found":
        card_data = None
    else:
        card_data = _check_room(card_ans, "card").get("data")
    owed_ans = _check_room(room.owed(program=program_ap, state="open", limit=200), "owed")
    owed_items = [item for item in (owed_ans.get("items") or []) if isinstance(item, dict)]
    rep_ans = _check_room(room.reports(program=program_ap, include_briefs=True, limit=200), "reports")
    report_items = [item for item in (rep_ans.get("items") or []) if isinstance(item, dict)]
    return {"data": card_data, "source": "room" if card_data is not None else "none"}, owed_items, report_items


# @beacon[
#   id=oc-engage@read_program,
#   slice_labels=opc-engage,opc-addressing,
#   kind=ast,
#   comment=Read engagement strictly through Room, including delivery disposition for the Conductor and each non-lead open worker (live=False) plus running-session inventory. A stopped Conductor wakes on mail and is not presented as live; answer, report, owed-work and read-error handling stay separate.,
# ]
def read_program(room: Any, handle: str) -> dict[str, Any]:
    """Read one program strictly from Room. Maps active_answer_for not_found to active_answer=None and program not_found to {handle, error}; raises RuntimeError on other Room errors or malformed envelopes."""
    ap = normal_handle(handle)
    prog_ans = room.program(ap, live=True)
    err = (prog_ans or {}).get("error") if isinstance(prog_ans, dict) else None
    if isinstance(err, dict) and err.get("code") == "not_found":
        return {"handle": handle, "ap": ap, "error": f"not_found: {err.get('message') or ap}"}
    prog = _check_room(prog_ans, "program").get("data") or {}

    kind_ans = room.program_kind(ap)
    kind_err = (kind_ans or {}).get("error") if isinstance(kind_ans, dict) else None
    if isinstance(kind_err, dict) and kind_err.get("code") in ("not_recorded", "no_program"):
        kind = "not recorded"
    else:
        kind = (_check_room(kind_ans, "program_kind").get("data") or {}).get("kind") or "not recorded"

    disp_ans = room.recipient_disposition(f"program:{ap}", delivery="steer", live=True)
    disp_err = (disp_ans or {}).get("error") if isinstance(disp_ans, dict) else None
    if isinstance(disp_err, dict) and disp_err.get("code") == "not_found":
        return {"handle": handle, "ap": ap, "error": f"not_found: {disp_err.get('message') or ap}"}
    recipient_disp = _check_room(disp_ans, "recipient_disposition").get("data") or {}

    seat_ans = _check_room(room.seat(f"program:{ap}"), "seat")
    seat = seat_ans.get("data") or {}
    open_ans = _check_room(room.running_sessions(program=ap, live=True), "running_sessions")
    open_sessions = [s for s in (open_ans.get("items") or []) if isinstance(s, dict)]

    lead_id = prog.get("lead")
    worker_dispositions: dict[str, dict[str, Any]] = {}
    for s in open_sessions:
        sid = s.get("id")
        if not sid or sid == lead_id:
            continue
        wdisp_ans = room.recipient_disposition(sid, delivery="steer", live=False)
        if _is_not_found(wdisp_ans):
            continue
        wdisp = _check_room(wdisp_ans, "recipient_disposition").get("data")
        if isinstance(wdisp, Mapping):
            worker_dispositions[str(sid)] = dict(wdisp)

    card, owed_items, reports = _read_card_and_owed(room, ap)
    asks = _ask_lines_from_room(room, ap, prog.get("lead"))

    boom_uuid = None
    boom_ans = room.resolve_boom_program(ap)
    if isinstance(boom_ans, dict) and boom_ans.get("ok") and isinstance(boom_ans.get("data"), dict):
        boom_uuid = boom_ans["data"].get("program_uuid")
    elif isinstance(boom_ans, dict) and boom_ans.get("error"):
        bcode = (boom_ans.get("error") or {}).get("code")
        if bcode not in ("not_found", "invalid_argument"):
            _check_room(boom_ans, "resolve_boom_program")

    return {
        "handle": handle,
        "error": None,
        "ap": str(prog.get("id") or ap),
        "uuid": boom_uuid,
        "title": str(prog.get("title") or prog.get("id") or ap),
        "kind": kind,
        "program": prog,
        "recipient_disposition": recipient_disp,
        "seat": seat,
        "open_sessions": open_sessions,
        "worker_dispositions": worker_dispositions,
        "card": card,
        "owed": owed_items,
        "reports": reports,
        "asks": asks,
    }


# @beacon[
#   id=oc-engage@conductor_card,
#   slice_labels=opc-engage,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Project the Conductor from Room.recipient_disposition and evaluate_context_guard: check deleted, active flood_held/flood_global_stop (never printing 'stopped (wakes on mail)' when flood-held), stopped, absent, sealed, gone or unknown holders before live reads; context past comes from the evaluator's refuse state and closes context-full ask/offer choices, not from another threshold comparison.,
# ]
def conductor_card(look: Mapping[str, Any]) -> dict[str, Any]:
    prog = look.get("program") or {}
    seat = look.get("seat") or {}
    disp = look.get("recipient_disposition") if isinstance(look.get("recipient_disposition"), Mapping) else None
    disposition = disp.get("disposition") if disp is not None else None
    lead_id = (
        (disp.get("holder") if disp is not None else None)
        or prog.get("lead")
        or (seat.get("holder") if seat.get("status") == "held" else None)
    )
    lead_state = (
        disp.get("holder_state")
        if (disp is not None and isinstance(disp.get("holder_state"), Mapping))
        else (prog.get("lead_state") if isinstance(prog.get("lead_state"), Mapping) else None)
    )
    if disposition == "no_holder" or not lead_id:
        why = (
            "program is sealed"
            if disposition == "program_sealed"
            else "program lifecycle not recorded"
            if disposition == "lifecycle_not_recorded"
            else "no lead holds program seat"
        )
        return {
            "session": None,
            "engine": None,
            "number": None,
            "status": "none",
            "live": False,
            "why": why,
            "model": None,
            "room": None,
            "disposition": disposition,
        }

    shows = lead_state.get("shows") if lead_state else None
    if disposition == "target_deleted":
        status, is_live, why = "deleted", False, "Conductor session is deleted"
    elif disposition in ("flood_held", "flood_global_stop"):
        stopped_underlying = (
            (disp is not None and disp.get("blocking_state") == "stopped")
            or bool(lead_state and lead_state.get("live_state") == "stopped")
        )
        if disposition == "flood_global_stop":
            status = "stopped (global flood stop)" if stopped_underlying else "global flood stop"
            why = "Keeper global flood stop is active (release with oc.sh room flood release --global)"
        else:
            status = "stopped (flood-held)" if stopped_underlying else "flood-held"
            why = "Keeper flood hold is active on Conductor (release with oc.sh room flood release)"
        is_live = False
    elif disposition == "stopped" or (lead_state and lead_state.get("live_state") == "stopped"):
        status, is_live, why = "stopped (wakes on mail)", False, "the Conductor wakes on mail"
    elif disposition == "process_not_known":
        status, is_live, why = "not known", None, "process is not known"
    elif disposition == "program_sealed":
        status, is_live, why = "closed", False, "program is sealed"
    elif disposition == "lifecycle_not_recorded":
        status, is_live, why = "not known", None, "program lifecycle not recorded"
    elif disposition == "generation_not_recorded":
        status, is_live, why = "not known", None, "generation not recorded"
    elif disposition == "unknown_engine":
        status, is_live, why = "not known", None, "unknown engine"
    else:
        status, is_live, why = _status_from_shows(shows)

    engine = (lead_state.get("engine") if lead_state else None) or seat.get("engine")
    number = (lead_state.get("seat_number") if lead_state else None) or seat.get("seat_number")
    model = (lead_state.get("model") or lead_state.get("requested_model")) if lead_state else None
    room = _guard_context_view(lead_state) if is_live else None
    return {
        "session": lead_id,
        "engine": engine or "not recorded",
        "number": int(number) if isinstance(number, int) else None,
        "status": status,
        "live": is_live,
        "shows": shows or "not known",
        "why": why,
        "model": model,
        "room": room,
        "disposition": disposition,
    }


# @beacon[
#   id=oc-engage@workers_of,
#   slice_labels=opc-engage,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Project non-lead open sessions newest-first from Room using Room.recipient_disposition (live=False) before shows: non-deliverable dispositions (target_deleted, flood_held, flood_global_stop, stopped, process_not_known, etc.) set askable False/None truthfully; otherwise idle, background and mid-turn recipients lose askable only on the shared G7 refuse verdict.,
# ]
def workers_of(look: Mapping[str, Any], *, limit: int | None = WORKERS_SHOWN) -> tuple[list[dict[str, Any]], int]:
    prog = look.get("program") or {}
    lead_id = prog.get("lead")
    others = [s for s in (look.get("open_sessions") or []) if s.get("id") and s.get("id") != lead_id]
    others.sort(key=lambda s: -float(s.get("started_at") or 0))
    selected = others if limit is None else others[:limit]
    worker_disps = look.get("worker_dispositions") if isinstance(look.get("worker_dispositions"), Mapping) else {}
    out: list[dict[str, Any]] = []
    for session in selected:
        shows = session.get("shows")
        wdisp = worker_disps.get(session["id"])
        wdisp_map = wdisp if isinstance(wdisp, Mapping) else None
        disposition = wdisp_map.get("disposition") if wdisp_map is not None else None
        deliverable_now = wdisp_map.get("deliverable_now") if wdisp_map is not None else True
        room: dict[str, Any] | None = None
        if wdisp_map is not None and deliverable_now is not True:
            if disposition == "target_deleted":
                status, why, askable = "deleted", "worker session is deleted", False
            elif disposition in ("flood_held", "flood_global_stop"):
                stopped_underlying = (
                    wdisp_map.get("blocking_state") == "stopped"
                    or session.get("live_state") == "stopped"
                )
                if disposition == "flood_global_stop":
                    status = "stopped (global flood stop)" if stopped_underlying else "global flood stop"
                    why = "Keeper global flood stop is active (release with oc.sh room flood release --global)"
                else:
                    status = "stopped (flood-held)" if stopped_underlying else "flood-held"
                    why = "Keeper flood hold is active on worker (release with oc.sh room flood release)"
                askable = False
            elif disposition == "stopped":
                status, why, askable = "stopped (wakes on mail)", "the worker wakes on mail", False
            elif disposition == "process_not_known" or deliverable_now is None:
                status, why, askable = "not known", "process is not known", None
            elif disposition == "program_sealed":
                status, why, askable = "closed", "program is sealed", False
            else:
                bstate = wdisp_map.get("blocking_state")
                status = str(disposition or "not deliverable")
                why = f"{status} ({bstate})" if bstate else status
                askable = False
        else:
            status, is_live, why = _status_from_shows(shows)
            room = _guard_context_view(session) if is_live else None
            if status in ("idle", "background", "mid-turn") and room and room["past"]:
                askable = False
                why = f"past its refusal line ({room['refusal_line']:.0%}): --force-context asks it anyway"
            elif status in ("idle", "background", "mid-turn"):
                askable = True
                if status == "mid-turn":
                    why = f"{why}: the ask reaches its next native pause"
            elif status == "not known":
                askable = None
            else:
                askable = False
        out.append(
            {
                "session": session["id"],
                "engine": session.get("engine") or "not recorded",
                "socket": session.get("socket"),
                "role": session.get("role"),
                "status": status,
                "shows": shows or "not known",
                "askable": askable,
                "why": why,
                "room": room,
            }
        )
    return out, max(0, len(others) - len(selected))


# @beacon[
#   id=oc-engage@owed_question,
#   slice_labels=opc-cards-reports,opc-engage,
#   kind=ast,
#   comment=Return the leading open Room.owed item (text and recorded actor/owner, never defaulting decider='Dan' and never reading retired formal Docket decisions).,
# ]
def owed_question(owed_items: list[dict[str, Any]] | None) -> tuple[str | None, str | None]:
    """Return (question_text, owner_or_not_recorded) from the first open Room.owed item."""
    for item in owed_items or []:
        if not isinstance(item, dict) or item.get("state") != "open":
            continue
        owner = item.get("actor") or (
            ", ".join(str(x) for x in item.get("owners") or () if str(x).strip()) or None
        )
        text = item.get("text") or item.get("summary") or None
        return (str(text).strip() if text else None), (str(owner).strip() if owner else "not recorded")
    return None, None


# @beacon[
#   id=oc-engage@state_of,
#   slice_labels=opc-engage,opc-cards-reports,
#   kind=ast,
#   comment=Compute program display state strictly from Room.program(P) lifecycle/shows/stance and Room.owed; zero root-note state scraping, zero default decider fabrication, and zero Docket fallback.,
# ]
def state_of(look: Mapping[str, Any], conductor: Mapping[str, Any]) -> dict[str, Any]:
    prog = look.get("program") or {}
    lifecycle = prog.get("lifecycle")
    shows = prog.get("shows")
    if lifecycle == "sealed":
        return {"word": "sealed", "text": "sealed"}
    if lifecycle is None:
        return {"word": "not recorded", "text": "lifecycle not recorded"}
    if shows == "paused":
        why = prog.get("pause_why")
        return {"word": "paused", "text": f"paused ({crop(why, 120)})" if why else "paused"}
    question, owner = owed_question(look.get("owed"))
    if shows in ("waiting (requires action)", "halted") or prog.get("stance") == "halted":
        who = owner or "not recorded"
        return {
            "word": "waiting",
            "owner": who,
            "question": question,
            "text": f"waiting on {who}: {question or 'not recorded'}",
        }
    if prog.get("stance") == "done" and conductor.get("status") not in ("mid-turn", "background"):
        return {"word": "done", "text": "done"}
    is_live = conductor.get("live") is True
    stopped = "" if is_live else " · no live Conductor"
    if shows in ("running", "prompt open") or (isinstance(shows, str) and shows.startswith("waiting on ")):
        return {"word": "running", "text": f"{shows}{stopped}"}
    return {"word": str(shows or "not known"), "text": f"{shows or 'not known'}{stopped}"}


# @beacon[
#   id=oc-engage@moves_of,
#   slice_labels=opc-engage,
#   kind=ast,
#   comment=Evaluate engagement moves from Room lifecycle, Conductor disposition/liveness, the one G7 verdict and worker askability; closed context asks cite refusal_line without an invented zero. Agent asks and offers use direct correlated Mail with current-input waiting, not answer observers or ask rings; preserve Boom waits, canonical launch, exclusions, reopen and quick templates.,
# ]
def moves_of(card: Mapping[str, Any]) -> list[dict[str, Any]]:
    P = f'"{card["handle"]}"'
    lifecycle = card.get("lifecycle")
    sealed = lifecycle == "sealed"
    c = card["conductor"]
    status, number = c["status"], c.get("number")
    who = f"Conductor -{number:03d}" if number else "its Conductor"
    live = c.get("live") is True
    room = c.get("room") or {}
    roomy = not room.get("past")
    target = P if live else (c.get("session") or P)
    not_live = {
        "closed": f"{who} is closed: {c.get('why')}",
        "deleted": f"{who} is deleted: {c.get('why')}",
        "stopped (wakes on mail)": f"{who} is stopped: {c.get('why')}",
        "gone": f"{who} is gone: {c.get('why')}",
        "none": f"no Conductor ({c.get('why')})",
        "not known": f"not known whether {who} is live ({c.get('why')})",
    }.get(status, "")
    full_room = (
        f"{who} is past its refusal line ({room['refusal_line']:.0%}): the boom, or `--force-context` asks it anyway"
        if room.get("past") else ""
    )
    askable = [w for w in card["workers"] if w["askable"]]
    seal_closed = (
        "sealed: Dan's words reopen it first (reopen)"
        if sealed
        else "lifecycle not recorded"
        if lifecycle is None
        else None
    )
    halted = "; it waits behind its question unless answered" if card["state"]["word"] == "waiting" else ""
    model = c.get("model") or "‹provider/model›"
    resume = f"{OC_SH} launch {P} --resume --model {model} --variant ‹level›"
    out: list[dict[str, Any]] = []

    def opened(move: str, command: str, note: str = "", first: str = "") -> None:
        out.append(
            {
                "move": move,
                "open": True,
                "command": command,
                **({"first": first} if first else {}),
                **({"note": note} if note else {}),
            }
        )

    def closed(move: str, why: str) -> None:
        out.append({"move": move, "open": False, "why": why})

    opened(
        "read",
        f"{OC_SH} view {P} -v --no-modal --wait",
        f"the standing account; a stored answer: `{OC_SH} view --answer ‹run id›`",
    )
    worker_note = "; a worker, for its own piece: the same with its id (workers:)" if askable else ""
    if live and roomy:
        opened(
            "ask",
            f"{OC_SH} ask {target} --file -",
            "the question on stdin with a quoted heredoc; agent callers send once without --wait / --wait-on "
            "or a ring on the ask, cover their own actual current handled input with "
            "`oc.sh card --waiting --covers M-‹current›`, and receive the recipient's "
            "`oc.sh room answer M-‹ask› --file F` directly through Mail; interactive CLI observers remain supported"
            + ("; mid-turn: the ask reaches its next native pause" if status == "mid-turn" else "")
            + worker_note,
        )
    elif askable:
        opened(
            "ask",
            f"{OC_SH} ask ‹a worker's id from workers:› --file -",
            "the question on stdin with a quoted heredoc; agent callers send once without --wait / --wait-on "
            "or a ring on the ask, cover their own actual current handled input with "
            "`oc.sh card --waiting --covers M-‹current›`, and receive the worker's "
            f"`oc.sh room answer M-‹ask› --file F` directly through Mail; {full_room if live else not_live}",
        )
    else:
        closed("ask", full_room if live else f"{not_live}: the boom reads its history")

    excl = card.get("excluded_families")
    excl_note = (
        f"; excluded families: {', '.join(excl)}"
        if isinstance(excl, list) and excl
        else f"; exclusions: not recorded (declare with oc.sh room program-meta set {P} --exclusions ‹families›)"
        if excl is None
        else ""
    )
    opened(
        "boom",
        f'{OC_SH} view {P} -v --no-modal --hint-file - --wait --keep-under "[ap:‹socket›]"',
        "the question on stdin with a quoted heredoc; in the background" + excl_note,
    )

    if seal_closed:
        closed("tell", seal_closed)
    elif live:
        opened(
            "tell",
            f"{OC_SH} steer {P} --rules --record --file -",
            "Dan's ruling in his own words on stdin; --asks in place of --rules without his authority",
        )
    else:
        closed("tell", f"{not_live}: write a Ruling or Brief and resume only if work waits on it")

    if seal_closed:
        closed("follow-up", seal_closed)
    elif status == "not known":
        closed("follow-up", f"{not_live}: look again")
    elif card["kind"] == "quick":
        if live:
            opened("follow-up", f"{OC_SH} steer {P} --rules --file -", f"on stdin: follow-up [ap:‹F›]: ‹words›{halted}")
        else:
            opened("follow-up", resume, f"{not_live}: record the follow-up by handle before resuming{halted}")
    elif live:
        opened("follow-up", f"{OC_SH} steer {P} --rules --record --file -", f"request in his words on stdin{halted}")
    else:
        opened("follow-up", resume, f"{not_live}{halted}", first="a Brief carrying his request")

    if seal_closed:
        closed("offer", seal_closed)
    elif not live:
        closed("offer", f"{not_live}: no offer")
    elif not roomy:
        closed("offer", full_room)
    else:
        opened(
            "offer",
            f"{OC_SH} ask {P} --file -",
            f"on stdin: Offer → TAKE/DECLINE to {who}; send once without --wait / --wait-on or a ring on the ask, "
            "cover your own actual current handled input with `oc.sh card --waiting --covers M-‹current›`, "
            "and receive its `oc.sh room answer M-‹ask› --file F` directly through Mail; an unanswered offer "
            "has not been taken",
        )

    if seal_closed:
        closed("resume", seal_closed)
    elif live:
        closed("resume", f"{who} is live ({status}): tell it or follow up instead")
    elif status == "not known":
        closed("resume", f"{not_live}: `oc.sh launch` refuses until that is known")
    else:
        opened("resume", resume, "work Dan asked for; choose the successor's thinking level explicitly, never resume just to get an answer")

    if sealed:
        opened(
            "reopen",
            f"{OC_SH} room reopen {P}",
            "the primary Manager reopens it on Dan's words; then the follow-up and a resume",
        )
    else:
        closed("reopen", "not sealed")

    opened(
        "new",
        f'{OC_SH} quick --parent "‹your session Dock›" --title-file T --job ‹job file› '
        "--route ‹fresh|fork|scouted› [--row ‹CODE›] --authority-file A --exclusions ‹families›",
        f"after your launch reads; declare the actual exclusions, write the card's Purpose separately, and cite {card['handle']} under Materials",
    )
    return out


# @beacon[
#   id=oc-engage@build_card,
#   slice_labels=opc-engage,opc-addressing,opc-room-api,opc-cards-reports,
#   kind=ast,
#   comment=Build one engagement view strictly from a Room read_program look (conductor, open workers, card, open owed, Room ask messages with active_answer_for not_found as unanswered absence and other errors/malformed envelopes raising loudly, Boom cache questions, excluded_families, and open moves); zero swallows.,
# ]
def build_card(look: Mapping[str, Any], *, questions=None, all_workers: bool = False) -> dict[str, Any]:
    prog = look.get("program") or {}
    conductor = conductor_card(look)
    workers, more = workers_of(look, limit=None if all_workers else WORKERS_SHOWN)
    boom_questions: list[dict[str, Any]] = []
    if look.get("uuid") or questions is not None:
        from oc_view_cache import Cache, asked_row

        records = (questions or (lambda uuid: Cache(uuid).questions(limit=ASKED_SHOWN)))(look.get("uuid"))
        boom_questions = [{"runId": r.get("runId"), "row": asked_row(r)} for r in (records or [])[:ASKED_SHOWN]]
    ask_rows = [{"id": r["id"], "row": _format_ask_row(r), **r} for r in (look.get("asks") or [])]

    card = {
        "handle": look["ap"],
        "uuid": look.get("uuid"),
        "title": look["title"],
        "kind": look["kind"],
        "lifecycle": prog.get("lifecycle"),
        "shows": prog.get("shows"),
        "excluded_families": prog.get("excluded_families"),
        "conductor": conductor,
        "workers": workers,
        "workers_more": more,
        "card": look.get("card") or {"data": None, "source": "none"},
        "owed": look.get("owed") or [],
        "reports": look.get("reports") or [],
        "asks": ask_rows,
        "asked": boom_questions,
    }
    card["state"] = state_of(look, conductor)
    card["moves"] = moves_of(card)
    return card


def _compact_room(room: Mapping[str, Any] | None, *, keep_unknown_why: bool = False) -> str | None:
    if not room:
        return None
    if room.get("used") is None:
        return room.get("text") if keep_unknown_why else "room not known"
    if room.get("land_by") is None:
        return f"{room['used']:.0%}"
    return f"{room['used']:.0%}/{room['land_by']:.0%}" + (" over" if room.get("past") else "")


def _compact_worker_state(w: Mapping[str, Any]) -> str:
    if w.get("askable") is True:
        return "askable (bg)" if w.get("status") == "background" else "askable"
    if w.get("status") == "mid-turn":
        return "mid-turn"
    if (w.get("room") or {}).get("past"):
        return "over (--force-context)"
    if w.get("askable") is None:
        return "not known"
    return str(w.get("status") or "not askable")


def _card_lines_from_room(card_entry: Mapping[str, Any], owed_items: list[dict[str, Any]]) -> list[str]:
    data = card_entry.get("data")
    if not isinstance(data, Mapping):
        return ["card: none"]
    out = ["card:"]
    purpose = data.get("purpose_text") or (data.get("purpose") or {}).get("text")
    if purpose and str(purpose).strip():
        out.append(f"  Purpose: {crop(purpose, 180)}")
    result = data.get("result_text") or (data.get("result") or {}).get("text")
    if result and str(result).strip():
        r_at = data.get("result_at") or (data.get("result") or {}).get("at")
        stamp = datetime.fromtimestamp(float(r_at), EASTERN).strftime("%m-%d") if r_at else None
        r_state = data.get("result_state") or (data.get("result") or {}).get("state")
        meta = " · ".join(x for x in (r_state, stamp) if x)
        out.append("  Result" + (f" ({meta})" if meta else "") + f": {crop(result, 220)}")
    if owed_items:
        shown = []
        for item in owed_items[:3]:
            who = item.get("actor") or "not recorded"
            txt = crop(item.get("text") or item.get("summary") or "", 180)
            shown.append(f"[{who}] {txt}" if txt else f"[{who}]")
        more = f" (+{len(owed_items) - 3})" if len(owed_items) > 3 else ""
        out.append("  Owed: " + " | ".join(shown) + more)
    return out


def card_lines(card: Mapping[str, Any], *, show_all: bool = False, show_launcher: bool = True) -> list[str]:
    c = card["conductor"]
    lines = [
        f"{card['handle']} · {crop(card['title'], 160)} · {card['kind']}",
        f"state: {card['state']['text']}",
    ]
    if c.get("session") is None:
        lines.append(f"conductor: {c['status']} · {c['why']}")
    else:
        num = f" · -{c['number']:03d}" if c.get("number") is not None else ""
        room_s = _compact_room(c.get("room"), keep_unknown_why=True)
        tail = room_s if room_s is not None else c["why"]
        lines.append(f"conductor: {c['session']}{num} · {c['engine']} · {c['status']} · {tail}")

    if not card["workers"]:
        lines.append("workers: none")
    else:
        shown_w, _ = _cap_list(card["workers"], None if show_all else TEXT_WORKERS_SHOWN)
        more_w = card["workers_more"] + (len(card["workers"]) - len(shown_w))
        lines.append("workers:")
        for w in shown_w:
            parts = [
                w["session"],
                (w["socket"] or "—") + (f" ({w['role']})" if w.get("role") else ""),
                _compact_worker_state(w),
            ]
            room_s = _compact_room(w.get("room"), keep_unknown_why=False)
            if room_s:
                parts.append(room_s)
            lines.append("  - " + " · ".join(parts))
        if more_w:
            lines.append("  " + (_cap_line(more_w, flag="--all", noun="workers") or ""))

    lines.extend(_card_lines_from_room(card["card"], card.get("owed") or []))

    if card.get("asks"):
        lines.append("asks:")
        for row in card["asks"][: (None if show_all else TEXT_ASKED_SHOWN)]:
            lines.append(f"  - {row['row']}")
    if not card["asked"]:
        lines.append("asked: none")
    else:
        shown_a, cap_a = _cap_list(card["asked"], None if show_all else TEXT_ASKED_SHOWN, flag="--all", noun="asked")
        lines.append("asked:")
        lines += [f"  - {row['row']}" for row in shown_a]
        if cap_a:
            lines.append("  " + cap_a)

    excl = card.get("excluded_families")
    excl_text = "not recorded" if excl is None else (", ".join(excl) if excl else "none")
    lines.append(f"excluded_families: {excl_text}")
    lines.append("You can, now:")
    if show_launcher:
        lines.append(f"  oc.sh = {OC_SH}")
    for m in card["moves"]:
        if not m["open"]:
            continue
        short_cmd = m["command"].replace(OC_SH, "oc.sh")
        first = f"first {m['first']}; then " if m.get("first") else ""
        note = f" · {m['note']}" if m.get("note") else ""
        lines.append(f"  {m['move']} · {first}`{short_cmd}`{note}")
    return lines


# @beacon[
#   id=oc-engage@main,
#   slice_labels=opc-engage,opc-room-api,opc-cards-reports,
#   kind=ast,
#   comment=CLI entry point for oc.sh engage: reads named programs strictly from Room (failing visibly on Room errors), prints concise text or JSON without writes.,
# ]
def main(argv: list[str] | None = None, *, room: Any = None) -> int:
    ap = argparse.ArgumentParser(
        prog="oc.sh engage",
        description="One first-class Room look at each program before you engage it. Sends nothing, writes nothing.",
    )
    ap.add_argument("programs", nargs="+", metavar="[ap:PROG]", help="program root handles: [ap:CORE] or CORE")
    ap.add_argument("--all", action="store_true", help="show every worker and fetched asked row")
    ap.add_argument("--json", action="store_true", help="one JSON object per program, in a list")
    a = ap.parse_args(argv)
    handles = list(dict.fromkeys(normal_handle(h) for h in a.programs))

    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        out = []
        failed = 0
        for h in handles:
            look = read_program(active_room, h)
            if look.get("error"):
                failed += 1
                out.append({"handle": look["handle"], "resolved": False, "error": look["error"]})
                continue
            out.append({"resolved": True, **build_card(look, all_workers=bool(a.all and not a.json))})
    finally:
        if owned:
            active_room.store.close()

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
    raise SystemExit(main())
