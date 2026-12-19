#!/usr/bin/env python3
"""oc.sh managers: Destination 2 read-only Manager operational view (Unit 8 O2, [ap:FFE6L8]).

Usage:
    oc.sh managers [--session <sid>] [--json]

Every section is one authoritative owner's read:
  - Standing seats (primary, inbox, desk, allocator): Room.seat, Room.session, Room.deadline,
    Room.standing_stand_down (N-1), Room.seat_latest_number.
  - Dan waits on: keyset-paged Room.program_waits formatted by oc_standing.waits_line (N-2).
  - Sub-sessions: two keyset-paged Room.sessions_by_parent(primary, role=...) reads
    (role="manager_sub" for Manager sub-sessions and role="manager_fork" for quick forks,
    open and closed) + Room.deadline per row.
  - You may steer: Unit 4's sole predicate oc_steer.manager_admission(room, caller_id, target)
    called directly once per listed Manager target (primary, its manager_sub and manager_fork
    children, and the caller's own parent for manager_sub/manager_fork callers; S1 self-send
    admitted; zero local rule).
  - Open: Room.open_sessions grouped by (role, engine) with `oc.sh seat close <id>`.
  - Workflowy: oc_wfsize.status().
  - Stores: oc_census.status().
  - Archive: oc_archive_daily.systemd_status() + newest daily-*.json in oc_archive_daily.report_dir().
  - Sign-in: Room.login_selection() + claude_headless.accounts live auth_status / validate_engine_auth
    (zero Mail read).
  - Jobs: live `systemctl show` on the 11 Unit 8 Linux units and `schtasks.exe /Query /TN <task> /V /FO CSV`
    on the 2 Windows tasks (display only, zero unapproved time limits).

Strictly read-only (Store.reader): zero writes, zero Workflowy scraping, zero swallowed errors.
Every failed or unavailable read renders visibly as `not known (<reason>)`.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any

from claude_headless import accounts as claude_accounts
from engine import identity
from engine.identity import IdentityRefused
from engine.room import Room
from engine.state import StateRefused
from engine.state import messages as state_messages
from engine.store import StaleBuildError, Store, StoreError
import oc_archive_daily
from oc_archive_daily import DailyArchiveRefused
import oc_census
import oc_standing
import oc_steer
import oc_wfsize

SCHEMA_VERSION = "managers-status/2"

EXIT_OK = 0
EXIT_NO_PRIMARY = 1
EXIT_CLI = 2
EXIT_STALE_BUILD = 75

STANDING_ROLES: tuple[str, ...] = ("primary", "inbox", "desk", "allocator")
STAND_DOWN_ROLES: frozenset[str] = frozenset({"inbox", "desk", "allocator"})

UNIT8_LINUX_UNITS: tuple[str, ...] = (
    "oc-boom",
    "oc-standing-recover",
    "oc-check-in",
    "oc-allocator-check-in",
    "oc-memory-cap-watch",
    "oc-tripwire",
    "wsl-backup-15m",
    "wsl-backup-1h",
    "wsl-backup-6h",
    "wsl-backup-daily",
    "wsl-backup-library",
    "wsl-backup-weekly",
)

SYSTEMD_JOB_PROPERTIES: tuple[str, ...] = (
    "ActiveState",
    "SubState",
    "Result",
    "NRestarts",
    "ExecMainStartTimestamp",
    "TimeoutStartUSec",
    "TimeoutStopUSec",
    "TimeoutAbortUSec",
    "RuntimeMaxUSec",
    "WatchdogUSec",
)

WINDOWS_TASKS: tuple[str, ...] = (
    "oc-tripwire-e",
    "wsl-backup-watchdog",
)

_WINDOWS_TIME_LIMIT_COLUMNS: tuple[str, ...] = (
    "Stop Task If Runs X Hours and X Mins",
    "Execution Time Limit",
)

_READ_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RuntimeError,
    LookupError,
    sqlite3.Error,
    subprocess.SubprocessError,
    csv.Error,
    StoreError,
    StateRefused,
    IdentityRefused,
    DailyArchiveRefused,
)


def _format_exc(exc: BaseException) -> str:
    return f"not known ({type(exc).__name__}: {exc})"


def _format_room_error(ans: Any, *, label: str) -> str:
    if isinstance(ans, Mapping):
        err = ans.get("error")
        if isinstance(err, Mapping):
            code = str(err.get("code") or "room_error")
            msg = str(err.get("message") or f"{label} failed")
            return f"not known ({code}: {msg})"
        return f"not known (room_error: {label} returned ok={ans.get('ok')!r})"
    return f"not known (TypeError: {label} returned {type(ans).__name__})"


def _iso_utc(ts: Any) -> str:
    if ts is None:
        return "not recorded"
    if isinstance(ts, str):
        return ts
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _open_readonly_room(
    store: Store | None,
    room: Room | None,
) -> tuple[Store | None, Room, bool]:
    if room is not None:
        return store, room, False
    if store is not None:
        return store, Room(store), False
    opened = Store.reader(raise_on_stale=True)
    return opened, Room(opened), True


def _read_deadline(room: Room, session_id: str) -> dict[str, Any]:
    try:
        ans = room.deadline(session_id)
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        reason = _format_exc(exc)
        return {"status": "not_known", "error": reason, "text": reason}

    if not isinstance(ans, Mapping):
        reason = _format_room_error(ans, label=f"Room.deadline({session_id})")
        return {"status": "not_known", "error": reason, "text": reason}

    if ans.get("ok") is not True:
        err = ans.get("error")
        if isinstance(err, Mapping) and err.get("code") == "not_found":
            return {"status": "not_recorded", "error": None, "text": "not recorded"}
        reason = _format_room_error(ans, label=f"Room.deadline({session_id})")
        return {"status": "not_known", "error": reason, "text": reason}

    data = ans.get("data")
    if not isinstance(data, Mapping):
        reason = f"not known (TypeError: Room.deadline({session_id}) data is not a mapping)"
        return {"status": "not_known", "error": reason, "text": reason}

    msg = data.get("message")
    if not isinstance(msg, Mapping):
        return {
            "status": "not_recorded",
            "deadline_n": data.get("deadline_n"),
            "deadline_id": data.get("deadline_id"),
            "last_checkin_at": data.get("last_checkin_at"),
            "error": None,
            "text": "not recorded",
        }

    wake = msg.get("wake")
    state = msg.get("state")
    until: float | None = None
    if isinstance(wake, str) and wake.startswith("at:"):
        try:
            until = state_messages._parse_wake_at(wake[3:])
        except ValueError:
            until = None
    passed = state == "passed" if isinstance(state, str) else None
    when_text = _iso_utc(until) if until is not None else (str(wake) if wake is not None else "not recorded")
    if state == "passed":
        phase = "passed"
    elif state == "waiting":
        phase = "live"
    elif isinstance(state, str) and state:
        phase = state
    else:
        phase = "not known"
    return {
        "status": "ok",
        "deadline_n": data.get("deadline_n"),
        "deadline_id": data.get("deadline_id"),
        "last_checkin_at": data.get("last_checkin_at"),
        "state": state,
        "wake": wake,
        "until": until,
        "passed": passed,
        "error": None,
        "text": f"{phase} ({when_text})",
    }


def read_caller(
    room: Room,
    *,
    session: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve caller strictly via --session flag or I-3 engine.identity.session_identity."""
    if session is not None:
        source = "flag"
        sid = session.strip() if isinstance(session, str) else ""
        if not sid:
            return {
                "known": False,
                "source": source,
                "id": None,
                "session": None,
                "error": "not known (ValueError: --session must be a non-empty session id)",
            }
    else:
        source = "env"
        try:
            sid = identity.session_identity(environ=env)
        except IdentityRefused as err:
            return {
                "known": False,
                "source": source,
                "id": None,
                "session": None,
                "error": f"not known ({err.code}: {err.message})",
            }

    try:
        ans = room.session(sid, live=False)
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        return {
            "known": False,
            "source": source,
            "id": sid,
            "session": None,
            "error": _format_exc(exc),
        }

    if not isinstance(ans, Mapping) or ans.get("ok") is not True or not isinstance(ans.get("data"), Mapping):
        return {
            "known": False,
            "source": source,
            "id": sid,
            "session": None,
            "error": _format_room_error(ans, label=f"Room.session({sid})"),
        }

    return {
        "known": True,
        "source": source,
        "id": sid,
        "session": dict(ans["data"]),
        "error": None,
    }


