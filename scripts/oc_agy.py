"""Library-only Antigravity/Neon adapter for Destination 2 (U3-P18).

Public CLI `resume-frontend` and direct un-admitted `fork`/`resume`/`load` entry points are deleted.
- `_host_resume_frontend` is an internal helper called strictly by Unit 2's admitted U2-P5 act.
- `info`, `context_of`, and `sessions_on_socket` read strictly from `Room.session` / `Room.open_sessions`.
- `close` executes I-8 `sessions.request_close` plus host `antigravity` `operation='close'`.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Mapping
import uuid

from claude_headless.client import Client, HostError, HostNotSent, HostReplyLost
from claude_headless.host import SOCKET_PATH
import session_ids


EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_ATTENTION = 4
EXIT_UNKNOWN = 5
EXIT_NO_HOST = 6


class SeatError(RuntimeError):
    """Typed failure raised by Antigravity library adapters."""

    def __init__(
        self,
        message: str,
        exit_code: int = EXIT_ERROR,
        *,
        code: str | None = None,
        pids: Any = None,
        detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code
        self.pids = pids
        self.detail = detail


def exact_id(handle: str) -> str | None:
    """Return canonical lower-case `agy-<uuid>` when `handle` is one, else None."""
    h = str(handle or "").strip().strip("`'\"").lower()
    try:
        return "agy-" + session_ids.parse_agy_id(h)
    except ValueError:
        return None


def new_execution_id() -> str:
    """Mint one fresh `agy-<uuid>` execution id."""
    return "agy-" + str(uuid.uuid4())


def connect(socket_path: str | os.PathLike[str] | None = None, *, wait: bool = True) -> Client:
    """Connect to the local host Unix socket (zero ambient env override) and verify Neon capability."""
    client = Client(SOCKET_PATH if socket_path is None else socket_path)
    try:
        health = client.request("health", connect_wait=wait)
    except (HostNotSent, HostError, HostReplyLost, OSError) as exc:
        raise SeatError(f"host unavailable: {exc}", EXIT_NO_HOST, code="host_unavailable") from exc
    client.health = health if isinstance(health, dict) else {}
    if not supported(client):
        raise SeatError(
            "the running host does not expose the Antigravity interface",
            EXIT_NO_HOST,
            code="unsupported_host",
        )
    return client


def supported(host: Any) -> bool:
    """Whether `host`'s health advertises Antigravity operations."""
    health = getattr(host, "health", None)
    if not isinstance(health, Mapping):
        return False
    if health.get("antigravity_interface"):
        return True
    verbs = health.get("implemented") or health.get("implemented_verbs") or ()
    return "antigravity" in verbs


def supports_operation(host: Any, operation: str) -> bool:
    """Whether `host`'s health advertises a specific Antigravity operation."""
    health = getattr(host, "health", None)
    if not isinstance(health, Mapping):
        return False
    return operation in (health.get("antigravity_operations") or ())


def call(host: Any, operation: str, **params: Any) -> Any:
    """Invoke one host Antigravity operation."""
    return host.call("antigravity", operation=operation, **params)


# @beacon[
#   id=oc-agy@_host_resume_frontend,
#   slice_labels=opc-neon-host,opc-claude-seats,
#   kind=ast,
#   comment=Private internal Neon frontend resume adapter called strictly by Unit 2 U2-P5 after admission; forwards explicit expect_generation to host antigravity resume with zero ambient env or card reads.,
# ]
def _host_resume_frontend(
    execution_id: str,
    *,
    expect_generation: int,
    live_replacement: bool = False,
    cwd: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    host: Any = None,
    **params: Any,
) -> dict[str, Any]:
    """Internal helper called ONLY by Unit 2's admitted U2-P5 act to resume one Neon frontend generation."""
    eid = exact_id(execution_id)
    if eid is None:
        raise SeatError(f"invalid Antigravity execution id: {execution_id!r}", EXIT_ERROR, code="invalid_handle")
    if isinstance(expect_generation, bool) or not isinstance(expect_generation, int) or expect_generation < 1:
        raise SeatError(
            f"expect_generation must be a positive integer, got {expect_generation!r}",
            EXIT_ERROR,
            code="invalid_argument",
        )
    conn = host if host is not None else connect(wait=True)
    payload: dict[str, Any] = {
        "execution_id": eid,
        "expect_generation": expect_generation,
        "live_replacement": bool(live_replacement),
        **params,
    }
    if cwd is not None:
        payload["cwd"] = cwd
    if model is not None:
        payload["model"] = model
    if effort is not None:
        payload["effort"] = effort
    result = call(conn, "resume", **payload)
    if not isinstance(result, dict):
        raise SeatError(f"{eid}: malformed host resume reply", EXIT_UNKNOWN, code="malformed_reply")
    return result


def _open_room(room: Any = None) -> tuple[Any, Any]:
    if room is not None:
        return room, None
    from engine.room import Room
    from engine.store import Store

    store = Store.open()
    return Room(store), store


