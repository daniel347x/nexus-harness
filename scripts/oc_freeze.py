#!/usr/bin/env python3
"""Workflowy freeze, pin, live-session, and verified archival-delete client.

First-class NEXUS freeze register and Room (engine.sqlite3) authority only:
  - oc.sh freeze "[ap:X]" ... --basis CODE [--basis-ref "[ap:REF]"]
  - oc.sh unfreeze "[ap:X]" ... --reason TEXT
  - oc.sh pin | unpin "[ap:X]" ... --reason TEXT
  - oc.sh frozen "[ap:PROG]" [--all] [--json]
  - oc.sh release "[ap:PROG]" --reason TEXT [--revoke] [--json]

Every --reason also accepts --reason-file FILE ('-' for stdin). Mutating CLI
commands attest their caller strictly through I-3 (session_identity and
check_caller). Loud writer-at-the-act helpers freeze_node and pin_node raise
on every refusal or failure.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
from typing import Any, Mapping, Sequence

UNKNOWN_VERB = "unknown_operation"
UNKNOWN_PARAMETER = "forbidden_parameter"
DEFAULT_FROZEN_SHOW = 20

_PROGRAM_AP_RE = re.compile(
    r"^(?:\[ap:([A-Za-z0-9]{6})\]|ap:([A-Za-z0-9]{6})|([A-Za-z0-9]{6}))$",
    re.ASCII,
)
_ARCHIVE_REFUSAL_CODES = frozenset({
    "frozen_target",
    "pinned_target",
    "export_mismatch",
    UNKNOWN_PARAMETER,
    UNKNOWN_VERB,
})


# -----------------------------------------------------------------------------
# Named errors
# -----------------------------------------------------------------------------


class FreezeUnavailable(RuntimeError):
    """The running NEXUS daemon does not implement this node freeze verb."""

    def __init__(self, verb: str) -> None:
        self.verb = verb
        super().__init__(f"the daemon has no node.{verb} yet")


class FreezeRefused(RuntimeError):
    """A loud freeze_node or pin_node write was refused or not confirmed."""

    def __init__(self, verb: str, handle: str, reason: str, reply: dict[str, Any] | None = None) -> None:
        self.verb = verb
        self.handle = handle
        self.reason = reason
        self.reply = reply
        super().__init__(f"node.{verb} refused for {handle}: {reason}")


class ArchiveRefused(RuntimeError):
    """Archival delete refused fail-closed; nothing was deleted."""


class LiveSessionsError(RuntimeError):
    """Room could not be opened or returned a non-not_found error."""


# -----------------------------------------------------------------------------
# Shared helpers
# -----------------------------------------------------------------------------


def _canonical_program(value: Any) -> str:
    """Normalize a 6-char program AP handle to '[ap:CORE]', or raise ValueError."""
    if not isinstance(value, str):
        raise ValueError(f"malformed program handle: {value!r}")
    match = _PROGRAM_AP_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"malformed program handle: {value!r}")
    core = next(part for part in match.groups() if part)
    return f"[ap:{core.upper()}]"


def _program_core(value: Any) -> str:
    if isinstance(value, str):
        match = _PROGRAM_AP_RE.fullmatch(value.strip())
        if match is not None:
            return next(part for part in match.groups() if part).upper()
    return str(value)


def _require_non_empty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _handles(handles: str | Sequence[str]) -> list[str]:
    return [handles] if isinstance(handles, str) else [str(h) for h in handles]


def _error_dict(reply: Any) -> dict[str, Any]:
    if not isinstance(reply, dict):
        return {}
    error = reply.get("error")
    if not isinstance(error, dict):
        return {}
    data = error.get("data")
    if isinstance(data, dict) and isinstance(data.get("code"), str) and data["code"]:
        return data
    return error


def error_code(reply: Any) -> str | None:
    """Extract the structured NEXUS error code from a decoded reply dict, or None."""
    err = _error_dict(reply)
    code = err.get("code")
    return code if isinstance(code, str) and code else None


def _parse_reply(family: str, verb: str, text: Any) -> dict[str, Any]:
    try:
        reply = json.loads(text)
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"{family}.{verb}: unreadable reply: {str(text)[:300]}") from error
    if not isinstance(reply, dict):
        raise RuntimeError(f"{family}.{verb}: unexpected reply: {str(text)[:300]}")
    return reply


def _refusal_reason(reply: dict[str, Any]) -> str:
    detail = reply.get("detail") if isinstance(reply.get("detail"), dict) else {}
    refused = detail.get("refused")
    if isinstance(refused, list) and refused:
        parts = []
        for item in refused:
            if isinstance(item, dict):
                who = item.get("handle") or item.get("root") or "?"
                why = item.get("reason") or item.get("detail") or "refused"
                extra = f": {item['detail']}" if item.get("reason") and item.get("detail") else ""
                parts.append(f"{who}: {why}{extra}")
            else:
                parts.append(str(item))
        return "; ".join(parts)
    err = _error_dict(reply)
    if err:
        code = err.get("code")
        msg = err.get("message")
        if code and msg:
            return f"{code}: {msg}"
        return str(code or msg or json.dumps(err, ensure_ascii=False)[:200])
    if reply.get("error") is not None:
        return json.dumps(reply["error"], ensure_ascii=False)[:200]
    return f"unconfirmed reply (success={reply.get('success')!r})"


class _SnapshotCursor:
    """Minimal read-only cursor adapting ReadSnapshot.read for check_caller."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _SnapshotTx:
    """Minimal read-only Tx adapter over Store.read_snapshot() for check_caller."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


# -----------------------------------------------------------------------------
# NEXUS freeze-family client
# -----------------------------------------------------------------------------


# @beacon[
#   id=oc-freeze@call,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Single companion client for NEXUS node freeze-family verbs; decodes JSON replies and raises FreezeUnavailable on unknown_operation.,
# ]
async def call(wf: Any, verb: str, params: dict[str, Any]) -> dict[str, Any]:
    """Invoke one NEXUS node freeze-family verb and return its decoded dict reply."""
    text = await wf.call("node", verb, params)
    reply = _parse_reply("node", verb, text)
    if error_code(reply) == UNKNOWN_VERB:
        raise FreezeUnavailable(verb)
    return reply


async def freeze(
    wf: Any,
    handles: str | Sequence[str],
    *,
    basis: str,
    basis_ref: str | None = None,
    by: str,
) -> dict[str, Any]:
    return await call(
        wf,
        "freeze",
        {"handles": _handles(handles), "basis": basis, "basis_ref": basis_ref, "by": by},
    )


async def unfreeze(
    wf: Any,
    handles: str | Sequence[str],
    *,
    reason: str,
    by: str,
) -> dict[str, Any]:
    return await call(wf, "unfreeze", {"handles": _handles(handles), "reason": reason, "by": by})


async def pin(
    wf: Any,
    handles: str | Sequence[str],
    *,
    reason: str,
    by: str,
    unpin: bool = False,
) -> dict[str, Any]:
    return await call(
        wf,
        "unpin" if unpin else "pin",
        {"handles": _handles(handles), "reason": reason, "by": by},
    )


async def status(wf: Any, handle: str | None = None) -> dict[str, Any]:
    return await call(wf, "freeze.status", {"handle": handle} if handle else {})


# @beacon[
#   id=oc-freeze@enclosing_frozen_others,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=The one reading of node.freeze.status's enclosing_frozen_roots for a node: NEXUS reports the frozen roots on the node's ancestry root-to-node inclusive (freeze_state.frozen_chain), so a frozen root lists itself; this returns only the other frozen roots that enclose it.,
# ]
def enclosing_frozen_others(status_reply: Mapping[str, Any], node_id: str) -> list[str]:
    return [
        str(root) for root in (status_reply.get("enclosing_frozen_roots") or ())
        if str(root) != str(node_id)
    ]


async def verify(wf: Any, handles: str | Sequence[str]) -> dict[str, Any]:
    return await call(wf, "freeze.verify", {"handles": _handles(handles)})


async def release(
    wf: Any,
    program: str,
    *,
    by: str,
    reason: str,
    revoke: bool = False,
) -> dict[str, Any]:
    verb = "freeze.release_revoked" if revoke else "freeze.release"
    return await call(wf, verb, {"program": program, "by": by, "reason": reason})


# -----------------------------------------------------------------------------
# Loud writer-at-the-act helpers (O19)
# -----------------------------------------------------------------------------


# @beacon[
#   id=oc-freeze@freeze_node,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Loud writer-at-the-act freeze helper requiring handle, attested actor, and reason; propagates transport and unavailable errors and raises FreezeRefused on any refusal or unconfirmed reply.,
# ]
async def freeze_node(
    wf: Any,
    handle: str,
    *,
    actor: str,
    reason: str,
    basis: str | None = None,
    basis_ref: str | None = None,
) -> dict[str, Any]:
    """Freeze one node loudly with an explicit attested actor; zero swallows."""
    target = _require_non_empty(handle, "handle")
    who = _require_non_empty(actor, "actor")
    why = _require_non_empty(reason, "reason")
    basis_val = _require_non_empty(basis, "basis") if basis is not None else why
    reply = await freeze(wf, [target], basis=basis_val, basis_ref=basis_ref, by=who)
    detail = reply.get("detail") if isinstance(reply.get("detail"), dict) else {}
    if reply.get("error") or reply.get("success") is not True or detail.get("refused"):
        raise FreezeRefused("freeze", target, _refusal_reason(reply), reply=reply)
    return reply


# @beacon[
#   id=oc-freeze@pin_node,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Loud writer-at-the-act pin helper requiring handle, attested actor, and reason; propagates transport and unavailable errors and raises FreezeRefused on any refusal or unconfirmed reply.,
# ]
async def pin_node(
    wf: Any,
    handle: str,
    *,
    actor: str,
    reason: str,
) -> dict[str, Any]:
    """Pin one node loudly with an explicit attested actor; zero swallows."""
    target = _require_non_empty(handle, "handle")
    who = _require_non_empty(actor, "actor")
    why = _require_non_empty(reason, "reason")
    reply = await pin(wf, [target], reason=why, by=who, unpin=False)
    detail = reply.get("detail") if isinstance(reply.get("detail"), dict) else {}
    if reply.get("error") or reply.get("success") is not True or detail.get("refused"):
        raise FreezeRefused("pin", target, _refusal_reason(reply), reply=reply)
    return reply


# -----------------------------------------------------------------------------
# Unconditional verified_export archival delete
# -----------------------------------------------------------------------------


async def check_frozen(wf: Any, roots: Sequence[str]) -> dict[str, Any]:
    """Verify every frozen root answers equal to node.freeze.verify, else raise ArchiveRefused."""
    unique = sorted({str(r) for r in roots if str(r).strip()})
    try:
        reply = await verify(wf, unique)
    except FreezeUnavailable as error:
        raise ArchiveRefused(f"{error}: frozen material is never deleted unverified") from None
    if reply.get("success") is not True:
        raise ArchiveRefused(
            f"freeze.verify failed: {json.dumps(reply.get('error'), ensure_ascii=False)[:200]}"
        )
    answers: dict[str, Any] = {}
    for result in reply.get("results") or ():
        if not isinstance(result, dict):
            continue
        for key in (result.get("root"), result.get("handle")):
            if key:
                answers[str(key)] = result.get("answer")
    bad = [f"{root[:8]} {answers.get(root) or 'no answer'}" for root in unique if answers.get(root) != "equal"]
    if bad:
        raise ArchiveRefused("freeze.verify does not answer equal (" + "; ".join(bad) + ")")
    return reply


async def _require_unconditional_verified_export(wf: Any) -> dict[str, Any]:
    """Gate archival delete on system.ping advertising unconditional node.delete.verified_export v>=1."""
    text = await wf.call("system", "ping", {})
    try:
        reply = json.loads(text)
    except (TypeError, ValueError):
        raise ArchiveRefused("nexus_unconditional_verified_export_required") from None
    if not isinstance(reply, dict) or reply.get("ok") is not True or reply.get("error"):
        raise ArchiveRefused("nexus_unconditional_verified_export_required")
    caps = reply.get("capabilities")
    cap = caps.get("node.delete.verified_export") if isinstance(caps, dict) else None
    if not isinstance(cap, dict):
        raise ArchiveRefused("nexus_unconditional_verified_export_required")
    version = cap.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ArchiveRefused("nexus_unconditional_verified_export_required")
    if cap.get("unconditional") is not True:
        raise ArchiveRefused("nexus_unconditional_verified_export_required")
    return cap


# @beacon[
#   id=oc-freeze@archive_delete,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Fail-closed archival node.delete requiring verified export: gates on system.ping unconditional node.delete.verified_export capability version >= 1, checks NEXUS freeze.status pins and register integrity plus check_frozen and oc_export.checkpoint, and maps daemon refusals to ArchiveRefused without retrying.,
# ]
async def archive_delete(wf: Any, handle: str, *, export: Any) -> dict[str, Any]:
    """Delete one archived subtree only with a verified export and unconditional NEXUS enforcement."""
    export_path = "" if export is None else str(export).strip()
    if not export_path:
        raise ArchiveRefused("verified_export_required: archival node.delete requires a verified export file")

    await _require_unconditional_verified_export(wf)

    try:
        st = await status(wf, handle)
    except FreezeUnavailable as error:
        raise ArchiveRefused(f"{error}: freeze register check required before archival delete") from None
    if st.get("success") is not True:
        raise ArchiveRefused(
            f"freeze.status failed: {json.dumps(st.get('error'), ensure_ascii=False)[:200]}"
        )
    register = st.get("register")
    if register is not None and (not isinstance(register, dict) or register.get("readable") is False):
        raise ArchiveRefused(f"freeze register unreadable: {register!r}")
    if st.get("pins"):
        raise ArchiveRefused(f"pinned_target: {handle} has active pins in freeze register")
    if st.get("registered_without_mark"):
        raise ArchiveRefused(
            f"freeze_register_mismatch: {handle} has registered_without_mark entries"
        )

    raw_frozen = st.get("frozen_roots") or []
    if raw_frozen:
        frozen_roots = [
            str(r.get("root") or r.get("handle"))
            for r in raw_frozen
            if isinstance(r, dict) and (r.get("root") or r.get("handle"))
        ]
        if len(frozen_roots) != len(raw_frozen):
            raise ArchiveRefused("freeze_register_mismatch: malformed frozen_roots entry")
        await check_frozen(wf, frozen_roots)

    try:
        import oc_export

        await oc_export.checkpoint(wf, handle, archive=export_path)
    except Exception as error:  # noqa: BLE001 - fail closed before any delete
        raise ArchiveRefused(
            f"nexus-data checkpoint failed ({str(error)[:300]}); nothing deleted"
        ) from None

    text = await wf.call("node", "delete", {"node_handle": handle, "verified_export": export_path})
    try:
        reply = json.loads(text)
    except (TypeError, ValueError):
        reply = None
    if not isinstance(reply, dict):
        raise RuntimeError(f"node.delete: {str(text)[:400]}")

    code = error_code(reply)
    if code in _ARCHIVE_REFUSAL_CODES:
        err = _error_dict(reply)
        extra = err.get("extra") if isinstance(err.get("extra"), dict) else {}
        rule = extra.get("rule")
        msg = str(err.get("message") or "")[:300]
        label = f"{code}/{rule}" if rule else code
        raise ArchiveRefused(f"node.delete refused ({label}): {msg}")
    if reply.get("error") or reply.get("success") is not True:
        from workflowy_invocation import WorkflowyToolError, tool_error

        raise WorkflowyToolError(f"node.delete: {str(text)[:400]}", error=tool_error(reply))
    return reply


# -----------------------------------------------------------------------------
# Live sessions over Room (D-211 / I-9)
# -----------------------------------------------------------------------------


# @beacon[
#   id=oc-freeze@live_sessions,
#   slice_labels=opc-basic,opc-archive,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Read session liveness strictly from Room.seat and Room.session process verdicts: alive maps to True, gone to False, and not known or not_found to None (holding quiet=False); unreadable Room raises LiveSessionsError with zero engine inference from session id prefixes.,
# ]
def live_sessions(
    program: str | None = None,
    *,
    session_ids: Sequence[str] = (),
    room: Any = None,
) -> dict[str, Any]:
    """Read session liveness from Room.seat and Room.session only; unreadable Room refuses."""
    from engine.room import Room

    canonical_prog = _canonical_program(program) if program is not None else None
    if isinstance(session_ids, str):
        raise TypeError("session_ids must be an iterable of session ids, not a bare string")

    opened = None
    try:
        if room is None:
            opened = Room.open()
            active_room = opened
        else:
            active_room = room

        sids: list[str] = []
        if canonical_prog is not None:
            seat_ans = active_room.seat(f"program:{canonical_prog}")
            if not isinstance(seat_ans, dict) or seat_ans.get("ok") is not True:
                code = seat_ans.get("code") if isinstance(seat_ans, dict) else "invalid_response"
                msg = seat_ans.get("message") if isinstance(seat_ans, dict) else repr(seat_ans)
                raise LiveSessionsError(f"Room.seat(program:{canonical_prog}) failed ({code}): {msg}")
            seat_data = seat_ans.get("data") if isinstance(seat_ans.get("data"), dict) else {}
            if seat_data.get("status") == "held" and seat_data.get("holder"):
                sids.append(str(seat_data["holder"]))

        for raw in session_ids or ():
            if isinstance(raw, str) and raw.strip():
                sids.append(raw.strip())
        ordered_sids = list(dict.fromkeys(sids))

        out: list[dict[str, Any]] = []
        for sid in ordered_sids:
            ans = active_room.session(sid, live=False)
            if not isinstance(ans, dict):
                raise LiveSessionsError(f"Room.session({sid}) returned non-dict reply: {ans!r}")
            if ans.get("ok") is not True:
                err = ans.get("error") if isinstance(ans.get("error"), dict) else {}
                code = ans.get("code") or err.get("code")
                if code == "not_found":
                    out.append({
                        "id": sid,
                        "engine": None,
                        "seat": None,
                        "role": None,
                        "socket": None,
                        "process": "not known",
                        "live": None,
                        "why": "not known (session not found in Room)",
                    })
                    continue
                msg = ans.get("message") or err.get("message") or repr(ans)
                raise LiveSessionsError(f"Room.session({sid}) failed ({code}): {msg}")

            data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
            proc = data.get("process")
            if proc == "alive":
                proc_val, live, why = "alive", True, "process alive"
            elif proc == "gone":
                proc_val, live, why = "gone", False, "process gone"
            else:
                proc_val, live, why = "not known", None, "process not known (holds)"
            out.append({
                "id": sid,
                "engine": data.get("engine"),
                "seat": data.get("seat"),
                "role": data.get("role"),
                "socket": data.get("socket"),
                "process": proc_val,
                "live": live,
                "why": why,
            })
    except LiveSessionsError:
        raise
    except Exception as error:
        raise LiveSessionsError(f"Room unreadable: {error}") from error
    finally:
        if opened is not None:
            opened.store.close()

    return {
        "program": canonical_prog,
        "sessions": out,
        "quiet": all(row["live"] is False for row in out),
        "unknown": [row["id"] for row in out if row["live"] is None],
    }


# -----------------------------------------------------------------------------
# Frozen report and CLI printing (Room + NEXUS only)
# -----------------------------------------------------------------------------


def report(verb: str, reply: dict[str, Any], out=print) -> int:
    """Print what the daemon answered; 0 when it succeeded, 1 otherwise."""
    if reply.get("error"):
        err = _error_dict(reply)
        out(f"⛔ node.{verb}: {err.get('code')}: {err.get('message')}")
        return 1
    detail = reply.get("detail") if isinstance(reply.get("detail"), dict) else reply
    for row in detail.get("frozen") or []:
        out(
            f"❄️ frozen {row.get('handle')} → {row.get('ap_id') or row.get('root')}"
            + (" (already frozen)" if row.get("already") else "")
            + (f" · {row['node_count']} nodes" if row.get("node_count") is not None else "")
            + (f" · at {row['frozen_at']}" if row.get("frozen_at") else "")
            + ("" if row.get("registered", True) else " · NOT registered: the mark stands, the next refresh adopts it")
        )
    for row in detail.get("thawed") or []:
        out(
            f"💧 unfrozen {row.get('handle')} → {row.get('root')}"
            + ("" if row.get("mark_removed", True) else " (no mark was on the page)")
            + ("" if row.get("registered", True) else " · thaw NOT registered")
        )
    for key, word in (("pinned", "📌 pinned"), ("unpinned", "unpinned")):
        for row in detail.get(key) or []:
            out(f"{word} {row.get('handle')} → {row.get('node')}" + (" (already)" if row.get("already") else ""))
    for row in detail.get("refused") or []:
        roots = row.get("frozen_roots") or row.get("pins")
        out(
            f"⛔ refused {row.get('handle')}: {row.get('reason')}: {row.get('detail')}"
            + (f" ({', '.join(map(str, roots))})" if roots else "")
        )
    if reply.get("event"):
        out(f"📝 {reply['event']} recorded for {reply.get('program')} at {reply.get('at')}")
    return 0 if reply.get("success") is True else 1


# @beacon[
#   id=oc-freeze@frozen_report,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Pure-read frozen listing for one program using only Room.program(live=False) and NEXUS node.freeze.status; reports roots, unmarked anomalies, pins, release, and Room or register problems with zero scry or write-journal reads.,
# ]
async def frozen_report(wf: Any, program: str, *, room: Any = None) -> dict[str, Any]:
    """Read one program's frozen roots, pins, release, and metadata from Room + NEXUS only."""
    from engine.room import Room

    canonical_prog = _canonical_program(program)
    problems: list[str] = []
    prog_title: str | None = None
    prog_lifecycle: str | None = None

    opened = None
    try:
        if room is None:
            opened = Room.open()
            active_room = opened
        else:
            active_room = room
        prog_ans = active_room.program(canonical_prog, live=False)
        if not isinstance(prog_ans, dict):
            problems.append(f"Room program {canonical_prog}: unexpected reply")
        elif prog_ans.get("ok") is not True:
            err = prog_ans.get("error") if isinstance(prog_ans.get("error"), dict) else {}
            code = prog_ans.get("code") or err.get("code") or "error"
            msg = prog_ans.get("message") or err.get("message") or ""
            problems.append(f"Room program {canonical_prog} ({code}): {str(msg)[:200]}")
        else:
            pdata = prog_ans.get("data") if isinstance(prog_ans.get("data"), dict) else {}
            prog_title = pdata.get("title")
            prog_lifecycle = pdata.get("lifecycle")
    except Exception as error:  # noqa: BLE001 - reported in problems so CLI exits 1
        problems.append(f"Room unreadable: {str(error)[:200]}")
    finally:
        if opened is not None:
            opened.store.close()

    st = await status(wf, canonical_prog)
    if st.get("success") is not True:
        problems.append(f"register: {json.dumps(st.get('error'), ensure_ascii=False)[:300]}")
        roots: list[dict[str, Any]] = []
        pins: list[dict[str, Any]] = []
        release_info = None
        register_readable = False
    else:
        register = st.get("register")
        if isinstance(register, dict) and register.get("readable") is False:
            problems.append(f"register unreadable: {register.get('path')}")
            register_readable = False
        elif register is not None and not isinstance(register, dict):
            problems.append(f"register unreadable: {register!r}")
            register_readable = False
        else:
            register_readable = True
        roots = [dict(r) for r in st.get("frozen_roots") or []] + [
            dict(r, unmarked=True) for r in st.get("registered_without_mark") or []
        ]
        pins = list(st.get("pins") or [])
        release_info = st.get("release")

    return {
        "program": canonical_prog,
        "title": prog_title,
        "lifecycle": prog_lifecycle,
        "roots": roots,
        "pins": pins,
        "release": release_info,
        "register_readable": register_readable,
        "problems": problems,
    }