def read_standing_seats(room: Room, *, live: bool = True) -> dict[str, dict[str, Any]]:
    """Read primary, inbox, desk, and allocator seats directly from Room and F8 operations."""
    out: dict[str, dict[str, Any]] = {}
    for role in STANDING_ROLES:
        seat = f"role:{role}"
        latest_num: int | None = None
        latest_error: str | None = None
        try:
            latest_ans = room.seat_latest_number(seat)
            if isinstance(latest_ans, Mapping) and latest_ans.get("ok") is True and isinstance(latest_ans.get("data"), Mapping):
                raw_latest = latest_ans["data"].get("seat_number")
                latest_num = int(raw_latest) if raw_latest is not None else None
            else:
                latest_error = _format_room_error(latest_ans, label=f"Room.seat_latest_number({seat})")
        except StaleBuildError:
            raise
        except _READ_ERRORS as exc:
            latest_error = _format_exc(exc)

        stand_down: dict[str, Any] | None = None
        stand_down_active = False
        stand_down_error: str | None = None
        if role in STAND_DOWN_ROLES:
            try:
                sd_ans = room.standing_stand_down(seat)
                if isinstance(sd_ans, Mapping) and sd_ans.get("ok") is True and isinstance(sd_ans.get("data"), Mapping):
                    sd_row = dict(sd_ans["data"])
                    if latest_error is not None:
                        stand_down_error = (
                            f"not known (stand-down #{sd_row.get('seat_number')} unreadable against "
                            f"seat_latest_number: {latest_error})"
                        )
                    elif latest_num is not None and int(sd_row["seat_number"]) == latest_num:
                        stand_down = sd_row
                        stand_down_active = True
                elif isinstance(sd_ans, Mapping) and isinstance(sd_ans.get("error"), Mapping) and sd_ans["error"].get("code") == "not_found":
                    stand_down = None
                else:
                    stand_down_error = _format_room_error(sd_ans, label=f"Room.standing_stand_down({seat})")
            except StaleBuildError:
                raise
            except _READ_ERRORS as exc:
                stand_down_error = _format_exc(exc)

        try:
            seat_ans = room.seat(seat)
        except StaleBuildError:
            raise
        except _READ_ERRORS as exc:
            out[role] = {
                "role": role,
                "seat": seat,
                "status": "not_known",
                "holder": None,
                "seat_number": None,
                "latest_seat_number": latest_num,
                "latest_error": latest_error,
                "engine": None,
                "process": None,
                "close_requested_at": None,
                "deadline": None,
                "stood_down": stand_down_active,
                "stand_down": stand_down,
                "stand_down_error": stand_down_error,
                "session_error": None,
                "error": _format_exc(exc),
            }
            continue

        if not isinstance(seat_ans, Mapping) or seat_ans.get("ok") is not True or not isinstance(seat_ans.get("data"), Mapping):
            out[role] = {
                "role": role,
                "seat": seat,
                "status": "not_known",
                "holder": None,
                "seat_number": None,
                "latest_seat_number": latest_num,
                "latest_error": latest_error,
                "engine": None,
                "process": None,
                "close_requested_at": None,
                "deadline": None,
                "stood_down": stand_down_active,
                "stand_down": stand_down,
                "stand_down_error": stand_down_error,
                "session_error": None,
                "error": _format_room_error(seat_ans, label=f"Room.seat({seat})"),
            }
            continue

        seat_data = seat_ans["data"]
        if seat_data.get("status") != "held" or not seat_data.get("holder"):
            out[role] = {
                "role": role,
                "seat": seat,
                "status": "no_holder",
                "holder": None,
                "seat_number": None,
                "latest_seat_number": latest_num,
                "latest_error": latest_error,
                "engine": None,
                "process": None,
                "close_requested_at": None,
                "deadline": None,
                "stood_down": stand_down_active,
                "stand_down": stand_down,
                "stand_down_error": stand_down_error,
                "session_error": None,
                "error": None,
            }
            continue

        holder_id = str(seat_data["holder"])
        session_error: str | None = None
        sdata: Mapping[str, Any] | None = None
        try:
            sess_ans = room.session(holder_id, live=live)
            if isinstance(sess_ans, Mapping) and sess_ans.get("ok") is True and isinstance(sess_ans.get("data"), Mapping):
                sdata = sess_ans["data"]
            else:
                session_error = _format_room_error(sess_ans, label=f"Room.session({holder_id})")
        except StaleBuildError:
            raise
        except _READ_ERRORS as exc:
            session_error = _format_exc(exc)

        deadline = _read_deadline(room, holder_id)
        seat_number = (
            sdata.get("seat_number")
            if (sdata is not None and sdata.get("seat_number") is not None)
            else seat_data.get("seat_number")
        )
        engine = (
            sdata.get("engine")
            if (sdata is not None and sdata.get("engine") is not None)
            else seat_data.get("engine")
        )
        process = sdata.get("process") if sdata is not None else session_error
        close_requested_at = (
            sdata.get("close_requested_at")
            if sdata is not None
            else seat_data.get("close_requested_at")
        )
        out[role] = {
            "role": role,
            "seat": seat,
            "status": "held",
            "holder": holder_id,
            "seat_number": seat_number,
            "latest_seat_number": latest_num,
            "latest_error": latest_error,
            "engine": engine or "not known",
            "process": process or "not known",
            "close_requested_at": close_requested_at,
            "deadline": deadline,
            "stood_down": stand_down_active,
            "stand_down": stand_down,
            "stand_down_error": stand_down_error,
            "session_error": session_error,
            "error": None,
        }
    return out


