"""Claude Code native host core on the one store (Destination 2, Unit 3 U3-P1, U3-P3, U3-P7, U3-P11).

Single OS-process owner per Claude generation:
- Writes session lifecycle, process witness, output read_offset/context, confirmed model,
  transcript_path, and drained_generation strictly into ``engine.sqlite3`` via ``engine.state.sessions.*``.
- Uses ``host.sqlite3`` strictly for ``restart_operations`` and ``restart_drained_streams``
  under plain inline ``PRAGMA synchronous=FULL`` (zero shadow session/receipt/card/meta tables).
- Delivers ``I-12`` inputs over zero-buffered FIFO channels (``delivery='steer'|'queue'`` writing
  Claude Code's native ``priority: "later"`` for ``'queue'`` and omitting ``priority`` for ``'steer'``),
  enforcing §5.2 protected-program readback-then-synchronous-writer-guard order, and returning
  ``written`` only once every frame byte is in the kernel pipe or ``stdin_ended_mid_frame`` on mid-frame exit.
- Stops generations strictly via ``close_task.stop_generation`` (``reason='close'`` or internal
  ``reason='replace'`` during admitted live-generation replacement), and drains without time bound
  on shutdown while serving ``health`` and I-8 closes.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import concurrent.futures
from datetime import datetime
import fcntl
import hashlib
import inspect
import json
import logging
import math
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import stat
import struct
import sys
import threading
import time
from typing import Any, TypeVar
import uuid

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import allocator_providers
from engine.operations import fillers as ops_fillers
from engine.operations.fillers import DEFAULT_HALT_LOCK
from engine.room import Room
from engine.state import StateRefused, sessions as session_writers
from engine.state.process import BOOT_ID_PATH, PROC, _read_boot_id, capture_witness, read_process
from engine.store import Store as EngineStore
import seat_roles
import sqlite_errors

from . import accounts, adoption, channels, close_task, controls, launch as launch_mod, metrics
from .delete_guard import check as check_delete
from .errors import (
    EXECUTION_NOT_FOUND,
    INVALID_REQUEST,
    NATIVE_NOT_READY,
    OPERATION_FAILED,
    SEND_BUSY,
    UNKNOWN_METHOD,
    coded,
    error_extra,
    failure_envelope,
)
from .root_search import judge as judge_root_search
from .store import Store, private_dir
from .wire import IPC_LIMIT, PARSE_LIMIT, member_raw, read_packet, write_packet

def _engine_activity_time(value: Any) -> float | None:
    """Parse the engine's recorded timestamp; never substitute a host clock."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            stamp = float(value)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return None
            stamp = parsed.timestamp()
        else:
            return None
    except (ValueError, OverflowError):
        return None
    return stamp if math.isfinite(stamp) else None


logger = logging.getLogger(__name__)

_T = TypeVar("_T")


async def _run_db_step_with_lock_retry(
    host: "Host", fn: Callable[[], _T], *, label: str,
) -> tuple[bool, _T | None]:
    """Retry only typed SQLite locks, yielding both the loop and the sole DB worker."""
    delay = 0.5
    warned = False
    while True:
        if host.stopping:
            return False, None
        try:
            return True, await host.run_db(fn)
        except Exception as exc:
            if not sqlite_errors.is_sqlite_locked(exc):
                raise
            if not warned:
                logger.warning("%s waiting for SQLite lock: %s: %s", label, type(exc).__name__, exc)
                warned = True
            if host.stopping:
                return False, None
            await asyncio.sleep(delay)
            if host.stopping:
                return False, None
            delay = min(delay * 2, 2.0)


def _session_deleted(store: Any, sid: str, *, tx: Any = None) -> bool:
    """Read deletion only through its Room owner."""
    answer = Room(store).purge(sid, tx=tx)
    if answer.get("code") == "not_found":
        return False
    if not answer.get("ok"):
        raise StateRefused(answer.get("code") or "unknown_coverage", str(answer.get("message")))
    return answer["data"]["state"] == "purged"

STATE_ROOT = Path.home() / ".local/state/opencode-companion/claude-headless"
SOCKET_PATH = Path(f"/tmp/opencode/cc-{os.getuid()}/host.sock")

ROOT_SEARCH_HOOK = "root-search-guard"
USER_PROMPT_SUBMIT_HOOK = "transcript-path-guard"
INITIALIZE_HOOKS: dict[str, list[dict[str, Any]]] = {
    "PreToolUse": [
        {
            "matcher": "Bash|Grep|Glob",
            "hookCallbackIds": [ROOT_SEARCH_HOOK],
            "timeout": 3600,
        }
    ],
    "UserPromptSubmit": [
        {
            "hookCallbackIds": [USER_PROMPT_SUBMIT_HOOK],
            "timeout": 3600,
        }
    ],
}
CONTROL_VERBS: frozenset[str] = frozenset(
    {"interrupt", "apply_effort", "apply_flag_settings", "get_settings", "get_context_usage"}
)
IMPLEMENTED_VERBS: tuple[str, ...] = (
    "account_status",
    "antigravity",
    "apply_effort",
    "apply_flag_settings",
    "close_session",
    "drain",
    "fork",
    "get_context_usage",
    "get_settings",
    "health",
    "interrupt",
    "interrupt_all",
    "launch",
    "resume",
    "send",
    "use_account",
)


_IPC_FORBIDDEN_STOP_KEYS: frozenset[str] = frozenset({
    "actor",
    "origin",
    "entry_point",
    "requester",
    "attested",
    "attested_actor",
    "attested_peer",
    "stop_receipt",
})


def _forbid_ipc_stop_keys(verb: str, params: Mapping[str, Any]) -> None:
    """Refuse caller-supplied internal provenance or attestation fields on stop/drain IPC."""
    bad = sorted(_IPC_FORBIDDEN_STOP_KEYS & set(params))
    if bad:
        raise SendBusy(
            "invalid_argument",
            f"IPC {verb} forbids internal provenance parameters: {', '.join(bad)}",
        )


def _peer_requester(
    host: Any,
    peer_sock: Any,
    *,
    attested_peer: str | None = None,
) -> dict[str, Any] | None:
    """Capture actual kernel peer witness without failing on unreadable peer evidence or inferring session identity."""
    if peer_sock is not None:
        try:
            raw = peer_sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            peer_pid, peer_uid, peer_gid = struct.unpack("3i", raw)
        except (OSError, AttributeError, TypeError, struct.error):
            if attested_peer is not None:
                return {"kind": "attested_peer", "actor": attested_peer}
            return {"kind": "rpc_peer", "witness": None}
        proc = getattr(host, "proc", PROC) if host is not None else PROC
        boot_id_path = getattr(host, "boot_id_path", BOOT_ID_PATH) if host is not None else BOOT_ID_PATH
        witness = capture_witness(peer_pid, proc=proc, boot_id_path=boot_id_path)
        info: dict[str, Any] = {
            "kind": "rpc_peer",
            "pid": int(peer_pid),
            "uid": int(peer_uid),
            "gid": int(peer_gid),
            "witness": witness,
        }
        if attested_peer is not None:
            info["attested_peer"] = attested_peer
        return info
    if attested_peer is not None:
        return {"kind": "attested_peer", "actor": attested_peer}
    return None


def ipc_params_fit(target: Any, verb: str, params: Mapping[str, Any], **extra: Any) -> None:
    """Refuse an IPC call whose parameters ``target`` (an unbound method) cannot take, naming the
    mismatch, instead of the TypeError a ``**params`` call would raise and the envelope would hide."""
    signature = inspect.signature(target)
    try:
        signature.bind(None, **params, **extra)
    except TypeError as exc:
        accepted = ", ".join(name for name, p in signature.parameters.items()
                             if name != "self" and p.kind is not inspect.Parameter.VAR_KEYWORD)
        raise SendBusy("invalid_argument", f"{verb}: {exc}; it accepts: {accepted}") from None


def ipc_session_target(verb: str, params: Mapping[str, Any]) -> tuple[Any, Any, dict[str, Any]]:
    """Split a session verb's ``execution_id`` and ``generation`` from its fields, naming any that is missing."""
    missing = [key for key in ("execution_id", "generation") if key not in params]
    if missing:
        raise SendBusy(
            "invalid_argument",
            f"{verb} requires {' and '.join(missing)}; got: {', '.join(sorted(params)) or 'nothing'}",
        )
    values = dict(params)
    return values.pop("execution_id"), values.pop("generation"), values


class SendBusy(RuntimeError):
    """Typed refusal raised when an input or operation is refused with a semantic code."""

    def __init__(self, code: str, detail: str = "", *, extra: dict[str, Any] | None = None) -> None:
        self.code = code
        self.detail = detail or code
        super().__init__(self.detail)
        coded(self, code, extra)


def native_id(value: str) -> str:
    """Validate and normalize a canonical UUID (accepting optional ``cc-`` prefix)."""
    if not isinstance(value, str):
        raise ValueError("use an exact canonical UUID or cc-UUID")
    raw = value[3:] if value.startswith("cc-") else value
    canonical = str(uuid.UUID(raw))
    if canonical != raw:
        raise ValueError("use an exact canonical UUID or cc-UUID")
    return canonical


def _session_key(execution_id: str) -> str:
    if not isinstance(execution_id, str) or not execution_id.strip():
        raise ValueError("execution_id must be a non-empty string")
    return execution_id[3:] if execution_id.startswith("cc-") else execution_id


def _execution_id_for(session_id: str) -> str:
    return session_id if session_id.startswith("cc-") else f"cc-{session_id}"


def owner_lock(path: str | os.PathLike[str], inherited_fd: int | None = None) -> int:
    """Take or adopt an exclusive non-blocking flock on ``path`` (host.lock single-instance guard)."""
    if inherited_fd is not None:
        actual, expected = os.fstat(inherited_fd), Path(path).stat()
        if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError("inherited owner FD is not this namespace lock")
        fcntl.flock(inherited_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return inherited_fd
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise RuntimeError("host lock already held") from None
    return fd


def hook_response(rid: str, denial: str | None, hook_event: str | None = "PreToolUse") -> str:
    """Format one hook callback answer (event-aware block/deny with reason, or empty no-opinion answer)."""
    if not denial:
        answer: dict[str, Any] = {}
    elif hook_event == "UserPromptSubmit":
        answer = {
            "decision": "block",
            "reason": denial,
        }
    else:
        answer = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": denial,
            }
        }
    return (
        '{"type":"control_response","response":{"subtype":"success","request_id":'
        + json.dumps(rid)
        + ',"response":'
        + json.dumps(answer)
        + "}}"
    )


def _extract_claude_usage(usage: Mapping[str, Any] | None) -> int | None:
    if not isinstance(usage, Mapping):
        return None
    parts = [
        usage.get("input_tokens"),
        usage.get("cache_creation_input_tokens"),
        usage.get("cache_read_input_tokens"),
    ]
    if not any(type(v) is int for v in parts):
        return None
    return sum(v for v in parts if type(v) is int and v >= 0)


class ProtectedReadbackResult(tuple):
    """4-tuple (ok, applied_model, code, detail) carrying `clear_model` for positive other-route reports."""

    clear_model: bool

    def __new__(
        cls,
        ok: bool,
        applied_model: str | None,
        code: str | None,
        detail: str | None,
        *,
        clear_model: bool = False,
    ) -> "ProtectedReadbackResult":
        obj = super().__new__(cls, (ok, applied_model, code, detail))
        obj.clear_model = bool(clear_model)
        return obj


# @beacon[
#   id=claude-headless@_validate_settings_readback,
#   slice_labels=opc-claude-host-sessions,opc-claude-seats,
#   kind=ast,
#   comment=Validate the single native get_settings envelope and its actual installed-engine route facts: applied.apiProvider firstParty, served_settings_state ok or ineligible (no server-managed settings for a Max login) and one source object naming flagSettings, plus model and optional refusal fields; sets clear_model=True strictly on a positive report of another provider or another/extra settings source, serving initial confirmation and every protected write without a fallback reply shape.,
# ]
def _validate_settings_readback(record: Any) -> ProtectedReadbackResult:
    """Return the native model only for the supported route in the observed Claude Code reply shape."""
    if not isinstance(record, Mapping) or record.get("status") != "success":
        return ProtectedReadbackResult(
            False, None, "readback_failed", "get_settings readback did not succeed", clear_model=False
        )
    outer = record.get("response")
    if not isinstance(outer, Mapping):
        return ProtectedReadbackResult(
            False, None, "readback_missing_field", "get_settings response envelope missing", clear_model=False
        )
    body = outer.get("response")
    if not isinstance(body, Mapping):
        return ProtectedReadbackResult(
            False, None, "readback_missing_field", "get_settings response body missing", clear_model=False
        )

    applied = body.get("applied")
    applied_map = applied if isinstance(applied, Mapping) else None
    api_provider = applied_map.get("apiProvider") if applied_map is not None else None
    other_provider = isinstance(api_provider, str) and bool(api_provider.strip()) and api_provider != "firstParty"
    key_parts = (body, applied_map) if applied_map is not None else (body,)
    has_api_key = any(bool(part.get(key)) for part in key_parts for key in ("apiKey", "apiKeySource"))
    sources = body.get("sources")
    other_source = (
        isinstance(sources, list)
        and len(sources) > 0
        and any(
            isinstance(entry, Mapping)
            and isinstance(entry.get("source"), str)
            and bool(entry["source"].strip())
            and entry["source"] != "flagSettings"
            for entry in sources
        )
    )
    other_route = other_provider or has_api_key or other_source

    if body.get("ineligible") is True or (
        "ineligible" in body and body.get("ineligible") not in (False, None)
    ):
        return ProtectedReadbackResult(
            False, None, "readback_ineligible", "get_settings readback reports route ineligible",
            clear_model=other_route,
        )

    if "errors" in body:
        errors_val = body["errors"]
        if not isinstance(errors_val, list) or len(errors_val) > 0:
            return ProtectedReadbackResult(
                False,
                None,
                "readback_errors",
                f"get_settings readback has non-empty or invalid errors: {errors_val!r}",
                clear_model=other_route,
            )

    if "withheld" in body and body["withheld"] is not False:
        return ProtectedReadbackResult(
            False,
            None,
            "readback_withheld",
            f"get_settings readback withheld={body['withheld']!r}",
            clear_model=other_route,
        )

    if applied_map is None:
        return ProtectedReadbackResult(
            False, None, "readback_missing_field", "get_settings readback missing applied block",
            clear_model=other_route,
        )

    applied_model = applied_map.get("model")
    if not isinstance(applied_model, str) or not applied_model.strip():
        return ProtectedReadbackResult(
            False, None, "readback_missing_field", "get_settings readback missing applied.model",
            clear_model=other_route,
        )

    if applied_map.get("apiProvider") != "firstParty":
        return ProtectedReadbackResult(
            False,
            None,
            "readback_missing_field" if "apiProvider" not in applied_map else "readback_ineligible",
            "get_settings applied.apiProvider is missing or is not firstParty",
            clear_model=other_route,
        )
    if has_api_key:
        return ProtectedReadbackResult(
            False, None, "readback_ineligible", "get_settings readback reports API key billing",
            clear_model=True,
        )
    # Server-managed settings exist only for Claude for Teams/Enterprise organizations; a Max login is
    # "ineligible" and is served none, which is what this route check wants. "ok" (served settings applied)
    # also passes; pending, stale_cache, failed or anything else could hide settings that were not applied.
    # Why both occur: an injected token (the retired annual CLAUDE_CODE_OAUTH_TOKEN route) carries no
    # subscription type, so Claude Code asks the server and reads "ok" with nothing served; a signed-in
    # monthly login knows it is `max` and answers "ineligible" without asking (every start since C7).
    if body.get("served_settings_state") not in ("ok", "ineligible"):
        return ProtectedReadbackResult(
            False,
            None,
            "readback_missing_field" if "served_settings_state" not in body else "readback_ineligible",
            "get_settings served_settings_state is missing or is neither ok nor ineligible",
            clear_model=other_route,
        )
    if not (
        isinstance(sources, list) and len(sources) == 1
        and isinstance(sources[0], Mapping) and sources[0].get("source") == "flagSettings"
    ):
        return ProtectedReadbackResult(
            False,
            None,
            "readback_missing_field" if "sources" not in body else "readback_ineligible",
            "get_settings sources must contain exactly one native entry naming flagSettings",
            clear_model=other_route,
        )
    return ProtectedReadbackResult(True, applied_model.strip(), None, None, clear_model=False)


def validate_protected_readback(
    record: Any,
    expanded_exclusions: frozenset[str],
    catalog: Mapping[str, Any] | None,
) -> ProtectedReadbackResult:
    """Validate the native route once, then prove its canonical model against the protected program's catalog."""
    import oc_backend

    result = _validate_settings_readback(record)
    ok, applied_model, code, detail = result
    if not ok:
        return result
    assert applied_model is not None
    try:
        canonical_applied = oc_backend.canonical_model_id("claude", applied_model)
    except oc_backend.SeatError as err:
        return ProtectedReadbackResult(
            False, None, "not_proved", f"unrecognized Claude readback model {applied_model!r}: {err}",
            clear_model=False,
        )

    check = session_writers._check_catalog_model(canonical_applied, expanded_exclusions, catalog)
    if not check["proved"]:
        return ProtectedReadbackResult(
            False, canonical_applied, check["code"] or "not_proved", check["reason"],
            clear_model=False,
        )
    return ProtectedReadbackResult(True, canonical_applied, None, None, clear_model=False)


from .restart_record import mark_drained, stopping_operation_for