# @beacon[
#   id=oc-agy@context_of,
#   slice_labels=opc-neon-host,opc-claude-seats,
#   kind=ast,
#   comment=Read one Neon session's host-written context columns through Room.session: context_window is the recorded engine size, not G7's profile cap; context_line divides by that size and can show the stamped target. No host context RPC or default window supplies missing facts.,
# ]
def context_of(execution_id: str, *, room: Any = None) -> dict[str, Any]:
    """Read one Neon session's recorded engine size and context facts from Room, without G7 math."""
    eid = exact_id(execution_id)
    if eid is None:
        raise SeatError(f"invalid Antigravity execution id: {execution_id!r}", EXIT_ERROR, code="invalid_handle")
    active_room, owned_store = _open_room(room)
    try:
        ans = active_room.session(eid)
    finally:
        if owned_store is not None:
            owned_store.close()
    if not isinstance(ans, dict) or not ans.get("ok"):
        code = ans.get("code") if isinstance(ans, dict) else "room_error"
        msg = ans.get("message") if isinstance(ans, dict) else "Room.session failed"
        raise SeatError(f"{eid}: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
    data = ans.get("data")
    if not isinstance(data, Mapping):
        raise SeatError(f"{eid}: missing Room session data", EXIT_ERROR, code="not_found")
    tokens = data.get("context_tokens")
    window = data.get("context_window")
    if (
        isinstance(tokens, bool)
        or not isinstance(tokens, int)
        or tokens < 0
        or isinstance(window, bool)
        or not isinstance(window, int)
        or window <= 0
    ):
        return {
            "ok": True,
            "state": "not_known",
            "execution_id": eid,
            "context_tokens": tokens,
            "context_window": window,
            "context_at": data.get("context_at"),
            "context_target": data.get("context_target"),
            "model": data.get("model"),
            "role": data.get("role"),
            "reason": "context_tokens or context_window is not recorded",
        }
    return {
        "ok": True,
        "state": "measured",
        "execution_id": eid,
        "context_tokens": tokens,
        "context_window": window,
        "context_at": data.get("context_at"),
        "context_target": data.get("context_target"),
        "model": data.get("model"),
        "role": data.get("role"),
    }


def context_line(ctx: Mapping[str, Any] | None) -> str:
    """Format recorded tokens over recorded engine size, plus a stamp if present; do not apply G7."""
    if not isinstance(ctx, Mapping) or ctx.get("state") != "measured":
        reason = (ctx or {}).get("reason") if isinstance(ctx, Mapping) else None
        return f"context: not known ({reason or 'no reading'})"
    tokens = ctx.get("context_tokens")
    window = ctx.get("context_window")
    if (
        isinstance(tokens, bool)
        or not isinstance(tokens, int)
        or isinstance(window, bool)
        or not isinstance(window, int)
        or window <= 0
    ):
        return "context: not known (invalid reading)"
    pct = tokens / window
    target = ctx.get("context_target")
    suffix = f" · target {float(target):.0%}" if isinstance(target, (int, float)) and not isinstance(target, bool) else ""
    return f"context: {tokens:,} / {window:,} ({pct:.0%}){suffix}"


# @beacon[
#   id=oc-agy@info,
#   slice_labels=opc-neon-host,opc-claude-seats,
#   kind=ast,
#   comment=Concise Antigravity session status read strictly from Room.session(S) with zero legacy card, transcript, or host RPC calls.,
# ]
def info(execution_id: str, *, room: Any = None, out: Callable[[str], Any] = print) -> dict[str, Any]:
    """Print and return Room.session(S) facts for one Antigravity session."""
    eid = exact_id(execution_id)
    if eid is None:
        raise SeatError(f"invalid Antigravity execution id: {execution_id!r}", EXIT_ERROR, code="invalid_handle")
    active_room, owned_store = _open_room(room)
    try:
        ans = active_room.session(eid)
    finally:
        if owned_store is not None:
            owned_store.close()
    if not isinstance(ans, dict) or not ans.get("ok"):
        code = ans.get("code") if isinstance(ans, dict) else "room_error"
        msg = ans.get("message") if isinstance(ans, dict) else "Room.session failed"
        raise SeatError(f"{eid}: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
    data = dict(ans["data"])
    proc = data.get("process") or "not known"
    bits = [
        f"role={data.get('role') or '?'}",
        f"process={proc}",
        f"gen={data.get('generation')}",
        f"socket={data.get('socket') or '—'}",
    ]
    if data.get("program"):
        bits.append(f"program={data['program']}")
    if data.get("parent"):
        bits.append(f"parent={data['parent']}")
    model = data.get("model") or data.get("requested_model")
    if model:
        bits.append(f"model={model}")
    if data.get("close_requested_at") is not None:
        bits.append("close_requested")
    if data.get("stop_kind"):
        bits.append(f"stop={data['stop_kind']}")
    out(f"{eid} · " + " · ".join(bits))
    tokens = data.get("context_tokens")
    window = data.get("context_window")
    ctx_view = (
        {
            "state": "measured",
            "context_tokens": tokens,
            "context_window": window,
            "context_target": data.get("context_target"),
        }
        if isinstance(tokens, int) and not isinstance(tokens, bool) and isinstance(window, int) and not isinstance(window, bool) and window > 0
        else {"state": "not_known", "reason": "no context recorded"}
    )
    out("   " + context_line(ctx_view))
    return data


# @beacon[
#   id=oc-agy@close,
#   slice_labels=opc-neon-host,opc-claude-seats,
#   kind=ast,
#   comment=I-8 permanent close for one Antigravity session: commits sessions.request_close under I-3 caller attestation in Store.write(close_write_modules()) with recorded integer generation, waits on wait_for_no_passing, invokes host antigravity close, and validates structured already_absent/orphans_ended status (raising SeatError carrying code/pids/detail on not_known, close_stuck, or malformed replies).,
# ]
def close(
    execution_id: str,
    *,
    store: Any = None,
    host: Any = None,
    by: str | None = None,
    env: Mapping[str, Any] | None = None,
    expect_seat: str | None = None,
) -> dict[str, Any]:
    """Record I-8 permanent close on `execution_id`, wait for passing mail, and stop its witnessed Neon frontend."""
    from engine.room import Room
    from engine import state as engine_state
    from engine.state import sessions as state_sessions
    from engine.store import Store

    eid = exact_id(execution_id)
    if eid is None:
        raise SeatError(f"invalid Antigravity execution id: {execution_id!r}", EXIT_ERROR, code="invalid_handle")

    own_store = Store.open() if store is None else None
    active_store = own_store if own_store is not None else store
    try:
        with active_store.write(engine_state.close_write_modules()) as tx:
            closed_row = state_sessions.request_close(
                tx,
                session=eid,
                by=by,
                expect_seat=expect_seat,
                env=env,
            )
            closed_ans = Room(active_store).session(eid, tx=tx, live=False)
        if not isinstance(closed_ans, Mapping) or closed_ans.get("ok") is not True:
            code = closed_ans.get("code") if isinstance(closed_ans, Mapping) else "room_error"
            msg = closed_ans.get("message") if isinstance(closed_ans, Mapping) else "Room.session failed"
            raise SeatError(f"{eid}: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
        data = closed_ans.get("data")
        generation = data.get("generation") if isinstance(data, Mapping) else None
        if isinstance(generation, bool) or not isinstance(generation, int):
            raise SeatError(
                f"{eid}: recorded integer generation is missing ({generation!r})",
                EXIT_ERROR,
                code="generation_not_known",
            )
        state_sessions.wait_for_no_passing(active_store, session=eid)
    finally:
        if own_store is not None:
            own_store.close()

    conn = host if host is not None else connect(wait=True)
    stop_res = call(conn, "close", execution_id=eid, generation=generation)
    if not isinstance(stop_res, Mapping):
        raise SeatError(
            f"Antigravity host close failed for {eid}: "
            f"status=None code='malformed_close_reply' pids=[] detail={stop_res!r}",
            EXIT_ERROR,
            code="malformed_close_reply",
            pids=[],
            detail=stop_res,
        )
    stop_status = stop_res.get("status")
    if stop_status not in ("already_absent", "orphans_ended"):
        stop_code = stop_res.get("code")
        stop_pids = stop_res.get("pids")
        stop_detail = stop_res.get("detail")
        err_code = (
            stop_code.strip()
            if isinstance(stop_code, str) and stop_code.strip()
            else (
                stop_status
                if stop_status in ("not_known", "close_stuck")
                else "malformed_close_reply"
            )
        )
        raise SeatError(
            f"Antigravity host close did not stop {eid}: "
            f"status={stop_status!r} code={stop_code!r} pids={stop_pids!r} detail={stop_detail!r}",
            EXIT_ERROR,
            code=err_code,
            pids=stop_pids,
            detail=stop_detail,
        )
    return {"execution_id": eid, "close": closed_row, "stop": stop_res}


def sessions_on_socket(socket: str, *, room: Any = None) -> list[dict[str, Any]]:
    """Return open Antigravity sessions on `socket` strictly from Room.open_sessions."""
    active_room, owned_store = _open_room(room)
    try:
        ans = active_room.open_sessions(engine="antigravity", socket=socket)
    finally:
        if owned_store is not None:
            owned_store.close()
    if not isinstance(ans, dict) or not ans.get("ok"):
        code = ans.get("code") if isinstance(ans, dict) else "room_error"
        msg = ans.get("message") if isinstance(ans, dict) else "Room.open_sessions failed"
        raise SeatError(f"Room.open_sessions failed: {code}: {msg}", EXIT_ERROR, code=str(code or "room_error"))
    return list(ans.get("items") or [])