def read_dan_waits(room: Room) -> dict[str, Any]:
    """Read all active operations.program_waits rows (keyset-paged) and format via oc_standing.waits_line."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    try:
        while True:
            ans = room.program_waits(limit=200, cursor=cursor)
            if not isinstance(ans, Mapping) or ans.get("ok") is not True:
                reason = _format_room_error(ans, label="Room.program_waits")
                return {"ok": False, "items": [], "error": reason, "line": f"Dan waits on: {reason}"}
            page_items = ans.get("items") or []
            items.extend(dict(r) for r in page_items if isinstance(r, Mapping))
            if not ans.get("has_more"):
                break
            next_cursor = ans.get("next_cursor")
            if not next_cursor:
                reason = "not known (room_error: Room.program_waits signalled has_more without next_cursor)"
                return {"ok": False, "items": [], "error": reason, "line": f"Dan waits on: {reason}"}
            cursor = str(next_cursor)
        line = oc_standing.waits_line(items)
        return {"ok": True, "items": items, "error": None, "line": line}
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        reason = _format_exc(exc)
        return {"ok": False, "items": [], "error": reason, "line": f"Dan waits on: {reason}"}


# @beacon[
#   id=oc-managers@read_sub_sessions,
#   slice_labels=opc-manager,
#   kind=ast,
#   comment=Read role:primary's open and closed manager_sub sub-sessions (items) and manager_fork quick forks (forks) by paging indexed Room.sessions_by_parent(primary_id, role='manager_sub') and Room.sessions_by_parent(primary_id, role='manager_fork') to exhaustion via has_more/next_cursor plus Room.deadline per row (D4-24 (b) / packet-so-r20 A1; accepting injectable sub_sessions_fn for tests; two role-filtered reads and no other read; zero SQL scan or Workflowy scrape).,
# ]
def read_sub_sessions(
    room: Room,
    primary_id: str | None,
    *,
    primary_error: str | None = None,
    live: bool = True,
    sub_sessions_fn: Callable[[Room, str], Any] | None = None,
) -> dict[str, Any]:
    """Read open and closed manager_sub sub-sessions and manager_fork quick forks of role:primary."""
    if primary_id is None:
        if primary_error is not None:
            return {
                "ok": False,
                "items": [],
                "forks": [],
                "closed_note": None,
                "error": f"not known (role:primary unavailable: {primary_error})",
            }
        return {"ok": True, "items": [], "forks": [], "closed_note": None, "error": None}

    def _page_role(role_name: str) -> tuple[list[dict[str, Any]] | None, str | None]:
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            ans = room.sessions_by_parent(
                primary_id,
                role=role_name,
                limit=200,
                cursor=cursor,
                live=live,
            )
            if not isinstance(ans, Mapping) or ans.get("ok") is not True:
                return None, _format_room_error(ans, label=f"Room.sessions_by_parent({role_name})")
            rows.extend(dict(r) for r in (ans.get("items") or []) if isinstance(r, Mapping))
            if not ans.get("has_more"):
                break
            next_cursor = ans.get("next_cursor")
            if not next_cursor:
                return (
                    None,
                    "not known (room_error: Room.sessions_by_parent signalled has_more without next_cursor)",
                )
            cursor_str = str(next_cursor)
            if cursor_str in seen_cursors:
                return (
                    None,
                    f"not known (cursor_stalled: Room.sessions_by_parent stalled on cursor {cursor_str!r})",
                )
            seen_cursors.add(cursor_str)
            cursor = cursor_str
        return rows, None

    def _project(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        out_rows: list[dict[str, Any]] = []
        for row in rows:
            sid = str(row["id"])
            raw_label = row.get("label")
            label = str(raw_label).strip() if isinstance(raw_label, str) and raw_label.strip() else None
            raw_socket = row.get("socket")
            socket_ap = str(raw_socket).strip() if isinstance(raw_socket, str) and raw_socket.strip() else None
            deadline = _read_deadline(room, sid)
            out_rows.append(
                {
                    "id": sid,
                    "role": row.get("role") or "not known",
                    "engine": row.get("engine") or "not known",
                    "label": label,
                    "socket": socket_ap,
                    "parent": row.get("parent"),
                    "process": row.get("process") or "not known",
                    "close_requested_at": row.get("close_requested_at"),
                    "deadline": deadline,
                }
            )
        return out_rows

    sub_raw: list[dict[str, Any]]
    fork_raw: list[dict[str, Any]]
    try:
        if sub_sessions_fn is not None:
            supplied = sub_sessions_fn(room, primary_id)
            if isinstance(supplied, Mapping):
                if supplied.get("ok") is not True:
                    reason = _format_room_error(supplied, label="sub_sessions_fn")
                    return {"ok": False, "items": [], "forks": [], "closed_note": None, "error": reason}
                if "forks" in supplied:
                    sub_raw = [dict(r) for r in (supplied.get("items") or []) if isinstance(r, Mapping)]
                    fork_raw = [dict(r) for r in (supplied.get("forks") or []) if isinstance(r, Mapping)]
                else:
                    combined = [dict(r) for r in (supplied.get("items") or []) if isinstance(r, Mapping)]
                    sub_raw = [r for r in combined if r.get("role") != "manager_fork"]
                    fork_raw = [r for r in combined if r.get("role") == "manager_fork"]
            elif isinstance(supplied, Sequence) and not isinstance(supplied, (str, bytes)):
                combined = [dict(r) for r in supplied if isinstance(r, Mapping)]
                sub_raw = [r for r in combined if r.get("role") != "manager_fork"]
                fork_raw = [r for r in combined if r.get("role") == "manager_fork"]
            else:
                raise TypeError(f"sub_sessions_fn returned {type(supplied).__name__}")
        else:
            subs_page, sub_err = _page_role("manager_sub")
            if sub_err is not None or subs_page is None:
                return {"ok": False, "items": [], "forks": [], "closed_note": None, "error": sub_err}
            forks_page, fork_err = _page_role("manager_fork")
            if fork_err is not None or forks_page is None:
                return {"ok": False, "items": [], "forks": [], "closed_note": None, "error": fork_err}
            sub_raw = subs_page
            fork_raw = forks_page

        projected_subs = _project(sub_raw)
        projected_forks = _project(fork_raw)
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        return {"ok": False, "items": [], "forks": [], "closed_note": None, "error": _format_exc(exc)}

    return {
        "ok": True,
        "items": projected_subs,
        "forks": projected_forks,
        "closed_note": None,
        "error": None,
    }


# @beacon[
#   id=oc-managers@read_you_may_steer,
#   slice_labels=opc-manager,
#   kind=ast,
#   comment=Evaluate You may steer strictly by calling Unit 4's read-only oc_steer.manager_admission(room, caller_id, target) directly once per listed Manager target (primary, listed manager_sub sub-sessions, listed manager_fork quick forks, caller's parent when caller is manager_sub or manager_fork), zero local rule, zero runtime probe, zero self-send refusal (S1), surfacing any raised error visibly as not known.,
# ]
def read_you_may_steer(
    room: Room,
    caller: Mapping[str, Any],
    primary_id: str | None,
    sub_sessions: Mapping[str, Any],
    *,
    admission_fn: Callable[[Room, str, str], Any] | None = None,
) -> dict[str, Any]:
    """Evaluate steer admission per listed Manager target strictly via oc_steer.manager_admission."""
    targets: list[str] = []

    def _add_target(sid: Any) -> None:
        if isinstance(sid, str) and sid and sid not in targets:
            targets.append(sid)

    _add_target(primary_id)
    for row in sub_sessions.get("items") or ():
        if isinstance(row, Mapping):
            _add_target(row.get("id"))
    for row in sub_sessions.get("forks") or ():
        if isinstance(row, Mapping):
            _add_target(row.get("id"))

    caller_sess = caller.get("session") if isinstance(caller, Mapping) else None
    if isinstance(caller_sess, Mapping) and caller_sess.get("role") in ("manager_fork", "manager_sub"):
        _add_target(caller_sess.get("parent"))

    if not caller.get("known") or not caller.get("id"):
        caller_err = caller.get("error") or "not known (no caller identity)"
        return {
            "ok": False,
            "targets": targets,
            "items": [],
            "error": f"not known (caller {caller_err})",
        }

    if not targets:
        return {"ok": True, "targets": [], "items": [], "error": None}

    caller_id = str(caller["id"])
    items: list[dict[str, Any]] = []
    for target_id in targets:
        try:
            raw = (
                admission_fn(room, caller_id, target_id)
                if admission_fn is not None
                else oc_steer.manager_admission(room, caller_id, target_id)
            )
            if not isinstance(raw, (tuple, list)) or len(raw) != 6:
                raise ValueError(
                    f"manager_admission must return a 6-tuple (allowed, code, why, instead, action, reopen), "
                    f"got {type(raw).__name__}"
                )
            allowed, code, why, instead, action, reopen = raw
        except StaleBuildError:
            raise
        except _READ_ERRORS as exc:
            items.append(
                {
                    "target": target_id,
                    "status": "not_known",
                    "allowed": None,
                    "code": None,
                    "why": None,
                    "instead": None,
                    "action": None,
                    "reopen": None,
                    "error": _format_exc(exc),
                }
            )
            continue

        items.append(
            {
                "target": target_id,
                "status": "allowed" if bool(allowed) else "refused",
                "allowed": bool(allowed),
                "code": code,
                "why": why,
                "instead": instead,
                "action": action,
                "reopen": bool(reopen) if reopen is not None else False,
                "error": None,
            }
        )

    return {
        "ok": all(item["status"] != "not_known" for item in items),
        "targets": targets,
        "items": items,
        "error": None,
    }


# @beacon[
#   id=oc-managers@read_open_sessions,
#   slice_labels=opc-manager,
#   kind=ast,
#   comment=Read every unclosed session from Room.open_sessions grouped deterministically by (role, engine) with Room.deadline and explicit `oc.sh seat close <id>` command per row (never counts alone; zero Meta reaping or Manager-private route).,
# ]
def read_open_sessions(room: Room, *, live: bool = True) -> dict[str, Any]:
    """List every unclosed session grouped deterministically by (role, engine) with close commands."""
    try:
        ans = room.open_sessions(live=live)
        if not isinstance(ans, Mapping) or ans.get("ok") is not True:
            return {
                "ok": False,
                "groups": [],
                "total": 0,
                "error": _format_room_error(ans, label="Room.open_sessions"),
            }

        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in ans.get("items") or ():
            if not isinstance(row, Mapping):
                continue
            sid = str(row["id"])
            role = str(row.get("role") or "not known")
            engine = str(row.get("engine") or "not known")
            deadline = _read_deadline(room, sid)
            entry = {
                "id": sid,
                "role": role,
                "engine": engine,
                "program": row.get("program"),
                "socket": row.get("socket"),
                "process": row.get("process") or "not known",
                "deadline": deadline,
                "close_command": f"oc.sh seat close {sid}",
            }
            grouped.setdefault((role, engine), []).append(entry)
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        return {"ok": False, "groups": [], "total": 0, "error": _format_exc(exc)}

    groups_out: list[dict[str, Any]] = []
    total = 0
    for role, engine in sorted(grouped.keys()):
        rows = sorted(grouped[(role, engine)], key=lambda item: item["id"])
        total += len(rows)
        groups_out.append({"role": role, "engine": engine, "items": rows})

    return {"ok": True, "groups": groups_out, "total": total, "error": None}


def read_workflowy_status(*, wfsize_fn: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Read Unit 9's oc_wfsize.status() with visible not-known formatting on failure."""
    reader = oc_wfsize.status if wfsize_fn is None else wfsize_fn
    try:
        raw = reader()
        if not isinstance(raw, Mapping) or not isinstance(raw.get("line"), str) or not raw["line"].strip():
            raise ValueError("oc_wfsize.status returned non-mapping or missing 'line'")
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        reason = _format_exc(exc)
        return {"ok": False, "line": f"Workflowy: {reason}", "data": None, "error": reason}

    line = raw["line"].strip()
    if not line.startswith("Workflowy:"):
        line = f"Workflowy: {line}"
    return {"ok": True, "line": line, "data": dict(raw), "error": None}


