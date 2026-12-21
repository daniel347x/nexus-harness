#!/usr/bin/env python3
"""Claude Code session CLI and adapter rebuilt for Destination 2 (U3-P18 + §3.7 G7).

- Public `start` delegates strictly to Unit 2's admitted U2-P5 dispatch act; private `_host_launch`
  is called ONLY by Unit 2's U2-P5.
- `status`, `info`, and `socket` read strictly from `Room.session` / `Room.open_sessions` (plus
  `sessions.transcript_path` for `info --tail`, display only, never scanning `~/.claude/projects`).
- `follow-up` enforces Design §3.7 item 5 (G7) over `Room.session(S)` and strict exact-`ids`
  `config/context_profiles.json` lookup (forbidding `match` regexes, `fallback: true`, and code
  defaults; never refusing `not known`), resumes a gone session through U2-P5, and sends via
  `Mail.send`.
- `wait` records an I-10 ring via `Mail.send`.
- `cancel` delegates to `oc_seat.park_session` for everyday close (refusing
  `role == 'manager'`): park first, then the owed engine stop. An already flagged
  row uses that owner's terminal-close stop retry instead.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import datetime
import json
import os
from pathlib import Path
import sys
import uuid
from typing import Any

from claude_headless.client import Client, HostError, HostNotSent, HostReplyLost
from claude_headless.host import SOCKET_PATH
import session_ids


EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_RUNNING = 2
EXIT_CONTEXT = 3
EXIT_ATTENTION = 4
EXIT_UNKNOWN = 5
EXIT_NO_HOST = 6

CONTEXT_PROFILES_PATH = Path(__file__).resolve().parent.parent / "config" / "context_profiles.json"
_WORKER_ROLES = frozenset({
    "worker",
    "helper",
    "seat",
    "base",
    "relay-leg",
    "relay-auditor",
    "desk-run",
    "desk-explain",
    "desk-grill",
    "manager_fork",
    "conductor_fork",
})


class SeatError(RuntimeError):
    """Typed failure raised by Claude CLI / adapter operations."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR, *, code: str | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code


def exact_id(handle: str) -> str:
    """Validate and return canonical `cc-<uuid>`."""
    raw = str(handle or "").strip().strip("`'\"").lower()
    if raw.startswith("cc-"):
        raw = raw[3:]
    try:
        parsed = str(uuid.UUID(raw))
    except ValueError as exc:
        raise SeatError(f"invalid Claude execution id: {handle!r}", EXIT_ERROR, code="invalid_handle") from exc
    if parsed != raw:
        raise SeatError(f"invalid Claude execution id: {handle!r}", EXIT_ERROR, code="invalid_handle")
    return "cc-" + parsed


def new_execution_id() -> str:
    """Mint one fresh `cc-<uuid>` execution id."""
    return "cc-" + str(uuid.uuid4())


def connect(socket_path: str | os.PathLike[str] | None = None, *, wait: bool = True) -> Client:
    """Connect to the local Claude host Unix socket (zero ambient env override)."""
    client = Client(SOCKET_PATH if socket_path is None else socket_path)
    try:
        health = client.request("health", connect_wait=wait)
    except (HostNotSent, HostError, HostReplyLost, OSError) as exc:
        raise SeatError(f"Claude host unavailable: {exc}", EXIT_NO_HOST, code="host_unavailable") from exc
    client.health = health if isinstance(health, dict) else {}
    return client


def _open_room(room: Any = None, store: Any = None) -> tuple[Any, Any]:
    if room is not None:
        return room, None
    from engine.room import Room
    from engine.store import Store

    if store is not None:
        return Room(store), None
    owned = Store.open()
    return Room(owned), owned