def _dedup_title(handle: Any, raw_title: Any, *, limit: int = 90) -> str:
    text = str(raw_title or "").strip()
    if handle and text.startswith(str(handle)):
        text = text[len(str(handle)):].lstrip()
    if limit and len(text) > limit:
        text = text[:limit - 1] + "…"
    return text


def _is_anomaly(row: dict[str, Any]) -> bool:
    return bool(row.get("contested") or row.get("unmarked") or not row.get("registered", True))


def _format_frozen_row(row: dict[str, Any]) -> str:
    state = []
    if row.get("unmarked"):
        state.append("registered, mark missing")
    elif not row.get("registered", True):
        state.append("marked, not registered")
    if row.get("contested"):
        contest = row.get("contest") or {}
        state.append(f"contested ({contest.get('event')} {contest.get('at')}: {contest.get('verb') or ''})")
    handle = row.get("handle") or row.get("root")
    label = _dedup_title(handle, row.get("title"))
    ref = row.get("basis_ref")
    ref_text = f", ref {ref}" if ref and ref != handle else ""
    head = f"{handle} {label}" if label else str(handle)
    when = row.get("frozen_at") or "—"
    return (
        f"   {head} · frozen {when}"
        f" ({row.get('basis') or '—'}, by {row.get('by') or '—'}{ref_text})"
        + (" · " + "; ".join(state) if state else "")
    )