class NativeSession:
    """In-memory OS-process owner for one live Claude generation backed by engine.sqlite3."""

    def __init__(
        self,
        host: "Host",
        *,
        sid: str,
        execution_id: str,
        generation: int,
        process: channels.Process | None,
        spool_path: str,
        run_dir: str,
        binding: str | None = None,
        input_stream_known: bool = True,
        adopted: bool = False,
        applied_model: str | None = None,
        boot_id: str | None = None,
        glob_honours_gitignore: bool = True,
        proc: Path = PROC,
        boot_id_path: Path = BOOT_ID_PATH,
    ) -> None:
        self.host = host
        self.sid = sid
        self.execution_id = execution_id
        self.generation = int(generation)
        self.process = process
        self.spool_path = str(spool_path)
        self.run_dir = str(run_dir)
        self.binding = binding
        self.input_stream_known = bool(input_stream_known)
        self.adopted = bool(adopted)
        self.applied_model = applied_model.removeprefix("anthropic/") if isinstance(applied_model, str) else None
        self.confirmed_canonical_model: str | None = None
        self.boot_id = boot_id
        self.glob_honours_gitignore = bool(glob_honours_gitignore)
        self.proc = Path(proc)
        self.boot_id_path = Path(boot_id_path)

        self.ready = False
        self.closing = False
        self.writes: asyncio.Queue[Any] = asyncio.Queue()
        self.writer_busy = False
        self.writer_idle = asyncio.Event()
        self.writer_idle.set()
        self.current_write: dict[str, Any] | None = None
        self.command_lock = asyncio.Lock()
        self.drained_event = asyncio.Event()
        self.tasks: list[asyncio.Task[Any]] = []
        self.control_tasks: set[asyncio.Task[Any]] = set()
        self.controls_pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_control_subtypes: dict[str, str] = {}
        self._context_stream: dict[str, Any] | None = None
        self._recorded_transcript_path: str | None = None
        self.reader_error: str | None = None
        self._root_search_hooked: dict[str, str] = {}
        self._bash_in_flight: set[str] = set()
        self._readback_override: Callable[[], Any] | None = None
        self._before_protected_write_hook: Callable[[], Any] | None = None
        self.one_shot_future: asyncio.Future[dict[str, Any]] | None = None
        self._one_shot_assistant_text: list[str] = []

    def start(self) -> None:
        """Activate pidfd observation and launch writer, stdout, stderr and exit tasks."""
        self.process.start()
        self.tasks = [
            asyncio.create_task(self.writer()),
            asyncio.create_task(self.stdout()),
            asyncio.create_task(self.stderr()),
            asyncio.create_task(self.exited()),
        ]

    def drain_queued_as_not_written(self) -> None:
        """Resolve every queued, not-yet-started write with ``not_written`` on host shutdown."""
        kept: list[Any] = []
        while not self.writes.empty():
            try:
                item = self.writes.get_nowait()
            except asyncio.QueueEmpty:
                break
            if isinstance(item, dict) and item.get("kind") == "user":
                fut = item.get("future")
                if fut is not None and not fut.done():
                    fut.set_result(
                        {
                            "status": "not_written",
                            "code": "host_exiting",
                            "detail": "host began shutdown before queued frame started writing",
                            "message_id": item.get("message_id"),
                            "native_id": item.get("native_id"),
                        }
                    )
                self.writes.task_done()
            else:
                kept.append(item)
                self.writes.task_done()
        for item in kept:
            self.writes.put_nowait(item)

    def _enqueue_raw(self, data: bytes, kind: str, detail: dict[str, Any] | None = None) -> None:
        if self.host.stopping or not self.input_stream_known:
            return
        self.writes.put_nowait({"kind": kind, "data": data, "detail": detail or {}})

    # @beacon[
    #   id=opc@NativeSession.writer,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Sole zero-buffered FIFO stdin writer for a Claude generation: runs synchronous pre_write_guard immediately before stdin.write with zero awaits, answers written only once drain() empties Python's write buffer into the kernel pipe, answers stdin_ended_mid_frame on EPIPE/broken pipe, and answers queued sends not_written on host shutdown.,
    # ]
    async def writer(self) -> None:
        """Drain stdin writes sequentially; zero awaits between synchronous pre_write_guard and stdin.write."""
        if self.input_stream_known:
            try:
                await self.process.connect()
            except OSError:
                self.process.stdin.close()
        try:
            while True:
                item = await self.writes.get()
                if item is None:
                    self.writes.task_done()
                    return
                kind = item.get("kind")
                fut: asyncio.Future[dict[str, Any]] | None = item.get("future")
                if self.host.stopping:
                    if fut is not None and not fut.done():
                        fut.set_result(
                            {
                                "status": "not_written",
                                "code": "host_exiting",
                                "detail": "host is exiting; queued write not started",
                                "message_id": item.get("message_id"),
                                "native_id": item.get("native_id"),
                            }
                        )
                    self.writes.task_done()
                    continue

                guard = item.get("guard")
                if guard is not None:
                    # Synchronous guard immediately before stdin.write: zero awaits between check and write.
                    refusal = guard()
                    if refusal is not None:
                        code, detail = refusal
                        if fut is not None and not fut.done():
                            fut.set_result({"status": "refused", "code": code, "detail": detail})
                        self.writes.task_done()
                        continue

                self.writer_busy = True
                self.writer_idle.clear()
                self.current_write = {
                    "kind": kind,
                    "message_id": item.get("message_id"),
                    "native_id": item.get("native_id"),
                }
                try:
                    self.process.stdin.write(item["data"])
                    await self.process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                    if fut is not None and not fut.done():
                        fut.set_result(
                            {
                                "status": "stdin_ended_mid_frame",
                                "code": "stdin_ended_mid_frame",
                                "detail": f"stdin ended while writing frame: {type(exc).__name__}: {exc}",
                                "message_id": item.get("message_id"),
                                "native_id": item.get("native_id"),
                            }
                        )
                else:
                    if fut is not None and not fut.done():
                        fut.set_result(
                            {
                                "status": "written",
                                "message_id": item.get("message_id"),
                                "native_id": item.get("native_id"),
                                "generation": self.generation,
                                "delivery": item.get("delivery"),
                            }
                        )
                finally:
                    self.current_write = None
                    self.writer_busy = False
                    self.writer_idle.set()
                    self.writes.task_done()
        finally:
            self.current_write = None
            self.writer_busy = False
            self.writer_idle.set()
            while not self.writes.empty():
                try:
                    leftover = self.writes.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if isinstance(leftover, dict):
                    fut = leftover.get("future")
                    if fut is not None and not fut.done():
                        fut.set_result(
                            {
                                "status": "refused",
                                "code": "writer_stopped",
                                "detail": "native stdin writer stopped before frame write",
                            }
                        )
                self.writes.task_done()

    def _read_effective_exclusions(self) -> tuple[list[str] | None, str | None]:
        """Read effective excluded_families for this session from engine.sqlite3."""
        engine_store = self.host.engine_store
        if engine_store is None:
            return (None, None)
        with engine_store.read_snapshot() as snap:
            rows = snap.read("SELECT program, excluded_families FROM sessions WHERE id = ?", (self.execution_id,))
            if not rows:
                return (None, "no_session_row")
            row = rows[0]
            if row["program"] is not None:
                prog = snap.read("SELECT excluded_families FROM programs WHERE id = ?", (row["program"],))
                if not prog:
                    return (None, "no_program")
                raw = prog[0]["excluded_families"]
                if raw is None:
                    return (None, "not_recorded")
            else:
                raw = row["excluded_families"]
                if raw is None:
                    return ([], None)
            try:
                parsed = session_writers._parse_stored_exclusions(raw)
            except StateRefused as exc:
                return (None, exc.code)
            return (parsed or [], None)

    def _check_store_send_row(
        self,
        *,
        message_id: int,
        native_id_val: str,
        witness: Mapping[str, Any],
        require_model_confirmed: bool = False,
        expected_model: str | None = None,
        expanded_exclusions: frozenset[str] = frozenset(),
        catalog: Mapping[str, Any] | None = None,
    ) -> tuple[str, str] | None:
        """Synchronous store snapshot verification for I-12 send; returns (code, detail) or None."""
        engine_store = self.host.engine_store
        if engine_store is None:
            return ("engine_store_unavailable", "engine.sqlite3 store is not configured")
        with engine_store.read_snapshot() as snap:
            srows = snap.read(
                "SELECT generation, pid, model, engine, live_state, stop_act_generation, program, excluded_families "
                "FROM sessions WHERE id = ?",
                (self.execution_id,),
            )
            if not srows:
                return ("no_session_row", f"session {self.execution_id!r} has no row in engine.sqlite3")
            srow = srows[0]
            if _session_deleted(engine_store, self.execution_id, tx=snap):
                return ("session_deleted", f"session {self.execution_id!r} is deleted")
            if session_writers.ended_by_act(srow):
                return ("session_stopped", f"our stop act ended session {self.execution_id!r}")
            if srow["generation"] != self.generation:
                return (
                    "generation_mismatch",
                    f"stored generation {srow['generation']!r} != live generation {self.generation!r}",
                )
            if srow["pid"] is None:
                return ("process_not_recorded", f"session {self.execution_id!r} generation {self.generation} has null pid")
            if require_model_confirmed:
                stored_model = srow["model"]
                if not isinstance(stored_model, str) or not stored_model.strip():
                    return ("model_not_confirmed", "confirmed sessions.model is null at write guard")
                if expected_model is not None and stored_model != expected_model:
                    return (
                        "model_changed",
                        f"sessions.model changed from {expected_model!r} to {stored_model!r} before write",
                    )
                if expanded_exclusions:
                    chk = session_writers._check_catalog_model(stored_model, expanded_exclusions, catalog)
                    if not chk["proved"]:
                        return (chk["code"] or "not_proved", chk["reason"] or "excluded model at write guard")

            mrows = snap.read(
                """SELECT state, passed_to, native_id, generation, marked_at,
                          claim_pid, claim_start, claim_boot
                   FROM messages WHERE id = ?""",
                (message_id,),
            )
            if not mrows:
                return ("message_not_found", f"message M-{message_id} not found")
            mrow = mrows[0]
            if mrow["state"] != "passing":
                return ("row_not_passing", f"message M-{message_id} state is {mrow['state']!r}, not 'passing'")
            if mrow["passed_to"] != self.execution_id:
                return ("passed_to_mismatch", f"message M-{message_id} passed_to={mrow['passed_to']!r}")
            if mrow["marked_at"] is None:
                return ("not_marked", f"message M-{message_id} marked_at is NULL")
            if mrow["native_id"] != native_id_val:
                return ("native_id_mismatch", f"message M-{message_id} native_id mismatch")
            if mrow["generation"] != self.generation:
                return ("generation_mismatch", f"message M-{message_id} generation mismatch")
            if (
                mrow["claim_pid"] != witness.get("pid")
                or mrow["claim_start"] != witness.get("pid_start")
                or mrow["claim_boot"] != witness.get("boot_id")
            ):
                return ("witness_mismatch", f"message M-{message_id} claim witness does not match caller")
        return None

    # @beacon[
    #   id=opc@NativeSession.send,
    #   slice_labels=opc-basic,opc-claude-seats,opc-claude-host-sessions,opc-session-lifecycle,
    #   kind=ast,
    #   comment=I-12 Claude write-and-answer: refuses reader_failed immediately and at the synchronous pre-write guard; preserves delivery priority, passing-row witness verification, protected readback and model clearing, and answers written only once every frame byte reaches the zero-buffered FIFO.,
    # ]
    async def send(
        self,
        *,
        generation: int,
        message_id: int,
        native_id: str,
        witness: Mapping[str, Any],
        text: str,
        delivery: Any = None,
        catalog: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Deliver one I-12 claimed message to Claude stdin; keeps zero host receipts."""
        if self.reader_error is not None:
            return {"status": "refused", "code": "reader_failed", "detail": self.reader_error}
        if delivery not in ("steer", "queue"):
            return {
                "status": "refused",
                "code": "invalid_delivery",
                "detail": f"delivery must be 'steer' or 'queue', got {delivery!r}",
            }
        if isinstance(generation, bool) or not isinstance(generation, int) or generation != self.generation:
            return {
                "status": "refused",
                "code": "generation_mismatch",
                "detail": f"requested generation {generation!r} != current {self.generation}",
            }
        if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id <= 0:
            return {"status": "refused", "code": "invalid_message_id", "detail": "positive integer message_id required"}
        if not isinstance(native_id, str) or not native_id.strip():
            return {"status": "refused", "code": "invalid_native_id", "detail": "non-empty native_id required"}
        if not isinstance(text, str) or not text:
            return {"status": "refused", "code": "invalid_text", "detail": "non-empty text required"}
        if not isinstance(witness, Mapping):
            return {"status": "refused", "code": "invalid_witness", "detail": "witness mapping required"}

        if self.host.stopping:
            return {"status": "refused", "code": "host_exiting", "detail": "host is exiting"}
        if not self.input_stream_known:
            return {
                "status": "refused",
                "code": "input_stream_not_known",
                "detail": f"generation {self.generation} input stream framing is not known",
            }
        if self.closing or self.process is None or self.process.returncode is not None:
            return {"status": "refused", "code": "session_closing", "detail": "session is closing or gone"}
        if not self.ready:
            return {"status": "refused", "code": NATIVE_NOT_READY, "detail": "session is not ready"}

        # Pre-write store row check.
        store_err = self._check_store_send_row(
            message_id=message_id,
            native_id_val=native_id,
            witness=witness,
        )
        if store_err is not None:
            return {"status": "refused", "code": store_err[0], "detail": store_err[1]}

        # §5.2 protected-program write order: readback FIRST, then synchronous guard inside writer.
        exclusions, ex_err = self._read_effective_exclusions()
        if ex_err is not None:
            return {"status": "refused", "code": ex_err, "detail": f"exclusions check failed: {ex_err}"}

        eff_catalog = catalog if catalog is not None else self.host.model_catalog
        expanded_exclusions: frozenset[str] = frozenset()
        confirmed_protected_model: str | None = None
        if exclusions:
            expanded, exp_err = session_writers._expand_exclusions(exclusions, eff_catalog)
            if exp_err is not None or expanded is None:
                return {
                    "status": "refused",
                    "code": (exp_err or {}).get("code", "not_proved"),
                    "detail": (exp_err or {}).get("reason", "cannot expand exclusions"),
                }
            expanded_exclusions = expanded
            readback_record = await self._run_protected_readback()
            readback_result = validate_protected_readback(
                readback_record,
                expanded_exclusions,
                eff_catalog,
            )
            ok, applied_model, ref_code, ref_detail = readback_result
            if not ok:
                # §5.2:46 & §11.3:39: clear sessions.model and resident confirmations ONLY on a
                # positive report of another provider or another/extra settings source.
                if readback_result.clear_model:
                    if self.host.engine_store is not None:
                        with self.host.engine_store.write("state") as tx:
                            session_writers.clear_model(tx, session=self.execution_id, generation=self.generation)
                    self.applied_model = None
                    self.confirmed_canonical_model = None
                return {
                    "status": "refused",
                    "code": ref_code or "protected_write_refused",
                    "detail": ref_detail or "protected write readback failed",
                }
            confirmed_protected_model = applied_model
            if self._before_protected_write_hook is not None:
                hook_res = self._before_protected_write_hook()
                if asyncio.iscoroutine(hook_res):
                    await hook_res

        payload: dict[str, Any] = {
            "type": "user",
            "uuid": native_id,
            "session_id": self.sid,
            "message": {"role": "user", "content": text},
            "parent_tool_use_id": None,
        }
        if delivery == "queue":
            payload["priority"] = "later"
        frame_bytes = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

        def pre_write_guard() -> tuple[str, str] | None:
            if self.reader_error is not None:
                return ("reader_failed", self.reader_error)
            if self.host.stopping:
                return ("host_exiting", "host began shutdown before write")
            if not self.input_stream_known:
                return ("input_stream_not_known", "input stream framing is not known")
            if self.closing or self.process is None or self.process.returncode is not None:
                return ("session_closing", "session closed or exited before write")
            if not self.ready:
                return (NATIVE_NOT_READY, "session not ready at write guard")
            err = self._check_store_send_row(
                message_id=message_id,
                native_id_val=native_id,
                witness=witness,
                require_model_confirmed=bool(expanded_exclusions),
                expected_model=confirmed_protected_model,
                expanded_exclusions=expanded_exclusions,
                catalog=eff_catalog,
            )
            if err is not None:
                return err
            return None

        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.writes.put_nowait(
            {
                "kind": "user",
                "data": frame_bytes,
                "guard": pre_write_guard,
                "future": fut,
                "message_id": message_id,
                "native_id": native_id,
                "delivery": delivery,
            }
        )
        return await fut

    async def _run_protected_readback(self) -> dict[str, Any]:
        if self._readback_override is not None:
            res = self._readback_override()
            return await res if asyncio.iscoroutine(res) else res
        return await self.run_control("get_settings", {})

    async def run_control(
        self,
        subtype: str,
        request: Mapping[str, Any] | None = None,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Pure native control sender; IPC dispatch records requested effort after a successful apply_effort reply."""
        if self.reader_error is not None:
            raise SendBusy("reader_failed", self.reader_error)
        if subtype == "set_model":
            raise coded(ValueError("set_model control is deleted; start a new generation"), UNKNOWN_METHOD)
        if not self.input_stream_known:
            raise SendBusy("input_stream_not_known", "cannot send control on unknown input stream")
        if self.process is None or self.process.returncode is not None:
            raise SendBusy("process_gone", "native process has exited")
        rid = request_id or str(uuid.uuid4())
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.controls_pending[rid] = fut
        self._pending_control_subtypes[rid] = subtype
        payload = {
            "type": "control_request",
            "request_id": rid,
            "request": {"subtype": subtype, **(dict(request) if request else {})},
        }
        self._enqueue_raw((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"), "control", {"request_id": rid})
        try:
            return await fut
        finally:
            self.controls_pending.pop(rid, None)
            self._pending_control_subtypes.pop(rid, None)

    def _apply_initial_settings_reply(self, reply: Mapping[str, Any]) -> None:
        """Confirm the initial model only through the same native route validator used by protected writes."""
        import oc_backend

        self.confirmed_canonical_model = None
        self.applied_model = None
        self.route_supported = False
        ok, bare, code, detail = _validate_settings_readback(reply)
        if not ok:
            logger.warning("Claude initial get_settings not confirmed for %s: %s: %s", self.execution_id, code, detail)
            return
        try:
            canonical = oc_backend.canonical_model_id("claude", bare)
        except oc_backend.SeatError:
            return
        self.applied_model = bare
        self.confirmed_canonical_model = canonical
        self.route_supported = True
        if self.host.engine_store is not None:
            with self.host.engine_store.write("state") as tx:
                session_writers.confirm_model(
                    tx,
                    session=self.execution_id,
                    generation=self.generation,
                    model=canonical,
                )

    async def verify_initial_settings(self) -> None:
        """Read native get_settings once initialized and confirm sessions.model by CAS (U3-P1)."""
        try:
            reply = await self.run_control("get_settings", {})
        except Exception:
            return  # Unverifiable readback leaves sessions.model NULL (open_unverified sets none).
        # If _project_frame already applied this get_settings response in frame order (and a
        # subsequent frame in the same chunk may already have cleared it), never re-confirm.
        if self.applied_model is None and not getattr(self, "_initial_settings_applied", False):
            completed, _ = await _run_db_step_with_lock_retry(
                self.host, lambda: self._apply_initial_settings_reply(reply),
                label=f"Claude initial settings {self.execution_id} generation {self.generation}",
            )
            if completed:
                self._initial_settings_applied = True

    def verify_model_witness(self, model: Any, *, api_error: bool = False) -> bool:
        """Return True iff executed model positively differs from applied readback (triggers CAS clear_model)."""
        if api_error or model == "<synthetic>":
            return False
        if not isinstance(model, str) or not model.strip():
            return False
        if not self.applied_model:
            return False
        return controls.compare_model(self.applied_model, model) == "differs"

    def _record_output_commit(
        self,
        new_offset: int,
        *,
        context_tokens: int | None = None,
        context_window: int | None = None,
        context_at: float | None = None,
        clear_claude_model: bool = False,
        wire_refusal: Mapping[str, Any] | None = None,
        turn_ended: bool = False,
        native_turn_end: Mapping[str, Any] | None = None,
        activity_at: float | None = None,
    ) -> dict[str, Any]:
        if self.host.engine_store is None:
            return {"updated": False, "ready_stops": []}
        with self.host.engine_store.write("state") as tx:
            return session_writers.record_output(
                tx,
                session=self.execution_id,
                spool_generation=self.generation,
                spool_path=self.spool_path,
                read_offset=new_offset,
                context_tokens=context_tokens,
                context_window=context_window,
                context_at=context_at,
                clear_claude_model=clear_claude_model,
                wire_refusal=wire_refusal,
                turn_ended=turn_ended,
                native_turn_end=native_turn_end,
                activity_at=activity_at,
            )

    def _send_delete_denial_notice(
        self,
        *,
        session: Any,
        call_id: Any,
        command: Any,
        cwd: Any,
        decision: Any,
    ) -> dict[str, Any]:
        """Send one I-3 attested delete-guard denial notice to role:desk; never overturns the denial."""
        del session
        if not isinstance(call_id, str) or not call_id.strip():
            logger.warning(
                "delete_guard denial notice skipped for %s: native tool_use_id missing",
                self.execution_id,
            )
            return {
                "sent": False,
                "code": "missing_call_id",
                "message": "native tool_use_id not supplied; denial notice not sent",
            }
        if self.host.engine_store is None:
            logger.error(
                "delete_guard denial notice skipped for %s (%s): host engine_store unavailable",
                self.execution_id,
                call_id,
            )
            return {
                "sent": False,
                "code": "store_unavailable",
                "message": "host engine_store is unavailable; denial notice not sent",
            }

        import oc_delete_guard
        from engine.identity import IdentityRefused
        from engine.store import StoreError

        rec = decision.record
        refusal = (
            rec.get("refusal")
            if isinstance(rec, Mapping) and rec.get("refusal")
            else {
                "outcome": rec.get("outcome") if isinstance(rec, Mapping) else None,
                "message": decision.message or "",
            }
        )
        # Full Claude I-3 session attestation checked by engine.state.sessions.check_caller:
        # CC_CONTEXT_EXECUTION_ID + CC_CONTEXT_GENERATION + CC_CONTEXT_BINDING (when held).
        caller_env: dict[str, str] = {
            "CC_CONTEXT_EXECUTION_ID": self.execution_id,
            "CC_CONTEXT_GENERATION": str(self.generation),
        }
        if isinstance(self.binding, str) and self.binding:
            caller_env["CC_CONTEXT_BINDING"] = self.binding
        try:
            return oc_delete_guard.send_denial_notice(
                self.host.engine_store,
                session=self.execution_id,
                call_id=call_id,
                command_summary=str(command or ""),
                refusal=refusal,
                cwd=cwd if isinstance(cwd, str) else None,
                env=caller_env,
            )
        except (StateRefused, IdentityRefused) as err:
            logger.warning(
                "delete_guard denial notice refused for %s (%s): %s: %s",
                self.execution_id,
                call_id,
                err.code,
                err.message,
            )
            return {
                "sent": False,
                "code": err.code,
                "message": err.message,
            }
        except (StoreError, OSError, sqlite3.Error) as err:
            logger.error(
                "delete_guard denial notice failed for %s (%s): %s: %s",
                self.execution_id,
                call_id,
                type(err).__name__,
                err,
            )
            return {
                "sent": False,
                "code": type(err).__name__,
                "message": str(err),
            }

    # @beacon[
    #   id=opc-claude-host-sessions@NativeSession._handle_hook_callback,
    #   slice_labels=opc-claude-host-sessions,opc-delete-guard,
    #   kind=ast,
    #   comment=Handle UserPromptSubmit and PreToolUse once per frame: memoize a committed transcript path per generation and retry typed SQLite locks on host-db; run delete-guard work on that same worker. Preserve event-aware conflict denial and termination, same-file CAS acceptance and root-search checks.,
    # ]
    async def _handle_hook_callback(self, event: Mapping[str, Any]) -> bool:
        """Answer one hook after off-loop path verification and delete-guard work."""
        request = event.get("request") if isinstance(event.get("request"), Mapping) else {}
        rid = event.get("request_id")
        if not isinstance(rid, str):
            return True
        hook_input = request.get("input") if isinstance(request.get("input"), Mapping) else {}
        hook_event = hook_input.get("hook_event_name")

        # E1 (U3-P1): record transcript_path once per generation from UserPromptSubmit/PreToolUse hook payload.
        if hook_event in ("UserPromptSubmit", "PreToolUse"):
            hook_sid = hook_input.get("session_id")
            if isinstance(hook_sid, str) and hook_sid and hook_sid != self.sid:
                self._enqueue_raw(
                    hook_response(
                        rid,
                        f"hook session_id {hook_sid!r} != generation session {self.sid!r}",
                        hook_event=hook_event,
                    ).encode("utf-8") + b"\n",
                    "permission",
                    {"request_id": rid},
                )
                self.process.terminate()
                return True
            tpath = hook_input.get("transcript_path")
            if (
                isinstance(tpath, str) and tpath.strip() and self.host.engine_store is not None
                and tpath.strip() != self._recorded_transcript_path
            ):
                tpath_stripped = tpath.strip()

                def record_path() -> bool:
                    with self.host.engine_store.write("state") as tx:
                        return session_writers.record_transcript_path(
                            tx, session=self.execution_id, generation=self.generation,
                            transcript_path=tpath_stripped,
                        )

                completed, ok = await _run_db_step_with_lock_retry(
                    self.host, record_path,
                    label=f"Claude transcript path {self.execution_id} generation {self.generation}",
                )
                if not completed:
                    return False
                if not ok:
                    self._enqueue_raw(
                        hook_response(
                            rid,
                            f"conflicting transcript_path {tpath!r} for generation {self.generation}",
                            hook_event=hook_event,
                        ).encode("utf-8") + b"\n",
                        "permission",
                        {"request_id": rid},
                    )
                    self.process.terminate()
                    return True
                self._recorded_transcript_path = tpath_stripped

        denial: str | None = None
        tool_use_id = request.get("tool_use_id") or hook_input.get("tool_use_id")
        if request.get("callback_id") == ROOT_SEARCH_HOOK and hook_event == "PreToolUse":
            others_running = bool(self._bash_in_flight - {tool_use_id})
            cwd = hook_input.get("cwd") if isinstance(hook_input.get("cwd"), str) and not others_running else None
            refusal = judge_root_search(
                hook_input.get("tool_name"),
                hook_input.get("tool_input"),
                cwd,
                shell_cwd=cwd,
                glob_honours_gitignore=self.glob_honours_gitignore,
            )
            if refusal:
                denial = refusal.message
            elif hook_input.get("tool_name") == "Bash":
                deleting = await self.host.run_db(lambda: check_delete(
                    hook_input.get("tool_input"),
                    cwd,
                    session_id=self.execution_id,
                    backend="claude",
                    store=self.host.engine_store,
                    call_id=tool_use_id,
                    notice_sender=self._send_delete_denial_notice,
                ))
                if deleting and getattr(deleting, "deny", False):
                    denial = deleting.message
            if isinstance(tool_use_id, str):
                self._root_search_hooked[tool_use_id] = "deny" if denial else "no_opinion"
                if len(self._root_search_hooked) > 1024:
                    self._root_search_hooked.pop(next(iter(self._root_search_hooked)))

        self._enqueue_raw(
            hook_response(rid, denial, hook_event=hook_event).encode("utf-8") + b"\n",
            "permission",
            {"request_id": rid},
        )
        return True

    async def _handle_control_request(self, event: Mapping[str, Any], text: str) -> bool:
        """Perform a live control act once, with delete-guard DB work off the loop."""
        request = event.get("request") if isinstance(event.get("request"), Mapping) else {}
        if request.get("subtype") == "hook_callback":
            return await self._handle_hook_callback(event)
        rid = event.get("request_id")
        if request.get("subtype") != "can_use_tool" or not isinstance(rid, str):
            return True
        tool_use_id = request.get("tool_use_id")
        denial: str | None = None
        if tool_use_id not in self._root_search_hooked:
            refusal = judge_root_search(
                request.get("tool_name"),
                request.get("input"),
                None,
                glob_honours_gitignore=self.glob_honours_gitignore,
            )
            if refusal:
                denial = refusal.message
            elif request.get("tool_name") == "Bash":
                deleting = await self.host.run_db(lambda: check_delete(
                    request.get("input"),
                    None,
                    session_id=self.execution_id,
                    backend="claude",
                    store=self.host.engine_store,
                    call_id=tool_use_id,
                    notice_sender=self._send_delete_denial_notice,
                ))
                if deleting and getattr(deleting, "deny", False):
                    denial = deleting.message
        if denial:
            response_raw = (
                '{"type":"control_response","response":{"subtype":"success","request_id":'
                + json.dumps(rid)
                + ',"response":{"behavior":"deny","message":'
                + json.dumps(denial)
                + "}}}"
            )
        elif "input" in request:
            input_raw = member_raw(text, "request", "input")
            response_raw = (
                '{"type":"control_response","response":{"subtype":"success","request_id":'
                + json.dumps(rid)
                + ',"response":{"behavior":"allow","updatedInput":'
                + input_raw
                + "}}}"
            )
        else:
            response_raw = (
                '{"type":"control_response","response":{"subtype":"success","request_id":'
                + json.dumps(rid)
                + ',"response":{"behavior":"allow"}}}'
            )
        self._enqueue_raw(response_raw.encode("utf-8") + b"\n", "permission", {"request_id": rid})
        return True

    # @beacon[
    #   id=claude-headless@NativeSession._project_frame,
    #   slice_labels=opc-claude-host-sessions,opc-claude-seats,
    #   kind=ast,
    #   comment=Share Claude frame fact classification and start-offset geometry with live two-phase _project_frame_async and process=None replay. Live control acts run once before commit-coupled fsync and record_output on host-db with typed lock retry; positive main-chain result completion schedules the independent original-generation actuator directly from ready_stops. Replay performs no control acts or activity fabrication, and token deltas remain memory-only.,
    # ]
    def _project_frame(
        self, event: Mapping[str, Any], text: str, end_offset: int, *, start_offset: int | None = None,
    ) -> bool:
        """Replay facts synchronously through the shared classifier, without live control acts."""
        output_args, one_shot_result = self._frame_facts(event, end_offset, start_offset=start_offset)
        committed = bool(output_args)
        if committed:
            self._record_output_commit(end_offset, **output_args)
        self._resolve_one_shot_result(one_shot_result)
        return committed

    async def _project_frame_async(
        self, event: Mapping[str, Any], text: str, end_offset: int, *, start_offset: int | None = None,
    ) -> bool | None:
        """Run Phase A once, then retry only the idempotent Phase B commit and schedule ready stops."""
        acted = False
        if event.get("type") == "control_request":
            if self.process is not None:
                if not await self._handle_control_request(event, text):
                    return None
                acted = True
        elif event.get("type") == "control_response":
            resp = event.get("response") if isinstance(event.get("response"), Mapping) else {}
            rid = resp.get("request_id")
            if isinstance(rid, str):
                subtype = self._pending_control_subtypes.get(rid)
                record = {"status": resp.get("subtype", "unknown"), "response": dict(resp)}
                if subtype == "get_settings" and not getattr(self, "_initial_settings_applied", False):
                    completed, _ = await _run_db_step_with_lock_retry(
                        self.host, lambda: self._apply_initial_settings_reply(record),
                        label=f"Claude initial settings {self.execution_id} generation {self.generation}",
                    )
                    if not completed:
                        return None
                    self._initial_settings_applied = True
                    acted = True
                fut = self.controls_pending.pop(rid, None)
                self._pending_control_subtypes.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.set_result(record)
        output_args, one_shot_result = self._frame_facts(event, end_offset, start_offset=start_offset)
        committed = bool(output_args) or acted
        if committed:
            completed, committed_value = await _run_db_step_with_lock_retry(
                self.host,
                lambda: (self.process.stdout.retained(), self._record_output_commit(end_offset, **output_args)),
                label=f"Claude output {self.execution_id} generation {self.generation}",
            )
            if not completed:
                return None
            _, commit_res = committed_value
            for ready_receipt in (commit_res or {}).get("ready_stops", ()):
                self.host._schedule_ready_stop(ready_receipt)
        self._resolve_one_shot_result(one_shot_result)
        return committed

    def _frame_facts(
        self, event: Mapping[str, Any], end_offset: int, *, start_offset: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Classify one frame's writer arguments and memory effects, never controls or DB work."""
        typ = event.get("type")
        is_sidechain = event.get("parent_tool_use_id") is not None or event.get("isSidechain") is True

        context_tokens: int | None = None
        context_window: int | None = None
        context_at: float | None = None
        clear_model = False
        wire_refusal: dict[str, Any] | None = None
        one_shot_result: dict[str, Any] | None = None
        activity_at = None
        if self.process is not None and typ in ("assistant", "user", "result"):
            activity_at = _engine_activity_time(event.get("written_at" if typ == "result" else "timestamp"))

        if not is_sidechain:
            if typ == "system" and event.get("subtype") == "init":
                init_model = event.get("model")
                if self.verify_model_witness(init_model):
                    clear_model = True
                    self.applied_model = None
                    self.confirmed_canonical_model = None
            elif typ == "stream_event":
                stream = event.get("event") if isinstance(event.get("event"), Mapping) else {}
                s_type = stream.get("type")
                if s_type == "content_block_start":
                    block = stream.get("content_block") if isinstance(stream.get("content_block"), Mapping) else {}
                    if block.get("type") == "tool_use" and block.get("name") == "Bash" and isinstance(block.get("id"), str):
                        self._bash_in_flight.add(block["id"])
                elif s_type == "message_start":
                    msg = stream.get("message") if isinstance(stream.get("message"), Mapping) else {}
                    self._context_stream = {
                        "usage": dict(msg.get("usage") or {}),
                        "model": msg.get("model"),
                    }
                elif s_type == "message_delta":
                    if self._context_stream is None:
                        self._context_stream = {"usage": {}, "model": None}
                    self._context_stream["usage"].update(stream.get("usage") or {})
                elif s_type == "message_stop":
                    call = self._context_stream or {}
                    toks = _extract_claude_usage(call.get("usage"))
                    if toks is not None:
                        context_tokens = toks
                        context_at = time.time()
                    self._context_stream = None
            elif typ == "assistant":
                msg = event.get("message") if isinstance(event.get("message"), Mapping) else {}
                api_err = bool(event.get("isApiErrorMessage"))
                if self.verify_model_witness(msg.get("model"), api_error=api_err):
                    clear_model = True
                    self.applied_model = None
                    self.confirmed_canonical_model = None
                toks = _extract_claude_usage(msg.get("usage"))
                if toks is not None:
                    context_tokens = toks
                    context_at = time.time()
                if self.one_shot_future is not None and not api_err:
                    content = msg.get("content")
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, Mapping) and block.get("type") == "text":
                                btext = block.get("text")
                                if isinstance(btext, str):
                                    self._one_shot_assistant_text.append(btext)
            elif typ == "result":
                self._bash_in_flight.clear()
                model_usage = event.get("modelUsage")
                if isinstance(model_usage, Mapping) and len(model_usage) == 1:
                    m_name, m_info = next(iter(model_usage.items()))
                    if self.verify_model_witness(m_name, api_error=bool(event.get("is_error"))):
                        clear_model = True
                        self.applied_model = None
                        self.confirmed_canonical_model = None
                    if isinstance(m_info, Mapping) and type(m_info.get("contextWindow")) is int:
                        context_window = m_info["contextWindow"]
                if self.one_shot_future is not None and not self.one_shot_future.done():
                    raw_result = event.get("result")
                    res_text = raw_result if isinstance(raw_result, str) else "".join(self._one_shot_assistant_text)
                    one_shot_result = {
                        "text": res_text,
                        "is_error": bool(event.get("is_error")),
                        "subtype": event.get("subtype") if isinstance(event.get("subtype"), str) else None,
                        "duration_ms": event.get("duration_ms") if type(event.get("duration_ms")) is int else None,
                        "usage": dict(event["usage"]) if isinstance(event.get("usage"), Mapping) else None,
                        "model_usage": dict(model_usage) if isinstance(model_usage, Mapping) else None,
                    }
            elif typ == "rate_limit_event":
                info = event.get("rate_limit_info") if isinstance(event.get("rate_limit_info"), Mapping) else {}
                if info.get("status") == "rejected":
                    wire_refusal = {"kind": "rate_limit_rejected", "offset": end_offset, "rate_limit_info": dict(info)}

        # The decision is derived from the same non-offset arguments sent to Core.
        turn_ended = typ == "result" and not is_sidechain
        native_turn_end = (
            {
                "generation": self.generation,
                "spool": self.spool_path,
                "start_offset": int(start_offset),
                "end_offset": int(end_offset),
                "type": "result",
                "subtype": event.get("subtype") if isinstance(event.get("subtype"), str) else None,
                "is_error": bool(event.get("is_error")),
            }
            if turn_ended and start_offset is not None else None
        )
        output_args = {key: value for key, value in {
            "context_tokens": context_tokens, "context_window": context_window, "context_at": context_at,
            "clear_claude_model": clear_model, "wire_refusal": wire_refusal,
            "turn_ended": turn_ended, "native_turn_end": native_turn_end, "activity_at": activity_at,
        }.items() if value is not None and value is not False}
        return output_args, one_shot_result

    def _resolve_one_shot_result(self, one_shot_result: dict[str, Any] | None) -> None:
        if one_shot_result is not None and self.one_shot_future is not None and not self.one_shot_future.done():
            self.one_shot_future.set_result(one_shot_result)

    def _project_output_frame(self, raw: bytes, end_offset: int, *, start_offset: int | None = None) -> bool:
        """Parse one complete native JSON frame and return its projector's commit decision unchanged."""
        text = raw.decode("utf-8")
        event = json.loads(text)
        if not isinstance(event, dict):
            raise ValueError("native stdout frame is not a JSON object")
        return self._project_frame(event, text, end_offset, start_offset=start_offset)

    # @beacon[
    #   id=opc@NativeSession.stdout,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Tail Claude frames in order with once-only live acts and commit-coupled fsync plus record_output on host-db. Memory chunks do no fsync or DB work; typed SQLite locks retry until clear or host stopping. Fatal reader errors surface immediately, fail pending controls and the one-shot future, and withhold drain.,
    # ]
    async def stdout(self) -> None:
        """Tail ordered frames off-loop at durable boundaries; surface fatal failures immediately."""
        frame_start = self.process.stdout.offset
        tail = bytearray()
        frame_size = 0
        oversize = False
        uncommitted = False
        try:
            while True:
                chunk = await self.process.stdout.read(65536)
                if not chunk:
                    break
                parts = chunk.split(b"\n")
                for idx, part in enumerate(parts):
                    complete = idx < len(parts) - 1
                    seg = part + (b"\n" if complete else b"")
                    frame_size += len(seg)
                    if not oversize and frame_size <= PARSE_LIMIT:
                        tail.extend(seg)
                    else:
                        oversize = True
                        tail.clear()
                    if complete:
                        end_offset = frame_start + frame_size
                        if oversize:
                            raise ValueError("native stdout frame exceeds the parser bound")
                        text = tail.decode("utf-8")
                        event = json.loads(text)
                        if not isinstance(event, dict):
                            raise ValueError("native stdout frame is not a JSON object")
                        committed = await self._project_frame_async(
                            event, text, end_offset, start_offset=frame_start,
                        )
                        if committed is None:
                            return
                        uncommitted = not committed
                        frame_start = end_offset
                        self.process.stdout.checkpoint = frame_start
                        tail.clear()
                        frame_size = 0
                        oversize = False

            if frame_size:
                raise ValueError("native stdout ended with an incomplete frame")
            if uncommitted:
                await _run_db_step_with_lock_retry(
                    self.host,
                    lambda: (self.process.stdout.retained(), self._record_output_commit(frame_start)),
                    label=f"Claude EOF {self.execution_id} generation {self.generation}",
                )
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            self.reader_error = f"{type(exc).__name__}: {exc}"
            logger.error(
                "Claude stdout reader failed for %s generation %s at offset %s: %s",
                self.execution_id, self.generation, frame_start, self.reader_error,
            )
            for fut in [*self.controls_pending.values(), self.one_shot_future]:
                if fut is not None and not fut.done():
                    fut.set_exception(SendBusy("reader_failed", self.reader_error))
            raise

    async def stderr(self) -> None:
        """Drain stderr.bin to EOF without blocking stdout or exit."""
        while await self.process.stderr.read(65536):
            pass

    # @beacon[
    #   id=opc@NativeSession.exited,
    #   slice_labels=opc-claude-host-sessions,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Await verified exit and successful output readers, then retry record_drained on host-db for typed SQLite locks until clear or host stopping, with no numeric cap and no mark_stopped write; when completed is True, delegate outside that tx via host.run_db to Host.truncate_superseded_stdout. Keep the resident and drain event pending during retries; fatal failures withhold drain and always release writer, event and the matching resident entry.,
    # ]
    async def exited(self) -> None:
        """Retain exit ownership through off-loop lock retry; never write stopped state."""
        from engine import state as engine_state

        await self.process.wait()
        self.process.stdin.close()
        try:
            await self.process.stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        readers_ok = len(self.tasks) >= 3
        if readers_ok:
            reader_results = await asyncio.gather(self.tasks[1], self.tasks[2], return_exceptions=True)
            for name, result in zip(("stdout", "stderr"), reader_results):
                if isinstance(result, BaseException):
                    readers_ok = False
                    logger.error(
                        "Claude %s reader failed for %s generation %s; drain not recorded: %s: %s",
                        name, self.execution_id, self.generation, type(result).__name__, result,
                    )
        else:
            logger.error("Claude output readers missing for %s; drain not recorded", self.execution_id)
        for fut in list(self.controls_pending.values()):
            if not fut.done():
                fut.set_exception(RuntimeError("native process exited before control response"))
        self.controls_pending.clear()
        if self.one_shot_future is not None and not self.one_shot_future.done():
            self.one_shot_future.set_exception(
                SendBusy(
                    "writer_exited_before_result",
                    "native Claude process exited before emitting a result frame",
                    extra={"execution_id": self.execution_id, "generation": self.generation},
                )
            )
        try:
            if readers_ok and self.host.engine_store is not None:
                def record_drain() -> bool:
                    with self.host.engine_store.write(engine_state.drain_write_modules()) as tx:
                        return session_writers.record_drained(
                            tx, session=self.execution_id, generation=self.generation,
                        )

                completed, _ = await _run_db_step_with_lock_retry(
                    self.host, record_drain,
                    label=f"Claude drain {self.execution_id} generation {self.generation}",
                )
                if completed:
                    await self.host.run_db(
                        lambda: self.host.truncate_superseded_stdout(self.execution_id)
                    )
        except Exception:
            logger.exception("Claude drain failed for %s generation %s", self.execution_id, self.generation)
            raise
        finally:
            self.drain_queued_as_not_written()
            self.writes.put_nowait(None)
            self.drained_event.set()
            if self.host.sessions.get(self.sid) is self:
                self.host.sessions.pop(self.sid, None)


# @beacon[
#   id=claude-headless@_drain_spool_file_to_eof,
#   slice_labels=opc-claude-host-sessions,
#   kind=ast,
#   comment=Replay every unread ended-spool Claude frame with process=None through the shared parser and projector: commit durable facts at their ends and one uncommitted final end before returning, never issue control acts. Missing, unreadable, short, malformed or incomplete spools and commit failures raise before record_drained can release X12 holds.,
# ]
def _drain_spool_file_to_eof(
    host: "Host",
    execution_id: str,
    generation: int,
    spool_path: str,
    start_offset: int,
    *,
    applied_model: str | None = None,
) -> int:
    """Project ended output without control acts; commit durable frames and any skipped final end before drain."""
    session = NativeSession(
        host,
        sid=_session_key(execution_id),
        execution_id=execution_id,
        generation=generation,
        process=None,
        spool_path=spool_path,
        run_dir=str(Path(spool_path).parent),
        input_stream_known=False,
        applied_model=applied_model,
    )
    offset = start_offset
    uncommitted = False
    with Path(spool_path).open("rb") as source:
        if source.seek(0, os.SEEK_END) < start_offset:
            raise channels.ShortFile("native spool is shorter than its committed read_offset")
        source.seek(start_offset)
        while raw := source.readline(PARSE_LIMIT + 1):
            if len(raw) > PARSE_LIMIT:
                raise ValueError("native stdout frame exceeds the parser bound")
            if not raw.endswith(b"\n"):
                raise ValueError("native stdout ended with an incomplete frame")
            end_offset = offset + len(raw)
            uncommitted = not session._project_output_frame(raw, end_offset, start_offset=offset)
            offset = end_offset
    if uncommitted:
        session._record_output_commit(offset)
    return offset


class Host:
    """Single-listener Claude & Neon host operating directly over engine.sqlite3 and inline host.sqlite3."""

    # @beacon[
    #   id=opc@Host.__init__,
    #   slice_labels=opc-basic,opc-host-core,
    #   kind=ast,
    #   comment=Load config/allocator-providers.json via allocator_providers.load_provider_data() when model_catalog is None (failing loudly before private_dir/host.lock), then initialize the two-table host restart store and Core engine store with one max_workers=1 host-db executor, shut down before closing Core. Preserve F1 reader DI, halt_lock_path DI forwarded to AntigravityRuntime, host.lock, C7 transfer, Runtime and metrics, and signal-free I-9 adoption. Startup warm buckets distinguish adopted writable streams from input_not_known deaf streams, ended and uncertain.,
    # ]
    def __init__(
        self,
        root: str | os.PathLike[str] = STATE_ROOT,
        socket_path: str | os.PathLike[str] = SOCKET_PATH,
        *,
        engine_store: EngineStore | None = None,
        engine_path: str | os.PathLike[str] | None = None,
        launch_builder: Callable[..., dict[str, Any]] | None = None,
        agy_launch_builder: Callable[..., dict[str, Any]] | None = None,
        agy_scope_spawner: Callable[..., Any] | None = None,
        auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
        bound_usage_reader: Callable[[str | None], dict[str, Any]] | None = None,
        f1_config_path: str | os.PathLike[str] | None = None,
        host_lock_fd: int | None = None,
        operation_id: str | None = None,
        ready_fd: int | None = None,
        model_catalog: Mapping[str, Any] | None = None,
        proc: Path = PROC,
        boot_id_path: Path = BOOT_ID_PATH,
        cgroup_root: Path = Path("/sys/fs/cgroup"),
        halt_lock_path: str | os.PathLike[str] = DEFAULT_HALT_LOCK,
    ) -> None:
        from .host_start import _identity_from_file

        self.model_catalog = (
            allocator_providers.load_provider_data() if model_catalog is None else model_catalog
        )
        self.source = _identity_from_file(__file__)
        self.root = private_dir(root)
        self.socket_path = Path(socket_path)
        self.proc = Path(proc)
        self.boot_id_path = Path(boot_id_path)
        self.cgroup_root = Path(cgroup_root)
        self.halt_lock_path = Path(halt_lock_path)

        self.host_lock = owner_lock(self.root / "host.lock", inherited_fd=host_lock_fd)
        self.start_operation = operation_id
        self.ready_fd = ready_fd
        self.own_witness = capture_witness(os.getpid(), proc=self.proc, boot_id_path=self.boot_id_path)

        self.store = Store(self.root)
        if engine_store is not None:
            self.engine_store = engine_store
            self._owns_engine_store = False
        elif engine_path is not None:
            self.engine_store = EngineStore.open(engine_path)
            self._owns_engine_store = True
        else:
            self.engine_store = EngineStore.open()
            self._owns_engine_store = True
        self._db_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="host-db",
        )

        try:
            self.c7_transfer = self.transfer_at_c7()
        except BaseException:
            self.close_stores()
            raise

        self.launch_builder = launch_builder
        self.auth_reader = auth_reader
        self.bound_usage_reader = bound_usage_reader
        self.f1_config_path = f1_config_path
        self.sessions: dict[str, NativeSession] = {}
        self.stopping = False
        self.shutdown_task: asyncio.Task[Any] | None = None
        self.channel_tail_task: asyncio.Task[Any] | None = None
        self.server: asyncio.AbstractServer | None = None
        self.launch_lock = asyncio.Lock()
        self.warm: dict[str, list[str]] = {"adopted": [], "input_not_known": [], "ended": [], "uncertain": []}
        self.adopted_starts: list[Any] = []
        self.health_parts: list[Callable[[], dict[str, Any]]] = []
        self.serve_parts: list[Any] = []
        self._ready_stop_tasks: set[asyncio.Task[Any]] = set()

        from .antigravity import Runtime as AntigravityRuntime

        self.antigravity = AntigravityRuntime(
            self,
            builder=agy_launch_builder,
            scope_spawner=agy_scope_spawner,
            proc=self.proc,
            boot_id_path=self.boot_id_path,
            cgroup_root=self.cgroup_root,
            halt_lock_path=self.halt_lock_path,
        )
        self.metrics = metrics.attach(self)

        adoption.adopt_all(self, proc=self.proc, boot_id_path=self.boot_id_path)

    # @beacon[
    #   id=opc@Host.transfer_at_c7,
    #   slice_labels=opc-host-store,
    #   kind=ast,
    #   comment=One-time C7 host-store transfer (U3-P16, temporary until C7 step 11 deletion): while predecessor legacy tables remain in host.sqlite3, inserts live Claude and all live/closed Neon rows into engine.sqlite3 once each with atomic X6 purge rows, verifies Neon count, and drops all 27 legacy tables before adoption.,
    # ]
    def transfer_at_c7(self) -> dict[str, Any] | None:
        from . import transfer

        return transfer.transfer_host_at_c7(self.store, self.engine_store)

    def close_stores(self) -> None:
        """Finish the sole off-loop DB worker before closing owned handles and host.lock."""
        self._db_executor.shutdown(wait=True, cancel_futures=False)
        self.store.close()
        if self._owns_engine_store and self.engine_store is not None:
            self.engine_store.close()
        if self.host_lock is not None:
            try:
                os.close(self.host_lock)
            except OSError:
                pass
            self.host_lock = None

    async def run_db(self, fn: Callable[[], _T]) -> _T:
        """Submit one DB step containing at most one Store.write transaction."""
        return await asyncio.get_running_loop().run_in_executor(self._db_executor, fn)

    # @beacon[
    #   id=opc@Host.truncate_superseded_stdout,
    #   slice_labels=opc-claude-host-sessions,opc-neon-host,opc-stores,
    #   kind=ast,
    #   comment=Single open-phase host stdout retirement for Claude and Neon ([ap:88JSZE] rev 3): reads Room recorded live_state=='running', generation, drain, root and spool facts, derives issued ordinals 1..min(G-1,D) on canonical run_dir/gNNNNNN/stdout.bin paths, excludes null or matching replay spool, opens only existing non-symlink regular files outside SQLite, rechecks Room in the short immediate state tx with zero DB writes, performs ftruncate(0) + size check, leaves all roots/siblings/inodes untouched, and logs retirement errors locally without altering launch/drain/adoption semantics.,
    # ]
    def truncate_superseded_stdout(self, execution_id: str) -> None:
        """Zero-length retire eligible superseded drained stdout for one running Claude or Neon session."""
        if self.engine_store is None or not isinstance(execution_id, str) or not execution_id:
            return
        room = Room.over(self.engine_store)
        try:
            ans = room.session(execution_id, live=False)
        except Exception as error:
            logger.warning(
                "truncate_superseded_stdout: Room.session failed for %s: %s: %s",
                execution_id,
                type(error).__name__,
                error,
            )
            return
        if not isinstance(ans, Mapping) or ans.get("ok") is not True:
            logger.warning(
                "truncate_superseded_stdout: Room.session returned non-ok for %s: %r",
                execution_id,
                ans,
            )
            return
        row = ans.get("data")
        if not isinstance(row, Mapping):
            logger.warning("truncate_superseded_stdout: Room.session returned no row for %s", execution_id)
            return
        if row.get("engine") not in ("claude", "antigravity"):
            return
        if row.get("live_state") != "running":
            return
        gen = row.get("generation")
        drained = row.get("drained_generation")
        if type(gen) is not int or type(drained) is not int or gen < 1 or drained < 1:
            return
        upper = min(gen - 1, drained)
        if upper < 1:
            return
        run_dir = row.get("run_dir")
        outer_spool = row.get("spool")
        if not isinstance(run_dir, str) or not run_dir.strip():
            return
        if not isinstance(outer_spool, str) or not outer_spool.strip():
            return

        run_dir_path = Path(run_dir)
        try:
            run_st = os.lstat(run_dir_path)
        except FileNotFoundError:
            return
        except OSError as error:
            logger.warning(
                "truncate_superseded_stdout: lstat run_dir failed for %s path=%s: %s",
                execution_id,
                run_dir_path,
                error,
            )
            return
        if stat.S_ISLNK(run_st.st_mode) or not stat.S_ISDIR(run_st.st_mode):
            logger.warning(
                "truncate_superseded_stdout: run_dir is not a real directory for %s path=%s",
                execution_id,
                run_dir_path,
            )
            return

        norm_outer_spool = os.path.normpath(os.path.abspath(outer_spool))
        try:
            outer_spool_st = os.lstat(outer_spool)
        except OSError:
            outer_spool_st = None

        for g in range(1, upper + 1):
            gen_dir = run_dir_path / f"g{g:06d}"
            candidate = gen_dir / "stdout.bin"
            norm_candidate = os.path.normpath(os.path.abspath(str(candidate)))
            if norm_candidate == norm_outer_spool:
                continue

            try:
                dir_fd = os.open(gen_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except FileNotFoundError:
                continue
            except OSError as error:
                logger.warning(
                    "truncate_superseded_stdout: open dir failed for %s g=%d path=%s: %s",
                    execution_id,
                    g,
                    gen_dir,
                    error,
                )
                continue

            try:
                fd = os.open("stdout.bin", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
            except FileNotFoundError:
                continue
            except OSError as error:
                logger.warning(
                    "truncate_superseded_stdout: open failed for %s g=%d path=%s: %s",
                    execution_id,
                    g,
                    candidate,
                    error,
                )
                continue
            finally:
                os.close(dir_fd)

            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    logger.warning(
                        "truncate_superseded_stdout: non-regular stdout candidate for %s g=%d path=%s mode=%#o",
                        execution_id,
                        g,
                        candidate,
                        st.st_mode,
                    )
                    continue
                if st.st_size == 0:
                    continue
                if outer_spool_st is not None and (outer_spool_st.st_dev, outer_spool_st.st_ino) == (
                    st.st_dev,
                    st.st_ino,
                ):
                    continue

                with self.engine_store.write("state") as tx:
                    tx_ans = room.session(execution_id, tx=tx, live=False)
                    if not isinstance(tx_ans, Mapping) or tx_ans.get("ok") is not True:
                        logger.warning(
                            "truncate_superseded_stdout: transactional Room.session failed for %s g=%d path=%s: %r",
                            execution_id,
                            g,
                            candidate,
                            tx_ans,
                        )
                        continue
                    tx_row = tx_ans.get("data")
                    if not isinstance(tx_row, Mapping):
                        logger.warning(
                            "truncate_superseded_stdout: transactional Room.session returned no row for %s g=%d path=%s",
                            execution_id,
                            g,
                            candidate,
                        )
                        continue
                    if tx_row.get("engine") not in ("claude", "antigravity"):
                        continue
                    if tx_row.get("live_state") != "running":
                        return
                    tx_gen = tx_row.get("generation")
                    tx_drained = tx_row.get("drained_generation")
                    tx_run_dir = tx_row.get("run_dir")
                    tx_spool = tx_row.get("spool")
                    if (
                        type(tx_gen) is not int
                        or type(tx_drained) is not int
                        or not (g < tx_gen and tx_drained >= g)
                    ):
                        continue
                    if not isinstance(tx_run_dir, str) or tx_run_dir != run_dir:
                        logger.warning(
                            "truncate_superseded_stdout: run_dir mismatch for %s g=%d expected=%r got=%r",
                            execution_id,
                            g,
                            run_dir,
                            tx_run_dir,
                        )
                        continue
                    if not isinstance(tx_spool, str) or not tx_spool.strip():
                        continue
                    if os.path.normpath(os.path.abspath(tx_spool)) == norm_candidate:
                        continue
                    os.ftruncate(fd, 0)
                    after_st = os.fstat(fd)
                    if after_st.st_size != 0:
                        logger.warning(
                            "truncate_superseded_stdout: post-truncate size nonzero (%d) for %s g=%d path=%s",
                            after_st.st_size,
                            execution_id,
                            g,
                            candidate,
                        )
            except OSError as error:
                logger.warning(
                    "truncate_superseded_stdout: truncate failed for %s g=%d path=%s: %s",
                    execution_id,
                    g,
                    candidate,
                    error,
                )
                continue
            except Exception as error:
                logger.warning(
                    "truncate_superseded_stdout: failed for %s g=%d path=%s: %s: %s",
                    execution_id,
                    g,
                    candidate,
                    type(error).__name__,
                    error,
                )
                continue
            finally:
                os.close(fd)

    def _drain_holders(self) -> list[dict[str, Any]]:
        holders: list[dict[str, Any]] = []
        for sess in (*self.sessions.values(), *self.antigravity.sessions.values()):
            proc = getattr(sess, "process", None)
            if sess.writer_busy or channels.pending_write_bytes(proc) > 0:
                holders.append(
                    {
                        "execution_id": sess.execution_id,
                        "generation": sess.generation,
                        "message": dict(sess.current_write) if sess.current_write else None,
                    }
                )
        return holders

    def health(self) -> dict[str, Any]:
        """Host process, build, implemented verbs matching Host.dispatch, drain holders and live computed deaf residents (no dropped tables)."""
        live_deaf: list[dict[str, Any]] = []
        for engine, sessions in (("claude", self.sessions), ("antigravity", self.antigravity.sessions)):
            for sess in sessions.values():
                if (
                    not sess.input_stream_known
                    and sess.process is not None
                    and sess.process.returncode is None
                ):
                    live_deaf.append(
                        {
                            "execution_id": sess.execution_id,
                            "generation": sess.generation,
                            "engine": engine,
                        }
                    )
        live_deaf.sort(key=lambda item: item["execution_id"])
        answer: dict[str, Any] = {
            "protocol_version": 1,
            "host_pid": os.getpid(),
            "process_witness": capture_witness(os.getpid(), proc=self.proc, boot_id_path=self.boot_id_path),
            "operation_id": self.start_operation,
            "state_root": str(self.root),
            "socket_path": str(self.socket_path),
            "source": self.source,
            "implemented": list(IMPLEMENTED_VERBS),
            # oc_backend.SEAT_INTERFACE: every Claude seat start (dispatch, quick, fork) requires it.
            "seat_interface": 1,
            "stopping": self.stopping,
            "drain_holders": self._drain_holders(),
            "warm": {key: list(ids) for key, ids in self.warm.items()},
            "input_not_known": live_deaf,
            "reader_errors": sorted(
                (
                    {"execution_id": sess.execution_id, "generation": sess.generation,
                     "engine": engine, "error": sess.reader_error}
                    for engine, residents in (("claude", self.sessions), ("antigravity", self.antigravity.sessions))
                    for sess in residents.values() if sess.reader_error is not None
                ),
                key=lambda row: row["execution_id"],
            ),
        }
        for part in self.health_parts:
            answer.update(part())
        return answer

    def _require_session(self, execution_id: str, generation: int) -> NativeSession:
        key = _session_key(execution_id)
        sess = self.sessions.get(key)
        if sess is None:
            raise coded(ValueError(f"no live Claude session for {execution_id!r}"), EXECUTION_NOT_FOUND)
        if isinstance(generation, bool) or not isinstance(generation, int) or sess.generation != generation:
            raise SendBusy(
                "generation_mismatch",
                f"requested generation {generation!r} != current {sess.generation}",
            )
        return sess

    async def _resolve_claude_preflight(
        self,
        *,
        mode: str,
        role: str,
        canonical_model: str,
        base_session: Mapping[str, Any] | None = None,
        expect_login: str | None = None,
        is_fork_session: bool = False,
        app_act: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        """Compute bound preflight outside SQLite using the explicit act or the resume's recorded act."""
        sel_ans = await self.run_db(lambda: Room(self.engine_store).login_selection())
        return await asyncio.to_thread(
            accounts.prepare_claude_preflight,
            None,
            selected_login=sel_ans,
            mode=mode,
            role=role,
            canonical_model=canonical_model,
            base_session=base_session,
            expect_login=expect_login,
            is_fork_session=is_fork_session,
            auth_reader=self.auth_reader,
            bound_usage_reader=self.bound_usage_reader,
            config_path=self.f1_config_path,
            app_act=app_act,
        )

    # @beacon[
    #   id=opc@Host.launch,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Launch Claude generation 1 with pre-effect role_policy validation (non-sealed launches when launch_builder is None), host-owned bound preflight plus halt.lock preflight read outside launch_lock and SQLite, and atomic session birth: accept an explicit app_act only from the established peer-attested App, pass it through F1 X1 for immutable recording, validate typed one_shot_user (plain string or semantic text-block list with <=1 cache mark) for sealed writers, and preserve caller checks, job starts, snapshots, FIFO spawn and initialization.,
    # ]
    async def launch(
        self,
        *,
        cwd: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        system_prompt: str | None = None,
        native_uuid: str | None = None,
        await_confirmation: bool = False,
        resume: bool = False,
        role: str = "worker",
        agent: str | None = None,
        program: str | None = None,
        program_kind: str | None = None,
        socket_handle: str | None = None,
        parent: str | None = None,
        seat: str | None = None,
        close_on_done: int = 0,
        label: str | None = None,
        excluded_families: Any = None,
        requested_ladder: str | None = None,
        requested_rung: str | None = None,
        prompt_source: str | None = None,
        workflowy_url: str | None = None,
        caller_check: Mapping[str, Any] | None = None,
        require_seat: str | None = None,
        start_args: Mapping[str, Any] | None = None,
        catalog: Mapping[str, Any] | None = None,
        auto_initialize: bool = True,
        attested_job_start: bool = False,
        attested_peer: str | None = None,
        sealed_writer: bool = False,
        output_tokens: int | None = None,
        one_shot_user: str | list[dict[str, Any]] | None = None,
        start_key: str | None = None,
        app_act: str | None = None,
    ) -> dict[str, Any]:
        """Start generation 1 with atomic admission and an optional explicit, peer-attested App act."""
        import model_catalog
        import oc_backend
        from engine import state as engine_state

        if self.stopping:
            raise SendBusy("host_exiting", "host is exiting; launch refused")
        if app_act is not None:
            if not isinstance(app_act, str) or not app_act.strip() or app_act != app_act.strip():
                raise SendBusy("invalid_argument", "app_act must be a trimmed non-empty string")
            if attested_peer != "app:oc-manager-app":
                raise SendBusy("not_attested", "app_act requires the peer-attested app:oc-manager-app")
        missing = [name for name, value in (("cwd", cwd), ("model", model), ("effort", effort),
                                            ("system_prompt", system_prompt)) if value is None]
        if missing:
            raise SendBusy(
                "invalid_argument",
                f"launch requires {', '.join(missing)}; the caller sent none "
                "(a Manager's are built by claude_headless.manager.manager_launch_spec)",
            )
        if type(resume) is not bool:
            raise SendBusy("invalid_argument", "resume must be a boolean")
        if resume:
            raise SendBusy("invalid_argument", "use method 'resume' instead of launch(resume=True)")
        if type(sealed_writer) is not bool:
            raise SendBusy("invalid_argument", "sealed_writer must be a boolean")
        if output_tokens is not None and (type(output_tokens) is not int or output_tokens <= 0 or output_tokens >= 2**63):
            raise SendBusy("invalid_argument", "output_tokens must be a positive signed 64-bit integer")
        if start_key is not None and (
            not isinstance(start_key, str) or not start_key.strip() or start_key != start_key.strip()
        ):
            raise SendBusy("invalid_argument", "start_key must be a non-empty stripped string")
        validated_one_shot_user: str | list[dict[str, Any]] | None = None
        if sealed_writer:
            try:
                validated_one_shot_user = launch_mod.validate_one_shot_user(one_shot_user)
            except ValueError as err:
                raise SendBusy("invalid_argument", f"sealed_writer=True invalid one_shot_user: {err}") from None
            if role != "worker":
                raise SendBusy("invalid_argument", f"sealed_writer=True requires role='worker', got {role!r}")
            if type(close_on_done) is not int or close_on_done != 1:
                raise SendBusy("invalid_argument", f"sealed_writer=True requires close_on_done=1, got {close_on_done!r}")
            if program is not None:
                raise SendBusy("invalid_argument", "sealed_writer=True requires program=None")
            if program_kind not in (None, "freestanding"):
                raise SendBusy(
                    "invalid_argument",
                    f"sealed_writer=True requires program_kind='freestanding' or None, got {program_kind!r}",
                )
            if seat is not None:
                raise SendBusy("invalid_argument", "sealed_writer=True requires seat=None")
            if parent is not None:
                raise SendBusy("invalid_argument", "sealed_writer=True requires parent=None")
            if auto_initialize is not True:
                raise SendBusy("invalid_argument", "sealed_writer=True requires auto_initialize=True")
        elif one_shot_user is not None:
            raise SendBusy("invalid_argument", "one_shot_user is forbidden when sealed_writer=False")
        if attested_job_start:
            if (
                not isinstance(attested_peer, str)
                or not attested_peer.startswith("job:")
                or len(attested_peer) <= 4
                or attested_peer != attested_peer.strip()
            ):
                raise SendBusy(
                    "not_attested",
                    "attested_job_start=True requires kernel-attested job peer via SO_PEERPIDFD",
                )

        sid = str(uuid.uuid4()) if native_uuid is None else native_id(native_uuid)
        execution_id = _execution_id_for(sid)
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
            raise ValueError(f"cwd must be an existing absolute directory: {cwd}")
        if not isinstance(system_prompt, str):
            raise ValueError("system_prompt must be a string")
        bare_model = oc_backend.native_model_arg("claude", model)
        canonical_model = oc_backend.canonical_model_id("claude", model)
        efforts = model_catalog.canonical_efforts()
        if not isinstance(effort, str) or effort not in efforts:
            raise ValueError(f"effort must be one of {', '.join(efforts)}: {effort!r}")
        if not sealed_writer and self.launch_builder is None:
            launch_mod.role_policy(role)

        eff_preflight, eff_account, _ = await self._resolve_claude_preflight(
            mode="launch",
            role=role,
            canonical_model=canonical_model,
            app_act=app_act,
        )
        eff_preflight = dict(eff_preflight)
        eff_preflight["halt_lock"] = await asyncio.to_thread(
            ops_fillers.read_halt_recovery_preflight,
            self.halt_lock_path,
        )

        async with self.launch_lock:
            current_boot = _read_boot_id(self.boot_id_path)
            if current_boot is None:
                raise SendBusy("boot_id_unreadable", "kernel boot_id is unreadable; cannot start generation")

            session_dir = private_dir(self.root / sid)
            gen_dir = private_dir(session_dir / "g000001")
            spool_path = str(gen_dir / "stdout.bin")
            binding = secrets.token_urlsafe(32)
            binding_sha256 = hashlib.sha256(binding.encode("utf-8")).hexdigest()

            eff_program_kind = program_kind or ("program" if program is not None else "freestanding")
            core_row: dict[str, Any] = {
                "id": execution_id,
                "engine": "claude",
                "program": program,
                "socket": socket_handle,
                "parent": parent,
                "role": role,
                "model": None,
                "requested_model": canonical_model,
                "requested_ladder": requested_ladder,
                "requested_rung": requested_rung,
                "generation": 1,
                "pid": None,
                "pid_start": None,
                "boot_id": current_boot,
                "binding_sha256": binding_sha256,
                "spool": None,
                "read_offset": None,
                "seat": seat,
                "holds_seat": 0,
                "covered_seq": 0,
                "program_kind": eff_program_kind,
                "run_dir": str(session_dir),
                "cwd": cwd,
                "effort": effort,
                "close_on_done": close_on_done,
                "excluded_families": excluded_families if program is None else None,
                "prompt_source": prompt_source,
            }
            if label is not None:
                core_row["label"] = label

            eff_catalog = catalog if catalog is not None else self.model_catalog
            with self.engine_store.write(engine_state.start_write_modules()) as tx:
                session_writers.start(
                    tx,
                    core_row=core_row,
                    caller_check=caller_check,
                    require_seat=require_seat,
                    preflight=eff_preflight,
                    start_args=start_args,
                    start_key=start_key,
                    catalog=eff_catalog,
                    attested_peer=attested_peer if attested_job_start else None,
                )

            spawn_attempted = False
            process: channels.Process | None = None
            try:
                if self.launch_builder is not None:
                    spec = self.launch_builder(
                        session_dir,
                        native_uuid=sid,
                        cwd=cwd,
                        model=bare_model,
                        effort=effort,
                        system_prompt=system_prompt,
                        resume=False,
                        generation=1,
                        sealed_writer=sealed_writer,
                        output_tokens=output_tokens,
                    )
                    if not (session_dir / "prompt.md").is_file():
                        launch_mod._write_private(session_dir / "prompt.md", system_prompt.encode("utf-8"))
                    if not (session_dir / "settings.json").is_file():
                        launch_mod._write_private(session_dir / "settings.json", b"{}\n")
                    if not (session_dir / "mcp.json").is_file():
                        launch_mod._write_private(session_dir / "mcp.json", b'{"mcpServers":{}}\n')
                    if not (session_dir / "launch.json").is_file():
                        safe_doc = spec.get("safe") if isinstance(spec.get("safe"), Mapping) else {
                            "session_id": sid,
                            "cwd": cwd,
                            "model": bare_model,
                            "effort": effort,
                            "run_dir": str(session_dir),
                        }
                        launch_mod._write_private(
                            session_dir / "launch.json",
                            (json.dumps(safe_doc, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                        )
                else:
                    spec = launch_mod.build_launch(
                        session_dir,
                        native_uuid=sid,
                        cwd=cwd,
                        model=bare_model,
                        effort=effort,
                        system_prompt=system_prompt,
                        resume=False,
                        workflowy_url=workflowy_url,
                        role=role,
                        account=eff_account,
                        generation=1,
                        sealed_writer=sealed_writer,
                        output_tokens=output_tokens,
                    )
                    launch_mod._write_private(
                        session_dir / "launch.json",
                        (json.dumps(spec["safe"], indent=2, sort_keys=True) + "\n").encode("utf-8"),
                    )
                child_env = dict(spec["env"])
                child_env.update(
                    CC_CONTEXT_EXECUTION_ID=execution_id,
                    CC_CONTEXT_GENERATION="1",
                    CC_CONTEXT_BINDING=binding,
                    CC_CONTEXT_HOST_SOCKET=str(self.socket_path),
                )
                spawn_attempted = True
                # FIFO-only spawn: channels.SetupError refuses by name with zero pipe-lane fallback.
                process = channels.spawn(
                    spec["argv"],
                    run_dir=gen_dir,
                    cwd=cwd,
                    env=child_env,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
            except BaseException as exc:
                pre_exec = (not spawn_attempted) or bool(getattr(exc, "before_process_ran", False))
                mods = engine_state.failed_start_write_modules() if pre_exec else engine_state.park_write_modules()
                with self.engine_store.write(mods) as tx:
                    session_writers.close_failed_start(
                        tx, session=execution_id, before_process_ran=pre_exec,
                        entry_point="host.launch.pre_exec_failed" if pre_exec else "host.launch.spawn_failed",
                        requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                    )
                raise

            witness_dict = process.proof
            stop_requested = False
            try:
                if witness_dict is not None:
                    with self.engine_store.write("state") as tx:
                        rp = session_writers.record_process(
                            tx,
                            session=execution_id,
                            generation=1,
                            pid=int(witness_dict["pid"]),
                            pid_start=int(witness_dict["pid_start"]),
                            spool=spool_path,
                            engine_session_id=sid,
                        )
                        stop_requested = bool(rp["stop_requested"])

                if stop_requested:
                    # U3-P1: a host that records a pid for a close-requested session ends that process immediately.
                    await close_task.stop_generation(
                        self,
                        execution_id,
                        1,
                        witness=witness_dict,
                        run_scope=None,
                        recorded_boot_id=current_boot,
                        reason="close",
                        entry_point="host.launch.stop_requested",
                        requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                        proc=self.proc,
                        boot_id_path=self.boot_id_path,
                    )
                    process.close_readers()
                    if sealed_writer:
                        raise SendBusy(
                            "session_stopped",
                            "session close was requested before one-shot writer initialized",
                            extra={"execution_id": execution_id, "generation": 1},
                        )
                    return {
                        "execution_id": execution_id,
                        "native_uuid": sid,
                        "generation": 1,
                        "model": None,
                        "route_supported": False,
                        "pid": witness_dict["pid"] if witness_dict else None,
                        "stop_requested": True,
                        "run_dir": str(session_dir),
                    }

                session = NativeSession(
                    self,
                    sid=sid,
                    execution_id=execution_id,
                    generation=1,
                    process=process,
                    spool_path=spool_path,
                    run_dir=str(gen_dir),
                    binding=binding,
                    input_stream_known=True,
                    boot_id=current_boot,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
                session.confirmed_canonical_model = None
                session.route_supported = False
                session.initialize_reply = None
                self.sessions[sid] = session
                session.start()
            except SendBusy:
                raise
            except BaseException:
                failed_rec: dict[str, Any] = {}
                try:
                    with self.engine_store.write(engine_state.park_write_modules()) as tx:
                        session_writers.close_failed_start(
                            tx, session=execution_id, before_process_ran=False,
                            entry_point="host.launch.failed_cleanup",
                            requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                            target_witness={**witness_dict, "spool": spool_path} if witness_dict else None,
                            receipt_out=failed_rec,
                        )
                finally:
                    if witness_dict is not None:
                        await close_task.stop_generation(
                            self,
                            execution_id,
                            1,
                            witness=witness_dict,
                            run_scope=None,
                            recorded_boot_id=current_boot,
                            reason="close",
                            stop_receipt=failed_rec.get("stop_receipt"),
                            entry_point="host.launch.failed_cleanup",
                            requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                            proc=self.proc,
                            boot_id_path=self.boot_id_path,
                        )
                raise

            launch_reply: dict[str, Any] = {
                "execution_id": execution_id,
                "native_uuid": sid,
                "generation": 1,
                "model": getattr(session, "confirmed_canonical_model", None),
                "route_supported": bool(getattr(session, "route_supported", False)),
                "pid": witness_dict["pid"] if witness_dict else None,
                "process_witness": witness_dict,
                "spool": spool_path if witness_dict else None,
                "run_dir": str(session_dir),
            }
            if not sealed_writer:
                if auto_initialize and witness_dict is not None:
                    if await_confirmation:
                        await self._initialize_session(session, is_new_start=True, raise_on_error=True)
                    else:
                        task = asyncio.create_task(
                            self._initialize_session(session, is_new_start=True, raise_on_error=False)
                        )
                        session.control_tasks.add(task)
                        task.add_done_callback(session.control_tasks.discard)
                launch_reply["model"] = getattr(session, "confirmed_canonical_model", None)
                launch_reply["route_supported"] = bool(getattr(session, "route_supported", False))
                return launch_reply

        # OUTSIDE self.launch_lock (sealed_writer=True): never hold launch_lock across the model turn.
        if witness_dict is None:
            session.process.terminate()
            await session.drained_event.wait()
            raise SendBusy(
                "process_witness_unavailable",
                "child process witness unavailable for one-shot writer",
                extra={"execution_id": execution_id, "generation": 1},
            )
        assert validated_one_shot_user is not None
        return await self._await_one_shot_writer(
            session,
            execution_id=execution_id,
            witness_dict=witness_dict,
            one_shot_user=validated_one_shot_user,
            launch_reply=launch_reply,
        )

    async def _await_one_shot_writer(
        self,
        session: NativeSession,
        *,
        execution_id: str,
        witness_dict: dict[str, Any],
        one_shot_user: str | list[dict[str, Any]],
        launch_reply: dict[str, Any],
    ) -> dict[str, Any]:
        """Await one sealed one-shot Claude writer turn outside launch_lock; stop generation cleanly in finally."""
        try:
            try:
                admitted_login = await self._initialize_session(session, is_new_start=True, raise_on_error=True)
            except SendBusy as err:
                extra = dict(error_extra(err))
                extra.setdefault("execution_id", execution_id)
                extra.setdefault("generation", 1)
                raise SendBusy(err.code, err.detail, extra=extra) from None
            except StateRefused as err:
                extra = dict(err.details) if isinstance(err.details, Mapping) else {}
                extra.setdefault("execution_id", execution_id)
                extra.setdefault("generation", 1)
                raise SendBusy(err.code, err.message, extra=extra) from None
            except Exception as err:
                raise SendBusy(
                    "initialize_failed",
                    f"one-shot writer initialization failed: {type(err).__name__}: {err}",
                    extra={"execution_id": execution_id, "generation": 1},
                ) from None

            if self.stopping:
                raise SendBusy(
                    "host_exiting",
                    "host is exiting; one-shot writer aborted",
                    extra={"execution_id": execution_id, "generation": 1},
                )

            session.one_shot_future = asyncio.get_running_loop().create_future()
            if session.drained_event.is_set() or session.process.returncode is not None:
                raise SendBusy(
                    "writer_exited_before_result",
                    "native Claude process exited before emitting a result frame",
                    extra={"execution_id": execution_id, "generation": 1},
                )
            content = launch_mod.format_one_shot_user_content(one_shot_user)
            payload = {
                "type": "user",
                "message": {"role": "user", "content": content},
            }
            session._enqueue_raw(
                (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"),
                "one_shot_user",
                {"execution_id": execution_id},
            )
            frame_res = await session.one_shot_future
        finally:
            stop_res = await self.stop_session(
                execution_id, 1, witness=witness_dict, reason="close",
                entry_point="host.one_shot_finish",
            )
            if stop_res.get("status") in ("orphans_ended", "already_absent"):
                await session.drained_event.wait()

        is_error = frame_res["is_error"]
        text = frame_res["text"]
        subtype = frame_res["subtype"]
        if is_error:
            raise SendBusy(
                "claude_writer_error",
                text.strip() or f"Claude one-shot writer returned is_error=True (subtype={subtype!r})",
                extra={"execution_id": execution_id, "generation": 1, "subtype": subtype},
            )
        if not text.strip():
            raise SendBusy(
                "claude_empty_text",
                f"Claude one-shot writer returned empty text (subtype={subtype!r})",
                extra={"execution_id": execution_id, "generation": 1, "subtype": subtype},
            )

        confirmed_model = session.confirmed_canonical_model
        reply = dict(launch_reply)
        reply["model"] = confirmed_model
        reply["route_supported"] = bool(session.route_supported)
        reply["writer_result"] = {
            "text": text,
            "model": confirmed_model,
            "account": admitted_login,
            "duration_ms": frame_res["duration_ms"],
            "usage": frame_res["usage"],
            "is_error": False,
            "subtype": subtype,
        }
        return reply

    # @beacon[
    #   id=claude-headless@Host.fork,
    #   slice_labels=opc-claude-host-sessions,opc-host-core,
    #   kind=ast,
    #   comment=Fork Claude from Room.session and the verified root birth snapshot, refusing purged bases with session_deleted, inheriting model/effort/cwd/prompt and computing host-owned F1 affinity/quota preflight plus halt.lock preflight outside launch_lock and SQLite; pass caller_check, require_seat, start_args (incl. row, context_target and halt_recovery) and X12 native_source into sessions.start, then preserve the child snapshot, admitted account, native fork flags, failed-start distinction and initialization.,
    # ]
    async def fork(
        self,
        *,
        source_execution_id: str,
        model: str | None = None,
        effort: str | None = None,
        cwd: str | None = None,
        system_prompt: str | None = None,
        native_uuid: str | None = None,
        await_confirmation: bool = False,
        role: str = "worker",
        agent: str | None = None,
        program: str | None = None,
        program_kind: str | None = None,
        socket_handle: str | None = None,
        parent: str | None = None,
        seat: str | None = None,
        close_on_done: int = 0,
        label: str | None = None,
        excluded_families: Any = None,
        requested_ladder: str | None = None,
        requested_rung: str | None = None,
        prompt_source: str | None = None,
        workflowy_url: str | None = None,
        caller_check: Mapping[str, Any] | None = None,
        require_seat: str | None = None,
        start_args: Mapping[str, Any] | None = None,
        catalog: Mapping[str, Any] | None = None,
        auto_initialize: bool = True,
    ) -> dict[str, Any]:
        """Fork a Claude session with caller and required-seat authority checked in the start transaction."""
        import model_catalog
        import oc_backend
        from engine import state as engine_state

        if self.stopping:
            raise SendBusy("host_exiting", "host is exiting; fork refused")
        if role in seat_roles.manager_conversation_roles():
            raise ValueError("a fork never runs as a Manager (a Manager is forked only into a worker)")

        base_ans = Room(self.engine_store).session(source_execution_id, live=False)
        if not base_ans.get("ok"):
            raise coded(ValueError(f"source session {source_execution_id!r} not found"), EXECUTION_NOT_FOUND)
        base = base_ans["data"]
        if base.get("engine") != "claude":
            raise ValueError(f"Host.fork handles Claude sessions only, got engine={base.get('engine')!r}")
        if base.get("purge_state") == "purged":
            raise SendBusy("session_deleted", f"session {source_execution_id!r} is deleted")

        base_run_dir = base.get("run_dir")
        base_dir = Path(base_run_dir) if isinstance(base_run_dir, str) and base_run_dir.strip() else None
        if base_dir is None or not base_dir.is_dir() or any(
            not (base_dir / fname).is_file() for fname in ("prompt.md", "settings.json", "mcp.json", "launch.json")
        ):
            raise SendBusy(
                "snapshot_missing",
                f"fork base {source_execution_id!r} missing birth snapshot under {base_run_dir!r}",
            )

        if model is None:
            base_model = base.get("model")
            if not isinstance(base_model, str) or not base_model.strip():
                raise SendBusy(
                    "model_not_known",
                    f"fork base {source_execution_id!r} has null confirmed model; pass explicit model",
                )
            eff_model_raw = base_model
        else:
            eff_model_raw = model
        bare_model = oc_backend.native_model_arg("claude", eff_model_raw)
        canonical_model = oc_backend.canonical_model_id("claude", eff_model_raw)

        eff_effort = base.get("effort") if effort is None else effort
        if eff_effort is None:
            raise SendBusy("effort_not_recorded", f"fork base {source_execution_id!r} has null effort")
        efforts = model_catalog.canonical_efforts()
        if not isinstance(eff_effort, str) or eff_effort not in efforts:
            raise ValueError(f"effort must be one of {', '.join(efforts)}: {eff_effort!r}")

        eff_cwd = base.get("cwd") if cwd is None else cwd
        if not isinstance(eff_cwd, str) or not eff_cwd.strip() or not Path(eff_cwd).is_absolute() or not Path(eff_cwd).is_dir():
            if cwd is None:
                raise SendBusy("cwd_not_recorded", f"fork base {source_execution_id!r} has no valid recorded cwd")
            raise ValueError(f"cwd must be an existing absolute directory: {cwd}")

        eff_prompt = (base_dir / "prompt.md").read_text(encoding="utf-8") if system_prompt is None else system_prompt
        if not isinstance(eff_prompt, str):
            raise ValueError("system_prompt must be a string")
        eff_prompt_source = (
            base.get("prompt_source") if (system_prompt is None and prompt_source is None) else prompt_source
        )

        base_sid = _session_key(base["id"])
        sid = str(uuid.uuid4()) if native_uuid is None else native_id(native_uuid)
        execution_id = _execution_id_for(sid)
        # The purge fence (engine.purge.fillers X12) names a Claude conversation by its execution id; the row's
        # engine_session_id (the bare native UUID, for the App's reader) is Neon's purge identity, never Claude's.
        native_source = base["id"]

        eff_preflight, eff_account, parent_login_not_kept = await self._resolve_claude_preflight(
            mode="fork",
            role=role,
            canonical_model=canonical_model,
            base_session=base,
        )
        eff_preflight = dict(eff_preflight)
        eff_preflight["halt_lock"] = await asyncio.to_thread(
            ops_fillers.read_halt_recovery_preflight,
            self.halt_lock_path,
        )

        async with self.launch_lock:
            current_boot = _read_boot_id(self.boot_id_path)
            if current_boot is None:
                raise SendBusy("boot_id_unreadable", "kernel boot_id is unreadable; cannot fork generation")

            child_session_dir = private_dir(self.root / sid)
            gen_dir = private_dir(child_session_dir / "g000001")
            spool_path = str(gen_dir / "stdout.bin")
            binding = secrets.token_urlsafe(32)
            binding_sha256 = hashlib.sha256(binding.encode("utf-8")).hexdigest()

            eff_program_kind = program_kind or ("program" if program is not None else "freestanding")
            core_row: dict[str, Any] = {
                "id": execution_id,
                "engine": "claude",
                "program": program,
                "socket": socket_handle,
                "parent": parent,
                "role": role,
                "model": None,
                "requested_model": canonical_model,
                "requested_ladder": requested_ladder,
                "requested_rung": requested_rung,
                "generation": 1,
                "pid": None,
                "pid_start": None,
                "boot_id": current_boot,
                "binding_sha256": binding_sha256,
                "spool": None,
                "read_offset": None,
                "seat": seat,
                "holds_seat": 0,
                "covered_seq": 0,
                "program_kind": eff_program_kind,
                "run_dir": str(child_session_dir),
                "cwd": eff_cwd,
                "effort": eff_effort,
                "close_on_done": close_on_done,
                "excluded_families": excluded_families if program is None else None,
                "prompt_source": eff_prompt_source,
            }
            if label is not None:
                core_row["label"] = label

            eff_catalog = catalog if catalog is not None else self.model_catalog
            with self.engine_store.write(engine_state.start_write_modules()) as tx:
                session_writers.start(
                    tx,
                    core_row=core_row,
                    caller_check=caller_check,
                    require_seat=require_seat,
                    preflight=eff_preflight,
                    start_args=start_args,
                    native_source=native_source,
                    catalog=eff_catalog,
                )

            spawn_attempted = False
            process: channels.Process | None = None
            try:
                if self.launch_builder is not None:
                    spec = self.launch_builder(
                        child_session_dir,
                        native_uuid=sid,
                        cwd=eff_cwd,
                        model=bare_model,
                        effort=eff_effort,
                        system_prompt=eff_prompt,
                        resume=False,
                        fork_from=base_sid,
                        snapshot_source=str(base_dir),
                        role=role,
                        generation=1,
                    )
                    if not (child_session_dir / "prompt.md").is_file():
                        launch_mod._write_private(child_session_dir / "prompt.md", eff_prompt.encode("utf-8"))
                    for fname in ("settings.json", "mcp.json", "launch.json", "agents.json"):
                        src_file = base_dir / fname
                        dst_file = child_session_dir / fname
                        if src_file.is_file() and not dst_file.is_file():
                            launch_mod._write_private(dst_file, src_file.read_bytes())
                else:
                    spec = launch_mod.build_launch(
                        child_session_dir,
                        native_uuid=sid,
                        cwd=eff_cwd,
                        model=bare_model,
                        effort=eff_effort,
                        system_prompt=eff_prompt,
                        resume=False,
                        fork_from=base_sid,
                        snapshot_source=str(base_dir),
                        workflowy_url=workflowy_url,
                        role=role,
                        account=eff_account,
                        generation=1,
                    )
                    launch_mod._write_private(
                        child_session_dir / "launch.json",
                        (json.dumps(spec["safe"], indent=2, sort_keys=True) + "\n").encode("utf-8"),
                    )
                child_env = dict(spec["env"])
                child_env.update(
                    CC_CONTEXT_EXECUTION_ID=execution_id,
                    CC_CONTEXT_GENERATION="1",
                    CC_CONTEXT_BINDING=binding,
                    CC_CONTEXT_HOST_SOCKET=str(self.socket_path),
                )
                spawn_attempted = True
                process = channels.spawn(
                    spec["argv"],
                    run_dir=gen_dir,
                    cwd=eff_cwd,
                    env=child_env,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
            except BaseException as exc:
                pre_exec = (not spawn_attempted) or bool(getattr(exc, "before_process_ran", False))
                mods = engine_state.failed_start_write_modules() if pre_exec else engine_state.park_write_modules()
                with self.engine_store.write(mods) as tx:
                    session_writers.close_failed_start(
                        tx, session=execution_id, before_process_ran=pre_exec,
                        entry_point="host.fork.pre_exec_failed" if pre_exec else "host.fork.spawn_failed",
                    )
                raise

            witness_dict = process.proof
            stop_requested = False
            try:
                if witness_dict is not None:
                    with self.engine_store.write("state") as tx:
                        rp = session_writers.record_process(
                            tx,
                            session=execution_id,
                            generation=1,
                            pid=int(witness_dict["pid"]),
                            pid_start=int(witness_dict["pid_start"]),
                            spool=spool_path,
                            engine_session_id=sid,
                        )
                        stop_requested = bool(rp["stop_requested"])

                if stop_requested:
                    await close_task.stop_generation(
                        self,
                        execution_id,
                        1,
                        witness=witness_dict,
                        run_scope=None,
                        recorded_boot_id=current_boot,
                        reason="close",
                        entry_point="host.fork.stop_requested",
                        proc=self.proc,
                        boot_id_path=self.boot_id_path,
                    )
                    process.close_readers()
                    return {
                        "execution_id": execution_id,
                        "native_uuid": sid,
                        "generation": 1,
                        "model": None,
                        "route_supported": False,
                        "pid": witness_dict["pid"] if witness_dict else None,
                        "stop_requested": True,
                        "run_dir": str(child_session_dir),
                    }

                session = NativeSession(
                    self,
                    sid=sid,
                    execution_id=execution_id,
                    generation=1,
                    process=process,
                    spool_path=spool_path,
                    run_dir=str(gen_dir),
                    binding=binding,
                    input_stream_known=True,
                    boot_id=current_boot,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
                session.confirmed_canonical_model = None
                session.route_supported = False
                session.initialize_reply = None
                self.sessions[sid] = session
                session.start()
            except BaseException:
                failed_rec: dict[str, Any] = {}
                try:
                    with self.engine_store.write(engine_state.park_write_modules()) as tx:
                        session_writers.close_failed_start(
                            tx, session=execution_id, before_process_ran=False,
                            entry_point="host.fork.failed_cleanup",
                            target_witness={**witness_dict, "spool": spool_path} if witness_dict else None,
                            receipt_out=failed_rec,
                        )
                finally:
                    if witness_dict is not None:
                        await close_task.stop_generation(
                            self,
                            execution_id,
                            1,
                            witness=witness_dict,
                            run_scope=None,
                            recorded_boot_id=current_boot,
                            reason="close",
                            stop_receipt=failed_rec.get("stop_receipt"),
                            entry_point="host.fork.failed_cleanup",
                            proc=self.proc,
                            boot_id_path=self.boot_id_path,
                        )
                raise

            if auto_initialize and witness_dict is not None:
                if await_confirmation:
                    await self._initialize_session(session, is_new_start=True, raise_on_error=True)
                else:
                    task = asyncio.create_task(self._initialize_session(session, is_new_start=True, raise_on_error=False))
                    session.control_tasks.add(task)
                    task.add_done_callback(session.control_tasks.discard)
            fork_reply: dict[str, Any] = {
                "execution_id": execution_id,
                "native_uuid": sid,
                "generation": 1,
                "model": getattr(session, "confirmed_canonical_model", None),
                "route_supported": bool(getattr(session, "route_supported", False)),
                "pid": witness_dict["pid"] if witness_dict else None,
                "process_witness": witness_dict,
                "spool": spool_path if witness_dict else None,
                "run_dir": str(child_session_dir),
            }
            if parent_login_not_kept is not None:
                fork_reply["parent_login_not_kept"] = parent_login_not_kept
            return fork_reply

    async def _initialize_session(
        self,
        session: NativeSession,
        *,
        is_new_start: bool = False,
        raise_on_error: bool = False,
    ) -> str | None:
        from engine import identity as engine_identity, state as engine_state
        from engine.room import _SnapshotTx

        try:
            reply = await session.run_control("initialize", {"hooks": INITIALIZE_HOOKS})
        except Exception:
            if raise_on_error:
                raise
            return None
        if not isinstance(reply, Mapping) or reply.get("status") != "success":
            if raise_on_error:
                raise SendBusy("initialize_failed", f"Claude initialize control failed: {reply!r}")
            return None
        session.initialize_reply = dict(reply)
        admitted_login: str | None = None

        if self.engine_store is not None:
            exts = engine_identity.load_extension_fillers()
            x4_hooks = exts.hooks_for("X4")
            if x4_hooks:
                try:
                    with self.engine_store.read_snapshot() as snap:
                        ro_tx = _SnapshotTx(snap)
                        sess_rows = snap.read(
                            "SELECT login, login_scope FROM sessions WHERE id = ?",
                            (session.execution_id,),
                        )
                        expected_identity = sess_rows[0]["login"] if sess_rows else None
                        expected_scope = sess_rows[0]["login_scope"] if sess_rows else None
                        init_body = reply["response"]["response"]
                        for _piece, hook in x4_hooks:
                            hook(
                                ro_tx,
                                phase="initialize",
                                session=session.execution_id,
                                generation=session.generation,
                                expected_identity=expected_identity,
                                expected_scope=expected_scope,
                                reply=init_body,
                            )
                        admitted_login = expected_identity
                except Exception:
                    session.ready = False
                    session.closing = True
                    init_rec: dict[str, Any] = {}
                    try:
                        if is_new_start:
                            with self.engine_store.write(engine_state.park_write_modules()) as tx:
                                session_writers.close_failed_start(
                                    tx,
                                    session=session.execution_id,
                                    before_process_ran=False,
                                    entry_point="host.initialize.failed_cleanup",
                                    target_witness=(
                                        {**session.process.proof, "spool": session.spool_path}
                                        if session.process is not None and session.process.proof else None
                                    ),
                                    receipt_out=init_rec,
                                )
                    finally:
                        await close_task.stop_generation(
                            self,
                            session.execution_id,
                            session.generation,
                            witness=session.process.proof,
                            run_scope=None,
                            recorded_boot_id=session.boot_id,
                            reason="close",
                            stop_receipt=init_rec.get("stop_receipt"),
                            entry_point="host.initialize.failed_cleanup",
                            proc=self.proc,
                            boot_id_path=self.boot_id_path,
                        )
                    if raise_on_error:
                        raise
                    return None

        if raise_on_error:
            settings_reply = await session.run_control("get_settings", {})
            if session.applied_model is None and not getattr(session, "_initial_settings_applied", False):
                session._initial_settings_applied = True
                session._apply_initial_settings_reply(settings_reply)
        else:
            await session.verify_initial_settings()
        session.ready = True
        return admitted_login

    # @beacon[
    #   id=opc@Host.resume,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Resume Claude with expected generation, verified birth snapshot and host-owned F1 preflight outside launch_lock and SQLite; preserve CH-R recovery attestation and next_generation ordering, require successful resident drain or replay every nonresident spool frame under R32-1 before record_drained releases X12, delegate off-loop via run_db to truncate_superseded_stdout after nonresident drain commit and after successful successor record_process (published and not stop_requested) plus started I/O (before optional initialize waits), keeping unchanged reader/drain and stop semantics. Host-verified replace_deaf=True (requires recovery=True and a resident live generation with input_stream_known=False) forwards deaf_replacement=True to sessions.next_generation.,
    # ]
    async def resume(
        self,
        *,
        execution_id: str,
        expect_generation: int | None,
        model: str | None = None,
        effort: str | None = None,
        live_replacement: bool = False,
        recovery: bool = False,
        replace_deaf: bool = False,
        attested_peer: str | None = None,
        follow_up: bool = False,
        expect_login: str | None = None,
        await_confirmation: bool = False,
        auto_initialize: bool = True,
        stop_grace_s: float = close_task.STOP_GRACE_S,
        kill_grace_s: float = close_task.KILL_GRACE_S,
    ) -> dict[str, Any]:
        """Resume under D-3/B2/CH-R only after the prior generation's output drain is proved."""
        import model_catalog
        import oc_backend
        from engine import state as engine_state

        if self.stopping:
            raise SendBusy("host_exiting", "host is exiting; resume refused")
        if recovery:
            if attested_peer != "job:oc-session-recover":
                raise SendBusy("not_attested", "recovery=True requires kernel-attested job:oc-session-recover")
            if model is not None or effort is not None:
                raise SendBusy("invalid_argument", "recovery resume forbids model and effort overrides")
            live_replacement = False
        if replace_deaf and not recovery:
            raise SendBusy("invalid_argument", "replace_deaf=True requires recovery=True")
        if isinstance(expect_generation, bool) or not isinstance(expect_generation, int) or expect_generation < 1:
            raise SendBusy("invalid_generation", "expect_generation must be a positive integer")

        canonical_model: str | None = None
        if model is not None:
            oc_backend.native_model_arg("claude", model)
            canonical_model = oc_backend.canonical_model_id("claude", model)
        if effort is not None:
            efforts = model_catalog.canonical_efforts()
            if not isinstance(effort, str) or effort not in efforts:
                raise SendBusy("invalid_argument", f"effort must be one of {', '.join(efforts)}: {effort!r}")

        sid = _session_key(execution_id)
        exec_id = _execution_id_for(sid)

        # Pre-lock snapshot validation and F1 preflight strictly outside launch_lock and SQLite
        # (all session state checks are re-verified atomically inside launch_lock before next_generation).
        pre_boot = _read_boot_id(self.boot_id_path)
        if pre_boot is None:
            raise SendBusy("boot_id_unreadable", "kernel boot_id is unreadable")
        with self.engine_store.read_snapshot() as snap:
            pre_rows = snap.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))
            if not pre_rows:
                raise coded(ValueError(f"session {exec_id!r} not found"), EXECUTION_NOT_FOUND)
            pre_row = dict(pre_rows[0])
            pre_cut_rows = snap.read("SELECT boot_id FROM cutover WHERE id = 1")
            pre_cutover_boot = pre_cut_rows[0]["boot_id"] if pre_cut_rows else None
        if pre_row["engine"] != "claude":
            raise ValueError(f"Host.resume handles Claude sessions only, got engine={pre_row['engine']!r}")
        if _session_deleted(self.engine_store, exec_id):
            raise SendBusy("session_deleted", f"session {exec_id!r} is deleted")
        if pre_row["generation"] != expect_generation:
            raise SendBusy(
                "stale_generation",
                f"expected generation {expect_generation}, stored generation is {pre_row['generation']!r}",
            )
        pre_run_dir = pre_row.get("run_dir")
        pre_snap_dir = Path(pre_run_dir) if isinstance(pre_run_dir, str) and pre_run_dir.strip() else None
        if pre_snap_dir is None or not pre_snap_dir.is_dir() or any(
            not (pre_snap_dir / fname).is_file() for fname in ("prompt.md", "settings.json", "mcp.json", "launch.json")
        ):
            raise SendBusy(
                "snapshot_missing",
                f"birth snapshot missing under {pre_run_dir!r} for session {exec_id!r}",
            )
        pre_g_boot = pre_row["boot_id"]
        pre_g_drained = pre_row["drained_generation"]
        pre_g_witness = (
            {"pid": int(pre_row["pid"]), "pid_start": int(pre_row["pid_start"]), "boot_id": str(pre_g_boot)}
            if pre_row["pid"] is not None and pre_row["pid_start"] is not None and isinstance(pre_g_boot, str)
            else None
        )
        pre_ended_later = (
            (pre_boot != pre_g_boot)
            if pre_g_boot is not None
            else (bool(pre_cutover_boot) and pre_boot != pre_cutover_boot if pre_g_drained is None else False)
        )
        if pre_g_witness is not None:
            pre_g_state = read_process(
                pre_g_witness["pid"],
                pre_g_witness["pid_start"],
                pre_g_witness["boot_id"],
                proc=self.proc,
                boot_id_path=self.boot_id_path,
            )
        elif pre_g_drained == expect_generation or pre_ended_later:
            pre_g_state = "gone"
        else:
            pre_g_state = "not known"
        pre_old_session = self.sessions.get(sid)
        if pre_old_session is not None and pre_old_session.generation != expect_generation:
            pre_old_session = None
        if replace_deaf and not (
            pre_old_session is not None
            and pre_old_session.generation == expect_generation
            and not pre_old_session.input_stream_known
            and pre_g_state == "alive"
        ):
            if (
                pre_g_state == "alive"
                and pre_old_session is not None
                and pre_old_session.generation == expect_generation
                and pre_old_session.input_stream_known
            ):
                raise SendBusy(
                    "frontend_alive",
                    f"generation {expect_generation} is live and writable; replace_deaf admits only a live deaf resident",
                )
            raise SendBusy(
                "deaf_generation_not_live",
                f"generation {expect_generation} is not a live deaf resident",
            )
        if not replace_deaf:
            if pre_g_state == "not known" and not pre_ended_later:
                raise SendBusy("frontend_not_known", f"generation {expect_generation} process state is not known")
            if pre_g_state == "alive" and not live_replacement:
                raise SendBusy("frontend_alive", f"generation {expect_generation} is still alive; live_replacement=True required")
        if pre_g_state == "gone" and pre_g_drained != expect_generation and not pre_ended_later and pre_old_session is None:
            raise SendBusy("generation_end_not_known", f"generation {expect_generation} is not drained on same boot")

        is_fork_session = pre_row["role"] in ("manager_fork", "conductor_fork")
        if not is_fork_session:
            launch_doc = json.loads((pre_snap_dir / "launch.json").read_text(encoding="utf-8"))
            if isinstance(launch_doc, Mapping):
                argv_val = launch_doc.get("argv")
                is_fork_session = (
                    (isinstance(argv_val, list) and "--fork-session" in argv_val)
                    or bool(launch_doc.get("forked_from"))
                )
        pre_eff_model = canonical_model if canonical_model is not None else (pre_row.get("requested_model") or "")
        eff_preflight, eff_account, parent_login_not_kept = await self._resolve_claude_preflight(
            mode="resume",
            role=str(pre_row["role"]),
            canonical_model=str(pre_eff_model),
            base_session=pre_row,
            expect_login=expect_login,
            is_fork_session=is_fork_session,
        )

        async with self.launch_lock:
            current_boot = _read_boot_id(self.boot_id_path)
            if current_boot is None:
                raise SendBusy("boot_id_unreadable", "kernel boot_id is unreadable")

            with self.engine_store.read_snapshot() as snap:
                rows = snap.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))
                if not rows:
                    raise coded(ValueError(f"session {exec_id!r} not found"), EXECUTION_NOT_FOUND)
                row = dict(rows[0])
                cut_rows = snap.read("SELECT boot_id FROM cutover WHERE id = 1")
                cutover_boot = cut_rows[0]["boot_id"] if cut_rows else None

            if row["engine"] != "claude":
                raise ValueError(f"Host.resume handles Claude sessions only, got engine={row['engine']!r}")
            if row["generation"] != expect_generation:
                raise SendBusy(
                    "stale_generation",
                    f"expected generation {expect_generation}, stored generation is {row['generation']!r}",
                )

            # D-3: verify birth snapshot directly under sessions.run_dir BEFORE advancing generation.
            raw_run_dir = row.get("run_dir")
            snap_dir = Path(raw_run_dir) if isinstance(raw_run_dir, str) and raw_run_dir.strip() else None
            if snap_dir is None or not snap_dir.is_dir() or any(
                not (snap_dir / fname).is_file() for fname in ("prompt.md", "settings.json", "mcp.json", "launch.json")
            ):
                raise SendBusy(
                    "snapshot_missing",
                    f"birth snapshot missing under {raw_run_dir!r} for session {exec_id!r}",
                )

            g = expect_generation
            g_boot_id = row["boot_id"]
            g_drained = row["drained_generation"]
            g_spool = row["spool"]
            g_offset = int(row["read_offset"] or 0)
            g_witness: dict[str, Any] | None = (
                {"pid": int(row["pid"]), "pid_start": int(row["pid_start"]), "boot_id": str(g_boot_id)}
                if row["pid"] is not None and row["pid_start"] is not None and isinstance(g_boot_id, str)
                else None
            )

            ended_on_later_boot = False
            if g_boot_id is not None:
                ended_on_later_boot = current_boot != g_boot_id
            elif g_drained is None and cutover_boot:
                ended_on_later_boot = current_boot != cutover_boot

            if g_witness is not None:
                g_state = read_process(
                    g_witness["pid"],
                    g_witness["pid_start"],
                    g_witness["boot_id"],
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
            elif g_drained == g or ended_on_later_boot:
                g_state = "gone"
            else:
                g_state = "not known"

            old_session = self.sessions.get(sid)
            if old_session is not None and old_session.generation != g:
                old_session = None

            deaf_proved = False
            if replace_deaf:
                if not (
                    old_session is not None
                    and old_session.generation == g
                    and not old_session.input_stream_known
                    and g_state == "alive"
                ):
                    if (
                        g_state == "alive"
                        and old_session is not None
                        and old_session.generation == g
                        and old_session.input_stream_known
                    ):
                        raise SendBusy(
                            "frontend_alive",
                            f"generation {g} is live and writable; replace_deaf admits only a live deaf resident",
                        )
                    raise SendBusy("deaf_generation_not_live", f"generation {g} is not a live deaf resident")
                live_replacement = True
                deaf_proved = True
            else:
                if g_state == "not known" and not ended_on_later_boot:
                    raise SendBusy("frontend_not_known", f"generation {g} process state is not known")
                if g_state == "alive" and not live_replacement:
                    raise SendBusy("frontend_alive", f"generation {g} is still alive; live_replacement=True required")

            if g_state == "gone" and g_drained != g and not ended_on_later_boot:
                if old_session is not None:
                    await old_session.drained_event.wait()
                    with self.engine_store.read_snapshot() as snap:
                        dr_rows = snap.read(
                            "SELECT drained_generation FROM sessions WHERE id = ?", (exec_id,)
                        )
                        g_drained = dr_rows[0]["drained_generation"] if dr_rows else None
                if g_drained != g:
                    raise SendBusy(
                        "generation_end_not_known",
                        f"generation {g} is not drained on same boot",
                    )

            new_gen = g + 1
            binding = secrets.token_urlsafe(32)
            binding_sha256 = hashlib.sha256(binding.encode("utf-8")).hexdigest()
            resume_start_args: dict[str, Any] | None = None
            if follow_up or expect_login is not None:
                resume_start_args = {"follow_up": bool(follow_up)}
                if expect_login is not None:
                    resume_start_args["expect_login"] = expect_login

            # Step 3 (U3-P11 / R32-1 / D-3 / CH-R): commit g+1 with pid=NULL leaving g's spool and read_offset intact.
            with self.engine_store.write(engine_state.resume_write_modules()) as tx:
                next_res = session_writers.next_generation(
                    tx,
                    session=exec_id,
                    expected_generation=g,
                    boot_id=current_boot,
                    binding_sha256=binding_sha256,
                    requested_model=canonical_model,
                    effort=effort,
                    live_replacement=(g_state == "alive"),
                    current_boot_id=current_boot,
                    preflight=eff_preflight,
                    start_args=resume_start_args,
                    catalog=self.model_catalog,
                    attested_peer=attested_peer if recovery else None,
                    deaf_replacement=deaf_proved,
                )

            # Step 4: stop a live replaced generation and drain it without recording an act stop.
            if g_state == "alive":
                if old_session is not None:
                    old_session.closing = True
                stop_res = await close_task.stop_generation(
                    self,
                    exec_id,
                    g,
                    witness=g_witness,
                    run_scope=None,
                    recorded_boot_id=g_boot_id,
                    reason="replace",
                    stop_grace_s=stop_grace_s,
                    kill_grace_s=kill_grace_s,
                    entry_point="host.resume.live_replace",
                    requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
                if stop_res["status"] == "close_stuck":
                    raise SendBusy(
                        "old_generation_stop_stuck",
                        f"generation {g} stop stuck on pids {stop_res['pids']}",
                        extra={"pids": list(stop_res["pids"]), "stop_result": stop_res},
                    )
                if stop_res["status"] == "not_known":
                    raise SendBusy(
                        stop_res["code"] or "frontend_not_known",
                        stop_res["detail"],
                        extra={"stop_result": stop_res},
                    )
                if old_session is not None:
                    await old_session.drained_event.wait()
                    drained = Room(self.engine_store).session(exec_id, live=False)
                    if not drained["ok"] or drained["data"]["drained_generation"] != g:
                        raise SendBusy("generation_end_not_known", f"generation {g} output drain was not proved")
                else:
                    if isinstance(g_spool, str) and g_spool:
                        _drain_spool_file_to_eof(self, exec_id, g, g_spool, g_offset, applied_model=row["model"])
                    with self.engine_store.write(engine_state.drain_write_modules()) as tx:
                        session_writers.record_drained(tx, session=exec_id, generation=g)
                    await self.run_db(lambda: self.truncate_superseded_stdout(exec_id))

            # Step 5: read {requested_model, cwd, effort, run_dir} strictly from next_res & root birth snapshot.
            session_dir = Path(next_res["run_dir"])
            gen_dir = private_dir(session_dir / f"g{new_gen:06d}")
            new_spool = str(gen_dir / "stdout.bin")
            eff_canonical_model = next_res["requested_model"]
            bare_model = oc_backend.native_model_arg("claude", eff_canonical_model)
            eff_cwd = next_res["cwd"]
            eff_effort = next_res["effort"]
            saved_prompt = (session_dir / "prompt.md").read_text(encoding="utf-8")

            if self.launch_builder is not None:
                spec = self.launch_builder(
                    gen_dir,
                    native_uuid=sid,
                    cwd=eff_cwd,
                    model=bare_model,
                    effort=eff_effort,
                    system_prompt=saved_prompt,
                    resume=True,
                    snapshot_source=str(session_dir),
                    generation=new_gen,
                )
            else:
                spec = launch_mod.build_launch(
                    gen_dir,
                    native_uuid=sid,
                    cwd=eff_cwd,
                    model=bare_model,
                    effort=eff_effort,
                    system_prompt=saved_prompt,
                    resume=True,
                    snapshot_source=str(session_dir),
                    role=row["role"],
                    account=eff_account,
                    generation=new_gen,
                )
            child_env = dict(spec["env"])
            child_env.update(
                CC_CONTEXT_EXECUTION_ID=exec_id,
                CC_CONTEXT_GENERATION=str(new_gen),
                CC_CONTEXT_BINDING=binding,
                CC_CONTEXT_HOST_SOCKET=str(self.socket_path),
            )
            process = channels.spawn(
                spec["argv"],
                run_dir=gen_dir,
                cwd=eff_cwd,
                env=child_env,
                proc=self.proc,
                boot_id_path=self.boot_id_path,
            )

            witness_dict = process.proof
            stop_requested = False
            published = False
            if witness_dict is not None:
                with self.engine_store.write("state") as tx:
                    rp = session_writers.record_process(
                        tx,
                        session=exec_id,
                        generation=new_gen,
                        pid=int(witness_dict["pid"]),
                        pid_start=int(witness_dict["pid_start"]),
                        spool=new_spool,
                        engine_session_id=sid,
                    )
                    published = bool(rp["updated"])
                    stop_requested = bool(rp["stop_requested"])

            if stop_requested:
                await close_task.stop_generation(
                    self,
                    exec_id,
                    new_gen,
                    witness=witness_dict,
                    run_scope=None,
                    recorded_boot_id=current_boot,
                    reason="close",
                    entry_point="host.resume.stop_requested",
                    requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
                process.close_readers()
                return {
                    "execution_id": exec_id,
                    "native_uuid": sid,
                    "generation": new_gen,
                    "model": None,
                    "route_supported": False,
                    "pid": witness_dict["pid"] if witness_dict else None,
                    "stop_requested": True,
                    "run_dir": str(session_dir),
                }

            session = NativeSession(
                self,
                sid=sid,
                execution_id=exec_id,
                generation=new_gen,
                process=process,
                spool_path=new_spool,
                run_dir=str(gen_dir),
                binding=binding,
                input_stream_known=True,
                boot_id=current_boot,
                proc=self.proc,
                boot_id_path=self.boot_id_path,
            )
            session.confirmed_canonical_model = None
            session.route_supported = False
            session.initialize_reply = None
            self.sessions[sid] = session
            session.start()
            if published and not stop_requested:
                await self.run_db(lambda: self.truncate_superseded_stdout(exec_id))
            if auto_initialize and witness_dict is not None:
                if await_confirmation:
                    await self._initialize_session(session, is_new_start=False, raise_on_error=True)
                else:
                    task = asyncio.create_task(self._initialize_session(session, is_new_start=False, raise_on_error=False))
                    session.control_tasks.add(task)
                    task.add_done_callback(session.control_tasks.discard)
            resume_reply: dict[str, Any] = {
                "execution_id": exec_id,
                "native_uuid": sid,
                "generation": new_gen,
                "model": getattr(session, "confirmed_canonical_model", None),
                "route_supported": bool(getattr(session, "route_supported", False)),
                "pid": witness_dict["pid"] if witness_dict else None,
                "process_witness": witness_dict,
                "spool": new_spool if witness_dict else None,
                "run_dir": str(session_dir),
                "carries": next_res["carries"],
            }
            if parent_login_not_kept is not None:
                resume_reply["parent_login_not_kept"] = parent_login_not_kept
            return resume_reply

    # @beacon[
    #   id=opc@Host._schedule_ready_stop,
    #   slice_labels=opc-claude-host-sessions,opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Schedule the independent original-generation actuator directly from record_output's ready_stops return: settle passing writes off-loop outside the stdout reader, mark only the matching original resident generation closing at actual actuation, and invoke close_task.stop_generation with the immutable original target descriptor. No subscription registry, reread, preemption or startup recovery scan exists.,
    # ]
    def _schedule_ready_stop(self, stop_receipt: Mapping[str, Any]) -> None:
        """Directly start one independent actuator task for a positively completed after_turn receipt."""
        receipt = dict(stop_receipt)
        stop_id = str(receipt["stop_id"])
        session_id = str(receipt["session_id"])
        engine = str(receipt["engine"])
        generation = int(receipt["generation"])
        witness, run_scope, recorded_boot_id = close_task._witness_from_receipt(receipt)
        owner: Any = self.antigravity if engine == "antigravity" else self
        proc = getattr(owner, "proc", self.proc)
        boot_id_path = getattr(owner, "boot_id_path", self.boot_id_path)
        cgroup_root = getattr(owner, "cgroup_root", self.cgroup_root)

        async def _actuate() -> None:
            try:
                if self.engine_store is not None:
                    await asyncio.to_thread(
                        session_writers.wait_for_no_passing, self.engine_store, session=session_id,
                    )
                residents = self.antigravity.sessions if engine == "antigravity" else self.sessions
                res_key = (
                    session_id[4:] if engine == "antigravity" and session_id.startswith("agy-")
                    else _session_key(session_id)
                )
                live = residents.get(res_key)
                if live is not None and live.generation == generation:
                    live.closing = True
                await close_task.stop_generation(
                    owner,
                    session_id,
                    generation,
                    witness=witness,
                    run_scope=run_scope,
                    recorded_boot_id=recorded_boot_id,
                    reason="close",
                    stop_id=stop_id,
                    stop_receipt=receipt,
                    proc=proc,
                    boot_id_path=boot_id_path,
                    cgroup_root=cgroup_root,
                )
            except Exception:  # noqa: BLE001 — log loudly; never leave unhandled task exception
                logger.exception(
                    "deferred stop_generation failed for %s generation %s stop_id %s",
                    session_id, generation, stop_id,
                )

        task = asyncio.create_task(_actuate())
        tasks = getattr(self, "_ready_stop_tasks", None)
        if tasks is None:
            tasks = set()
            self._ready_stop_tasks = tasks
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    # @beacon[
    #   id=opc@Host.stop_session,
    #   slice_labels=opc-claude-host-sessions,opc-host-core,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Bind an existing Core stop receipt through Room or fall back generation-qualified on Claude; for admitted after_turn self-close record the physical append-only spool byte boundary without setting resident closing and return deferred (or not_known if the spool boundary is unavailable, never synchronously self-signalling); immediate effects mark the matching resident generation closing and delegate to close_task.stop_generation. Served during host exit without writing live state or drain.,
    # ]
    async def stop_session(
        self,
        session_id: str,
        generation: int,
        *,
        witness: dict[str, Any] | None = None,
        run_scope: str | None = None,
        recorded_boot_id: str | None = None,
        reason: str = "close",
        stop_id: str | None = None,
        stop_receipt: Mapping[str, Any] | None = None,
        entry_point: str = "host.stop_session",
        requester: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Stop generation ``generation`` of ``session_id`` via verified pidfd + population stop, or arm deferred self-close."""
        if self.engine_store is not None:
            if stop_receipt is None and stop_id is not None:
                answer = await self.run_db(lambda: Room.over(self.engine_store).stop_receipt(stop_id))
                if not answer["ok"]:
                    raise SendBusy("stop_receipt_not_found", f"stop receipt not found: {stop_id}")
                stop_receipt = answer["data"]
            if stop_receipt is not None:
                if (stop_receipt["session_id"], stop_receipt["engine"], stop_receipt["generation"]) != (
                    session_id, "claude", generation,
                ):
                    raise SendBusy(
                        "stop_receipt_mismatch",
                        f"stop receipt {stop_receipt['stop_id']!r} does not match ({session_id!r}, 'claude', {generation})",
                    )
                stop_id = stop_receipt["stop_id"]
                if stop_receipt.get("target_witness") is not None:
                    witness, run_scope, recorded_boot_id = close_task._witness_from_receipt(stop_receipt)

        key = _session_key(session_id)
        sess = self.sessions.get(key)
        if stop_receipt is not None and stop_receipt["finish_mode"] == "after_turn" and reason == "close":
            # Do not set sess.closing merely to arm deferred completion.
            spool_path: str | None = None
            if sess is not None and sess.generation == generation and sess.spool_path:
                spool_path = sess.spool_path
            elif isinstance(stop_receipt.get("target_witness"), Mapping):
                raw_spool = stop_receipt["target_witness"].get("spool")
                if isinstance(raw_spool, str) and raw_spool:
                    spool_path = raw_spool
            byte_offset: int | None = None
            unavailable_detail: str | None = None
            if (
                sess is not None
                and sess.generation == generation
                and sess.process is not None
                and callable(getattr(getattr(sess.process, "stdout", None), "size", None))
            ):
                try:
                    byte_offset = int(sess.process.stdout.size())
                except OSError as exc:
                    unavailable_detail = f"spool size unreadable: {type(exc).__name__}: {exc}"
            elif spool_path:
                try:
                    byte_offset = int(os.stat(spool_path).st_size)
                except OSError as exc:
                    unavailable_detail = f"spool path {spool_path!r} unreadable: {type(exc).__name__}: {exc}"
            else:
                unavailable_detail = f"Claude generation {generation} spool path is not recorded"

            if byte_offset is None or not spool_path:
                detail = unavailable_detail or f"Claude generation {generation} physical stdout boundary unavailable"
                if self.engine_store is not None:
                    def _record_unproved() -> dict[str, Any]:
                        with self.engine_store.write("state") as tx:
                            return session_writers.record_stop_actuation(
                                tx,
                                stop_receipt["stop_id"],
                                boundary={
                                    "kind": "claude",
                                    "state": "not_known",
                                    "generation": generation,
                                    "spool": spool_path,
                                    "detail": detail,
                                },
                            )

                    await self.run_db(_record_unproved)
                return {
                    "status": "not_known",
                    "code": "arm_boundary_not_known",
                    "reason": reason,
                    "pids": [],
                    "scope": "identity_carrying_only",
                    "detail": detail,
                    "unknown_proc_entries": [],
                    "stop_id": stop_receipt["stop_id"],
                }

            def _arm_claude() -> dict[str, Any]:
                with self.engine_store.write("state") as tx:
                    return session_writers.record_stop_actuation(
                        tx,
                        stop_receipt["stop_id"],
                        boundary={
                            "kind": "claude",
                            "state": "armed",
                            "generation": generation,
                            "spool": spool_path,
                            "byte_offset": byte_offset,
                        },
                    )

            armed = await self.run_db(_arm_claude)
            return {
                "status": "deferred",
                "code": None,
                "reason": reason,
                "pids": [],
                "scope": "identity_carrying_only",
                "detail": f"Claude generation {generation} self-close armed at byte {byte_offset}.",
                "unknown_proc_entries": [],
                "stop_id": stop_receipt["stop_id"],
                "boundary": armed["stop_receipt"]["boundary"],
            }

        if stop_receipt is None and witness is None and self.engine_store is not None:
            with self.engine_store.read_snapshot() as snap:
                rows = snap.read(
                    "SELECT pid, pid_start, boot_id, run_scope FROM sessions WHERE id = ? AND generation = ?",
                    (session_id, generation),
                )
                if rows:
                    r = rows[0]
                    if r["pid"] is not None and r["pid_start"] is not None and r["boot_id"] is not None:
                        witness = {
                            "pid": int(r["pid"]),
                            "pid_start": int(r["pid_start"]),
                            "boot_id": str(r["boot_id"]),
                        }
                    if recorded_boot_id is None:
                        recorded_boot_id = r["boot_id"]
                    if run_scope is None:
                        run_scope = r["run_scope"]
        if sess is not None and sess.generation == generation:
            sess.closing = True
        return await close_task.stop_generation(
            self,
            session_id,
            generation,
            witness=witness,
            run_scope=run_scope,
            recorded_boot_id=recorded_boot_id,
            reason=reason,
            stop_id=stop_id,
            stop_receipt=stop_receipt,
            entry_point=entry_point,
            requester=requester,
            proc=kwargs.pop("proc", self.proc),
            boot_id_path=kwargs.pop("boot_id_path", self.boot_id_path),
            cgroup_root=kwargs.pop("cgroup_root", self.cgroup_root),
            **kwargs,
        )

    # ------------------------------------------------------------------
    # Unit 3 3l verbs: Host.use_account & Host.account_status (F1 §3.8)
    # ------------------------------------------------------------------

    def _attest_use_account_caller(
        self,
        *,
        peer_sock: Any = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        ownership_config_path: str | os.PathLike[str] | None = None,
    ) -> str:
        """Admit role:primary, role:allocator, or SO_PEERPIDFD-attested job:oc-login-watch (act='use_account')."""
        from engine import identity as engine_identity

        # 1. Session caller (role:primary or role:allocator) when caller/env is provided.
        if caller is not None or env is not None:
            class _SnapCursor:
                def __init__(self, rows: list[Any]) -> None:
                    self._rows = rows

                def fetchone(self) -> Any:
                    return self._rows[0] if self._rows else None

                def fetchall(self) -> list[Any]:
                    return list(self._rows)

            class _SnapTx:
                def __init__(self, snap: Any) -> None:
                    self._snap = snap

                def execute(self, sql: str, params: Any = ()) -> _SnapCursor:
                    return _SnapCursor(self._snap.read(sql, params))

            with self.engine_store.read_snapshot() as snap:
                stx = _SnapTx(snap)
                try:
                    crow = session_writers.check_caller(stx, caller, env)
                except StateRefused as exc:
                    raise SendBusy("caller_refused", f"use_account caller refused: {exc.code}: {exc.message}") from None
                if (
                    session_writers.holds(stx, crow["id"], "role:primary")
                    or session_writers.holds(stx, crow["id"], "role:allocator")
                ):
                    return str(crow["id"])
                raise SendBusy(
                    "caller_refused",
                    f"use_account requires role:primary or role:allocator hold; session {crow['id']!r} holds neither",
                )

        # 2. Peer-attested system unit job:oc-login-watch via SO_PEERPIDFD (option 77).
        if peer_sock is not None:
            try:
                kind, unit = engine_identity.attested_peer_unit(
                    peer_sock,
                    required_act="use_account",
                    config_path=ownership_config_path,
                )
            except engine_identity.IdentityRefused as exc:
                raise SendBusy("caller_refused", f"use_account peer attestation failed: {exc.code}: {exc.message}") from None
            actor = f"{kind}:{unit}"
            if actor != "job:oc-login-watch":
                raise SendBusy("caller_refused", f"use_account peer {actor!r} is not admitted")
            return actor

        raise SendBusy("caller_refused", "use_account requires role:primary, role:allocator, or attested job:oc-login-watch")

    # @beacon[
    #   id=claude-headless@Host.use_account,
    #   slice_labels=opc-host-core,opc-claude-seats,
    #   kind=ast,
    #   comment=Commit Claude login_selection inside account-transition.lock shared side via accounts.commit_selection (Store.write('login')), explicitly accepting lapsed access with enrolled scope at resolve and commit and returning access; grant_expired stays a coded SendBusy refusal. Admits strictly role:primary, role:allocator, or SO_PEERPIDFD-attested job:oc-login-watch (required_act='use_account').,
    # ]
    def use_account(
        self,
        *,
        label: str,
        expected_version: int | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
        peer_sock: Any = None,
        registry_file: str | os.PathLike[str] | None = None,
        auth_reader: Callable[[str | None], dict[str, Any]] | None = None,
        profile_reader: Callable[[str | None], dict[str, Any]] | None = None,
        ownership_config_path: str | os.PathLike[str] | None = None,
    ) -> dict[str, Any]:
        """Select an enrolled login under the shared transition lock, opting into lapse and carrying access truthfully."""
        from engine.login import schema as login_schema
        from engine.room import Room
        from . import accounts

        self._attest_use_account_caller(
            peer_sock=peer_sock,
            caller=caller,
            env=env,
            ownership_config_path=ownership_config_path,
        )
        with accounts.transition_lock(root=self.root, shared=True):
            try:
                target = accounts.resolve_account(
                    label,
                    accept_lapsed=True,
                    registry_file=registry_file,
                    auth_reader=auth_reader,
                    profile_reader=profile_reader,
                )
            except ValueError as exc:
                from .errors import ACCESS_LAPSED, LOGIN_GRANT_EXPIRED, error_code
                code = error_code(exc)
                if code in (ACCESS_LAPSED, LOGIN_GRANT_EXPIRED):
                    raise SendBusy(code, str(exc)) from None
                raise
            if not accounts.is_default_config_dir(target["config_dir"]):
                accounts.prepare_shared_directory(target["config_dir"], mirror_preferences=False)
            login_schema.ensure(self.engine_store)
            if expected_version is None:
                sel = Room(self.engine_store).login_selection()
                if not sel.get("ok"):
                    raise SendBusy("store_error", f"Room.login_selection failed: {sel.get('message')}")
                cur = sel.get("data")
                eff_expected = 0 if cur is None else int(cur["version"])
            else:
                eff_expected = expected_version
            try:
                return accounts.commit_selection(
                    target,
                    eff_expected,
                    accept_lapsed=True,
                    store=self.engine_store,
                    registry_file=registry_file,
                    auth_reader=auth_reader,
                    profile_reader=profile_reader,
                )
            except StateRefused as exc:
                raise SendBusy(exc.code, exc.message, extra=dict(exc.details) if exc.details else None) from None

    # @beacon[
    #   id=claude-headless@Host.account_status,
    #   slice_labels=opc-host-core,opc-claude-seats,
    #   kind=ast,
    #   comment=Read Claude login selection, interactive sign-ins, 4-state watch health strictly through Room plus the enrolled registry (zero cards, zero quota_frames, zero self.sessions witness scans).,
    # ]
    def account_status(
        self,
        *,
        registry_file: str | os.PathLike[str] | None = None,
    ) -> dict[str, Any]:
        """Return F1 login selection, sign-ins, watch health, and enrolled accounts from Room + registry."""
        from engine.login import schema as login_schema
        from engine.room import Room
        from . import accounts

        login_schema.ensure(self.engine_store)
        room = Room(self.engine_store)
        sel = room.login_selection()
        if not sel.get("ok"):
            raise SendBusy("store_error", f"Room.login_selection failed: {sel.get('message')}")
        signins = room.login_signins()
        if not signins.get("ok"):
            raise SendBusy("store_error", f"Room.login_signins failed: {signins.get('message')}")
        watch = room.login_watch_health()
        if not watch.get("ok"):
            raise SendBusy("store_error", f"Room.login_watch_health failed: {watch.get('message')}")

        registry_error: str | None = None
        enrolled: list[dict[str, Any]] = []
        try:
            enrolled = accounts.enrolled_entries(accounts.read_registry(registry_file))
        except (OSError, ValueError) as exc:
            registry_error = str(exc)

        return {
            "selection": sel.get("data"),
            "default_for_new_work": sel.get("data"),
            "signins": list(signins.get("items") or []),
            "watch": watch.get("data"),
            "enrolled": enrolled,
            "registry_error": registry_error,
        }

    # @beacon[
    #   id=claude-headless@Host.interrupt_all,
    #   slice_labels=opc-host-core,opc-claude-seats,
    #   kind=ast,
    #   comment=Emergency tripwire interrupt_all(reason) attested strictly via SO_PEERPIDFD attested_peer_unit (job:oc-tripwire, required_act='interrupt_all', zero authority string or SO_PEERCRED pid fallback); iterates only live open NativeSession stdin handles sending native interrupt (cancel_queued=True) and returns {ok, interrupted, errors}.,
    # ]
    async def interrupt_all(
        self,
        *,
        reason: str = "",
        peer_sock: Any = None,
        ownership_config_path: str | os.PathLike[str] | None = None,
    ) -> dict[str, Any]:
        """Interrupt every live open Claude NativeSession on this host for attested job:oc-tripwire (U3-P18/U8-P9)."""
        from engine import identity as engine_identity

        if peer_sock is None:
            raise SendBusy("caller_refused", "interrupt_all requires SO_PEERPIDFD-attested job:oc-tripwire peer socket")
        try:
            kind, unit = engine_identity.attested_peer_unit(
                peer_sock,
                required_act="interrupt_all",
                config_path=ownership_config_path,
            )
        except engine_identity.IdentityRefused as exc:
            raise SendBusy("caller_refused", f"interrupt_all peer attestation failed: {exc.code}: {exc.message}") from None
        actor = f"{kind}:{unit}"
        if actor != "job:oc-tripwire":
            raise SendBusy("caller_refused", f"interrupt_all peer {actor!r} is not admitted")

        _ = reason
        interrupted: list[str] = []
        errors: list[dict[str, Any]] = []
        for sess in sorted(self.sessions.values(), key=lambda s: s.execution_id):
            if sess.process is None or sess.process.returncode is not None:
                continue
            if not sess.input_stream_known:
                errors.append(
                    {
                        "execution_id": sess.execution_id,
                        "generation": sess.generation,
                        "code": "input_stream_not_known",
                        "message": "cannot send interrupt on unknown input stream",
                    }
                )
                continue
            try:
                await sess.run_control("interrupt", {"cancel_queued": True})
                interrupted.append(sess.execution_id)
            except Exception as exc:  # noqa: BLE001 — record per-session error and keep interrupting remaining sessions
                errors.append(
                    {
                        "execution_id": sess.execution_id,
                        "generation": sess.generation,
                        "code": getattr(exc, "code", type(exc).__name__),
                        "message": str(exc),
                    }
                )
        return {"ok": len(errors) == 0, "interrupted": interrupted, "errors": errors}

    # @beacon[
    #   id=opc@Host.dispatch,
    #   slice_labels=opc-basic,opc-host-core,opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Dispatch surviving host verbs under D-3/B2/CH-R/O1 IPC boundaries and peer attestation; construct internal stop/drain origin and kernel peer evidence from the chosen method and peer_sock while forbidding caller-supplied actor/origin/entry_point/requester/attested packet fields. After native apply_effort success record requested effort against canonical id and pre-await generation. Serve health and close during host exit and answer cut verbs unknown_method.,
    # ]
    async def dispatch(
        self,
        packet: Mapping[str, Any],
        *,
        peer_sock: Any = None,
        attested_peer: str | None = None,
    ) -> Any:
        """Route kept IPC verbs and record effort by canonical session id with a post-reply generation CAS."""
        method = packet.get("method")
        params = packet.get("params", {})
        if not isinstance(method, str):
            raise coded(ValueError("method must be a string"), INVALID_REQUEST)
        if not isinstance(params, dict):
            raise ValueError("params must be an object")

        if self.stopping:
            if method == "health":
                return self.health()
            if method == "close_session":
                _forbid_ipc_stop_keys(method, params)
                ipc_params_fit(type(self).stop_session, method, params)
                return await self.stop_session(
                    **params,
                    entry_point="host.close_session",
                    requester=_peer_requester(self, peer_sock, attested_peer=attested_peer),
                )
            if method == "antigravity" and params.get("operation") == "close":
                if {"attested_peer", "peer_sock"} & set(params):
                    raise SendBusy("invalid_argument", "internal peer parameters cannot be supplied by IPC caller")
                return await self.antigravity.dispatch(**params, peer_sock=peer_sock, attested_peer=attested_peer)
            raise SendBusy("host_exiting", f"host is exiting; verb {method!r} refused")

        if method == "health":
            return self.health()
        if method == "use_account":
            ipc_params_fit(type(self).use_account, method, params, peer_sock=peer_sock)
            return self.use_account(peer_sock=peer_sock, **params)
        if method == "account_status":
            ipc_params_fit(type(self).account_status, method, params)
            return self.account_status(**params)
        if method == "interrupt_all":
            ipc_params_fit(type(self).interrupt_all, method, params, peer_sock=peer_sock)
            return await self.interrupt_all(peer_sock=peer_sock, **params)
        if method == "antigravity":
            if {"attested_peer", "peer_sock"} & set(params):
                raise SendBusy("invalid_argument", "attested_peer cannot be supplied by IPC caller")
            return await self.antigravity.dispatch(**params, peer_sock=peer_sock, attested_peer=attested_peer)
        if method == "drain":
            _forbid_ipc_stop_keys(method, params)
            ipc_params_fit(type(self.antigravity).drain, method, params)
            return await self.antigravity.drain(
                **params,
                entry_point="host.drain",
                requester=_peer_requester(self, peer_sock, attested_peer=attested_peer),
            )
        if method == "launch":
            forbidden = {"auto_initialize", "attested_peer", "preflight", "account"} & set(params.keys())
            if forbidden:
                raise SendBusy(
                    "invalid_argument",
                    f"IPC launch forbids parameters: {', '.join(sorted(forbidden))}",
                )
            ipc_params_fit(type(self).launch, method, params, attested_peer=attested_peer)
            return await self.launch(**params, attested_peer=attested_peer)
        if method == "fork":
            forbidden = {"auto_initialize", "attested_peer", "preflight", "account"} & set(params.keys())
            if forbidden:
                raise SendBusy(
                    "invalid_argument",
                    f"IPC fork forbids parameters: {', '.join(sorted(forbidden))}",
                )
            ipc_params_fit(type(self).fork, method, params)
            return await self.fork(**params)
        if method == "resume":
            forbidden = {"auto_initialize", "attested_peer", "cwd", "system_prompt", "preflight", "account"} & set(
                params.keys()
            )
            if forbidden:
                raise SendBusy(
                    "invalid_argument",
                    f"IPC resume forbids parameters: {', '.join(sorted(forbidden))}",
                )
            ipc_params_fit(type(self).resume, method, params, attested_peer=attested_peer)
            return await self.resume(**params, attested_peer=attested_peer)
        if method == "send":
            exec_id, gen, values = ipc_session_target(method, params)
            ipc_params_fit(NativeSession.send, method, values, generation=gen)
            sess = self._require_session(exec_id, gen)
            return await sess.send(generation=gen, **values)
        if method == "close_session":
            _forbid_ipc_stop_keys(method, params)
            ipc_params_fit(type(self).stop_session, method, params)
            return await self.stop_session(
                **params,
                entry_point="host.close_session",
                requester=_peer_requester(self, peer_sock, attested_peer=attested_peer),
            )
        if method in CONTROL_VERBS:
            exec_id, gen, values = ipc_session_target(method, params)
            sess = self._require_session(exec_id, gen)
            reply = await sess.run_control(method, values)
            if method == "apply_effort" and reply.get("status") == "success":
                try:
                    session_writers.record_requested_effort(self.engine_store, sess.execution_id, gen, values.get("effort"))
                except StateRefused as error:
                    return {
                        **reply,
                        "requested_effort_refusal": {"code": error.code, "message": error.message},
                    }
            return reply
        raise coded(ValueError(f"unknown method: {method}"), UNKNOWN_METHOD)

    # @beacon[
    #   id=opc@Host.connection,
    #   slice_labels=opc-host-core,
    #   kind=ast,
    #   comment=Authenticate same-UID IPC and use the established SO_PEERPIDFD actor/act attestation for recovery resumes, listed-job starts and explicit App launch acts; reject spoofed identities before store/spawn, preserve semantic refusal codes, and frame replies with existing metrics.,
    # ]
    async def connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        from engine import identity as engine_identity
        import oc_backend

        oversize = {
            "ok": False,
            "error": "oversize_response",
            "message": "response exceeds 64 MiB",
            "code": OPERATION_FAILED,
        }
        try:
            peer = writer.get_extra_info("socket")
            peer_pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != os.getuid():
                return
            while True:
                packet = await read_packet(reader)
                if not isinstance(packet.get("method"), str):
                    await write_packet(
                        writer,
                        {
                            "ok": False,
                            "error": "ValueError",
                            "message": "method must be a string",
                            "code": INVALID_REQUEST,
                        },
                    )
                    return
                timing = self.metrics.begin(packet, peer_pid) if self.metrics is not None else None
                try:
                    method = packet.get("method")
                    params = packet.get("params", {})
                    attested_peer: str | None = None
                    is_recovery = (
                        isinstance(params, dict)
                        and bool(params.get("recovery"))
                        and (
                            method == "resume"
                            or (method == "antigravity" and params.get("operation") == "resume")
                        )
                    )
                    is_attested_job_launch = (
                        isinstance(params, dict)
                        and bool(params.get("attested_job_start"))
                        and (
                            method == "launch"
                            or (method == "antigravity" and params.get("operation") == "launch")
                        )
                    )
                    if is_recovery:
                        kind, unit = engine_identity.attested_peer_unit(peer, required_act="session_recover")
                        if (kind, unit) != ("job", "oc-session-recover"):
                            raise SendBusy(
                                "not_attested",
                                f"recovery resume requires job:oc-session-recover, got {kind}:{unit}",
                            )
                        attested_peer = f"{kind}:{unit}"
                    elif is_attested_job_launch:
                        kind, unit = engine_identity.attested_peer_unit(peer)
                        if kind != "job":
                            raise SendBusy(
                                "not_attested",
                                f"attested job launch requires a job unit, got {kind}:{unit}",
                            )
                        actor_row = engine_identity.load_non_session_actors().get(f"{unit}.service")
                        if actor_row is None or actor_row["kind"] != "job":
                            raise SendBusy(
                                "not_attested",
                                f"attested job launch requires a listed job unit, got {kind}:{unit}",
                            )
                        if not (
                            "scheduled_start" in actor_row["acts"]
                            or "standing_recover" in actor_row["acts"]
                            or "seat_cutoff_replace" in actor_row["acts"]
                        ):
                            raise SendBusy(
                                "act_not_listed",
                                f"{kind}:{unit} does not list a declared session birth act",
                            )
                        attested_peer = f"{kind}:{unit}"
                    elif method == "launch" and isinstance(params, dict) and params.get("app_act") is not None:
                        act = params["app_act"]
                        if not isinstance(act, str) or not act.strip() or act != act.strip():
                            raise SendBusy("invalid_argument", "app_act must be a trimmed non-empty string")
                        kind, unit = engine_identity.attested_peer_unit(peer, required_act=act)
                        if (kind, unit) != ("app", "oc-manager-app"):
                            raise SendBusy("not_attested", "app_act requires app:oc-manager-app")
                        attested_peer = f"{kind}:{unit}"
                    result = await self.dispatch(packet, peer_sock=peer, attested_peer=attested_peer)
                    response: dict[str, Any] = {"ok": True, "result": result}
                except Exception as error:
                    if isinstance(error, (StateRefused, engine_identity.IdentityRefused)):
                        error = SendBusy(
                            error.code,
                            error.message,
                            extra=getattr(error, "details", None),
                        )
                    elif isinstance(error, oc_backend.SeatError) and error.code:
                        error = SendBusy(error.code, str(error), extra=error.extra)
                    response = failure_envelope(error)
                reply_bytes = None
                ok = bool(response.get("ok"))
                try:
                    try:
                        reply_bytes = await write_packet(writer, response)
                    except ValueError:
                        ok = False
                        reply_bytes = await write_packet(writer, oversize)
                finally:
                    if timing is not None:
                        self.metrics.end(timing, reply_bytes, ok)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError, OSError):
            pass
        finally:
            if self.metrics is not None:
                self.metrics.release()
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    # @beacon[
    #   id=opc@Host.begin_shutdown,
    #   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
    #   kind=ast,
    #   comment=Enter host exit mode on SIGTERM: keeps the listener open for health and I-8 closes, answers queued not-yet-started writes not_written, pauses channel readers, and launches unbounded drain_and_exit.,
    # ]
    def begin_shutdown(self, *, exit_process: bool = True) -> None:
        """Begin graceful host exit: refuse new mutations, resolve queued writes not_written, keep listener for health/close."""
        if self.stopping:
            return
        self.stopping = True
        for sess in (*self.sessions.values(), *self.antigravity.sessions.values()):
            sess.drain_queued_as_not_written()
            proc = getattr(sess, "process", None)
            if isinstance(proc, channels.Process):
                proc.pause()
        self.shutdown_task = asyncio.create_task(self.drain_and_exit(exit_process=exit_process))

    # @beacon[
    #   id=opc@Host.drain_and_exit,
    #   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
    #   kind=ast,
    #   comment=Warm-host handoff, not generation stop: await started Claude/Neon stdin frames and Neon hook threads, handoffs and conflict stops without deadline, close the listener, then mark_drained on stopping_operation_for's whole-witness match (own start operation only as fallback). Record only known non-closing live input streams, leave native children running and exit the host main; do not write session drained_generation.,
    # ]
    async def drain_and_exit(self, *, exit_process: bool = True) -> dict[str, Any]:
        """Drain frames and Neon hook work without deadline, record warm input permission, then exit only the host."""
        def owners() -> list[Any]:
            return [*self.sessions.values(), *self.antigravity.sessions.values()]

        # Wait without any timeout until every started frame is wholly in the kernel pipe (or peer exited).
        while True:
            pending_events = [
                sess.writer_idle.wait()
                for sess in owners()
                if sess.writer_busy or not sess.writer_idle.is_set()
            ]
            if not pending_events:
                break
            await asyncio.gather(*pending_events)

        unfinished: list[str] = []
        for sess in owners():
            proc = getattr(sess, "process", None)
            if proc is None or proc.returncode is not None:
                continue
            try:
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass  # Dead peers have no buffered frame to finish.
            if channels.pending_write_bytes(proc) > 0:
                unfinished.append(f"{sess.execution_id}:g{sess.generation}")

        # Await all running Neon hook worker threads without time bound.
        await self.antigravity.await_hook_threads()

        # Collect ONLY non-closing live streams whose input framing THIS host knew (never inherited input_stream_not_known or closing generations).
        known_streams = [
            (sess.execution_id, sess.generation)
            for sess in owners()
            if getattr(sess, "input_stream_known", False)
            and not getattr(sess, "closing", False)
            and getattr(sess, "process", None) is not None
            and sess.process.returncode is None
        ]

        if self.server is not None:
            self.server.close()

        marked = False
        drained_operation: str | None = None
        if not unfinished:
            # The driver stopping this host recorded its own operation row (phase stopping_old, this host as
            # old_host) and sent only SIGTERM; self.start_operation is the row that STARTED this host, whose
            # old_host is the previous host, so marking it never matches.
            drained_operation = stopping_operation_for(self.store, self.own_witness) or self.start_operation
            marked = mark_drained(
                self.store,
                drained_operation,
                old_host_witness=self.own_witness,
                streams=known_streams,
            )
        else:
            logger.error("drain_and_exit: unfinished writers %s; old_host_drained remains 0", unfinished)

        result = {"marked": marked, "operation_id": drained_operation, "streams": known_streams, "unfinished": unfinished}
        if exit_process:
            os._exit(0)
        return result

    def _write_ready_pipe(self) -> None:
        if self.ready_fd is None:
            return
        fd = self.ready_fd
        self.ready_fd = None
        payload = (
            json.dumps(
                {
                    "host_pid": os.getpid(),
                    "process_witness": self.own_witness,
                    "operation_id": self.start_operation,
                },
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
        try:
            os.write(fd, payload)
        except OSError as exc:
            logger.warning("ready pipe write failed (%s: %s); host continues serving", type(exc).__name__, exc)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    # @beacon[
    #   id=opc@Host.serve,
    #   slice_labels=opc-basic,opc-host-core,
    #   kind=ast,
    #   comment=Start adopted I/O and the Unix listener under host.lock, then notify READY=1. Preserve health and I-8 closes through warm drain, leave native children alive, and finish the sole host-db worker in teardown before any Core store close.,
    # ]
    async def serve(self) -> None:
        """Start adopted sessions, bind the IPC socket, signal readiness, and serve until drain completes."""
        for part in self.serve_parts:
            await part.start()
        await adoption.start(self)
        private_dir(self.socket_path.parent)
        if len(os.fsencode(self.socket_path)) > 100:
            raise ValueError("Unix socket path too long")
        if self.socket_path.exists():
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.connect(str(self.socket_path))
            except ConnectionRefusedError:
                self.socket_path.unlink()
            else:
                raise RuntimeError("IPC endpoint already owned")
            finally:
                probe.close()
        self.server = await asyncio.start_unix_server(self.connection, path=str(self.socket_path))
        self.socket_path.chmod(0o600)
        notify_socket = os.environ.get("NOTIFY_SOCKET")
        if notify_socket:
            address = "\0" + notify_socket[1:] if notify_socket.startswith("@") else notify_socket
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notifier:
                notifier.sendto(b"READY=1", address)
        self._write_ready_pipe()
        self.channel_tail_task = asyncio.create_task(channels.tail_tick(self))
        loop = asyncio.get_running_loop()
        handles_term = threading.current_thread() is threading.main_thread()
        prior_term = signal.getsignal(signal.SIGTERM) if handles_term else None
        if handles_term:
            loop.add_signal_handler(signal.SIGTERM, self.begin_shutdown)
        try:
            async with self.server:
                await self.server.serve_forever()
        except asyncio.CancelledError:
            if self.stopping and self.shutdown_task is not None:
                await asyncio.shield(self.shutdown_task)
            else:
                raise
        finally:
            if handles_term:
                loop.remove_signal_handler(signal.SIGTERM)
                signal.signal(signal.SIGTERM, prior_term)
            await asyncio.gather(*(part.stop() for part in reversed(self.serve_parts)), return_exceptions=True)
            if self.channel_tail_task is not None:
                self.channel_tail_task.cancel()
                await asyncio.gather(self.channel_tail_task, return_exceptions=True)
            self._db_executor.shutdown(wait=True, cancel_futures=False)