def _valid_fraction(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if 0.0 < fval <= 1.0 else None


def _format_context_at(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.datetime.fromtimestamp(float(value), tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "not known"


# @beacon[
#   id=oc-claude@load_strict_context_profile,
#   slice_labels=opc-claude-seats,opc-basic,
#   kind=ast,
#   comment=Read config/context_profiles.json for each G7 lookup and match exact case-insensitive ids on non-fallback rows; validate the returned row's optional refuse as null or a number in (0, 1]. No regex, variant stripping, fallback row or code default supplies policy.,
# ]
def load_strict_context_profile(
    model: str | None,
    *,
    profiles_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Read exact non-fallback policy and validate its optional refusal authority."""
    if not isinstance(model, str) or not model.strip():
        return None
    needle = model.strip().casefold()
    source = CONTEXT_PROFILES_PATH if profiles_path is None else Path(profiles_path)
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != "context-profiles/1":
        raise ValueError(f"{source}: invalid context-profiles/1 schema")
    profiles = data.get("profiles")
    if not isinstance(profiles, list):
        raise ValueError(f"{source}: missing profiles list")
    for row in profiles:
        if not isinstance(row, dict):
            continue
        if row.get("fallback") is True:
            continue
        ids = row.get("ids")
        if not isinstance(ids, list):
            continue
        for item in ids:
            if isinstance(item, str) and item.strip().casefold() == needle:
                refuse = row.get("refuse")
                if refuse is not None and (
                    isinstance(refuse, bool)
                    or not isinstance(refuse, (int, float))
                    or not 0 < refuse <= 1
                ):
                    raise ValueError(f"{source}: refuse must be null or a number in (0, 1]")
                return dict(row)
    return None


# @beacon[
#   id=oc-claude@evaluate_context_guard,
#   slice_labels=opc-claude-seats,opc-basic,
#   kind=ast,
#   comment=Evaluate G7 once from Room facts and exact-ids policy, returning raw profile_window and profile_name: null refuse never refuses any role or stamped target; numeric refuse preserves existing role composition. OpenCode uses live_context.window without a cap; other engines use min(recorded, positive profile_window). Missing facts stay not_known.,
# ]
def evaluate_context_guard(
    session_row: Mapping[str, Any],
    *,
    profiles_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Compose the sole G7 verdict, retaining profile provenance and separate refusal authority."""
    is_opencode = str(session_row.get("engine") or "").strip().lower() == "opencode"
    role = str(session_row.get("role") or "").strip().lower()
    context_target = _valid_fraction(session_row.get("context_target"))

    if is_opencode:
        lc = session_row.get("live_context")
        if not isinstance(lc, Mapping) or lc.get("state") != "measured":
            partial_tokens = lc.get("tokens") if isinstance(lc, Mapping) else None
            partial_window = lc.get("window") if isinstance(lc, Mapping) else None
            partial_at = lc.get("measured_at") if isinstance(lc, Mapping) else None
            partial_model = lc.get("model") if isinstance(lc, Mapping) else None
            raw_reason = lc.get("reason") if isinstance(lc, Mapping) else None
            reason = (
                raw_reason.strip()
                if isinstance(raw_reason, str) and raw_reason.strip()
                else "opencode live_context is not known"
            )
            return {
                "context_tokens": partial_tokens,
                "context_window": partial_window,
                "effective_window": None,
                "context_at": partial_at,
                "model": partial_model,
                "role": role,
                "context_target": context_target,
                "fraction": None,
                "handoff": None,
                "land_by": None,
                "refuse": None,
                "refusal_line": None,
                "profile_window": None,
                "profile_name": None,
                "crossed_line": None,
                "state": "not_known",
                "reason": reason,
            }
        tokens = lc.get("tokens")
        window = lc.get("window")
        context_at = lc.get("measured_at")
        model = lc.get("model")
    else:
        tokens = session_row.get("context_tokens")
        window = session_row.get("context_window")
        context_at = session_row.get("context_at")
        model = session_row.get("model")

    base: dict[str, Any] = {
        "context_tokens": tokens,
        "context_window": window,
        "effective_window": None,
        "context_at": context_at,
        "model": model,
        "role": role,
        "context_target": context_target,
        "fraction": None,
        "handoff": None,
        "land_by": None,
        "refuse": None,
        "refusal_line": None,
        "profile_window": None,
        "profile_name": None,
        "crossed_line": None,
    }

    if not isinstance(model, str) or not model.strip():
        return {**base, "state": "not_known", "reason": "confirmed model is not known"}

    if (
        isinstance(tokens, bool)
        or not isinstance(tokens, int)
        or tokens < 0
        or isinstance(window, bool)
        or not isinstance(window, int)
        or window <= 0
    ):
        return {**base, "state": "not_known", "reason": "context_tokens or context_window is not known"}

    profile = load_strict_context_profile(model if isinstance(model, str) else None, profiles_path=profiles_path)
    prof_win = profile.get("window") if profile else None
    profile_window = (
        prof_win if isinstance(prof_win, int) and not isinstance(prof_win, bool) and prof_win > 0 else None
    )
    base.update(
        profile_window=profile_window,
        profile_name=profile.get("name") if profile else None,
    )
    effective_window = min(window, profile_window) if not is_opencode and profile_window is not None else window

    prof_conductor = _valid_fraction(profile.get("conductor")) if profile else None
    prof_handoff = _valid_fraction(profile.get("handoff")) if profile else None
    prof_land_by = _valid_fraction(profile.get("land_by")) if profile else None
    refuse_raw = _valid_fraction(profile.get("refuse")) if profile else None
    refusal_line = None

    if role == "conductor":
        handoff = context_target if context_target is not None else prof_conductor
        land_by = handoff if refuse_raw is not None else prof_land_by
        if refuse_raw is not None:
            refusal_line = handoff
    elif role in _WORKER_ROLES:
        handoff = prof_handoff
        land_by = context_target if context_target is not None else prof_land_by
        if refuse_raw is not None:
            refusal_line = context_target if context_target is not None else refuse_raw
    else:
        handoff = context_target if context_target is not None else prof_handoff
        land_by = prof_land_by
        if refuse_raw is not None:
            land_by = max(context_target, prof_land_by) if context_target is not None and prof_land_by is not None else (
                context_target if context_target is not None else prof_land_by
            )
            refusal_line = max(context_target, refuse_raw) if context_target is not None else refuse_raw

    fraction = tokens / effective_window
    base.update(
        effective_window=effective_window,
        fraction=fraction,
        handoff=handoff,
        land_by=land_by,
        refuse=refuse_raw,
        refusal_line=refusal_line,
    )

    if land_by is None and handoff is None and refusal_line is None:
        reason = (
            f"model {model!r} has no exact ids row in config/context_profiles.json"
            if profile is None
            else f"no threshold declared for role {role!r}"
        )
        return {**base, "state": "not_known", "reason": reason}

    if refusal_line is not None and fraction >= refusal_line:
        return {**base, "state": "refuse", "crossed_line": refusal_line, "reason": "context_target_crossed"}
    if refuse_raw is None and land_by is not None and fraction >= land_by:
        return {**base, "state": "warn", "crossed_line": land_by, "reason": "land_by_crossed"}
    if handoff is not None and fraction >= handoff:
        return {**base, "state": "warn", "crossed_line": handoff, "reason": "handoff_line_crossed"}
    return {**base, "state": "ok", "reason": None}


# @beacon[
#   id=oc-claude@format_context_status,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=The only supported-window formatter: call evaluate_context_guard once and read profile_window and profile_name from that reading without another profile lookup. Keep supported_window distinct from effective_window and recorded size, and label crossed advice or refusal lines from the verdict.,
# ]
def format_context_status(
    session_row: Mapping[str, Any],
    *,
    profiles_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Label recorded, supported and effective sizes from one guard evaluation."""
    reading = evaluate_context_guard(session_row, profiles_path=profiles_path)
    recorded = reading["context_window"]
    profile_window = reading["profile_window"]
    is_opencode = str(session_row.get("engine") or "").strip().lower() == "opencode"
    if is_opencode:
        supported = recorded
        lc = session_row.get("live_context")
        basis = lc.get("window_basis") if isinstance(lc, Mapping) else None
        source = f"room.session(live_context:{basis})" if basis else "room.session(live_context)"
    elif profile_window is not None:
        supported = profile_window
        source = reading["profile_name"]
    else:
        supported = recorded
        source = "sessions.context_window"
    state = reading["state"]
    used = reading["context_tokens"]
    effective = reading["effective_window"]
    if state == "not_known" or effective is None or reading["fraction"] is None:
        text = f"context: not known ({reading['reason']})"
    elif supported != recorded:
        text = (
            f"context: {used:,} / {effective:,} ({reading['fraction']:.0%})"
            f" · supported window {supported:,} ({source}) · recorded engine size {recorded:,}"
        )
    else:
        text = f"context: {used:,} / supported window {supported:,} ({source}) ({reading['fraction']:.0%})"
    line = reading["crossed_line"]
    if state == "warn" and line is not None:
        line_name = "strong-landing" if reading["reason"] == "land_by_crossed" else "handoff"
        text += f" · at or past its {line_name} line ({line:.0%}) (advice, not a refusal)"
    elif state == "refuse":
        text += f" · past its refusal line ({line:.0%})"
    return {
        **reading, "recorded_window": recorded, "supported_window": supported,
        "source": source, "guard_state": state, "text": text,
    }


# @beacon[
#   id=oc-claude@enforce_context_guard,
#   slice_labels=opc-claude-seats,opc-basic,
#   kind=ast,
#   comment=Apply evaluate_context_guard for follow_up: obey its refuse state with context_target_crossed exit 3 unless --force, cite crossed_line as the refusal line, and label warnings as advice. Let not_known send; never repeat threshold math.,
# ]
def enforce_context_guard(
    eid: str,
    session_row: Mapping[str, Any],
    *,
    force: bool = False,
    profiles_path: str | os.PathLike[str] | None = None,
    out: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Apply the evaluator's state, without another threshold comparison; not_known never refuses."""
    reading = evaluate_context_guard(session_row, profiles_path=profiles_path)
    state = reading["state"]
    if state == "not_known":
        out(f"context: not known ({reading.get('reason') or 'missing reading'})")
        return reading
    fill = f"{reading['context_tokens']:,} / {reading['effective_window']:,} ({reading['fraction']:.0%})"
    when = _format_context_at(reading.get("context_at"))
    if state == "refuse" and not force:
        line = reading["crossed_line"]
        raise SeatError(
            f"context_target_crossed: {eid} fill {fill} as of {when} past its refusal line ({line:.0%}); "
            "pass --force to send anyway",
            EXIT_CONTEXT,
            code="context_target_crossed",
        )
    if state in ("warn", "refuse"):
        line = reading["crossed_line"]
        line_name = "refusal" if state == "refuse" else (
            "strong-landing" if reading["reason"] == "land_by_crossed" else "handoff"
        )
        suffix = " (--force passed)" if state == "refuse" else " (advice, not a refusal)"
        out(f"⚠️  {eid}: fill {fill} as of {when} at or past its {line_name} line ({line:.0%}){suffix}")
    return reading


# @beacon[
#   id=oc-claude@_host_launch,
#   slice_labels=opc-claude-seats,opc-host-core,
#   kind=ast,
#   comment=Private internal Claude host launch adapter called strictly by Unit 2 U2-P5 after admission; forwards admitted parameters to host launch with zero deliver, preconditions, or legacy gates.,
# ]
def _host_launch(*, host: Any = None, **params: Any) -> dict[str, Any]:
    """Internal adapter called ONLY by Unit 2's admitted U2-P5 act."""
    conn = host if host is not None else connect(wait=True)
    result = conn.call("launch", **params)
    if not isinstance(result, dict):
        raise SeatError("malformed Claude host launch reply", EXIT_UNKNOWN, code="malformed_reply")
    return result


# @beacon[
#   id=oc-claude@start,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Public Claude start maps prompt, effort, and context_target to the real oc_seat.dispatch_two_tx body, variant, and target arguments, using one Store/Room and M1 key; admission and birth remain with U2-P5.,
# ]
def start(
    *,
    model: str,
    effort: str = "high",
    role: str = "worker",
    cwd: str,
    prompt: str = "",
    system_prompt: str = "",
    socket: str | None = None,
    program: str | None = None,
    parent: str | None = None,
    context_target: float | None = None,
    agent: str | None = None,
    store: Any = None,
    room: Any = None,
    m1_key: str | None = None,
    dispatcher: Callable[..., dict[str, Any]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Map the public Claude arguments onto the real U2-P5 two-transaction dispatch act."""
    if context_target is not None:
        if _valid_fraction(context_target) is None:
            raise SeatError(
                f"invalid_argument: context_target must satisfy 0 < v <= 1, got {context_target!r}",
                EXIT_ERROR,
                code="invalid_argument",
            )
    if dispatcher is None:
        import oc_seat

        dispatcher = oc_seat.dispatch_two_tx
    active_room, owned_store = _open_room(room, store)
    active_store = store if store is not None else active_room.store
    try:
        return dispatcher(
            store=active_store,
            room=active_room,
            engine="claude",
            model=model,
            requested_model=model,
            variant=effort,
            role=role,
            cwd=cwd,
            body=prompt,
            m1_key=m1_key or f"claude-start:{uuid.uuid4().hex}",
            system_prompt=system_prompt,
            socket=socket,
            program=program,
            parent=parent,
            target=context_target,
            agent=agent,
            **extra,
        )
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc-claude@status,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read one Claude session's status strictly from Room.session(S) without legacy cards or host state RPC.,
# ]
def status(execution_id: str, *, room: Any = None, store: Any = None) -> dict[str, Any]:
    """Return `Room.session(eid)` facts for one Claude session."""
    eid = exact_id(execution_id)
    active_room, owned_store = _open_room(room, store)
    try:
        ans = active_room.session(eid)
    finally:
        if owned_store is not None:
            owned_store.close()
    if not isinstance(ans, dict) or not ans.get("ok"):
        code = ans.get("code") if isinstance(ans, dict) else "room_error"
        msg = ans.get("message") if isinstance(ans, dict) else "Room.session failed"
        raise SeatError(f"{eid}: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
    return dict(ans["data"])


# @beacon[
#   id=oc-claude@info,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Display Room.session(S) facts with confirmed model separate from an unconfirmed requested_model; optional transcript tail reads only sessions.transcript_path.,
# ]
def info(
    execution_id: str,
    *,
    tail: int = 0,
    room: Any = None,
    store: Any = None,
    out: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Print confirmed facts, explicitly label an unconfirmed model request, and optionally tail the recorded transcript."""
    data = status(execution_id, room=room, store=store)
    eid = data["id"]
    bits = [
        f"role={data.get('role') or '?'}",
        f"process={data.get('process') or 'not known'}",
        f"gen={data.get('generation')}",
        f"socket={data.get('socket') or '—'}",
    ]
    if data.get("program"):
        bits.append(f"program={data['program']}")
    if data.get("model"):
        bits.append(f"model={data['model']}")
    elif data.get("requested_model"):
        bits.append(f"requested_model={data['requested_model']}")
    if data.get("login"):
        bits.append(f"login={data['login']}")
    if data.get("engine_session_id"):
        bits.append(f"native={data['engine_session_id']}")
    if data.get("close_requested_at") is not None:
        bits.append("close_requested")
    out(f"{eid} · " + " · ".join(bits))
    if tail and tail > 0:
        tpath = data.get("transcript_path")
        if isinstance(tpath, str) and tpath.strip():
            path = Path(tpath)
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                out("---")
                out(text[-tail:])
            else:
                out(f"   (transcript not present at {tpath})")
        else:
            out("   (transcript_path not recorded)")
    return data


# @beacon[
#   id=oc-claude@follow_up,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Enforce G7 on Room facts then send via real Mail with steering delivery by default and explicit queue preserved; a gone or parked session resumes through oc_seat.resume_session(sid, expect_generation) (parked: its stop guard, then next_generation unparks) with the same Store/Room/host/env before the follow-up.,
# ]
def follow_up(
    execution_id: str,
    prompt: str,
    *,
    force: bool = False,
    delivery: str = "steer",
    key: str | None = None,
    room: Any = None,
    store: Any = None,
    mail: Any = None,
    host: Any = None,
    resumer: Callable[..., dict[str, Any]] | None = None,
    env: Mapping[str, Any] | None = None,
    profiles_path: str | os.PathLike[str] | None = None,
    out: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Enforce G7, resume a gone session through the integrated U2-P5 interface, then send through Mail."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise SeatError("follow-up prompt must be non-empty", EXIT_ERROR, code="invalid_argument")
    eid = exact_id(execution_id)

    from engine.msg.store import Mail
    from engine.room import Room
    from engine.store import Store

    owned_store = None
    active_store = store
    if active_store is None and (room is None or mail is None):
        owned_store = Store.open()
        active_store = owned_store
    active_room = room if room is not None else Room(active_store)
    active_mail = mail if mail is not None else Mail(active_store)

    try:
        ans = active_room.session(eid)
        if not isinstance(ans, dict) or not ans.get("ok"):
            code = ans.get("code") if isinstance(ans, dict) else "room_error"
            msg = ans.get("message") if isinstance(ans, dict) else "Room.session failed"
            raise SeatError(f"{eid}: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
        row = dict(ans["data"])
        if str(row.get("role") or "").lower() == "manager":
            raise SeatError(f"{eid} is a Manager session; scripts do not follow up on it", EXIT_ERROR, code="manager_refused")
        if row.get("close_requested_at") is not None:
            raise SeatError(f"{eid} already has close requested", EXIT_ERROR, code="already_closed")

        guard = enforce_context_guard(eid, row, force=force, profiles_path=profiles_path, out=out)

        resumed = False
        # A parked row (spec [ap:8A9S5O] rev 14) resumes through the same act: its parked stop guard, then the
        # next_generation that unparks; a gone process resumes as before.
        if row.get("process") == "gone" or row.get("parked_reason") is not None:
            resume_fn = resumer
            if resume_fn is None:
                import oc_seat

                resume_fn = oc_seat.resume_session
            resume_fn(
                sid=eid, expect_generation=row.get("generation"),
                store=active_store, room=active_room, host=host, env=env,
            )
            resumed = True

        msg_key = key or f"follow-up:{eid}:{uuid.uuid4().hex[:12]}"
        sent_row, created = active_mail.send(
            kind="steer",
            to=eid,
            body=prompt,
            wake="now",
            delivery=delivery,
            key=msg_key,
            env=env,
        )
        return {
            "execution_id": eid,
            "message": sent_row,
            "created": created,
            "resumed": resumed,
            "context": guard,
        }
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc-claude@wait,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Record an I-10 ring through real Mail with its steering delivery default for the I-3 caller: gone:<sid> for a Claude execution id or covered:<mid> for a numeric message id (also accepting M-<mid>); no polling.,
# ]
def wait(
    execution_id: str | int,
    *,
    store: Any = None,
    mail: Any = None,
    key: str | None = None,
    env: Mapping[str, Any] | None = None,
    out: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Record a session-gone or message-covered ring for the current I-3 caller."""
    from engine import identity as engine_identity
    from engine.msg.store import Mail
    from engine.store import Store

    raw = str(execution_id).strip()
    message_number = raw.removeprefix("M-")
    if message_number.isdigit() and int(message_number) > 0:
        target = str(int(message_number))
        wake = f"covered:{target}"
        target_result = {"message_id": int(target)}
    else:
        target = exact_id(raw)
        wake = f"gone:{target}"
        target_result = {"execution_id": target}
    caller_sid = engine_identity.session_identity(os.environ if env is None else env)
    owned_store = Store.open() if (store is None and mail is None) else None
    active_mail = mail if mail is not None else Mail(store if store is not None else owned_store)
    try:
        ring_key = key or f"wait:{caller_sid}:{target}:{uuid.uuid4().hex[:12]}"
        row, created = active_mail.send(
            kind="ring",
            to=caller_sid,
            body=f"wait:{target}",
            wake=wake,
            key=ring_key,
            env=env,
        )
        out(f"🔔 ring M-{row['id']} recorded on {target} for {caller_sid}")
        return {**target_result, "ring": row, "created": created}
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc-claude@sessions_on_socket,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read open Claude sessions on one socket strictly from bounded Room.open_sessions(engine='claude', socket=AP).,
# ]
def sessions_on_socket(socket: str, *, room: Any = None, store: Any = None) -> list[dict[str, Any]]:
    """Return open Claude sessions on `socket` strictly from Room.open_sessions."""
    active_room, owned_store = _open_room(room, store)
    try:
        ans = active_room.open_sessions(engine="claude", socket=socket)
    finally:
        if owned_store is not None:
            owned_store.close()
    if not isinstance(ans, dict) or not ans.get("ok"):
        code = ans.get("code") if isinstance(ans, dict) else "room_error"
        msg = ans.get("message") if isinstance(ans, dict) else "Room.open_sessions failed"
        raise SeatError(f"Room.open_sessions failed: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
    return list(ans.get("items") or [])


# @beacon[
#   id=oc-claude@cancel,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Everyday-close door for one non-Manager Claude session (spec [ap:8A9S5O] rev 14): refuses role manager, then delegates to the one everyday-close module oc_seat.park_session under I-3 (park everyday committed first, wait_for_no_passing, the owed host stop validated as already_absent/orphans_ended; a flagged row is the Defect-3 close_session stop retry). Never calls request_close itself.,
# ]
def cancel(
    execution_id: str,
    note: str = "",
    *,
    store: Any = None,
    host: Any = None,
    by: str | None = None,
    env: Mapping[str, Any] | None = None,
    out: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Everyday-close one non-Manager Claude session through oc_seat.park_session; never close a Manager."""
    from engine.room import Room
    from engine.store import Store
    import oc_seat

    eid = exact_id(execution_id)
    owned_store = Store.open() if store is None else None
    active_store = owned_store if owned_store is not None else store
    try:
        ans = Room(active_store).session(eid)
        if not isinstance(ans, dict) or not ans.get("ok"):
            code = ans.get("code") if isinstance(ans, dict) else "room_error"
            msg = ans.get("message") if isinstance(ans, dict) else "Room.session failed"
            raise SeatError(f"{eid}: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
        row = ans["data"]
        if str(row.get("role") or "").lower() == "manager":
            raise SeatError(f"{eid} is a Manager session; cancel refuses Manager close", EXIT_ERROR, code="manager_refused")
        conn = host if host is not None else connect(wait=True)
        try:
            res = oc_seat.park_session(eid, store=active_store, host=conn, env=env, by=by)
        except oc_seat.EngineStopFailed as exc:
            raise SeatError(f"Claude host close_session did not stop {eid}: {exc.code}: {exc}", EXIT_ERROR, code=exc.code) from None
        out(f"🛑 {eid} closed" + (f" ({note.strip()})" if note.strip() else ""))
        return {"execution_id": eid, **res}
    finally:
        if owned_store is not None:
            owned_store.close()

def _add_prose_flag(parser: argparse.ArgumentParser, flag: str, *, help_text: str) -> None:
    name = flag.lstrip("-").replace("-", "_")
    parser.add_argument(flag, dest=name, default=None, help=help_text)
    parser.add_argument(f"{flag}-file", dest=f"{name}_file", default=None, help=f"read {flag} from file ('-' for stdin)")


def _read_prose_flag(args: argparse.Namespace, name: str) -> str:
    inline = getattr(args, name, None)
    fpath = getattr(args, f"{name}_file", None)
    if inline is not None and fpath is not None:
        raise SeatError(f"pass either --{name.replace('_', '-')} or --{name.replace('_', '-')}-file, not both")
    if fpath is not None:
        return sys.stdin.read() if fpath == "-" else Path(fpath).read_text(encoding="utf-8")
    return inline or ""


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("start", help="start a Claude session through Unit 2 U2-P5")
    s.add_argument("--agent", default=None)
    s.add_argument("--model", required=True)
    s.add_argument("--variant", default="high")
    s.add_argument("--role", required=True)
    s.add_argument("--cwd", required=True)
    _add_prose_flag(s, "--prompt", help_text="first input message")
    _add_prose_flag(s, "--system-prompt", help_text="system prompt")
    s.add_argument("--socket", default=None)
    s.add_argument("--program", default=None)
    s.add_argument("--parent", default=None)
    s.add_argument("--target", type=float, default=None)

    st = sub.add_parser("status", help="print Room.session JSON")
    st.add_argument("id")

    inf = sub.add_parser("info", help="print Room.session summary and optional transcript tail")
    inf.add_argument("id")
    inf.add_argument("--tail", type=int, default=0)

    fu = sub.add_parser("follow-up", help="send one follow-up via Mail.send with G7 context guard")
    fu.add_argument("id")
    _add_prose_flag(fu, "--prompt", help_text="follow-up text")
    fu.add_argument("--force", action="store_true", help="override G7 context-target guard")
    fu.add_argument("--delivery", choices=("queue", "steer"), default="steer")

    w = sub.add_parser("wait", help="record an I-10 ring on the session")
    w.add_argument("id")

    c = sub.add_parser("cancel", help="park a non-Manager Claude session everyday")
    c.add_argument("id")
    _add_prose_flag(c, "--note", help_text="close reason note")

    so = sub.add_parser("socket", help="list open Claude sessions on one socket via Room")
    so.add_argument("socket")

    he = sub.add_parser("health", help="print Claude host health")
    he.add_argument("--json", action="store_true")

    ro = sub.add_parser("route", help="print backend_for route without deciding state")
    ro.add_argument("agent_or_model")

    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "start":
            res = start(
                model=args.model,
                effort=args.variant,
                role=args.role,
                cwd=args.cwd,
                prompt=_read_prose_flag(args, "prompt"),
                system_prompt=_read_prose_flag(args, "system_prompt"),
                socket=args.socket,
                program=args.program,
                parent=args.parent,
                context_target=args.target,
                agent=args.agent,
            )
            print(json.dumps(res, ensure_ascii=False, default=str))
            return EXIT_DONE
        if args.cmd == "status":
            print(json.dumps(status(args.id), ensure_ascii=False, indent=2, default=str))
            return EXIT_DONE
        if args.cmd == "info":
            info(args.id, tail=args.tail)
            return EXIT_DONE
        if args.cmd == "follow-up":
            res = follow_up(args.id, _read_prose_flag(args, "prompt"), force=args.force, delivery=args.delivery)
            print(json.dumps(res, ensure_ascii=False, default=str))
            return EXIT_DONE
        if args.cmd == "wait":
            wait(args.id)
            return EXIT_DONE
        if args.cmd == "cancel":
            cancel(args.id, _read_prose_flag(args, "note"))
            return EXIT_DONE
        if args.cmd == "socket":
            rows = sessions_on_socket(args.socket)
            if not rows:
                print(f"(no open Claude sessions on {args.socket})")
            for row in rows:
                print(f"{row['id']} · {row.get('role') or '?'} · process={row.get('process') or 'not known'}")
            return EXIT_DONE
        if args.cmd == "health":
            health = connect(wait=False).health
            print(json.dumps(health, ensure_ascii=False, indent=2, default=str))
            return EXIT_DONE
        if args.cmd == "route":
            import oc_backend

            print(oc_backend.backend_for(args.agent_or_model))
            return EXIT_DONE
    except SeatError as exc:
        print(f"ERROR ({exc.code or 'seat_error'}): {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130
    return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