def print_frozen(data: dict[str, Any], out=print, *, show_all: bool = False) -> None:
    """Print frozen_report data cleanly from Room + NEXUS facts only."""
    from oc_common import cap_list

    title_label = data.get("title") or data["program"]
    out(f"❄️ Frozen · {title_label} · {data['program']}")
    if data.get("lifecycle"):
        out(f"   lifecycle: {data['lifecycle']}")
    roots = data.get("roots") or []
    if not roots:
        out("   no frozen roots")
    else:
        anomalies = [r for r in roots if _is_anomaly(r)]
        normal = [r for r in roots if not _is_anomaly(r)]
        parts = [f"{len(roots)} total", f"{len(normal)} normal"]
        if anomalies:
            parts.append(f"{len(anomalies)} need attention")
        out("   roots: " + " · ".join(parts))
        for row in anomalies:
            out(_format_frozen_row(row))
        shown, cap_note = cap_list(
            normal,
            None if show_all else DEFAULT_FROZEN_SHOW,
            flag="--all",
            noun="frozen roots",
        )
        for row in shown:
            out(_format_frozen_row(row))
        if cap_note:
            out(f"   {cap_note}")
    for row in data.get("pins") or []:
        handle = row.get("handle") or row.get("node")
        label = _dedup_title(handle, row.get("title"), limit=0)
        out(f"   📌 {handle} {label}" if label else f"   📌 {handle}")
    release_info = data.get("release") or {}
    out(
        "   release: "
        + (
            f"{'released' if release_info.get('released') else 'revoked'} {release_info.get('at')} by "
            f"{release_info.get('by')} ({release_info.get('reason')})"
            if release_info
            else "none"
        )
    )
    for problem in data.get("problems") or []:
        out(f"   ⚠️ {problem}")