def read_stores_status(*, census_fn: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Read Unit 9's oc_census.status() with visible not-known formatting on error or SourceError."""
    reader = oc_census.status if census_fn is None else census_fn
    try:
        raw = reader()
        if not isinstance(raw, Mapping):
            raise ValueError(f"oc_census.status returned {type(raw).__name__}, expected mapping")
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        reason = _format_exc(exc)
        return {"ok": False, "line": f"Stores: {reason}", "counts": None, "items": [], "error": reason}

    err_text = raw.get("error") or raw.get("source_error")
    if err_text:
        reason = f"not known ({err_text})"
        return {"ok": False, "line": f"Stores: {reason}", "counts": None, "items": [], "error": reason}

    raw_line = raw.get("line")
    if not isinstance(raw_line, str) or not raw_line.strip():
        reason = "not known (ValueError: oc_census.status missing 'line')"
        return {"ok": False, "line": f"Stores: {reason}", "counts": None, "items": [], "error": reason}

    items = [dict(i) for i in (raw.get("items") or ()) if isinstance(i, Mapping)]
    lines = raw.get("lines") or ()
    entries = raw.get("entries") or ()
    raised = raw.get("raised") or ()
    cleared = raw.get("cleared") or ()
    crossed = len({item["key"][0] for item in items if item.get("key")})
    counts = {
        "lines": len(lines),
        "entries": len(entries),
        "crossed": crossed,
        "items": len(items),
        "raised": len(raised),
        "cleared": len(cleared),
    }
    line = raw_line.strip()
    if not line.startswith("Stores:"):
        line = f"Stores: {line}"
    return {
        "ok": True,
        "line": line,
        "at": raw.get("at"),
        "counts": counts,
        "items": items,
        "error": None,
    }


def read_archive_status(
    *,
    archive_dir: str | Path | None = None,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Read Unit 7's oc_archive_daily systemd status and newest daily-*.json receipt."""
    eff_runner = subprocess.run if runner is None else runner
    systemd_block: dict[str, Any]
    try:
        facts = oc_archive_daily.systemd_status(runner=eff_runner)
        formatted = oc_archive_daily.format_systemd_status(facts)
        systemd_block = {"ok": True, "facts": facts, "text": formatted, "error": None}
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        reason = _format_exc(exc)
        systemd_block = {"ok": False, "facts": None, "text": reason, "error": reason}

    receipt_block: dict[str, Any]
    try:
        folder = oc_archive_daily.report_dir(archive_dir)
        if not folder.exists() or not folder.is_dir():
            raise FileNotFoundError(f"archive daily report directory missing: {folder}")
        candidates = sorted(
            (
                path
                for path in folder.iterdir()
                if path.is_file() and path.name.startswith("daily-") and path.name.endswith(".json")
            ),
            key=lambda p: p.name,
        )
        if not candidates:
            receipt_block = {
                "status": "no_recorded_run",
                "file": None,
                "data": None,
                "text": "no recorded run",
                "error": None,
            }
        else:
            newest = candidates[-1]
            parsed = json.loads(newest.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError(f"{newest.name} is not a JSON object")
            cuts = parsed.get("cuts") if isinstance(parsed.get("cuts"), list) else []
            sealed = parsed.get("sealed") if isinstance(parsed.get("sealed"), list) else []
            dev_clean = parsed.get("dev_clean") if isinstance(parsed.get("dev_clean"), list) else []
            summary = {
                "file": newest.name,
                "schema": parsed.get("schema"),
                "started": parsed.get("started"),
                "apply": parsed.get("apply"),
                "actor": parsed.get("actor"),
                "ledger_hold": parsed.get("ledger_hold"),
                "cuts": len(cuts),
                "sealed": len(sealed),
                "dev_clean": len(dev_clean),
                "mail": parsed.get("mail"),
            }
            lh = summary["ledger_hold"]
            if isinstance(lh, Mapping):
                hold_part = f" · ledger_hold={lh.get('code', lh)}"
            elif lh is not None:
                hold_part = f" · ledger_hold={lh}"
            else:
                hold_part = ""
            text = (
                f"{newest.name} · started={summary['started'] or 'not recorded'} · "
                f"apply={summary['apply']} · cuts={summary['cuts']} · sealed={summary['sealed']} · "
                f"dev_clean={summary['dev_clean']}{hold_part}"
            )
            receipt_block = {
                "status": "ok",
                "file": str(newest),
                "data": summary,
                "text": text,
                "error": None,
            }
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        reason = _format_exc(exc)
        receipt_block = {
            "status": "not_known",
            "file": None,
            "data": None,
            "text": reason,
            "error": reason,
        }

    return {
        "ok": bool(systemd_block["ok"]) and receipt_block["status"] != "not_known",
        "systemd": systemd_block,
        "receipt": receipt_block,
    }


def read_sign_in(
    room: Room,
    *,
    registry_path: str | Path | None = None,
    auth_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Read Room.login_selection() and live Unit 3 Claude login owner auth_status (zero Mail read)."""
    selection_block: dict[str, Any]
    try:
        sel_ans = room.login_selection()
        if not isinstance(sel_ans, Mapping) or sel_ans.get("ok") is not True:
            reason = _format_room_error(sel_ans, label="Room.login_selection")
            selection_block = {"status": "not_known", "data": None, "error": reason}
        elif sel_ans.get("data") is None:
            selection_block = {"status": "none_recorded", "data": None, "error": None}
        elif isinstance(sel_ans.get("data"), Mapping):
            selection_block = {"status": "ok", "data": dict(sel_ans["data"]), "error": None}
        else:
            reason = "not known (TypeError: Room.login_selection data is not a mapping)"
            selection_block = {"status": "not_known", "data": None, "error": reason}
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        selection_block = {"status": "not_known", "data": None, "error": _format_exc(exc)}

    folders: list[dict[str, Any]] = []
    registry_error: str | None = None
    try:
        registry = claude_accounts.read_registry(registry_path)
        entries = claude_accounts.enrolled_entries(registry)
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        registry_error = _format_exc(exc)
        entries = []

    for entry in entries:
        label = str(entry["label"])
        config_dir = entry["config_dir"]
        expected_identity = entry["identity"]
        try:
            auth = claude_accounts.auth_status(config_dir=config_dir, runner=auth_runner)
            valid, observed_identity, failure_reason = claude_accounts.validate_engine_auth(
                auth,
                expected_identity=expected_identity,
            )
            folders.append(
                {
                    "label": label,
                    "config_dir": config_dir,
                    "expected_identity": expected_identity,
                    "status": "ok" if valid else "invalid",
                    "valid": bool(valid),
                    "observed_identity": observed_identity,
                    "failure_reason": failure_reason,
                    "subscription_type": auth.get("subscriptionType"),
                    "login_expires_at": auth.get("loginExpiresAt"),
                    "error": None,
                }
            )
        except StaleBuildError:
            raise
        except _READ_ERRORS as exc:
            folders.append(
                {
                    "label": label,
                    "config_dir": config_dir,
                    "expected_identity": expected_identity,
                    "status": "not_known",
                    "valid": None,
                    "observed_identity": None,
                    "failure_reason": None,
                    "subscription_type": None,
                    "login_expires_at": None,
                    "error": _format_exc(exc),
                }
            )

    ok = (
        selection_block["status"] != "not_known"
        and registry_error is None
        and all(f["status"] != "not_known" for f in folders)
    )
    return {
        "ok": ok,
        "selection": selection_block,
        "registry_error": registry_error,
        "folders": folders,
    }


def _read_linux_job(unit: str, runner: Callable[..., Any]) -> dict[str, Any]:
    cmd = [
        "systemctl",
        "show",
        "-p",
        ",".join(SYSTEMD_JOB_PROPERTIES),
        "--no-pager",
        f"{unit}.service",
    ]
    try:
        proc = runner(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            reason = f"not known (systemctl exit {proc.returncode}: {detail})"
            return {"unit": unit, "status": "not_known", "properties": None, "error": reason}
        parsed: dict[str, str] = {}
        for line in (proc.stdout or "").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                parsed[key.strip()] = value.strip()
        if not parsed:
            raise ValueError(f"systemctl show returned no properties for {unit}.service")
        props = {prop: parsed.get(prop, "not known") for prop in SYSTEMD_JOB_PROPERTIES}
        return {"unit": unit, "status": "ok", "properties": props, "error": None}
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        return {"unit": unit, "status": "not_known", "properties": None, "error": _format_exc(exc)}


def _read_windows_task(task: str, runner: Callable[..., Any]) -> dict[str, Any]:
    cmd = ["schtasks.exe", "/Query", "/TN", task, "/V", "/FO", "CSV"]
    try:
        proc = runner(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            reason = f"not known (schtasks exit {proc.returncode}: {detail})"
            return {"task": task, "status": "not_known", "fields": None, "error": reason}
        raw_csv = (proc.stdout or "").lstrip("\ufeff")
        reader = csv.DictReader(io.StringIO(raw_csv))
        fieldnames = list(reader.fieldnames or ())
        required = ("Status", "Last Run Time", "Last Result")
        missing = [col for col in required if col not in fieldnames]
        time_col = next((col for col in _WINDOWS_TIME_LIMIT_COLUMNS if col in fieldnames), None)
        if missing or time_col is None:
            miss_desc = ", ".join(missing + ([] if time_col else [_WINDOWS_TIME_LIMIT_COLUMNS[0]]))
            raise ValueError(f"malformed schtasks CSV for {task}: missing columns {miss_desc}")
        row = next(reader, None)
        if row is None:
            raise ValueError(f"schtasks CSV returned no rows for {task}")
        fields = {
            "Status": (row.get("Status") or "").strip(),
            "Last Run Time": (row.get("Last Run Time") or "").strip(),
            "Last Result": (row.get("Last Result") or "").strip(),
            "Time Limit": (row.get(time_col) or "").strip(),
            "time_limit_column": time_col,
        }
        return {"task": task, "status": "ok", "fields": fields, "error": None}
    except StaleBuildError:
        raise
    except _READ_ERRORS as exc:
        return {"task": task, "status": "not_known", "fields": None, "error": _format_exc(exc)}


def read_jobs(*, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Read live OS state for the 12 Unit 8 Linux systemd units and 2 Windows tasks (display only)."""
    eff_runner = subprocess.run if runner is None else runner
    linux = [_read_linux_job(unit, eff_runner) for unit in UNIT8_LINUX_UNITS]
    windows = [_read_windows_task(task, eff_runner) for task in WINDOWS_TASKS]
    ok = all(item["status"] == "ok" for item in linux) and all(item["status"] == "ok" for item in windows)
    return {"ok": ok, "linux": linux, "windows": windows}


# @beacon[
#   id=oc-managers@collect_view,
#   slice_labels=opc-manager,opc-basic,
#   kind=ast,
#   comment=Assemble the complete read-only Destination 2 operational view across all 10 single-owner sections using Store.reader(raise_on_stale=True) with zero writes, zero Workflowy scraping, and explicit not-known reporting on every failed read.,
# ]
def collect_view(
    *,
    session: str | None = None,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    live: bool = True,
    sub_sessions_fn: Callable[[Room, str], Any] | None = None,
    admission_fn: Callable[[Room, str, str], Any] | None = None,
    wfsize_fn: Callable[[], Any] | None = None,
    census_fn: Callable[[], Any] | None = None,
    archive_dir: str | Path | None = None,
    archive_runner: Callable[..., Any] | None = None,
    registry_path: str | Path | None = None,
    auth_runner: Callable[..., Any] | None = None,
    jobs_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Collect every section of `oc.sh managers` strictly read-only from its single authoritative owner."""
    opened_store, target_room, owned = _open_readonly_room(store, room)
    try:
        caller = read_caller(target_room, session=session, env=env)
        seats = read_standing_seats(target_room, live=live)
        primary_seat = seats["primary"]
        primary_held = primary_seat["status"] == "held" and bool(primary_seat.get("holder"))
        primary_id = str(primary_seat["holder"]) if primary_held else None
        primary_error = primary_seat.get("error")

        dan_waits = read_dan_waits(target_room)
        sub_sessions = read_sub_sessions(
            target_room,
            primary_id,
            primary_error=primary_error,
            live=live,
            sub_sessions_fn=sub_sessions_fn,
        )
        you_may_steer = read_you_may_steer(
            target_room,
            caller,
            primary_id,
            sub_sessions,
            admission_fn=admission_fn,
        )
        open_sessions = read_open_sessions(target_room, live=live)
        workflowy = read_workflowy_status(wfsize_fn=wfsize_fn)
        stores = read_stores_status(census_fn=census_fn)
        archive = read_archive_status(archive_dir=archive_dir, runner=archive_runner)
        sign_in = read_sign_in(target_room, registry_path=registry_path, auth_runner=auth_runner)
        jobs = read_jobs(runner=jobs_runner)

        return {
            "schema": SCHEMA_VERSION,
            "primary_held": primary_held,
            "caller": caller,
            "seats": seats,
            "dan_waits": dan_waits,
            "sub_sessions": sub_sessions,
            "you_may_steer": you_may_steer,
            "open_sessions": open_sessions,
            "workflowy": workflowy,
            "stores": stores,
            "archive": archive,
            "sign_in": sign_in,
            "jobs": jobs,
        }
    finally:
        if owned and opened_store is not None:
            opened_store.close()


def _format_seat_line(entry: Mapping[str, Any]) -> str:
    title = str(entry["role"]).capitalize()
    if entry.get("status") == "not_known":
        bits = [str(entry.get("error") or "not known")]
    elif entry.get("status") == "held":
        snum = entry.get("seat_number")
        num_str = f"#{snum}" if snum is not None else "#?"
        bits = [
            f"held {num_str} by {entry['holder']}",
            f"engine={entry.get('engine') or 'not known'}",
            f"process={entry.get('process') or 'not known'}",
        ]
        if entry.get("close_requested_at") is not None:
            bits.append(f"close_requested={_iso_utc(entry['close_requested_at'])}")
        dl = entry.get("deadline")
        dl_text = dl.get("text", "not known") if isinstance(dl, Mapping) else "not known"
        bits.append(f"deadline={dl_text}")
    else:
        bits = ["unheld"]
        if entry.get("latest_seat_number") is not None:
            bits.append(f"latest=#{entry['latest_seat_number']}")
        elif entry.get("latest_error"):
            bits.append(f"latest={entry['latest_error']}")

    if entry.get("stood_down"):
        sd = entry.get("stand_down") or {}
        bits.append(
            f"stood_down(#{sd.get('seat_number')} by {sd.get('stood_down_by')} at {_iso_utc(sd.get('stood_down_at'))})"
        )
    elif entry.get("stand_down_error"):
        bits.append(f"stand_down={entry['stand_down_error']}")
    return f"{title}: " + " · ".join(bits)


def render(view: Mapping[str, Any]) -> str:
    """Render the complete read-only operational view to plain text."""
    lines: list[str] = []

    caller = view["caller"]
    if caller.get("known"):
        cs = caller.get("session") or {}
        role_txt = cs.get("role") or "not known"
        seat_txt = f" · seat={cs['seat']}" if cs.get("seat") else ""
        lines.append(f"Caller: {caller['id']} ({role_txt}{seat_txt}; via {caller['source']})")
    else:
        cid = f"{caller['id']} · " if caller.get("id") else ""
        lines.append(f"Caller: {cid}{caller.get('error') or 'not known'}")

    seats = view["seats"]
    for role in STANDING_ROLES:
        lines.append(_format_seat_line(seats[role]))

    lines.append(str(view["dan_waits"]["line"]))

    subs = view["sub_sessions"]
    if not subs.get("ok"):
        lines.append(f"Sub-sessions: {subs.get('error') or 'not known'}")
    else:
        sub_items = subs.get("items") or []
        fork_items = subs.get("forks") or []

        def _format_child_row(row: Mapping[str, Any], indent: str) -> str:
            lbl = row["label"] if row.get("label") is not None else "not known"
            sock = row["socket"] if row.get("socket") is not None else "not known"
            dl = row.get("deadline")
            dl_text = dl.get("text", "not known") if isinstance(dl, Mapping) else "not known"
            closed_part = (
                f" · closed at {_iso_utc(row['close_requested_at'])}"
                if row.get("close_requested_at") is not None
                else ""
            )
            return (
                f"{indent}{row['id']} · label={lbl} · socket={sock} · "
                f"process={row.get('process') or 'not known'} · deadline={dl_text}{closed_part}"
            )

        if not sub_items and not fork_items:
            lines.append("Sub-sessions: none")
        else:
            lines.append("Sub-sessions:")
            if not sub_items:
                lines.append("  none")
            else:
                for row in sub_items:
                    lines.append(_format_child_row(row, "  "))
            if fork_items:
                lines.append("  Quick forks:")
                for row in fork_items:
                    lines.append(_format_child_row(row, "    "))

    steer = view["you_may_steer"]
    if steer.get("error"):
        lines.append(f"You may steer: {steer['error']}")
    else:
        steer_items = steer.get("items") or []
        if not steer_items:
            lines.append("You may steer: none (no Manager targets listed)")
        else:
            lines.append("You may steer:")
            for item in steer_items:
                tid = item["target"]
                st = item["status"]
                if st == "not_known":
                    lines.append(f"  {tid}: {item['error']}")
                elif st == "allowed":
                    act = item.get("action") or "deliver"
                    reopen_txt = "; reopen=true" if item.get("reopen") else ""
                    why_txt = f" — {item['why']}" if item.get("why") else ""
                    lines.append(f"  {tid}: allowed ({act}{reopen_txt}){why_txt}")
                else:
                    code_txt = item.get("code") or "refused"
                    why_txt = f": {item['why']}" if item.get("why") else ""
                    instead_txt = f" (instead: {item['instead']})" if item.get("instead") else ""
                    lines.append(f"  {tid}: refused ({code_txt}{why_txt}){instead_txt}")

    open_block = view["open_sessions"]
    if not open_block.get("ok"):
        lines.append(f"Open: {open_block.get('error') or 'not known'}")
    elif not open_block.get("groups"):
        lines.append("Open: none")
    else:
        lines.append(f"Open ({open_block['total']}):")
        for grp in open_block["groups"]:
            grp_items = grp["items"]
            lines.append(f"  {grp['role']} / {grp['engine']} ({len(grp_items)}):")
            for row in grp_items:
                prog = row.get("program") or "none"
                sock = row.get("socket") or "none"
                dl = row.get("deadline")
                dl_text = dl.get("text", "not known") if isinstance(dl, Mapping) else "not known"
                lines.append(
                    f"    {row['id']} · program={prog} · socket={sock} · "
                    f"process={row.get('process') or 'not known'} · deadline={dl_text} · "
                    f"close: {row['close_command']}"
                )

    lines.append(str(view["workflowy"]["line"]))

    stores = view["stores"]
    if stores.get("ok") and isinstance(stores.get("counts"), Mapping):
        c = stores["counts"]
        lines.append(
            f"{stores['line']} (lines={c['lines']}, entries={c['entries']}, "
            f"crossed={c['crossed']}, items={c['items']})"
        )
    else:
        lines.append(str(stores["line"]))

    arch = view["archive"]
    lines.append("Archive:")
    sysd = arch["systemd"]
    if sysd.get("ok"):
        for sline in str(sysd["text"]).splitlines():
            lines.append(f"  {sline}")
    else:
        lines.append(f"  systemd: {sysd.get('error') or 'not known'}")
    rec = arch["receipt"]
    lines.append(f"  receipt: {rec['text']}")

    sign = view["sign_in"]
    lines.append("Sign-in:")
    sel = sign["selection"]
    if sel["status"] == "ok" and isinstance(sel.get("data"), Mapping):
        sd = sel["data"]
        lines.append(
            f"  selection: {sd.get('label')} ({sd.get('identity')}, dir={sd.get('config_dir')}, "
            f"v{sd.get('version')}, selected_at={sd.get('selected_at')})"
        )
    elif sel["status"] == "none_recorded":
        lines.append("  selection: none recorded")
    else:
        lines.append(f"  selection: {sel.get('error') or 'not known'}")
    if sign.get("registry_error"):
        lines.append(f"  folders: {sign['registry_error']}")
    elif not sign.get("folders"):
        lines.append("  folders: none enrolled")
    else:
        for folder in sign["folders"]:
            lbl = folder["label"]
            if folder["status"] == "not_known":
                lines.append(f"  {lbl}: {folder['error']}")
            elif folder["status"] == "ok":
                exp = folder.get("login_expires_at") or "not recorded"
                lines.append(
                    f"  {lbl}: ok ({folder.get('observed_identity')}, "
                    f"plan={folder.get('subscription_type')}, expires={exp})"
                )
            else:
                lines.append(
                    f"  {lbl}: invalid ({folder.get('failure_reason')}; "
                    f"reported={folder.get('observed_identity') or 'none'})"
                )

    jobs = view["jobs"]
    lines.append("Jobs:")
    for item in jobs["linux"]:
        unit = item["unit"]
        if item["status"] != "ok" or not isinstance(item.get("properties"), Mapping):
            lines.append(f"  {unit}: {item.get('error') or 'not known'}")
        else:
            p = item["properties"]
            lines.append(
                f"  {unit}: {p['ActiveState']}/{p['SubState']} result={p['Result']} "
                f"restarts={p['NRestarts']} started={p['ExecMainStartTimestamp']} · "
                f"TimeoutStartUSec={p['TimeoutStartUSec']} · TimeoutStopUSec={p['TimeoutStopUSec']} · "
                f"TimeoutAbortUSec={p['TimeoutAbortUSec']} · RuntimeMaxUSec={p['RuntimeMaxUSec']} · "
                f"WatchdogUSec={p['WatchdogUSec']}"
            )
    for item in jobs["windows"]:
        task = item["task"]
        if item["status"] != "ok" or not isinstance(item.get("fields"), Mapping):
            lines.append(f"  {task}: {item.get('error') or 'not known'}")
        else:
            f = item["fields"]
            lines.append(
                f"  {task}: Status={f['Status']} · Last Run Time={f['Last Run Time']} · "
                f"Last Result={f['Last Result']} · Time Limit={f['Time Limit']}"
            )

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oc.sh managers",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--session",
        help="explicit caller session id (defaults to I-3 session_identity)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the full operational view as one JSON object",
    )
    return parser


# @beacon[
#   id=oc-managers@main,
#   slice_labels=opc-basic,opc-manager,
#   kind=ast,
#   comment=CLI entrypoint for `oc.sh managers [--session <sid>] [--json]`: opens Store.reader(raise_on_stale=True) strictly read-only, renders all 10 single-owner operational sections (seats, Dan waits on, Sub-sessions, You may steer via Unit 4 oc_steer.manager_admission, Open, Workflowy, Stores, Archive, Sign-in, Jobs), exits 0 when role:primary is held, 1 when unheld or unreadable, 2 on invalid args, 75 on StaleBuildError.,
# ]
def main(
    argv: Sequence[str] | None = None,
    *,
    store: Store | None = None,
    room: Room | None = None,
    env: Mapping[str, Any] | None = None,
    live: bool = True,
    sub_sessions_fn: Callable[[Room, str], Any] | None = None,
    admission_fn: Callable[[Room, str, str], Any] | None = None,
    wfsize_fn: Callable[[], Any] | None = None,
    census_fn: Callable[[], Any] | None = None,
    archive_dir: str | Path | None = None,
    archive_runner: Callable[..., Any] | None = None,
    registry_path: str | Path | None = None,
    auth_runner: Callable[..., Any] | None = None,
    jobs_runner: Callable[..., Any] | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.session is not None and not args.session.strip():
        parser.error("--session must be a non-empty session id")

    try:
        view = collect_view(
            session=args.session,
            store=store,
            room=room,
            env=env,
            live=live,
            sub_sessions_fn=sub_sessions_fn,
            admission_fn=admission_fn,
            wfsize_fn=wfsize_fn,
            census_fn=census_fn,
            archive_dir=archive_dir,
            archive_runner=archive_runner,
            registry_path=registry_path,
            auth_runner=auth_runner,
            jobs_runner=jobs_runner,
        )
    except StaleBuildError as exc:
        print(f"oc.sh managers: stale_build: {exc}", file=sys.stderr)
        return EXIT_STALE_BUILD
    except StoreError as exc:
        print(f"oc.sh managers: {_format_exc(exc)}", file=sys.stderr)
        return EXIT_NO_PRIMARY

    if args.json:
        print(json.dumps(view, ensure_ascii=False, indent=2))
    else:
        print(render(view))
    return EXIT_OK if view["primary_held"] else EXIT_NO_PRIMARY


if __name__ == "__main__":
    raise SystemExit(main())