# -----------------------------------------------------------------------------
# Aligned I-3 actor attestation and CLI dispatch
# -----------------------------------------------------------------------------


def attested_actor(*, store: Any = None, env: Mapping[str, Any] | None = None) -> str:
    """Attest the caller strictly via I-3 (session_identity + check_caller) over a read snapshot."""
    from engine.identity import session_identity
    from engine.state.sessions import check_caller
    from engine.store import Store

    sid = session_identity(env)
    opened = Store.reader(raise_on_stale=True) if store is None else None
    active_store = store if store is not None else opened
    try:
        with active_store.read_snapshot() as snap:
            check_caller(_SnapshotTx(snap), sid, env=env)
    finally:
        if opened is not None:
            opened.close()
    return sid


# @beacon[
#   id=oc-freeze@release_reply,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Adapts release and revoke-release outcomes onto oc_seal.Reply using the I-3 attested actor as via (unattested only on pre-attestation errors), classifying unavailable, unattested, daemon refusals, and lost replies into one final JSON line.,
# ]
def release_reply(
    args: argparse.Namespace,
    *,
    actor: str | None = None,
    daemon_reply: dict[str, Any] | None = None,
    error: BaseException | None = None,
) -> int:
    """Format one release or release-revoke JSON reply through oc_seal.Reply."""
    from engine.identity import IdentityRefused
    from engine.state import StateRefused
    from oc_seal import Refusal, Reply, write_class

    core = _program_core(args.program)
    via = actor if actor else "unattested"
    reply = Reply(
        "release_revoke" if args.revoke else "release",
        core,
        via,
        True,
        getattr(args, "_json_out", None),
    )
    if error is not None:
        if isinstance(error, FreezeUnavailable):
            cls = "unavailable"
        elif isinstance(error, (IdentityRefused, StateRefused)):
            cls = "unattested"
        else:
            cls = write_class(error, lost=True)
        return reply.refuse(Refusal(cls, f"Release was not confirmed: {error}"))
    if daemon_reply is not None and daemon_reply.get("success") is True:
        return reply.done(
            "release_revoked" if args.revoke else "released",
            "Release revoked for pages that have not moved."
            if args.revoke
            else "Release recorded.",
        )
    detail = (daemon_reply or {}).get("detail") or daemon_reply
    message = json.dumps((daemon_reply or {}).get("error") or detail, ensure_ascii=False)
    return reply.refuse(Refusal(write_class(daemon_reply), f"Release was refused: {message}"))


def parser() -> argparse.ArgumentParser:
    from oc_common import prose_flag

    p = argparse.ArgumentParser(
        prog="oc.sh freeze | unfreeze | frozen | pin | unpin | release",
        description="Workflowy freeze, pin, and release commands over NEXUS and Room.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    f = sub.add_parser("freeze", help="mark finished pages frozen in NEXUS")
    f.add_argument("handles", nargs="+")
    f.add_argument("--basis", required=True, help="short reason code for the freeze")
    f.add_argument("--basis-ref", help="handle of the record the freeze rests on")

    for name, text in (
        ("unfreeze", "reopen pages whose work continues"),
        ("pin", "mark pages that will still be written"),
        ("unpin", "remove pins"),
    ):
        s = sub.add_parser(name, help=text)
        s.add_argument("handles", nargs="+")
        prose_flag(s, "--reason", required=True, help="why, in your own words")

    fr = sub.add_parser("frozen", help="list a program's frozen roots, pins, and release from Room and NEXUS")
    fr.add_argument("program")
    fr.add_argument("--all", action="store_true", help="list every frozen root without capping")
    fr.add_argument("--json", action="store_true")

    r = sub.add_parser("release", help="record or revoke a program release")
    r.add_argument("program")
    prose_flag(r, "--reason", required=True, help="Dan's word, and where it was said")
    r.add_argument("--revoke", action="store_true", help="revoke the release for pages that have not moved")
    r.add_argument("--json", action="store_true", help="one seal-queue JSON reply on stdout; transcript on stderr")
    return p


# @beacon[
#   id=oc-freeze@run,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=CLI dispatcher for oc.sh freeze, unfreeze, frozen, pin, unpin, and release: frozen runs a pure Room plus NEXUS read, and all five mutating commands enforce aligned I-3 session attestation before delegating directly to NEXUS with zero placement pre-checks.,
# ]
async def run(
    args: argparse.Namespace,
    wf: Any,
    *,
    room: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
) -> int:
    if args.command == "frozen":
        data = await frozen_report(wf, args.program, room=room)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        else:
            print_frozen(data, show_all=bool(getattr(args, "all", False)))
        return 0 if not data["problems"] else 1

    if args.command == "release":
        actor: str | None = None
        try:
            actor = attested_actor(store=store, env=env)
            program = _canonical_program(args.program)
            answer = await release(wf, program, by=actor, reason=args.reason, revoke=args.revoke)
        except Exception as error:
            if args.json:
                return release_reply(args, actor=actor, error=error)
            raise
        if args.json:
            return release_reply(args, actor=actor, daemon_reply=answer)
        return report("freeze.release_revoked" if args.revoke else "freeze.release", answer)

    actor = attested_actor(store=store, env=env)
    if args.command == "freeze":
        return report(
            "freeze",
            await freeze(wf, args.handles, basis=args.basis, basis_ref=args.basis_ref, by=actor),
        )
    if args.command == "unfreeze":
        return report("unfreeze", await unfreeze(wf, args.handles, reason=args.reason, by=actor))
    return report(
        args.command,
        await pin(wf, args.handles, reason=args.reason, by=actor, unpin=args.command == "unpin"),
    )


async def _main(args: argparse.Namespace) -> int:
    from oc_common import WorkflowyHTTP

    async with WorkflowyHTTP() as wf:
        return await run(args, wf)


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    release_json = args.command == "release" and args.json
    if release_json:
        args._json_out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr) if release_json else contextlib.nullcontext():
        try:
            return asyncio.run(_main(args))
        except FreezeUnavailable as error:
            if release_json:
                return release_reply(args, error=error)
            print(f"oc.sh {args.command}: {error}; nothing was changed.", file=sys.stderr)
            return 1
        except Exception as error:  # noqa: BLE001
            if release_json:
                return release_reply(args, error=error)
            print(f"oc.sh {args.command}: {error}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
