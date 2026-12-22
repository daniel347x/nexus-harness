"""Room: the one strictly read-only query authority over engine.sqlite3 (I-4).

Reads P2+B3's four core state tables (programs, sessions, messages, cutover), §3.2 live display reads
(only outside transactions), and the cleaned retained subsystem tables. Never writes, never migrates,
never probes table presence, never synthesizes defaults, and never table-scans sessions or messages.
"""
from __future__ import annotations

import base64
from collections.abc import Iterable
import ctypes
from datetime import datetime, timezone
from functools import wraps
import json
import math
import os
from pathlib import Path
import re
import selectors
import sqlite3
import struct
import time
from typing import Any, Mapping, Sequence

import anchor_ids
from actors_vocab import normalize_owed_owners

from .desk.store import hydrate_rulings
from .mark.addresses import MarkNotFoundError, subject_for_note, to_wire
from .mark.store import _ATTEMPT_KEYS, _NOTE_PAYLOAD_KEYS, note_version_id
from .prog.boom import Boom, BoomAnswerError, TERMINAL_STATES as _BOOM_TERMINAL_STATES
from .prog.schema import RECORD_KINDS
from .relay.schema import canon_ap
from .relay.store import RelayStore
from .state import sessions as state_sessions
from .state.process import read_process
from .state.schema import RUNNING_PREDICATE
from .store import StaleBuildError, Store, StoreError


ROOM_ERROR_CODES: tuple[str, ...] = (
    "invalid_argument",
    "not_found",
    "no_program",
    "not_recorded",
    "ambiguous_prefix",
    "unknown_coverage",
    "not_known",
)
_INTERNAL_ERROR_CODES = frozenset({
    "boom_answer_not_found",
    "ambiguous_boom_answer_key",
    "blob_missing",
    "blob_corrupt",
    "question_sha_mismatch",
    "corrupt_answer_chain",
})

_IN_CLOEXEC = 0x00080000
_IN_NONBLOCK = 0x00000800
_IN_ATTRIB = 0x00000004
_IN_CLOSE_WRITE = 0x00000008
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_IN_Q_OVERFLOW = 0x00004000
_IN_IGNORED = 0x00008000
_INOTIFY_EVENT_HDR = struct.Struct("iIII")
_LIBC_INOTIFY: Any = None


class RoomWatchError(StoreError):
    """Raised loudly when Room.open_state_watch() or Room.await_boom_runs() cannot initialize or its watched path disappears/moves."""


class BoomRunNotFoundError(LookupError):
    """Raised loudly when Room.await_boom_runs() encounters a missing run id (never coerced to terminal)."""


def _libc_inotify() -> Any:
    global _LIBC_INOTIFY
    if _LIBC_INOTIFY is None:
        lib = ctypes.CDLL("libc.so.6", use_errno=True)
        lib.inotify_init1.argtypes = [ctypes.c_int]
        lib.inotify_init1.restype = ctypes.c_int
        lib.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        lib.inotify_add_watch.restype = ctypes.c_int
        _LIBC_INOTIFY = lib
    return _LIBC_INOTIFY


class _StateWatch:
    """Kernel directory-scoped inotify handle for Room.open_state_watch() (simplified CH-F3-1; zero poll/R36C-1)."""

    def __init__(self, fd: int, wd: int, store_dir: Path, *, wake_name: str, db_names: frozenset[str]) -> None:
        self._fd = fd
        self._wd = wd
        self._store_dir = store_dir
        self._wake_name = wake_name
        self._db_names = db_names

    def __enter__(self) -> "_StateWatch":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def fileno(self) -> int:
        if self._fd < 0:
            raise RoomWatchError("state watch is closed")
        return self._fd

    def close(self) -> None:
        if self._fd >= 0:
            fd = self._fd
            self._fd = -1
            try:
                os.close(fd)
            except OSError:
                pass

    def drain(self) -> bool:
        """Drain queued inotify events non-blockingly; returns True iff a relevant wake occurred."""
        if self._fd < 0:
            raise RoomWatchError("state watch is closed")
        woke = False
        while True:
            try:
                buf = os.read(self._fd, 4096)
            except BlockingIOError:
                break
            except OSError as err:
                self.close()
                raise RoomWatchError(f"inotify read failed on {self._store_dir}: {err}") from err
            if not buf:
                break
            offset = 0
            total = len(buf)
            while offset + _INOTIFY_EVENT_HDR.size <= total:
                _wd, mask, _cookie, name_len = _INOTIFY_EVENT_HDR.unpack_from(buf, offset)
                offset += _INOTIFY_EVENT_HDR.size
                raw_name = buf[offset : offset + name_len]
                offset += name_len
                if mask & (_IN_DELETE_SELF | _IN_MOVE_SELF | _IN_IGNORED):
                    self.close()
                    raise RoomWatchError(
                        f"store directory {self._store_dir} was deleted, moved, or unwatched (mask=0x{mask:x})"
                    )
                if mask & _IN_Q_OVERFLOW:
                    woke = True
                    continue
                name = os.fsdecode(raw_name.split(b"\x00", 1)[0]) if raw_name else ""
                if name == self._wake_name and (mask & _IN_ATTRIB):
                    woke = True
                elif name in self._db_names and (mask & _IN_CLOSE_WRITE):
                    woke = True
        return woke

    def wait(self, timeout: float | None = None) -> bool:
        """Block via kernel selectors until a relevant state wake arrives (or optional timeout expires)."""
        if self._fd < 0:
            raise RoomWatchError("state watch is closed")
        deadline = None if timeout is None else (time.monotonic() + float(timeout))
        if self.drain():
            return True
        with selectors.DefaultSelector() as sel:
            sel.register(self._fd, selectors.EVENT_READ)
            while True:
                if deadline is None:
                    remaining = None
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                events = sel.select(timeout=remaining)
                if not events:
                    return False
                if self.drain():
                    return True

_ENGINES: tuple[str, ...] = ("claude", "opencode", "antigravity")
_PROGRAM_LIFECYCLES: tuple[str, ...] = ("open", "sealed")
_PROGRAM_KINDS: tuple[str, ...] = ("full", "quick")
_MESSAGE_STATES: tuple[str, ...] = ("waiting", "passing", "passed", "not known", "returned")
_ACTIVE_MESSAGE_STATES: tuple[str, ...] = ("waiting", "passing", "not known")
_HISTORICAL_MESSAGE_STATES: tuple[str, ...] = ("passed", "returned")
_MESSAGE_KINDS: tuple[str, ...] = ("steer", "ask", "answer", "ring", "notice", "carry", "away")
_OWED_STATES: tuple[str, ...] = ("open", "done", "withdrawn")
_OWED_ACTION_KINDS: tuple[str, ...] = ("seal_only", "decision", "review", "action", "other")
_REPORT_STATES: tuple[str, ...] = ("open", "writing", "landed", "archived")
_DEFAULT_MARK_REVISION_KINDS: tuple[str, ...] = (
    "stars",
    "item-favorites",
    "turn",
    "showcase",
    "bookmarks",
    "item-tags",
    "session-names",
    "round-reads",
)
_MARK_NOTES_COLS_12 = (
    "id, subject, subject_kind, subject_id, text, captured_sha256, "
    "created_at, updated_at, noted_at, state, version, capture_meta_json"
)
_HEX_PREFIX_RE = re.compile(r"[0-9a-f]{8,32}")

CLAUDE_SESSIONS_DIR: Path = Path.home() / ".claude" / "sessions"


# @beacon[
#   id=engine-room@_read_opencode_active,
#   slice_labels=opc-room-api,opc-opencode-sessions,
#   kind=ast,
#   comment=Reads session-wide active IDs from GET /api/session/active (returns set or None when unreachable); uncorrelated with messages.native_id and blind to /api/session/<sid>/inbox.,
# ]
def _read_opencode_active() -> set[str] | None:
    """Live OpenCode active session IDs from GET /api/session/active, or None when unreachable."""
    try:
        import oc_client

        raw = oc_client.oc_get("/api/session/active")
    except Exception:
        return None
    if isinstance(raw, dict):
        return {str(k) for k in raw.keys()}
    if isinstance(raw, list):
        return {str(k) for k in raw if isinstance(k, str)}
    return None


def _nonneg_finite_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0:
        return None
    return value


def _positive_nonbool_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _epoch_seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval):
        return None
    return fval / 1000.0 if fval > 1e11 else fval


def _timestamp_epoch(value: Any) -> float | None:
    numeric = _epoch_seconds(value)
    if numeric is not None:
        return numeric
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _undrained_live_input_turn(
    data: dict[str, Any],
    sess_row: Mapping[str, Any],
    msg_gen: int,
    *,
    source: str,
    note: str | None = None,
) -> None:
    data["source"] = source
    sess_gen = sess_row["generation"]
    if isinstance(sess_gen, bool) or not isinstance(sess_gen, int) or sess_gen != msg_gen:
        reason = (
            f"generation {msg_gen} does not match current session generation "
            f"{sess_gen!r} without a recorded drain"
        )
        data["reason"] = f"{reason}; {note}" if note else reason
        return
    proc_state = read_process(sess_row["pid"], sess_row["pid_start"], sess_row["boot_id"])
    if proc_state == "alive":
        data["state"] = "turn_open"
        if note:
            data["reason"] = note
    else:
        reason = f"generation {msg_gen} process is {proc_state} without a recorded drain"
        data["reason"] = f"{reason}; {note}" if note else reason


def _format_neon_reply_error(reply_error: Any) -> dict[str, Any]:
    return {
        "type": "neon_reply_error",
        "message": str(reply_error)[:500],
        "status": None,
        "retry_after_ms": None,
    }


def _format_opencode_error(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_type = raw.get("type")
    err_type = raw_type.strip() if isinstance(raw_type, str) and raw_type.strip() else None
    raw_msg = raw.get("message")
    err_msg = raw_msg[:500] if isinstance(raw_msg, str) else None
    if err_type is None and err_msg is None:
        return None
    raw_status = raw.get("status")
    status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
    raw_retry = raw.get("retryAfterMs") if "retryAfterMs" in raw else raw.get("retry_after_ms")
    retry_after_ms = (
        raw_retry if isinstance(raw_retry, int) and not isinstance(raw_retry, bool) and raw_retry >= 0 else None
    )
    return {
        "type": err_type,
        "message": err_msg,
        "status": status,
        "retry_after_ms": retry_after_ms,
    }


def _opencode_live_not_known(
    reason: str,
    *,
    message_id: str | None = None,
    model: str | None = None,
    provider_id: str | None = None,
    model_id: str | None = None,
    tokens: int | None = None,
    measured_at: float | None = None,
) -> dict[str, Any]:
    return {
        "state": "not_known",
        "source": "opencode_live",
        "message_id": message_id,
        "model": model,
        "provider_id": provider_id,
        "model_id": model_id,
        "tokens": tokens,
        "window": None,
        "window_basis": None,
        "measured_at": measured_at,
        "reason": reason,
    }


# @beacon[
#   id=engine-room@_read_opencode_live_state,
#   slice_labels=opc-room-api,opc-opencode-sessions,
#   kind=ast,
#   comment=Off-snapshot live OpenCode session read behind Room.session(live=True) and Room.opencode_live_context: fetches newest 10 assistant messages, optional n=1 type=idle called only when turn == 'idle' (Room.session and _project_session_view suppress idle_since and last_turn_outcome when turn != 'idle'), and exact session Location plus scoped model limits; per-input messages.native_id turn correlation lives beside it in _read_opencode_input_turn / Room.opencode_input_turn.,
# ]
def _read_opencode_live_state(
    session_id: str,
    *,
    exclude_message_id: str | None = None,
    include_idle: bool = True,
) -> dict[str, Any]:
    """Read bounded tokens and outcomes; resolve the executed model's window only in the exact native session's observed current Location.

    Current Location is not historical assistant attribution or an atomic move snapshot.
    Preserve strict selection, Design §6.4 arithmetic and partial facts without a stored copy.
    """
    import oc_client

    asst_msgs: list[Any] | None = None
    asst_err: str | None = None
    try:
        raw_asst = oc_client.oc_recent_messages(session_id, n=10, type="assistant")
        if isinstance(raw_asst, list):
            asst_msgs = raw_asst
        else:
            asst_err = "oc_recent_messages returned non-list payload"
    except Exception as exc:  # noqa: BLE001
        asst_err = f"oc_recent_messages failed: {exc}"

    idle_msgs: list[Any] | None = None
    idle_err: str | None = None
    if include_idle:
        try:
            raw_idle = oc_client.oc_recent_messages(session_id, n=1, type="idle")
            if isinstance(raw_idle, list):
                idle_msgs = raw_idle
            else:
                idle_err = "oc_recent_messages(type='idle') returned non-list payload"
        except Exception as exc:  # noqa: BLE001
            idle_err = f"oc_recent_messages(type='idle') failed: {exc}"

    idle_since: float | None = None
    newest_completed_asst: dict[str, Any] | None = None
    newest_completed_mid: str | None = None
    newest_completed_s: float | None = None

    valid_msg: dict[str, Any] | None = None
    valid_mid: str | None = None
    valid_completed_s: float | None = None
    valid_tokens: dict[str, Any] | None = None
    valid_used_tokens: int | None = None

    if asst_msgs:
        for raw in asst_msgs:
            if not isinstance(raw, dict):
                continue
            info = raw.get("info") if isinstance(raw.get("info"), dict) else raw
            raw_type = info.get("type")
            raw_role = info.get("role")
            if raw_type is not None and raw_type != "assistant":
                continue
            if raw_type is None and raw_role is not None and raw_role != "assistant":
                continue
            raw_mid = info.get("id") or raw.get("id")
            mid = raw_mid if isinstance(raw_mid, str) and raw_mid else None
            if exclude_message_id is not None and mid == exclude_message_id:
                continue
            time_obj = info.get("time")
            completed_s = _epoch_seconds(time_obj.get("completed")) if isinstance(time_obj, dict) else None
            if completed_s is None:
                continue
            if idle_since is None or completed_s > idle_since:
                idle_since = completed_s
                newest_completed_asst = info
                newest_completed_mid = mid
                newest_completed_s = completed_s

            toks = info.get("tokens")
            if not isinstance(toks, dict):
                continue
            cache = toks.get("cache")
            if not isinstance(cache, dict):
                continue
            inp = _nonneg_finite_number(toks.get("input"))
            out = _nonneg_finite_number(toks.get("output"))
            reas = _nonneg_finite_number(toks.get("reasoning"))
            cread = _nonneg_finite_number(cache.get("read"))
            cwrite = _nonneg_finite_number(cache.get("write"))
            if None in (inp, out, reas, cread, cwrite):
                continue
            if valid_completed_s is None or completed_s > valid_completed_s:
                valid_completed_s = completed_s
                valid_msg = info
                valid_mid = mid
                valid_tokens = {
                    "input": inp,
                    "output": out,
                    "reasoning": reas,
                    "cache": {"read": cread, "write": cwrite},
                }
                valid_used_tokens = int(round(float(inp) + float(cread) + float(cwrite)))

    # Build live_context from completed facts and the exact session's current Location catalog.
    if asst_err is not None:
        live_context = _opencode_live_not_known(asst_err)
    elif valid_msg is None or valid_completed_s is None or valid_used_tokens is None:
        reason = (
            "no completed assistant message with valid tokens before calling step"
            if exclude_message_id is not None
            else "no completed assistant message with valid tokens in recent 10 assistant messages"
        )
        live_context = _opencode_live_not_known(reason)
    else:
        model_obj = valid_msg.get("model")
        provider_id = model_obj.get("providerID") if isinstance(model_obj, dict) else None
        model_id = model_obj.get("id") if isinstance(model_obj, dict) else None
        if (
            not isinstance(provider_id, str)
            or not provider_id
            or not isinstance(model_id, str)
            or not model_id
        ):
            live_context = _opencode_live_not_known(
                "completed assistant message lacks exact model (providerID, id)",
                message_id=valid_mid,
                tokens=valid_used_tokens,
                measured_at=valid_completed_s,
            )
        else:
            model_str = f"{provider_id}/{model_id}"
            models: list[Any] | None = None
            models_err: str | None = None
            try:
                native_session = oc_client.oc_session(session_id)
            except Exception as exc:  # noqa: BLE001
                models_err = f"oc_session() failed: {exc}"
            else:
                if not isinstance(native_session, dict):
                    models_err = "oc_session() returned non-dict payload"
                elif native_session.get("id") != session_id:
                    models_err = "oc_session() returned a different or missing session id"
                elif not isinstance(native_session.get("location"), dict):
                    models_err = "native session location is missing or not an object"
                else:
                    directory = native_session["location"].get("directory")
                    if not isinstance(directory, str) or not directory.strip():
                        models_err = "native session location.directory is missing or not a nonblank string"

            if models_err is None:
                try:
                    raw_models = oc_client.oc_models(directory=directory)
                    if isinstance(raw_models, list):
                        models = raw_models
                    else:
                        models_err = "oc_models() returned non-list payload"
                except Exception as exc:  # noqa: BLE001
                    models_err = f"oc_models() failed: {exc}"

            if models_err is not None or models is None:
                live_context = _opencode_live_not_known(
                    models_err or "oc_models() failed",
                    message_id=valid_mid,
                    model=model_str,
                    provider_id=provider_id,
                    model_id=model_id,
                    tokens=valid_used_tokens,
                    measured_at=valid_completed_s,
                )
            else:
                matched_model: dict[str, Any] | None = None
                for entry in models:
                    if (
                        isinstance(entry, dict)
                        and entry.get("providerID") == provider_id
                        and entry.get("id") == model_id
                    ):
                        matched_model = entry
                        break
                if matched_model is None:
                    live_context = _opencode_live_not_known(
                        f"live GET /api/model omits exact ({provider_id!r}, {model_id!r})",
                        message_id=valid_mid,
                        model=model_str,
                        provider_id=provider_id,
                        model_id=model_id,
                        tokens=valid_used_tokens,
                        measured_at=valid_completed_s,
                    )
                else:
                    limit_obj = matched_model.get("limit")
                    if not isinstance(limit_obj, dict):
                        live_context = _opencode_live_not_known(
                            f"live GET /api/model entry ({provider_id!r}, {model_id!r}) lacks limit",
                            message_id=valid_mid,
                            model=model_str,
                            provider_id=provider_id,
                            model_id=model_id,
                            tokens=valid_used_tokens,
                            measured_at=valid_completed_s,
                        )
                    else:
                        ctx_lim = _positive_nonbool_int(limit_obj.get("context"))
                        inp_lim = _positive_nonbool_int(limit_obj.get("input"))
                        if inp_lim is not None and (ctx_lim is None or inp_lim < ctx_lim):
                            window = inp_lim
                            window_basis = "limit.input"
                        elif ctx_lim is not None:
                            window = ctx_lim
                            window_basis = "limit.context"
                        else:
                            window = None
                            window_basis = None

                        if window is None or window_basis is None:
                            live_context = _opencode_live_not_known(
                                f"live GET /api/model entry ({provider_id!r}, {model_id!r}) has no positive limit.input/limit.context",
                                message_id=valid_mid,
                                model=model_str,
                                provider_id=provider_id,
                                model_id=model_id,
                                tokens=valid_used_tokens,
                                measured_at=valid_completed_s,
                            )
                        else:
                            live_context = {
                                "state": "measured",
                                "source": "opencode_live",
                                "message_id": valid_mid,
                                "model": model_str,
                                "provider_id": provider_id,
                                "model_id": model_id,
                                "tokens": valid_used_tokens,
                                "window": window,
                                "window_basis": window_basis,
                                "measured_at": valid_completed_s,
                                "reason": None,
                            }

    # Build last_turn_outcome (when include_idle=True).
    last_turn_outcome: dict[str, Any] | None = None
    if include_idle:
        idle_hit: dict[str, Any] | None = None
        if idle_msgs:
            for raw in idle_msgs:
                if not isinstance(raw, dict):
                    continue
                info = raw.get("info") if isinstance(raw.get("info"), dict) else raw
                if info.get("type") is not None and info.get("type") != "idle":
                    continue
                outcome = info.get("outcome")
                if outcome in ("succeeded", "failed", "interrupted"):
                    raw_mid = info.get("id") or raw.get("id")
                    time_obj = info.get("time")
                    at_s = _epoch_seconds(time_obj.get("created")) if isinstance(time_obj, dict) else None
                    idle_hit = {
                        "state": "observed",
                        "source": "opencode_idle",
                        "outcome": outcome,
                        "id": raw_mid if isinstance(raw_mid, str) and raw_mid else None,
                        "at": at_s,
                        "error": _format_opencode_error(info.get("error")),
                        "reason": None,
                    }
                    break
        if idle_hit is not None:
            last_turn_outcome = idle_hit
        elif idle_err is not None:
            last_turn_outcome = {
                "state": "not_known",
                "source": "opencode_live",
                "outcome": None,
                "id": None,
                "at": None,
                "error": None,
                "reason": idle_err,
            }
        elif asst_err is not None:
            last_turn_outcome = {
                "state": "not_known",
                "source": "opencode_live",
                "outcome": None,
                "id": None,
                "at": None,
                "error": None,
                "reason": asst_err,
            }
        elif newest_completed_asst is not None and (
            newest_completed_asst.get("finish") == "error"
            or isinstance(newest_completed_asst.get("error"), dict)
        ):
            last_turn_outcome = {
                "state": "observed",
                "source": "opencode_assistant_error",
                "outcome": "failed",
                "id": newest_completed_mid,
                "at": newest_completed_s,
                "error": _format_opencode_error(newest_completed_asst.get("error")),
                "reason": None,
            }

    return {
        "idle_since": idle_since,
        "tokens": valid_tokens,
        "live_context": live_context,
        "last_turn_outcome": last_turn_outcome,
        "assistant_error": asst_err,
    }


def _project_opencode_turn_live(
    turn: str,
    oc_live: dict[str, Any] | None,
) -> tuple[float | None, dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Gate OpenCode idle_since and last_turn_outcome on UP-04 session-wide turn state ([ap:7VG0E5] rev 2)."""
    tokens = oc_live.get("tokens") if isinstance(oc_live, dict) else None
    live_context = oc_live.get("live_context") if isinstance(oc_live, dict) else None
    if turn == "running":
        return None, tokens, live_context, None
    if turn == "not known":
        asst_err = oc_live.get("assistant_error") if isinstance(oc_live, dict) else None
        reason = "OpenCode active session list unavailable (turn is not known)"
        if isinstance(asst_err, str) and asst_err:
            reason = f"{reason}; {asst_err}"
        return (
            None,
            tokens,
            live_context,
            {
                "state": "not_known",
                "source": "opencode_live",
                "outcome": None,
                "id": None,
                "at": None,
                "error": None,
                "reason": reason,
            },
        )
    idle_since = oc_live.get("idle_since") if isinstance(oc_live, dict) else None
    last_turn_outcome = oc_live.get("last_turn_outcome") if isinstance(oc_live, dict) else None
    return idle_since, tokens, live_context, last_turn_outcome


# @beacon[
#   id=engine-room@_read_opencode_input_turn,
#   slice_labels=opc-room-api,opc-opencode-sessions,
#   kind=ast,
#   comment=Off-snapshot per-input OpenCode turn correlation for one native_id: checks oc_inbox first (in_inbox), then pages descending seq-ordered unfiltered /message stopping at user(id=native_id) to project turn_open, turn_ended(first idle after user), or fail-closed not_known.,
# ]
def _read_opencode_input_turn(session_id: str, native_id: str) -> dict[str, Any]:
    """Read inbox membership, then the first durable turn boundary after this exact native input."""
    import urllib.parse

    import oc_client

    unknown = {
        "state": "not_known", "source": "opencode_live", "outcome": None,
        "idle_id": None, "idle_at": None, "error": None, "reason": None,
    }
    try:
        inbox_items = oc_client.oc_inbox(session_id)
    except Exception as exc:  # noqa: BLE001
        return {**unknown, "reason": f"oc_inbox failed: {exc}"}
    for item in inbox_items:
        if item.get("id") == native_id:
            if item.get("type") not in (None, "user"):
                return {
                    **unknown,
                    "reason": f"matched inbox native_id {native_id!r} with unexpected type {item.get('type')!r}",
                }
            return {**unknown, "state": "in_inbox", "source": "opencode_inbox"}

    path = f"/api/session/{urllib.parse.quote(session_id, safe='')}/message"
    params: dict[str, Any] = {"order": "desc", "limit": oc_client.PAGE}
    seen_cursors: set[str] = set()
    nearest_idle: dict[str, Any] | None = None
    while True:
        try:
            status, parsed = oc_client.oc_raw("GET", path + "?" + urllib.parse.urlencode(params), None, None)
        except Exception as exc:  # noqa: BLE001
            return {**unknown, "reason": f"OpenCode message read failed: {exc}"}
        if status >= 400:
            return {**unknown, "reason": f"OpenCode message read failed: HTTP {status}: {parsed}"}
        if not isinstance(parsed, dict):
            return {**unknown, "reason": "OpenCode message payload is not an object"}
        page = parsed.get("data")
        if not isinstance(page, list) or any(not isinstance(raw, dict) for raw in page):
            return {**unknown, "reason": "OpenCode message data is not a list of objects"}
        for raw in page:
            info = raw.get("info") if isinstance(raw.get("info"), dict) else raw
            msg_id = info.get("id") or raw.get("id")
            msg_type = info.get("type")
            if msg_id == native_id:
                if msg_type != "user":
                    return {
                        **unknown,
                        "reason": f"matched native_id {native_id!r} with unexpected message type {msg_type!r}",
                    }
                if nearest_idle is None:
                    return {**unknown, "state": "turn_open", "source": "opencode_message"}
                outcome = nearest_idle.get("outcome")
                if outcome not in ("succeeded", "failed", "interrupted"):
                    return {**unknown, "reason": f"unexpected OpenCode idle outcome {outcome!r}"}
                idle_id = nearest_idle.get("id")
                time_obj = nearest_idle.get("time")
                return {
                    "state": "turn_ended", "source": "opencode_message", "outcome": outcome,
                    "idle_id": idle_id if isinstance(idle_id, str) and idle_id else None,
                    "idle_at": _epoch_seconds(time_obj.get("created")) if isinstance(time_obj, dict) else None,
                    "error": _format_opencode_error(nearest_idle.get("error")), "reason": None,
                }
            if msg_type == "idle":
                # Descending seq: replace newer boundaries with the nearest one
                # before reaching the target user row, including across pages.
                nearest_idle = info
        cursor = parsed.get("cursor")
        if cursor is not None and not isinstance(cursor, dict):
            return {**unknown, "reason": "OpenCode message cursor is not an object"}
        next_cursor = cursor.get("next") if cursor is not None else None
        if next_cursor is not None and not isinstance(next_cursor, str):
            return {**unknown, "reason": "OpenCode message next cursor is not a string"}
        if next_cursor and next_cursor in seen_cursors:
            return {**unknown, "reason": f"OpenCode message next cursor repeated: {next_cursor!r}"}
        if not next_cursor or len(page) < oc_client.PAGE:
            break
        seen_cursors.add(next_cursor)
        params = {"cursor": next_cursor, "limit": oc_client.PAGE}
    return {
        **unknown,
        "reason": f"native_id {native_id!r} not found in OpenCode session inbox or message history",
    }


class _RowsCursor:
    """Minimal read-only cursor over rows already fetched from a ReadSnapshot."""

    def __init__(self, rows: list[sqlite3.Row]):
        self._rows = rows
        self._index = 0

    def fetchone(self) -> sqlite3.Row | None:
        if self._index >= len(self._rows):
            return None
        row = self._rows[self._index]
        self._index += 1
        return row

    def fetchall(self) -> list[sqlite3.Row]:
        rest = self._rows[self._index:]
        self._index = len(self._rows)
        return rest

    def __iter__(self):
        while self._index < len(self._rows):
            yield self._rows[self._index]
            self._index += 1


class _SnapshotTx:
    """Read-only Tx-compatible adapter over ReadSnapshot so owes_work works with .execute() or .read()."""

    def __init__(self, snap: Any):
        self._snap = snap
        self.store = snap.store

    def read(self, sql: str, args: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return list(self._snap.read(sql, args))

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _RowsCursor:
        return _RowsCursor(list(self._snap.read(sql, args)))


def _query(method):
    """Run B1 floor/schema checks first, then map domain errors into Room's closed I-4 envelope."""
    @wraps(method)
    def read(self, *args, **kwargs):
        try:
            self.store.check_reader_floors()
        except StaleBuildError as error:
            return self._answer(error=("unknown_coverage", str(error)))
        except (sqlite3.Error, OSError) as error:
            return self._answer(error=("unknown_coverage", str(error)))
        try:
            return method(self, *args, **kwargs)
        except BoomAnswerError as error:
            return self._answer(error=(error.code, str(error)))
        except MarkNotFoundError as error:
            return self._answer(error=("not_found", str(error)))
        except ValueError as error:
            return self._answer(error=("invalid_argument", str(error)))
        except (sqlite3.Error, StoreError, OSError) as error:
            return self._answer(error=("unknown_coverage", str(error)))
    return read


_SQLITE_MAX_INT = 2**63 - 1


def _limit(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError("limit must be a positive integer")
    return value


def _fetch_limit(limit: int) -> int:
    return -1 if limit >= _SQLITE_MAX_INT else limit + 1


def _ap_handle(value: Any) -> str:
    """Canonical [ap:CORE] handle via anchor_ids.try_parse_handle; anything else raises ValueError."""
    if not isinstance(value, str):
        raise ValueError(f"invalid Anchor Point handle: {value!r}")
    parsed = anchor_ids.try_parse_handle(value.strip())
    if parsed is None or parsed.kind != "ap":
        raise ValueError(f"invalid Anchor Point handle: {value!r}")
    return parsed.canonical


def _non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _prefix_upper_bound(text: str) -> str:
    """Exclusive upper bound for an indexed string-range scan over `text`."""
    if not isinstance(text, str) or not text or not text.strip():
        raise ValueError("prefix must be a non-empty string")
    last = ord(text[-1])
    if last >= 0x10FFFF:
        raise ValueError("prefix cannot end with maximum Unicode code point")
    return text[:-1] + chr(last + 1)


def _parse_message_id(value: int | str) -> int:
    """Parse an integer or M-<n> / <n> string into a positive message id."""
    if isinstance(value, bool):
        raise ValueError("expected message id M-‹n› or positive integer")
    if isinstance(value, int):
        mid = value
    elif isinstance(value, str):
        text = value.strip()
        if text[:2].lower() == "m-" and text[2:].isdigit():
            mid = int(text[2:])
        elif text.isdigit():
            mid = int(text)
        else:
            raise ValueError("expected message id M-‹n› or positive integer")
    else:
        raise ValueError("expected message id M-‹n› or positive integer")
    if mid < 1:
        raise ValueError("expected message id M-‹n› or positive integer")
    return mid


def _cursor(kind: str, value: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps([kind, value]).encode("utf-8")).decode("ascii").rstrip("=")


def _uncursor(kind: str, value: str | None) -> Any:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("invalid cursor for this question")
    try:
        decoded = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if not isinstance(decoded, list) or len(decoded) != 2 or decoded[0] != kind:
            raise ValueError
        return decoded[1]
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("invalid cursor for this question") from None


def _decode_excluded_families(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise StoreError(f"excluded_families must be JSON TEXT or NULL, got {type(raw).__name__}")
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as error:
        raise StoreError(f"corrupt excluded_families JSON: {error}") from error
    if not isinstance(parsed, list) or any(not isinstance(item, str) for item in parsed):
        raise StoreError("excluded_families JSON must be an array of strings")
    return list(parsed)


def _is_paused(paused_until: Any, now: float) -> bool:
    if paused_until is None:
        return False
    if isinstance(paused_until, (int, float)) and not isinstance(paused_until, bool):
        return math.isfinite(float(paused_until)) and float(paused_until) > now
    if not isinstance(paused_until, str):
        return False
    text = paused_until.strip()
    if not text:
        return False
    if text.lower() == "forever":
        return True
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        return math.isfinite(numeric) and numeric > now
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp() > now


# @beacon[
#   id=engine-room@_project_session_core,
#   slice_labels=opc-room-api,opc-data-map,
#   kind=ast,
#   comment=Project current non-secret session facts and the independent raw nullable explicit_closed marker. Keep covering kind/time/note/sequence verbatim and the single cause helper; omit six retired columns and the binding secret without reconstructing missing facts.,
# ]
def _project_session_core(row: sqlite3.Row) -> dict[str, Any]:
    """Project 53 current non-secret stored columns and ended_by_act; omit six retired columns and the binding secret."""
    return {
        "id": row["id"],
        "engine": row["engine"],
        "program": row["program"],
        "socket": row["socket"],
        "parent": row["parent"],
        "role": row["role"],
        "model": row["model"],
        "requested_model": row["requested_model"],
        "requested_ladder": row["requested_ladder"],
        "requested_rung": row["requested_rung"],
        "generation": row["generation"],
        "pid": row["pid"],
        "pid_start": row["pid_start"],
        "boot_id": row["boot_id"],
        "spool": row["spool"],
        "read_offset": row["read_offset"],
        "seat": row["seat"],
        "seat_number": row["seat_number"],
        "holds_seat": bool(row["holds_seat"]),
        "seat_input": row["seat_input"],
        "covered_seq": row["covered_seq"],
        "stop_kind": row["stop_kind"],
        "stopped_at": row["stopped_at"],
        "stop_note": row["stop_note"],
        "context_tokens": row["context_tokens"],
        "context_window": row["context_window"],
        "context_at": row["context_at"],
        "started_at": row["started_at"],
        "started_by_job": row["started_by_job"],
        "live_state": row["live_state"],
        "last_activity_at": row["last_activity_at"],
        "stop_act_generation": row["stop_act_generation"],
        "explicit_closed": row["explicit_closed"],
        "ended_by_act": state_sessions.ended_by_act(row),
        "engine_session_id": row["engine_session_id"],
        "program_kind": row["program_kind"],
        "transcript_path": row["transcript_path"],
        "run_dir": row["run_dir"],
        "cwd": row["cwd"],
        "effort": row["effort"],
        "run_scope": row["run_scope"],
        "drained_generation": row["drained_generation"],
        "close_on_done": bool(row["close_on_done"]),
        "label": row["label"],
        "excluded_families": _decode_excluded_families(row["excluded_families"]),
        "prompt_source": row["prompt_source"],
        "row": row["row"],
        "context_target": row["context_target"],
        "login": row["login"],
        "login_dir": row["login_dir"],
        "login_scope": row["login_scope"],
        "app_act": row["app_act"],
        "pool": row["pool"],
        "pool_read": row["pool_read"],
    }


def _project_message(row: sqlite3.Row) -> dict[str, Any]:
    """Project all 36 columns of `messages` (31 core + 4 F4 door/provenance + 1 D4-12 ref)."""
    return {
        "id": row["id"],
        "key": row["key"],
        "kind": row["kind"],
        "sender": row["sender"],
        "to": row["to"],
        "body": row["body"],
        "record": row["record"],
        "reply_to": row["reply_to"],
        "supersedes": row["supersedes"],
        "carry_of": row["carry_of"],
        "wake": row["wake"],
        "delivery": row["delivery"],
        "created_at": row["created_at"],
        "state": row["state"],
        "passed_to": row["passed_to"],
        "native_id": row["native_id"],
        "generation": row["generation"],
        "claim_pid": row["claim_pid"],
        "claim_start": row["claim_start"],
        "claim_boot": row["claim_boot"],
        "claims": row["claims"],
        "rang_on": row["rang_on"],
        "marked_at": row["marked_at"],
        "passed_at": row["passed_at"],
        "passed_seq": row["passed_seq"],
        "replied_at": row["replied_at"],
        "reply_error": row["reply_error"],
        "refused_at": row["refused_at"],
        "refused_why": row["refused_why"],
        "returned_why": row["returned_why"],
        "body_dropped_at": row["body_dropped_at"],
        "door": row["door"],
        "original_text": row["original_text"],
        "reply_segments_json": row["reply_segments_json"],
        "author_kind": row["author_kind"],
        "ref": row["ref"],
    }


def _session_process(row: sqlite3.Row) -> str:
    """I-9 live process state: OpenCode is always 'not known'; Claude/Neon delegate to read_process."""
    if row["engine"] == "opencode":
        return "not known"
    return read_process(row["pid"], row["pid_start"], row["boot_id"])


def _read_claude_turn(row: sqlite3.Row, proc_state: str) -> str:
    """§3.2 Claude turn display from CLAUDE_SESSIONS_DIR/<pid>.json verified by pid and procStart."""
    pid = row["pid"]
    pid_start = row["pid_start"]
    if proc_state != "alive" or pid is None or pid_start is None or isinstance(pid, bool) or isinstance(pid_start, bool):
        return "not known"
    try:
        raw_text = (CLAUDE_SESSIONS_DIR / f"{int(pid)}.json").read_text(encoding="utf-8")
        obj = json.loads(raw_text)
    except (OSError, ValueError, TypeError):
        return "not known"
    if not isinstance(obj, dict):
        return "not known"
    file_pid = obj.get("pid")
    if isinstance(file_pid, bool) or not isinstance(file_pid, int) or file_pid != int(pid):
        return "not known"
    raw_start = obj.get("procStart")
    if isinstance(raw_start, bool):
        return "not known"
    if isinstance(raw_start, int):
        file_start = raw_start
    elif isinstance(raw_start, str) and raw_start.strip().isdigit():
        file_start = int(raw_start.strip())
    else:
        return "not known"
    if file_start != int(pid_start):
        return "not known"
    status = obj.get("status")
    if status == "busy":
        return "running"
    if status == "waiting":
        return "waiting (requires action)"
    if status == "idle":
        return "idle"
    return "not known"


# @beacon[
#   id=engine.room@_session_shows,
#   slice_labels=opc-room-api,opc-seat-lifecycle,
#   kind=ast,
#   comment=First-match session summary: an I-9 gone process shows done only for a stored done stop ended by our act, otherwise gone. Preserve live turn and waiting-ring precedence without rewriting the independent process fact.,
# ]
def _session_shows(
    engine: str,
    proc_state: str,
    turn: str | None,
    waiting_rings: list[dict[str, Any]],
    *,
    stop_kind: str | None,
    ended_by_act: bool,
) -> str | None:
    """§3.3 summary: a gone process with a recorded done close shows done, not a process rewrite."""
    if proc_state == "gone":
        if stop_kind == "done" and ended_by_act:
            return "done"
        return "gone"
    if turn in ("running", "waiting (requires action)", "prompt open"):
        return turn
    if turn == "not known":
        return "not known"
    if waiting_rings:
        return f"waiting on {waiting_rings[0]['wake']}"
    if turn is not None:
        return "no prompt open" if engine == "antigravity" else "idle"
    return None


def _session_overlays(
    row: sqlite3.Row,
    passing: dict[str, Any] | None,
    oldest_refused: dict[str, Any] | None,
) -> dict[str, Any]:
    last_stop = (
        {
            "stopped_at": row["stopped_at"],
            "stop_kind": row["stop_kind"],
            "stop_note": row["stop_note"],
            "covered_seq": row["covered_seq"],
        }
        if (row["stopped_at"] is not None or row["stop_kind"] is not None)
        else None
    )
    passing_since = (
        (passing["marked_at"] if passing["marked_at"] is not None else passing["created_at"])
        if passing is not None
        else None
    )
    refused = (
        {
            "why": oldest_refused["refused_why"],
            "at": oldest_refused["refused_at"],
            "message_id": oldest_refused["id"],
        }
        if oldest_refused is not None
        else None
    )
    return {
        "last_stop": last_stop,
        "passing_since": passing_since,
        "refused": refused,
    }


# @beacon[
#   id=engine.room@_program_shows,
#   slice_labels=opc-room-api,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=First-match program summary: sealed, paused, then no lead; alarm-class lead shows (gone, running, waiting, prompt open, not known, or waiting-on) is copied before programs.stance. Lead shows of done is not alarm-class, so the existing matching stance_by rule returns the recorded stance.,
# ]
def _program_shows(
    row: sqlite3.Row,
    lead_id: str | None,
    lead_state: dict[str, Any] | None,
    now: float,
) -> str | None:
    """§2.3 first-match shown program state."""
    if row["lifecycle"] == "sealed":
        return "sealed"
    if _is_paused(row["paused_until"], now):
        return "paused"
    if lead_id is None or lead_state is None:
        return "no lead"
    ls = lead_state["shows"]
    if ls is None:
        return None
    if ls in ("gone", "running", "waiting (requires action)", "prompt open", "not known") or (
        isinstance(ls, str) and ls.startswith("waiting on ")
    ):
        return ls
    if row["stance"] is not None and row["stance_by"] == lead_id:
        return row["stance"]
    return "idle, no stance"


# ----------------------------------------------------------------------------- Boom retained helpers


def _boom_retry_eligibility(retry_eligible_at: Any, now: float) -> dict[str, Any]:
    """Retry eligibility projection over one Boom account or run row."""
    cooldown = retry_eligible_at is not None and float(now) < float(retry_eligible_at)
    return {
        "automatic_eligible": not cooldown,
        "retry_eligible_at": float(retry_eligible_at) if retry_eligible_at is not None else None,
        "failed_cooldown_active": cooldown,
        "explicit_refresh_allowed": True,
    }


def _boom_aliases(reader: Any, program_uuid: str) -> list[str]:
    return [
        row["alias_raw"]
        for row in reader.read(
            "SELECT alias_raw FROM prog_boom_aliases WHERE program_uuid = ? ORDER BY alias_norm",
            (program_uuid,),
        )
    ]


def _resolve_boom_program_inner(reader: Any, handle: str) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    """Resolve one Boom program strictly from prog_boom_aliases and prog_boom_programs."""
    text = str(handle or "").strip()
    if not text:
        raise ValueError("program handle is required")
    norm = text.lower()
    rows = reader.read(
        "SELECT p.* FROM prog_boom_aliases a JOIN prog_boom_programs p ON p.program_uuid = a.program_uuid "
        "WHERE a.alias_norm = ?",
        (norm,),
    )
    if rows:
        found = rows[0]
        return (
            {
                "program_uuid": found["program_uuid"],
                "program": found["program"],
                "aliases": _boom_aliases(reader, found["program_uuid"]),
                "source": "aliases",
            },
            None,
        )
    rows = reader.read(
        "SELECT * FROM prog_boom_programs WHERE program_uuid = ? OR lower(program) = ?",
        (norm, norm),
    )
    if not rows and _HEX_PREFIX_RE.fullmatch(norm):
        rows = reader.read(
            "SELECT * FROM prog_boom_programs WHERE program_uuid LIKE ?",
            (norm + "%",),
        )
    if len(rows) > 1:
        return None, ("invalid_argument", f"ambiguous program prefix {handle!r}")
    if rows:
        found = rows[0]
        return (
            {
                "program_uuid": found["program_uuid"],
                "program": found["program"],
                "aliases": _boom_aliases(reader, found["program_uuid"]),
                "source": "programs",
            },
            None,
        )
    return None, ("not_found", f"no boom program matches {handle!r}")


def _boom_read_account_meta(reader: Any, program: str | None, key: str) -> dict[str, Any]:
    """Use the exact metadata owner in this Room snapshot, before content verification."""
    return Boom.read_account_meta(reader, program, key)


def _project_boom_run(
    row: Mapping[str, Any],
    *,
    waiters: Sequence[Mapping[str, Any]] = (),
    operation_id: str | None = None,
    retry_eligibility: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project one prog_boom_runs row with three-value owner_process/waiter_process_counts (no no_chinese)."""
    detail = json.loads(row["detail_json"] or "{}")
    if not isinstance(detail, dict):
        detail = {}
    coverage_detail = json.loads(row["coverage_detail_json"]) if row["coverage_detail_json"] else None
    owner_process = (
        read_process(row["owner_pid"], row["owner_start"], row["owner_boot_id"])
        if row["owner_pid"] is not None
        else "not known"
    )
    waiter_process_counts = {"alive": 0, "gone": 0, "not known": 0}
    for waiter in waiters:
        waiter_state = read_process(waiter["pid"], waiter["start_token"], waiter["boot_id"])
        waiter_process_counts[waiter_state] += 1
    if retry_eligibility is None:
        retry_eligibility = _boom_retry_eligibility(row["retry_eligible_at"], time.time())
    return {
        "run_id": row["run_id"],
        "runId": row["run_id"],
        "program_uuid": row["program_uuid"],
        "program": row["program"],
        "account_key": row["account_key"],
        "is_standing": bool(row["is_standing"]),
        "record_id": row["record_id"],
        "request_sha256": row["request_sha256"],
        "mode": row["mode"],
        "kind": row["kind"],
        "route": row["route"],
        "state": row["state"],
        "no_generation": bool(row["no_generation"]),
        "publish_retries": row["publish_retries"],
        "config_model": row["config_model"],
        "config_effort": row["config_effort"],
        "config_policy": row["config_policy"],
        "refresh": bool(row["refresh"]),
        "owner_pid": row["owner_pid"],
        "owner_start": row["owner_start"],
        "owner_boot_id": row["owner_boot_id"],
        "owner_process": owner_process,
        "waiter_process_counts": waiter_process_counts,
        "writer_kind": row["writer_kind"],
        "writer_model": row["writer_model"],
        "writer_effort": row["writer_effort"],
        "writer_seconds": row["writer_seconds"],
        "actual_tokens": row["actual_tokens"],
        "writer_state": row["writer_state"],
        "writer_completed_at": row["writer_completed_at"],
        "generation_path": row["generation_path"],
        "generation_sha256": row["generation_sha256"],
        "publication_state": row["publication_state"],
        "published_at": row["published_at"],
        "failed_stage": row["failed_stage"],
        "error_code": row["error_code"],
        "error_detail": row["error_detail"],
        "coverage_status": row["coverage_status"],
        "is_partial": bool(row["is_partial"]),
        "coverage_detail": coverage_detail,
        "quota_refused": bool(row["quota_refused"]),
        "retry_eligible_at": row["retry_eligible_at"],
        "caller_session": row["caller_session"],
        "caller_runtime": row["caller_runtime"],
        "started_at": row["started_at"],
        "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
        "version": row["version"],
        "detail": detail,
        "operation_id": operation_id,
        "retry_eligibility": retry_eligibility,
        "keepUnder": detail.get("keepUnder", detail.get("keep_under", [])),
        "joined": detail.get("joined", []),
        "humanJoined": bool(detail.get("humanJoined", detail.get("human_joined", False))),
    }


def _project_prog_card(row: sqlite3.Row) -> dict[str, Any]:
    """Project one prog_cards row without prog_cards.kind (kind delegates to Room.program_kind)."""
    card = dict(row)
    card.pop("kind", None)
    card["seal_request"] = (
        {"why": card["seal_request_why"], "at": float(card["seal_request_at"]), "by": card["seal_request_by"]}
        if card.get("seal_request_why") is not None
        else None
    )
    return card


def _project_report(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    keys = row.keys()
    item["report_kind"] = (
        row["report_kind"] if ("report_kind" in keys and row["report_kind"] is not None) else "not_recorded"
    )
    return item


# @beacon[
#   id=engine-room@Room,
#   slice_labels=opc-room-api,opc-data-map,opc-engine,
#   kind=ast,
#   comment=Strictly read-only authority for current session live state, activity, cause and purge facts alongside the kept subsystem reads. Check reader floors, preserve off-transaction native context and bounded indexes, and never write or synthesize absent facts.,
# ]
class Room:
    """One strictly read-only query path over engine.sqlite3 (I-4)."""

    def __init__(self, store: Store, *, clock=time.time):
        self.store = store
        self.clock = clock

    @classmethod
    def open(cls, path=None) -> Room:
        """Open the existing store strictly through Store.reader with zero writes or migrations."""
        return cls(Store.reader(path))

    @classmethod
    def over(cls, store: Store, *, clock=time.time) -> Room:
        """Wrap an existing Store without writing."""
        return cls(store, clock=clock)

    def _answer(
        self,
        *,
        data: Any = None,
        items: list[Any] | None = None,
        more: bool = False,
        cursor: str | None = None,
        error: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        as_of = float(self.clock())
        code, message = error if error else (None, None)
        if code is not None:
            if code not in ROOM_ERROR_CODES and code not in _INTERNAL_ERROR_CODES:
                raise ValueError(f"unregistered Room error code: {code!r}")
            return {
                "ok": False,
                "code": code,
                "message": message,
                "as_of": as_of,
                "data": data,
                "items": items,
                "has_more": False,
                "next_cursor": None,
                "error": {"code": code, "message": message},
            }
        if items is not None:
            return {
                "ok": True,
                "as_of": as_of,
                "items": items,
                "has_more": bool(more),
                "next_cursor": cursor,
                "data": data if data is not None else {"count": len(items), "items": items},
                "error": None,
            }
        return {
            "ok": True,
            "as_of": as_of,
            "data": data,
            "error": None,
        }

    def _sql_read(self, sql: str, args: Sequence[Any] = (), *, tx: Any = None) -> list[sqlite3.Row]:
        if tx is not None:
            if hasattr(tx, "execute"):
                return list(tx.execute(sql, args).fetchall())
            return list(tx.read(sql, args))
        return list(self.store.read(sql, args))

    def _owes_work(self, reader: Any, session_id: str) -> bool:
        from .state.sessions import owes_work

        return bool(owes_work(reader, session_id))

    @staticmethod
    def _id_cursor(kind: str, cursor: str | None) -> int | None:
        value = _uncursor(kind, cursor)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError("invalid cursor for this question")
        return value

    @staticmethod
    def _text_cursor(kind: str, cursor: str | None) -> str | None:
        value = _uncursor(kind, cursor)
        if value is not None and not isinstance(value, str):
            raise ValueError("invalid cursor for this question")
        return value

    @staticmethod
    def _is_finite_real(value: Any) -> bool:
        return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))

    @staticmethod
    def _real_text_cursor(kind: str, cursor: str | None) -> tuple[float, str] | None:
        raw = _uncursor(kind, cursor)
        if raw is None:
            return None
        if not (isinstance(raw, list) and len(raw) == 2 and Room._is_finite_real(raw[0]) and isinstance(raw[1], str)):
            raise ValueError("invalid cursor for this question")
        return (float(raw[0]), raw[1])

    # ------------------------------------------------------------------ core session sub-queries

    def _session_passing(self, session_id: str, *, reader: Any) -> dict[str, Any] | None:
        rows = self._sql_read(
            "SELECT * FROM messages INDEXED BY idx_messages_passing_passed_to "
            "WHERE passed_to = ? AND state = 'passing'",
            (session_id,),
            tx=reader,
        )
        return _project_message(rows[0]) if rows else None

    def _session_waiting_rings(
        self,
        session_id: str,
        seat: str | None,
        holds_seat: bool,
        *,
        reader: Any,
    ) -> list[dict[str, Any]]:
        by_id: dict[int, dict[str, Any]] = {}
        for row in self._sql_read(
            'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' AND kind = \'ring\' ORDER BY id ASC',
            (session_id,),
            tx=reader,
        ):
            by_id[int(row["id"])] = _project_message(row)
        if holds_seat and seat:
            for row in self._sql_read(
                'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' AND kind = \'ring\' ORDER BY id ASC',
                (seat,),
                tx=reader,
            ):
                by_id[int(row["id"])] = _project_message(row)
        return [by_id[mid] for mid in sorted(by_id)]

    def _session_oldest_refused(
        self,
        session_id: str,
        seat: str | None,
        holds_seat: bool,
        *,
        reader: Any,
    ) -> dict[str, Any] | None:
        candidates: list[sqlite3.Row] = []
        rows = self._sql_read(
            'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' '
            "AND kind != 'away' AND (refused_at IS NOT NULL OR refused_why IS NOT NULL) ORDER BY id ASC LIMIT 1",
            (session_id,),
            tx=reader,
        )
        if rows:
            candidates.append(rows[0])
        if holds_seat and seat:
            seat_rows = self._sql_read(
                'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' '
                "AND kind != 'away' AND (refused_at IS NOT NULL OR refused_why IS NOT NULL) ORDER BY id ASC LIMIT 1",
                (seat,),
                tx=reader,
            )
            if seat_rows:
                candidates.append(seat_rows[0])
        if not candidates:
            return None
        oldest = min(candidates, key=lambda r: int(r["id"]))
        return _project_message(oldest)

    # @beacon[
    #   id=engine-room@Room._neon_turn,
    #   slice_labels=opc-room-api,opc-neon-host,
    #   kind=ast,
    #   comment=Sole Neon turn-and-outcome projection (shared by Room.recipient_disposition on both live=True and live=False): derives prompt open / no prompt open / not known from current-generation messages, suppresses last_turn_outcome while turn == 'prompt open' (or when stopped with an open passed input), returns not_known (source='neon_live') when alive with uncertain passing/not-known input, and preserves post-crash ended-turn inspection; per-input Neon turn reads live in Room.neon_input_turn.,
    # ]
    def _neon_turn(
        self,
        row: sqlite3.Row,
        proc_state: str,
        *,
        reader: Any,
        include_outcome_when_not_alive: bool = False,
    ) -> tuple[str, dict[str, Any] | None]:
        if row["generation"] is None:
            return "not known", None
        if proc_state != "alive" and not include_outcome_when_not_alive:
            return "not known", None
        rows = self._sql_read(
            "SELECT id, state, marked_at, replied_at, reply_error FROM messages "
            "WHERE passed_to = ? AND state IN ('passing', 'passed', 'not known') AND generation = ?",
            (row["id"], row["generation"]),
            tx=reader,
        )
        has_open_passed = any(
            item["state"] == "passed" and item["replied_at"] is None
            for item in rows
        )
        if proc_state != "alive":
            turn = "not known"
            if has_open_passed:
                return turn, None
        else:
            has_uncertain_input = any(
                item["state"] == "not known"
                or (item["state"] == "passing" and item["marked_at"] is not None)
                for item in rows
            )
            if has_uncertain_input:
                return (
                    "not known",
                    {
                        "state": "not_known",
                        "source": "neon_live",
                        "outcome": None,
                        "id": None,
                        "at": None,
                        "error": None,
                        "reason": "current-generation Neon input is passing or not known (turn is not known)",
                    },
                )
            if has_open_passed:
                return "prompt open", None
            turn = "no prompt open"

        replied_rows = [
            item
            for item in rows
            if item["replied_at"] is not None
            and not isinstance(item["replied_at"], bool)
            and isinstance(item["replied_at"], (int, float))
            and math.isfinite(float(item["replied_at"]))
        ]
        if not replied_rows:
            return turn, None
        newest = max(replied_rows, key=lambda item: (float(item["replied_at"]), int(item["id"])))
        reply_error = newest["reply_error"]
        mid = f"M-{int(newest['id'])}"
        at = float(newest["replied_at"])
        if reply_error is not None:
            outcome_obj: dict[str, Any] = {
                "state": "observed",
                "source": "neon_reply",
                "outcome": "failed",
                "id": mid,
                "at": at,
                "error": _format_neon_reply_error(reply_error),
                "reason": None,
            }
        else:
            outcome_obj = {
                "state": "observed",
                "source": "neon_reply",
                "outcome": "succeeded",
                "id": mid,
                "at": at,
                "error": None,
                "reason": None,
            }
        return turn, outcome_obj

    def _project_session_view(
        self,
        row: sqlite3.Row,
        *,
        reader: Any,
        live_enabled: bool,
        include_opencode_messages: bool,
        opencode_active_loaded: bool = False,
        opencode_active: set[str] | None = None,
        opencode_live_loaded: bool = False,
        opencode_live_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Project 55 non-secret session columns including stop_note, plus existing live and message overlays."""
        data = _project_session_core(row)
        sid = row["id"]
        purge = self._sql_read("SELECT state FROM purges WHERE target = ?", (sid,), tx=reader)
        data["purge_state"] = purge[0]["state"] if purge else None
        engine = row["engine"]
        holds_seat = bool(row["holds_seat"])
        seat = row["seat"]
        proc_state = _session_process(row)
        passing = self._session_passing(sid, reader=reader)
        waiting_rings = self._session_waiting_rings(sid, seat, holds_seat, reader=reader)
        oldest_refused = self._session_oldest_refused(sid, seat, holds_seat, reader=reader)

        turn: str | None = None
        idle_since: float | None = None
        tokens: dict[str, Any] | None = None
        live_context: dict[str, Any] | None = None
        last_turn_outcome: dict[str, Any] | None = None
        if live_enabled:
            if engine == "claude":
                turn = _read_claude_turn(row, proc_state)
            elif engine == "opencode":
                active_ids = opencode_active if opencode_active_loaded else _read_opencode_active()
                if active_ids is None:
                    turn = "not known"
                elif sid in active_ids:
                    turn = "running"
                else:
                    turn = "idle"
                if include_opencode_messages:
                    oc_live = (
                        opencode_live_state
                        if opencode_live_loaded
                        else _read_opencode_live_state(sid, exclude_message_id=None, include_idle=(turn == "idle"))
                    )
                    idle_since, tokens, live_context, last_turn_outcome = _project_opencode_turn_live(turn, oc_live)
            elif engine == "antigravity":
                turn, last_turn_outcome = self._neon_turn(
                    row,
                    proc_state,
                    reader=reader,
                    include_outcome_when_not_alive=include_opencode_messages,
                )

        shows = _session_shows(
            engine, proc_state, turn, waiting_rings,
            stop_kind=row["stop_kind"],
            ended_by_act=state_sessions.ended_by_act(row),
        )
        overlays = _session_overlays(row, passing, oldest_refused)
        data.update({
            "process": proc_state,
            "passing": passing,
            "waiting_rings": waiting_rings,
            "oldest_refused": oldest_refused,
            "turn": turn,
            "idle_since": idle_since,
            "tokens": tokens,
            "live_context": live_context,
            "last_turn_outcome": last_turn_outcome,
            "shows": shows,
            **overlays,
        })
        return data

    def _project_program_row(
        self,
        row: sqlite3.Row,
        lead_row: sqlite3.Row | None,
        *,
        reader: Any,
        live_enabled: bool,
        now: float,
        opencode_active_loaded: bool = False,
        opencode_active: set[str] | None = None,
    ) -> dict[str, Any]:
        lead_id = lead_row["id"] if lead_row is not None else None
        lead_state = (
            self._project_session_view(
                lead_row,
                reader=reader,
                live_enabled=live_enabled,
                include_opencode_messages=False,
                opencode_active_loaded=opencode_active_loaded,
                opencode_active=opencode_active,
            )
            if lead_row is not None
            else None
        )
        shows = _program_shows(row, lead_id, lead_state, now)
        return {
            "id": row["id"],
            "kind": row["kind"],
            "title": row["title"],
            "started_at": row["started_at"],
            "started_by": row["started_by"],
            "excluded_families": _decode_excluded_families(row["excluded_families"]),
            "paused_until": row["paused_until"],
            "stance": row["stance"],
            "stance_note": row["stance_note"],
            "stance_until": row["stance_until"],
            "stance_at": row["stance_at"],
            "stance_by": row["stance_by"],
            "lifecycle": row["lifecycle"],
            "sealed_at": row["sealed_at"],
            "sealed_by": row["sealed_by"],
            "pause_why": row["pause_why"],
            "pause_ref": row["pause_ref"],
            "notes_ap": row["notes_ap"],
            "skyview": row["skyview"],
            "brief": row["brief"],
            "project_map": row["project_map"],
            "export_opt_out": row["export_opt_out"],
            "folder_name": row["folder_name"] if "folder_name" in row.keys() else None,
            "lead": lead_id,
            "lead_state": lead_state,
            "lifecycle_not_recorded": row["lifecycle"] is None,
            "shows": shows,
        }

    # ------------------------------------------------------------------ 20 core Room methods (I-4)

    # @beacon[
    #   id=engine-room@Room.program,
    #   slice_labels=opc-room-api,opc-data-map,opc-program-core,
    #   kind=ast,
    #   comment=Read one program by PK programs(id) with its held program:<id> lead via idx_sessions_seat_held, projecting all 23 columns (21 core + F4 export_opt_out + Option C-lite folder_name, excluded_families JSON-decoded), lead, lead_state, lifecycle_not_recorded, and first-match shows; refuses not_found when absent and skips live reads when tx is supplied or live is False.,
    # ]
    @_query
    def program(self, handle: str, *, tx: Any = None, live: bool = True) -> dict[str, Any]:
        """One program row (23 columns incl. export_opt_out and folder_name), its held lead, and §2.3 first-match shows."""
        pid = _ap_handle(handle)
        now = float(self.clock())
        live_enabled = bool(live and tx is None)

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read("SELECT * FROM programs WHERE id = ?", (pid,), tx=reader)
            if not rows:
                return self._answer(error=("not_found", f"program not found: {pid}"))
            lead_rows = self._sql_read(
                "SELECT * FROM sessions INDEXED BY idx_sessions_seat_held WHERE holds_seat = 1 AND seat = ?",
                (f"program:{pid}",),
                tx=reader,
            )
            lead_row = lead_rows[0] if lead_rows else None
            data = self._project_program_row(
                rows[0], lead_row, reader=reader, live_enabled=live_enabled, now=now
            )
            return self._answer(data=data)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.program_kind,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read programs.kind by PK programs(id): returns quick or full, or typed refusals no_program (absent row) and not_recorded (null kind, naming oc.sh room program-meta set); single authority for every Room answer carrying a program kind.,
    # ]
    @_query
    def program_kind(self, handle: str, *, tx: Any = None) -> dict[str, Any]:
        """The one typed read of programs.kind: quick/full, or no_program / not_recorded."""
        pid = _ap_handle(handle)
        rows = self._sql_read("SELECT kind FROM programs WHERE id = ?", (pid,), tx=tx)
        if not rows:
            return self._answer(
                error=("no_program", f"{pid} has no program row: a row is written only at a birth")
            )
        kind = rows[0]["kind"]
        if kind is None:
            return self._answer(
                error=(
                    "not_recorded",
                    f"the kind of {pid} is not recorded; declare it with oc.sh room program-meta set {pid} --kind quick|full",
                )
            )
        return self._answer(data={"program": pid, "kind": kind})

    # @beacon[
    #   id=engine-room@Room.program_starters,
    #   slice_labels=opc-room-api,opc-data-map,opc-boom,
    #   kind=ast,
    #   comment=Read the complete distinct non-null programs.started_by column for recorded forklift membership without hydrating unrelated programs or session holders. This is a narrow global fact, not a window-limited starter inventory.,
    # ]
    @_query
    def program_starters(self, *, tx: Any = None) -> dict[str, Any]:
        """Complete distinct recorded starter identities, with no unrelated program or session body projection."""
        rows = self._sql_read(
            "SELECT DISTINCT started_by FROM programs WHERE started_by IS NOT NULL ORDER BY started_by", tx=tx,
        )
        return self._answer(items=[dict(row) for row in rows])

    # @beacon[
    #   id=engine-room@Room.programs,
    #   slice_labels=opc-room-api,opc-data-map,opc-program-core,
    #   kind=ast,
    #   comment=Page programs with stored lifecycle, kind, missing-title, activity and mark selection before projection. Raw title/id text matching keeps exact Unicode casefold semantics at Room; preserve keysets, complete defaults, derived running classification and one batched OpenCode active observation.,
    # ]
    @_query
    def programs(
        self,
        *,
        lifecycle: str | None = None,
        running: bool = False,
        kind: str | None = None,
        include_sealed: bool = False,
        activity_since: float | None = None,
        mark: str | None = None,
        with_activity: bool = False,
        text: str | None = None,
        title_missing: bool = False,
        limit: int = 100,
        cursor: str | None = None,
        tx: Any = None,
        live: bool = True,
    ) -> dict[str, Any]:
        """Select stored program facts and exact casefold text before projection, with unchanged keyset paging."""
        limit = _limit(limit)
        if with_activity and limit > 500:
            raise ValueError("with_activity pages must contain at most 500 programs")
        if activity_since is not None:
            activity_since = _finite_number(activity_since, "activity_since")
        if mark is not None and mark not in ("star", "showcase", "bookmark"):
            raise ValueError("mark must be star, showcase or bookmark")
        if lifecycle is not None and lifecycle not in _PROGRAM_LIFECYCLES:
            raise ValueError(f"lifecycle must be one of {', '.join(_PROGRAM_LIFECYCLES)}")
        if kind is not None and kind not in _PROGRAM_KINDS:
            raise ValueError(f"kind must be one of {', '.join(_PROGRAM_KINDS)}")
        if text is not None and not isinstance(text, str):
            raise ValueError("text must be a string or None")
        after_id = self._text_cursor("programs", cursor)
        now = float(self.clock())
        live_enabled = bool(live and tx is None)
        selection: list[str] = []
        selection_args: list[Any] = []
        needle = text.strip().casefold() if text is not None else None
        if title_missing:
            selection.append("title IS NULL")
        if activity_since is not None:
            selection.append(
                "id IN ("
                "SELECT program FROM sessions INDEXED BY idx_sessions_open_engine_role "
                "WHERE live_state = 'running' AND engine >= '' AND program IS NOT NULL "
                "UNION "
                "SELECT program FROM sessions INDEXED BY idx_sessions_stopped_activity "
                "WHERE live_state = 'stopped' AND last_activity_at >= ? AND program IS NOT NULL)"
            )
            selection_args.append(activity_since)
        if mark is not None:
            selection.append(
                "id IN (SELECT substr(subject, 9) FROM mark_marks INDEXED BY mark_marks_kind_active "
                "WHERE kind = ? AND cleared_at IS NULL AND subject >= 'program:' AND subject < 'program;')"
            )
            selection_args.append(mark)
        selection_sql = "".join(f" AND {clause}" for clause in selection)

        def run(reader: Any) -> dict[str, Any]:
            lead_rows = self._sql_read(
                "SELECT * FROM sessions INDEXED BY idx_sessions_seat_held "
                "WHERE holds_seat = 1 AND seat >= 'program:' AND seat < 'program;' ORDER BY seat ASC",
                (),
                tx=reader,
            )
            leads_by_program: dict[str, sqlite3.Row] = {}
            any_oc_lead = False
            for lrow in lead_rows:
                seat_val = lrow["seat"] or ""
                if seat_val.startswith("program:"):
                    leads_by_program[seat_val[len("program:"):]] = lrow
                    if lrow["engine"] == "opencode":
                        any_oc_lead = True

            oc_active: set[str] | None = None
            oc_loaded = False
            if live_enabled and any_oc_lead:
                oc_active = _read_opencode_active()
                oc_loaded = True

            matched: list[dict[str, Any]] = []
            batch_size = max(limit + 1, 64)
            scan_after = after_id
            while len(matched) <= limit:
                if scan_after is None:
                    batch = self._sql_read(
                        f"SELECT * FROM programs WHERE id >= ''{selection_sql} ORDER BY id ASC LIMIT ?",
                        (*selection_args, batch_size),
                        tx=reader,
                    )
                else:
                    batch = self._sql_read(
                        f"SELECT * FROM programs WHERE id > ?{selection_sql} ORDER BY id ASC LIMIT ?",
                        (scan_after, *selection_args, batch_size),
                        tx=reader,
                    )
                if not batch:
                    break
                for prow in batch:
                    scan_after = prow["id"]
                    if lifecycle is not None and prow["lifecycle"] != lifecycle:
                        continue
                    if lifecycle is None and not include_sealed and prow["lifecycle"] == "sealed":
                        continue
                    if kind is not None and prow["kind"] != kind:
                        continue
                    if needle is not None and not (
                        needle in str(prow["title"] or "").casefold()
                        or needle in str(prow["id"] or "").casefold()
                    ):
                        continue
                    if running:
                        if prow["lifecycle"] != "open" or _is_paused(prow["paused_until"], now):
                            continue
                    projected = self._project_program_row(
                        prow,
                        leads_by_program.get(prow["id"]),
                        reader=reader,
                        live_enabled=live_enabled,
                        now=now,
                        opencode_active_loaded=oc_loaded,
                        opencode_active=oc_active,
                    )
                    if running and projected["shows"] != "running":
                        continue
                    matched.append(projected)
                    if len(matched) > limit:
                        break
                if len(batch) < batch_size:
                    break

            more = len(matched) > limit
            items = matched[:limit]
            if with_activity and items:
                # One program-index range batch, not one query or stopped-session projection per program.
                ids = [item["id"] for item in items]
                activity_rows = self._sql_read(
                    "SELECT program, MAX(last_activity_at) AS last_activity_at, "
                    "MAX(live_state = 'running') AS has_running_sessions "
                    "FROM sessions INDEXED BY idx_sessions_program "
                    f"WHERE program IN ({','.join('?' for _ in ids)}) GROUP BY program",
                    ids,
                    tx=reader,
                )
                activity = {row["program"]: row for row in activity_rows}
                for item in items:
                    facts = activity.get(item["id"])
                    item["last_activity_at"] = facts["last_activity_at"] if facts is not None else None
                    item["has_running_sessions"] = bool(facts["has_running_sessions"]) if facts is not None else False
            next_cursor = _cursor("programs", items[-1]["id"]) if (more and items) else None
            return self._answer(items=items, more=more, cursor=next_cursor)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.opencode_live_context,
    #   slice_labels=opc-room-api,opc-opencode-sessions,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Reads one bounded OpenCode context measurement from completed assistant tokens and the executed model, resolving limits only in the exact native session's observed current Location; preserves before exclusion, partial not_known facts and zero stored copy.,
    # ]
    @_query
    def opencode_live_context(
        self,
        session_id: str,
        *,
        before: str | None = None,
    ) -> dict[str, Any]:
        """Read bounded completed context, excluding `before`, with the executed model's limits from the exact session's observed current Location.

        Retains known partial facts on unavailable limits; stores no copy and makes no
        historical Location attribution across a manual move.
        """
        sid = _non_empty_str(session_id, "session_id")
        exclude_id: str | None = None
        if before is not None:
            exclude_id = _non_empty_str(before, "before")
        state = _read_opencode_live_state(sid, exclude_message_id=exclude_id, include_idle=False)
        return self._answer(data=state["live_context"])

    # @beacon[
    #   id=engine-room@Room.opencode_input_turn,
    #   slice_labels=opc-room-api,opc-opencode-sessions,opc-away,
    #   kind=ast,
    #   comment=Read-only single-input OpenCode turn state by message_id: reads messages/sessions PKs in one snapshot, refuses non-OpenCode engines, returns not_known for non-passed or missing native_id without HTTP, else delegates off-snapshot to _read_opencode_input_turn.,
    # ]
    @_query
    def opencode_input_turn(self, message_id: int | str) -> dict[str, Any]:
        """Read one input's native turn after closing its bounded managed-state snapshot."""
        mid = _parse_message_id(message_id)
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM messages WHERE id = ?", (mid,))
            if not rows:
                return self._answer(error=("not_found", f"message M-{mid} not found"))
            row = rows[0]
            sess_row = None
            if row["passed_to"]:
                sessions = snap.read("SELECT id, engine FROM sessions WHERE id = ?", (row["passed_to"],))
                sess_row = sessions[0] if sessions else None
        if sess_row is not None and sess_row["engine"] != "opencode":
            return self._answer(error=(
                "invalid_argument", f"message M-{mid} targets engine {sess_row['engine']!r}, not 'opencode'",
            ))
        data = {
            "message_id": mid, "session_id": row["passed_to"], "native_id": row["native_id"],
            "message_state": row["state"], "state": "not_known", "source": "message_state",
            "outcome": None, "idle_id": None, "idle_at": None, "error": None, "reason": None,
        }
        if row["state"] != "passed":
            data["reason"] = f"message state is {row['state']!r}, not 'passed'"
        elif not row["passed_to"]:
            data["reason"] = "message has no passed_to session"
        elif sess_row is None:
            data["reason"] = f"passed_to session {row['passed_to']!r} has no session row"
        elif not row["native_id"]:
            data["reason"] = "message has no native_id"
        else:
            data.update(_read_opencode_input_turn(row["passed_to"], row["native_id"]))
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.neon_input_turn,
    #   slice_labels=opc-room-api,opc-neon-host,opc-away,
    #   kind=ast,
    #   comment=Read-only single-input Neon turn state by message_id: reads messages/sessions PKs in one snapshot, refuses non-Neon engines, projects turn_ended from recorded replied_at/reply_error or monotonic drained_generation >= message.generation (including act-stopped mid-turn exits), else checks off-snapshot I-9 read_process for turn_open or fail-closed not_known.,
    # ]
    @_query
    def neon_input_turn(self, message_id: int | str) -> dict[str, Any]:
        """Read one Neon input's reply or drain fact, checking undrained liveness off-snapshot."""
        mid = _parse_message_id(message_id)
        sess_row = None
        with self.store.read_snapshot() as snap:
            rows = snap.read(
                "SELECT id, state, passed_to, native_id, generation, replied_at, reply_error "
                "FROM messages WHERE id = ?",
                (mid,),
            )
            if not rows:
                return self._answer(error=("not_found", f"message M-{mid} not found"))
            row = rows[0]
            if row["passed_to"]:
                sess_rows = snap.read(
                    "SELECT id, engine, generation, drained_generation, pid, pid_start, boot_id "
                    "FROM sessions WHERE id = ?",
                    (row["passed_to"],),
                )
                if sess_rows:
                    sess_row = sess_rows[0]

        if sess_row is not None and sess_row["engine"] != "antigravity":
            return self._answer(error=(
                "invalid_argument",
                f"message M-{mid} targets engine {sess_row['engine']!r}, not 'antigravity'",
            ))

        data = {
            "message_id": mid,
            "session_id": row["passed_to"],
            "native_id": row["native_id"],
            "generation": row["generation"],
            "message_state": row["state"],
            "state": "not_known",
            "source": "message_state",
            "outcome": None,
            "replied_at": None,
            "error": None,
            "reason": None,
        }
        if row["state"] != "passed":
            data["reason"] = f"message state is {row['state']!r}, not 'passed'"
        elif not row["passed_to"]:
            data["reason"] = "message has no passed_to session"
        elif sess_row is None:
            data["reason"] = f"passed_to session {row['passed_to']!r} has no session row"
        elif isinstance(row["generation"], bool) or not isinstance(row["generation"], int):
            data["reason"] = "message has no generation"
        elif not isinstance(row["native_id"], str) or not row["native_id"]:
            data["reason"] = "message has no native_id"
        if data["reason"] is not None:
            return self._answer(data=data)

        msg_gen = int(row["generation"])
        raw_replied = row["replied_at"]
        sess_gen = sess_row["generation"]
        drained_gen = sess_row["drained_generation"]
        if raw_replied is not None:
            if (
                isinstance(raw_replied, bool)
                or not isinstance(raw_replied, (int, float))
                or not math.isfinite(float(raw_replied))
            ):
                data["reason"] = f"message M-{mid} has malformed replied_at {raw_replied!r}"
                return self._answer(data=data)
            reply_error = row["reply_error"]
            data.update(
                state="turn_ended",
                source="neon_reply",
                outcome="failed" if reply_error is not None else "succeeded",
                replied_at=float(raw_replied),
                error=_format_neon_reply_error(reply_error) if reply_error is not None else None,
            )
        elif not isinstance(drained_gen, bool) and isinstance(drained_gen, int) and drained_gen >= msg_gen:
            data.update(state="turn_ended", source="generation_drained", outcome="ended_without_reply")
        else:
            _undrained_live_input_turn(data, sess_row, msg_gen, source="neon_live")
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.claude_input_turn,
    #   slice_labels=opc-room-api,opc-claude-host-sessions,opc-away,
    #   kind=ast,
    #   comment=Read-only single-input Claude turn state by message_id: reads messages/sessions PKs plus transcript_path in one snapshot, refuses non-Claude engines, then off-snapshot checks drained_generation >= message.generation, claude_records.read_conversation(transcript_path) for the first main-chain assistant terminal stop_reason after native_id, or the shared undrained I-9 live branch (preserving transcript absence/read errors in reason).,
    # ]
    @_query
    def claude_input_turn(self, message_id: int | str) -> dict[str, Any]:
        """Read one Claude input's drain or transcript turn-end fact, checking undrained liveness off-snapshot."""
        import claude_records

        mid = _parse_message_id(message_id)
        sess_row = None
        with self.store.read_snapshot() as snap:
            rows = snap.read(
                "SELECT id, state, passed_to, native_id, generation FROM messages WHERE id = ?",
                (mid,),
            )
            if not rows:
                return self._answer(error=("not_found", f"message M-{mid} not found"))
            row = rows[0]
            if row["passed_to"]:
                sess_rows = snap.read(
                    "SELECT id, engine, generation, drained_generation, pid, pid_start, boot_id, transcript_path "
                    "FROM sessions WHERE id = ?",
                    (row["passed_to"],),
                )
                if sess_rows:
                    sess_row = sess_rows[0]

        if sess_row is not None and sess_row["engine"] != "claude":
            return self._answer(error=(
                "invalid_argument",
                f"message M-{mid} targets engine {sess_row['engine']!r}, not 'claude'",
            ))

        data = {
            "message_id": mid,
            "session_id": row["passed_to"],
            "native_id": row["native_id"],
            "generation": row["generation"],
            "message_state": row["state"],
            "state": "not_known",
            "source": "message_state",
            "outcome": None,
            "replied_at": None,
            "error": None,
            "reason": None,
        }
        if row["state"] != "passed":
            data["reason"] = f"message state is {row['state']!r}, not 'passed'"
        elif not row["passed_to"]:
            data["reason"] = "message has no passed_to session"
        elif sess_row is None:
            data["reason"] = f"passed_to session {row['passed_to']!r} has no session row"
        elif isinstance(row["generation"], bool) or not isinstance(row["generation"], int):
            data["reason"] = "message has no generation"
        elif not isinstance(row["native_id"], str) or not row["native_id"]:
            data["reason"] = "message has no native_id"
        if data["reason"] is not None:
            return self._answer(data=data)

        msg_gen = int(row["generation"])
        drained_gen = sess_row["drained_generation"]
        if not isinstance(drained_gen, bool) and isinstance(drained_gen, int) and drained_gen >= msg_gen:
            data.update(state="turn_ended", source="generation_drained", outcome="ended_without_reply")
            return self._answer(data=data)

        transcript_path = sess_row["transcript_path"]
        transcript_note: str | None = None
        if not isinstance(transcript_path, str) or not transcript_path.strip():
            transcript_note = "session has no recorded transcript_path"
        else:
            try:
                conv = claude_records.read_conversation(transcript_path)
            except (claude_records.ClaudeRecordError, OSError) as exc:
                transcript_note = str(exc) or type(exc).__name__
            else:
                items = conv.get("items") or ()
                target_idx: int | None = None
                for idx, item in enumerate(items):
                    if isinstance(item, Mapping) and item.get("id") == row["native_id"]:
                        target_idx = idx
                        break
                if target_idx is None:
                    transcript_note = f"native_id {row['native_id']!r} not found in transcript"
                else:
                    for later in items[target_idx + 1:]:
                        if (
                            isinstance(later, Mapping)
                            and later.get("kind") == "assistant"
                            and not later.get("is_sidechain")
                        ):
                            stop_reason = later.get("stop_reason")
                            if (
                                isinstance(stop_reason, str)
                                and stop_reason
                                and stop_reason not in ("tool_use", "pause_turn")
                            ):
                                data.update(
                                    state="turn_ended",
                                    source="claude_transcript",
                                    outcome=stop_reason,
                                    replied_at=_timestamp_epoch(later.get("timestamp")),
                                )
                                return self._answer(data=data)

        _undrained_live_input_turn(data, sess_row, msg_gen, source="claude_live", note=transcript_note)
        return self._answer(data=data)

    @staticmethod
    def _stop_receipt_data(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for name in ("target_witness", "requester", "boundary", "completion", "actuation", "result"):
            raw = data.pop(f"{name}_json")
            data[name] = json.loads(raw) if raw is not None else ([] if name == "actuation" else None)
        return data

    # @beacon[
    #   id=engine-room@Room.stop_receipt,
    #   slice_labels=opc-room-api,opc-session-lifecycle,opc-data-map,
    #   kind=ast,
    #   comment=Read one Core stop receipt by its exact stop ID, decoding immutable admission and separate boundary, native completion, attempts and result evidence. Never reinterpret a receipt as covering outcome or process exit.,
    # ]
    @_query
    def stop_receipt(self, stop_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Read retained stop provenance and observed effects through the single Room path."""
        key = _non_empty_str(stop_id, "stop_id")
        rows = self._sql_read("SELECT * FROM session_stop_receipts WHERE stop_id = ?", (key,), tx=tx)
        if not rows:
            return self._answer(error=("not_found", f"stop receipt not found: {key}"))
        return self._answer(data=self._stop_receipt_data(rows[0]))

    # @beacon[
    #   id=engine-room@Room.stop_receipts,
    #   slice_labels=opc-room-api,opc-session-lifecycle,opc-data-map,
    #   kind=ast,
    #   comment=Keyset-page one exact target's retained Core stop history or indexed native pending cohort. Original generation witnesses survive resume and purge; pending means missing effect evidence, never successful completion.,
    # ]
    @_query
    def stop_receipts(
        self, session_id: str, *, pending: bool = False, generation: int | None = None,
        limit: int = 200, cursor: str | None = None, tx: Any = None,
    ) -> dict[str, Any]:
        """Read a target's history without scanning unrelated sessions or native spools."""
        sid = _non_empty_str(session_id, "session_id")
        size = _limit(limit)
        after = _uncursor("stop_receipts", cursor)
        clauses, args = ["session_id = ?"], [sid]
        if pending:
            clauses += [
                "engine IN ('claude', 'antigravity')",
                "finish_mode = 'after_turn'", "result_json IS NULL",
            ]
        if generation is not None:
            clauses.append("generation = ?")
            args.append(generation)
        if after is not None:
            if not isinstance(after, list) or len(after) != 2:
                raise ValueError("invalid stop receipt cursor")
            clauses.append("(recorded_at, stop_id) > (?, ?)")
            args += after
        rows = self._sql_read(
            "SELECT * FROM session_stop_receipts WHERE " + " AND ".join(clauses)
            + " ORDER BY recorded_at, stop_id LIMIT ?",
            (*args, size + 1), tx=tx,
        )
        more = len(rows) > size
        rows = rows[:size]
        next_cursor = _cursor("stop_receipts", [rows[-1]["recorded_at"], rows[-1]["stop_id"]]) if more else None
        return self._answer(
            items=[self._stop_receipt_data(row) for row in rows], more=more, cursor=next_cursor,
        )

    # @beacon[
    #   id=engine-room@Room.session,
    #   slice_labels=opc-room-api,opc-data-map,opc-seat-lifecycle,opc-opencode-sessions,
    #   kind=ast,
    #   comment=Read one session by primary key with current non-secret lifecycle and birth facts, the cause helper and one purge-state primary-key read. Preserve three-value process, owed work, message overlays, session-wide OpenCode turn via _read_opencode_active (suppressing idle_since and last_turn_outcome while turn == 'running', and projecting idle_since=None with last_turn_outcome=not_known when turn == 'not known'), Neon turn via _neon_turn, and off-transaction OpenCode context without fabricated defaults or retired fields; per-input Neon turn reads live in Room.neon_input_turn(message_id) while Room.session keeps session-level _neon_turn.,
    # ]
    @_query
    def session(self, session_id: str, *, tx: Any = None, live: bool = True) -> dict[str, Any]:
        """One session by PK with 55 non-secret columns, current last-stop note and existing live overlays."""
        sid = _non_empty_str(session_id, "session_id")
        live_enabled = bool(live and tx is None)

        if tx is not None:
            rows = self._sql_read("SELECT * FROM sessions WHERE id = ?", (sid,), tx=tx)
            if not rows:
                return self._answer(error=("not_found", f"session not found: {sid}"))
            data = self._project_session_view(
                rows[0],
                reader=tx,
                live_enabled=False,
                include_opencode_messages=False,
            )
            data["owes_work"] = self._owes_work(tx, sid)
            return self._answer(data=data)

        with self.store.read_snapshot() as snap:
            owes_reader = _SnapshotTx(snap)
            rows = self._sql_read("SELECT * FROM sessions WHERE id = ?", (sid,), tx=snap)
            if not rows:
                return self._answer(error=("not_found", f"session not found: {sid}"))
            row = rows[0]
            engine = row["engine"]
            if live_enabled and engine == "opencode":
                # Collect SQLite-only fields inside the read snapshot, then run bounded OpenCode HTTP off-snapshot.
                data = self._project_session_view(
                    row,
                    reader=snap,
                    live_enabled=False,
                    include_opencode_messages=False,
                )
            else:
                data = self._project_session_view(
                    row,
                    reader=snap,
                    live_enabled=live_enabled,
                    include_opencode_messages=live_enabled,
                )
            data["owes_work"] = self._owes_work(owes_reader, sid)

        if live_enabled and engine == "opencode":
            active_ids = _read_opencode_active()
            if active_ids is None:
                turn = "not known"
            elif sid in active_ids:
                turn = "running"
            else:
                turn = "idle"
            oc_live = _read_opencode_live_state(sid, exclude_message_id=None, include_idle=(turn == "idle"))
            idle_since, tokens, live_context, last_turn_outcome = _project_opencode_turn_live(turn, oc_live)
            shows = _session_shows(
                engine, data["process"], turn, data["waiting_rings"],
                stop_kind=data["stop_kind"],
                ended_by_act=data["ended_by_act"],
            )
            data.update({
                "turn": turn,
                "idle_since": idle_since,
                "tokens": tokens,
                "live_context": live_context,
                "last_turn_outcome": last_turn_outcome,
                "shows": shows,
            })

        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.seat,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Look up one seat holder via UNIQUE partial index idx_sessions_seat_held (holds_seat = 1): returns status held with holder metadata or status no_holder with holder None (distinguishing empty seat from error).,
    # ]
    @_query
    def seat(self, seat: str, *, tx: Any = None) -> dict[str, Any]:
        """Current holder of one seat via idx_sessions_seat_held, or status no_holder."""
        target = _non_empty_str(seat, "seat")
        rows = self._sql_read(
            "SELECT id, seat, seat_number, engine, program, generation, stop_act_generation, live_state, seat_input "
            "FROM sessions INDEXED BY idx_sessions_seat_held WHERE holds_seat = 1 AND seat = ?",
            (target,),
            tx=tx,
        )
        if not rows:
            return self._answer(data={"seat": target, "status": "no_holder", "holder": None})
        row = rows[0]
        return self._answer(
            data={
                "seat": row["seat"],
                "status": "held",
                "holder": row["id"],
                "seat_number": row["seat_number"],
                "engine": row["engine"],
                "program": row["program"],
                "live_state": row["live_state"],
                "ended_by_act": state_sessions.ended_by_act(row),
                "purge_state": self._purge_state(row["id"], tx=tx),
                "seat_input": row["seat_input"],
            }
        )

    # @beacon[
    #   id=engine-room@Room.seat_holders,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Range seek active seat holders via INDEXED BY idx_sessions_seat_held (with optional seat prefix upper-bound range) ordered by seat ASC, zero table scan over sessions.,
    # ]
    @_query
    def seat_holders(self, *, prefix: str | None = None, tx: Any = None) -> dict[str, Any]:
        """All active seat holders (or those matching a seat prefix) via idx_sessions_seat_held."""
        if prefix is not None:
            upper = _prefix_upper_bound(prefix)
            rows = self._sql_read(
                "SELECT id, seat, seat_number, engine, program, generation, stop_act_generation, live_state, seat_input "
                "FROM sessions INDEXED BY idx_sessions_seat_held "
                "WHERE holds_seat = 1 AND seat >= ? AND seat < ? ORDER BY seat ASC",
                (prefix, upper),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                "SELECT id, seat, seat_number, engine, program, generation, stop_act_generation, live_state, seat_input "
                "FROM sessions INDEXED BY idx_sessions_seat_held "
                "WHERE holds_seat = 1 AND seat >= '' ORDER BY seat ASC",
                (),
                tx=tx,
            )
        items = [
            {
                "seat": row["seat"],
                "holder": row["id"],
                "seat_number": row["seat_number"],
                "engine": row["engine"],
                "program": row["program"],
                "live_state": row["live_state"],
                "ended_by_act": state_sessions.ended_by_act(row),
                "purge_state": self._purge_state(row["id"], tx=tx),
                "seat_input": row["seat_input"],
            }
            for row in rows
        ]
        return self._answer(items=items)

    # @beacon[
    #   id=engine-room@Room.seat_by_number,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Indexed lookup of a seat by exact (seat, seat_number) over partial covering index idx_sessions_seat_seat_number, returning 55 non-secret session columns or not_found.,
    # ]
    @_query
    def seat_by_number(self, seat: str, number: int, *, tx: Any = None) -> dict[str, Any]:
        """Exact indexed lookup of a historical or live seat holder by (seat, seat_number) via idx_sessions_seat_seat_number."""
        target = _non_empty_str(seat, "seat")
        if type(number) is not int or number < 1:
            raise ValueError("number must be a positive integer")
        rows = self._sql_read(
            "SELECT * FROM sessions INDEXED BY idx_sessions_seat_seat_number "
            "WHERE seat = ? AND seat_number = ? AND seat IS NOT NULL "
            "ORDER BY started_at DESC, id DESC LIMIT 1",
            (target, number),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"no session found for seat {target!r} number {number}"))
        return self._answer(data=_project_session_core(rows[0]))

    # @beacon[
    #   id=engine-room@Room.warm_bases,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read warm_bases rows in three modes (F7 [ap:1GR8BN] rev 38d): exact PK lookup by session, active-horizon range seek by active_after using INDEXED BY idx_warm_bases_active_until ordered by (until ASC, session ASC) with zero fallback scan, or all rows ordered by session ASC (unpaged, has_more=False); refuses invalid_argument on both-args/blank session/non-finite or bool active_after and unknown_coverage when table or index is absent.,
    # ]
    @_query
    def warm_bases(
        self,
        *,
        session: str | None = None,
        active_after: float | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Read `warm_bases` by PK (`session`), active horizon (`active_after`), or all rows."""
        if session is not None and active_after is not None:
            raise ValueError("pass at most one of session or active_after")
        if session is not None:
            sid = _non_empty_str(session, "session")
            rows = self._sql_read(
                "SELECT session, max_age, until, set_by, released_at, released_by "
                "FROM warm_bases WHERE session = ?",
                (sid,),
                tx=tx,
            )
        elif active_after is not None:
            if (
                isinstance(active_after, bool)
                or not isinstance(active_after, (int, float))
                or not math.isfinite(float(active_after))
            ):
                raise ValueError(f"active_after must be a finite number, got {active_after!r}")
            rows = self._sql_read(
                "SELECT session, max_age, until, set_by, released_at, released_by "
                "FROM warm_bases INDEXED BY idx_warm_bases_active_until "
                "WHERE released_at IS NULL AND until > ? "
                "ORDER BY until ASC, session ASC",
                (float(active_after),),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                "SELECT session, max_age, until, set_by, released_at, released_by "
                "FROM warm_bases ORDER BY session ASC",
                (),
                tx=tx,
            )
        items = [
            {
                "session": row["session"],
                "max_age": row["max_age"],
                "until": row["until"],
                "set_by": row["set_by"],
                "released_at": row["released_at"],
                "released_by": row["released_by"],
            }
            for row in rows
        ]
        return self._answer(items=items)

    # @beacon[
    #   id=engine-room@Room.optimizer_passes,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read optimizer declarations by program and optional kind through the two optimizer-prefixed indexes, newest id first with immutable id keyset paging and a 500-row maximum; absent schema answers unknown_coverage without a presence probe or cache.,
    # ]
    @_query
    def optimizer_passes(
        self, program: str, *, kind: str | None = None, limit: int = 200,
        cursor: str | None = None, tx: Any = None,
    ) -> dict[str, Any]:
        """Page declarations through optimizer-owned indexes without interpreting timestamps."""
        pid = _ap_handle(program)
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        if kind is not None and kind not in ("done", "skip", "skip_clear", "release"):
            raise ValueError("kind must be done, skip, skip_clear or release")
        before_id = self._id_cursor("optimizer_passes", cursor)
        clauses = ["program = ?"]
        args: list[Any] = [pid]
        index = "optimizer_passes_program_id"
        if kind is not None:
            clauses.append("kind = ?")
            args.append(kind)
            index = "optimizer_passes_program_kind_id"
        if before_id is not None:
            clauses.append("id < ?")
            args.append(before_id)
        rows = self._sql_read(
            f"SELECT * FROM optimizer_passes INDEXED BY {index} "
            f"WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            (*args, limit + 1), tx=tx,
        )
        more = len(rows) > limit
        items = [dict(row) for row in rows[:limit]]
        next_cursor = _cursor("optimizer_passes", items[-1]["id"]) if more else None
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.optimizer_program_summary,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read latest done and skip/skip_clear declarations through bounded per-kind probes of optimizer-owned indexes and at most 50 recent releases in one snapshot; optional open-pass release membership is queried directly and independently of that display limit, with no inferred due state, table probe or cache.,
    # ]
    @_query
    def optimizer_program_summary(
        self, program: str, *, open_pass_sessions: Iterable[str] | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Read optimizer-owned indexes for declarations and exact supplied-pass release membership."""
        pid = _ap_handle(program)
        open_ids = None
        if open_pass_sessions is not None:
            if isinstance(open_pass_sessions, (str, bytes)):
                raise ValueError("open_pass_sessions must be an iterable of non-empty strings")
            try:
                open_ids = list(open_pass_sessions)
            except TypeError:
                raise ValueError("open_pass_sessions must be an iterable of non-empty strings") from None
            for sid in open_ids:
                _non_empty_str(sid, "open_pass_sessions item")

        def run(reader: Any) -> dict[str, Any]:
            done = self._sql_read(
                "SELECT * FROM optimizer_passes INDEXED BY optimizer_passes_program_kind_id "
                "WHERE program = ? AND kind = 'done' ORDER BY id DESC LIMIT 1",
                (pid,), tx=reader,
            )
            skips = []
            for kind in ("skip", "skip_clear"):
                skips.extend(self._sql_read(
                    "SELECT * FROM optimizer_passes INDEXED BY optimizer_passes_program_kind_id "
                    "WHERE program = ? AND kind = ? ORDER BY id DESC LIMIT 1",
                    (pid, kind), tx=reader,
                ))
            last_skip = max(skips, key=lambda row: row["id"]) if skips else None
            releases = self._sql_read(
                "SELECT * FROM optimizer_passes INDEXED BY optimizer_passes_program_kind_id "
                "WHERE program = ? AND kind = 'release' ORDER BY id DESC LIMIT 50",
                (pid,), tx=reader,
            )
            released_open_sessions = None
            if open_ids is not None:
                released = set()
                if open_ids:
                    marks = ", ".join("?" for _ in open_ids)
                    rows = self._sql_read(
                        "SELECT session FROM optimizer_passes INDEXED BY optimizer_passes_program_kind_id "
                        f"WHERE program = ? AND kind = 'release' AND session IN ({marks})",
                        (pid, *open_ids), tx=reader,
                    )
                    released = {row["session"] for row in rows}
                released_open_sessions = [sid for sid in open_ids if sid in released]
            return self._answer(data={
                "program": pid,
                "last_done": dict(done[0]) if done else None,
                "last_skip": dict(last_skip) if last_skip is not None else None,
                "recent_releases": [dict(row) for row in releases],
                "released_open_sessions": released_open_sessions,
            })

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.app_pairing_by_credential,
    #   slice_labels=opc-room-api,opc-data-map,opc-pane,
    #   kind=ast,
    #   comment=O(1) credential lookup over partial unique index app_pairings_credential_id returning the 9 verification fields (incl. credential_sha256, never code_sha256) or not_found.,
    # ]
    @_query
    def app_pairing_by_credential(self, credential_id: str, *, tx: Any = None) -> dict[str, Any]:
        """O(1) lookup by credential_id via app_pairings_credential_id; never returns code_sha256."""
        cid = _non_empty_str(credential_id, "credential_id")
        rows = self._sql_read(
            "SELECT id, device_label, state, credential_id, credential_sha256, "
            "approved_by, issued_at, revoked_at, revoked_by "
            "FROM app_pairings INDEXED BY app_pairings_credential_id "
            "WHERE credential_id = ? AND credential_id IS NOT NULL",
            (cid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"app pairing credential not found: {cid}"))
        return self._answer(data=dict(rows[0]))

    # @beacon[
    #   id=engine-room@Room.app_pairing,
    #   slice_labels=opc-room-api,opc-data-map,opc-pane,
    #   kind=ast,
    #   comment=O(1) PK lookup of one app_pairings row returning metadata only (zero code_sha256 or credential_sha256 hashes) or not_found.,
    # ]
    @_query
    def app_pairing(self, pairing_id: str, *, tx: Any = None) -> dict[str, Any]:
        """O(1) PK lookup of one device pairing returning metadata only (zero hashes)."""
        pid = _non_empty_str(pairing_id, "pairing_id")
        rows = self._sql_read(
            "SELECT id, device_label, state, credential_id, requested_at, requested_door, "
            "approved_at, approved_by, issued_at, revoked_at, revoked_by "
            "FROM app_pairings WHERE id = ?",
            (pid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"app pairing not found: {pid}"))
        return self._answer(data=dict(rows[0]))

    # @beacon[
    #   id=engine-room@Room.app_pairings,
    #   slice_labels=opc-room-api,opc-data-map,opc-pane,
    #   kind=ast,
    #   comment=Bounded keyset-paged device-pairing inventory over app_pairings_state_requested_at ordered (requested_at DESC, id DESC) with limit<=500, zero hashes, and Desk D-447 no-picker refusal (invalid_argument) on 'requested'.,
    # ]
    @_query
    def app_pairings(
        self,
        *,
        states: Sequence[str] = ("approved", "issued", "revoked"),
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Bounded device-pairing inventory forbidding 'requested' (Desk D-447) and returning zero hashes."""
        if isinstance(states, (str, bytes)) or not isinstance(states, Sequence) or len(states) == 0:
            raise ValueError("states must be a non-empty sequence of pairing states")
        allowed_set = ("approved", "issued", "revoked")
        norm_states: list[str] = []
        for item in states:
            if not isinstance(item, str) or item not in allowed_set:
                raise ValueError(
                    f"states entries must be in {allowed_set!r} ('requested' is forbidden), got {item!r}"
                )
            if item not in norm_states:
                norm_states.append(item)
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        after = _uncursor("app_pairings", cursor)
        marks = ", ".join("?" for _ in norm_states)
        cols = (
            "id, device_label, state, credential_id, requested_at, requested_door, "
            "approved_at, approved_by, issued_at, revoked_at, revoked_by"
        )
        if after is not None:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and isinstance(after[0], (int, float))
                and not isinstance(after[0], bool)
                and math.isfinite(float(after[0]))
                and isinstance(after[1], str)
            ):
                raise ValueError("invalid cursor for this question")
            cursor_ts, cursor_id = float(after[0]), after[1]
            rows = self._sql_read(
                f"SELECT {cols} FROM app_pairings INDEXED BY app_pairings_state_requested_at "
                f"WHERE state IN ({marks}) AND requested_at <= ? AND (requested_at < ? OR id < ?) "
                f"ORDER BY requested_at DESC, id DESC LIMIT ?",
                (*norm_states, cursor_ts, cursor_ts, cursor_id, limit + 1),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                f"SELECT {cols} FROM app_pairings INDEXED BY app_pairings_state_requested_at "
                f"WHERE state IN ({marks}) ORDER BY requested_at DESC, id DESC LIMIT ?",
                (*norm_states, limit + 1),
                tx=tx,
            )
        more = len(rows) > limit
        items = [dict(row) for row in rows[:limit]]
        next_cursor = (
            _cursor("app_pairings", [items[-1]["requested_at"], items[-1]["id"]]) if (more and items) else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.refusals,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Bounded keyset-paged reader over refusals_events (since_id via INTEGER PRIMARY KEY, optional since_at via refusals_events_at_id, limit<=500, explicit 13-column projection, zero table scan); absent refusals_events table returns unknown_coverage via @_query without a presence probe.,
    # ]
    @_query
    def refusals(
        self,
        *,
        since_id: int = 0,
        since_at: float | None = None,
        limit: int = 200,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Bounded PK/index-backed reader over local start/admission/dispatch refusal rows (F4 O27 #9)."""
        if isinstance(since_id, bool) or not isinstance(since_id, int) or since_id < 0:
            raise ValueError(f"since_id must be a non-negative integer, got {since_id!r}")
        if since_at is not None and (
            isinstance(since_at, bool)
            or not isinstance(since_at, (int, float))
            or not math.isfinite(float(since_at))
        ):
            raise ValueError(f"since_at must be a finite numeric epoch or None, got {since_at!r}")
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        cols = (
            "id, at, act, code, engine, provider, pool, login, model, "
            "program, session, caller, detail"
        )
        if since_at is None:
            rows = self._sql_read(
                f"SELECT {cols} FROM refusals_events WHERE id > ? ORDER BY id ASC LIMIT ?",
                (since_id, limit + 1),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                f"SELECT {cols} FROM refusals_events INDEXED BY refusals_events_at_id "
                f"WHERE at >= ? AND id > ? ORDER BY at ASC, id ASC LIMIT ?",
                (float(since_at), since_id, limit + 1),
                tx=tx,
            )
        more = len(rows) > limit
        items = [dict(row) for row in rows[:limit]]
        next_cursor = _cursor("refusals", items[-1]["id"]) if (more and items) else None
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.proxy_exchanges,
    #   slice_labels=opc-room-api,opc-data-map,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Read one session's proxy exchanges through its existing index with optional exact wire kind, states and refusal-status-or-failed selection before hydration. Preserve complete defaults and exchange-id order without truncation; absent coverage remains explicit.,
    # ]
    @_query
    def proxy_exchanges(
        self, session: str, *, wire_account_kind: str | None = None, states: Sequence[str] | None = None,
        refusal_statuses: Sequence[int] | None = None, tx: Any = None,
    ) -> dict[str, Any]:
        """Every selected R11 exchange for a session, with typed stored predicates before hydration."""
        sid = _non_empty_str(session, "session")
        where, args = ["session_id IS NOT NULL", "session_id = ?"], [sid]
        if wire_account_kind is not None:
            where.append("wire_account_kind = ?")
            args.append(wire_account_kind)
        if states is not None:
            where.append("state IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(list(states)))
        if refusal_statuses is not None:
            where.append("(http_status IN (SELECT value FROM json_each(?)) OR state = 'failed')")
            args.append(json.dumps(list(refusal_statuses)))
        cols = (
            "exchange_id, session_id, route, requested_model, response_model, "
            "wire_account_id, wire_account_kind, state, http_status, stream_outcome, "
            "error_type, forwarded_at, ended_at"
        )
        rows = self._sql_read(
            f"SELECT {cols} FROM proxy_exchanges INDEXED BY proxy_exchanges_session_idx "
            "WHERE " + " AND ".join(where) + " ORDER BY exchange_id ASC",
            args,
            tx=tx,
        )
        items = [dict(row) for row in rows]
        return self._answer(items=items, more=False, cursor=None)

    # @beacon[
    #   id=engine-room@Room.proxy_exchanges_by_account,
    #   slice_labels=opc-room-api,opc-data-map,opc-proxy-plugins,
    #   kind=ast,
    #   comment=Page one wire account through proxy_exchanges_account_idx with optional exact wire kind and states before hydration. Preserve ended-at/rowid descending keysets, null-time continuation and the existing page-size rule, including empty requested state sets.,
    # ]
    @_query
    def proxy_exchanges_by_account(
        self,
        wire_account_id: str,
        *,
        wire_account_kind: str | None = None,
        states: Sequence[str] | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Newest-first selected exchanges for one wire identity, with unchanged null-aware account keysets."""
        acct = _non_empty_str(wire_account_id, "wire_account_id")
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        after = _uncursor("proxy_exchanges_by_account", cursor)
        selected, selected_args = [], []
        if wire_account_kind is not None:
            selected.append("wire_account_kind = ?")
            selected_args.append(wire_account_kind)
        if states is not None:
            selected.append("state IN (SELECT value FROM json_each(?))")
            selected_args.append(json.dumps(list(states)))
        selection_sql = "".join(" AND " + clause for clause in selected)
        cols = (
            "exchange_id, session_id, route, requested_model, response_model, "
            "wire_account_id, wire_account_kind, state, http_status, stream_outcome, "
            "error_type, forwarded_at, ended_at, rowid AS _rowid"
        )
        if after is None:
            rows = self._sql_read(
                f"SELECT {cols} FROM proxy_exchanges INDEXED BY proxy_exchanges_account_idx "
                f"WHERE wire_account_id IS NOT NULL AND wire_account_id = ?{selection_sql} "
                "ORDER BY ended_at DESC, rowid DESC LIMIT ?",
                (acct, *selected_args, limit + 1),
                tx=tx,
            )
        else:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and (after[0] is None or isinstance(after[0], str))
                and isinstance(after[1], int)
                and not isinstance(after[1], bool)
            ):
                raise ValueError("invalid cursor for this question")
            cursor_ended, cursor_rowid = after[0], after[1]
            if cursor_ended is None:
                rows = self._sql_read(
                    f"SELECT {cols} FROM proxy_exchanges INDEXED BY proxy_exchanges_account_idx "
                    f"WHERE wire_account_id IS NOT NULL AND wire_account_id = ?{selection_sql} "
                    "AND ended_at IS NULL AND rowid < ? "
                    "ORDER BY ended_at DESC, rowid DESC LIMIT ?",
                    (acct, *selected_args, cursor_rowid, limit + 1),
                    tx=tx,
                )
            else:
                rows = list(
                    self._sql_read(
                        f"SELECT {cols} FROM proxy_exchanges INDEXED BY proxy_exchanges_account_idx "
                        f"WHERE wire_account_id IS NOT NULL AND wire_account_id = ?{selection_sql} "
                        "AND ended_at <= ? AND (ended_at < ? OR rowid < ?) "
                        "ORDER BY ended_at DESC, rowid DESC LIMIT ?",
                        (acct, *selected_args, cursor_ended, cursor_ended, cursor_rowid, limit + 1),
                        tx=tx,
                    )
                )
                rem = (limit + 1) - len(rows)
                if rem > 0:
                    rows.extend(
                        self._sql_read(
                            f"SELECT {cols} FROM proxy_exchanges INDEXED BY proxy_exchanges_account_idx "
                            f"WHERE wire_account_id IS NOT NULL AND wire_account_id = ?{selection_sql} "
                            "AND ended_at IS NULL ORDER BY ended_at DESC, rowid DESC LIMIT ?",
                            (acct, *selected_args, rem),
                            tx=tx,
                        )
                    )
        more = len(rows) > limit
        page = rows[:limit]
        items = [{k: v for k, v in dict(row).items() if k != "_rowid"} for row in page]
        next_cursor = (
            _cursor("proxy_exchanges_by_account", [page[-1]["ended_at"], int(page[-1]["_rowid"])])
            if (more and page)
            else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.running_sessions,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read running session facts with stored engine, role, codebook rows, parent, socket, program or batched programs, prompt source, login and pool selection before projection. Preserve complete defaults, empty requested sets and one batched OpenCode active observation.,
    # ]
    @_query
    def running_sessions(
        self,
        *,
        engine: str | None = None,
        role: str | None = None,
        parent: str | None = None,
        socket: str | None = None,
        program: str | None = None,
        programs: Sequence[str | None] | None = None,
        rows: Sequence[str] | None = None,
        prompt_source: str | None = None,
        login: str | None = None,
        pool: str | None = None,
        tx: Any = None,
        live: bool = True,
    ) -> dict[str, Any]:
        """Running rows selected by stored membership, including exact codebook rows, before independent observations."""
        return self._unclosed_sessions(
            RUNNING_PREDICATE,
            engine=engine, role=role, parent=parent, socket=socket, program=program,
            prompt_source=prompt_source, login=login, pool=pool, tx=tx, live=live, programs=programs, rows=rows,
        )

    # @beacon[
    #   id=engine-room@Room.manager_pills,
    #   slice_labels=opc-room-api,opc-data-map,opc-manager,
    #   kind=ast,
    #   comment=One snapshot selects R union T union U before full projection: running Manager roles, five recent non-purged stopped primary Managers and non-purged manager_sub rows with explicit_closed NULL. Exclude closed subs globally even if resumed. Preserve one OpenCode active read, exact primary facts and label-only siblings including closed rows; no inferred close or creation-time recency.,
    # ]
    @_query
    def manager_pills(
        self, *, roles: Sequence[str], tx: Any = None, live: bool = True,
    ) -> dict[str, Any]:
        """R union T union U, excluding explicitly closed sub-sessions globally before projection."""
        if isinstance(roles, (str, bytes)):
            raise ValueError("roles must be a sequence of role names")
        selected_roles = list(dict.fromkeys(_non_empty_str(role, "role") for role in roles))
        live_enabled = bool(live and tx is None)

        def run(reader: Any) -> dict[str, Any]:
            seat = self.seat("role:primary", tx=reader)
            if not seat["ok"]:
                return seat
            primary = seat["data"]["holder"]
            number = seat["data"].get("seat_number")
            label_parent = primary
            if seat["data"]["status"] == "no_holder":
                latest = self.seat_latest_number("role:primary", tx=reader)
                if not latest["ok"]:
                    return latest
                number = latest["data"]["seat_number"]
                if number is not None:
                    previous = self.seat_by_number("role:primary", number, tx=reader)
                    if not previous["ok"]:
                        return previous
                    label_parent = previous["data"]["id"]
            labels = []
            if label_parent is not None:
                labels = [row["label"] for row in self._sql_read(
                    "SELECT label FROM sessions INDEXED BY idx_sessions_parent_id "
                    "WHERE parent = ? AND parent IS NOT NULL AND role = 'manager_sub' "
                    "AND label IS NOT NULL ORDER BY id", (label_parent,), tx=reader,
                )]
            rows = self._sql_read(
                "WITH recent_primary AS ("
                "SELECT id FROM sessions INDEXED BY idx_sessions_stopped_activity "
                "WHERE live_state = 'stopped' AND role = 'manager' "
                "AND NOT EXISTS (SELECT 1 FROM purges WHERE target = sessions.id AND state = 'purged') "
                "ORDER BY last_activity_at DESC, id DESC LIMIT 5"
                "), selected AS ("
                "SELECT id FROM sessions INDEXED BY idx_sessions_open_engine_role "
                "WHERE live_state = 'running' AND engine IN ('claude', 'opencode', 'antigravity') "
                "AND role IN (SELECT value FROM json_each(?)) "
                "UNION SELECT id FROM recent_primary "
                "UNION SELECT id FROM sessions WHERE role = 'manager_sub' AND explicit_closed IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM purges WHERE target = sessions.id AND state = 'purged')"
                ") SELECT s.* FROM selected JOIN sessions AS s ON s.id = selected.id "
                "WHERE (s.role IS NOT 'manager_sub' OR s.explicit_closed IS NULL) "
                "ORDER BY (s.id = ?) DESC, s.last_activity_at DESC, s.id DESC",
                (json.dumps(selected_roles), primary), tx=reader,
            )
            oc_loaded = live_enabled and any(row["engine"] == "opencode" for row in rows)
            oc_active = _read_opencode_active() if oc_loaded else None
            items = [self._project_session_view(
                row, reader=reader, live_enabled=live_enabled, include_opencode_messages=False,
                opencode_active_loaded=oc_loaded, opencode_active=oc_active,
            ) for row in rows]
            return self._answer(items=items, data={
                "primary_id": primary, "primary_seat_number": number, "sub_session_labels": labels,
            })

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.stopped_sessions,
    #   slice_labels=opc-room-api,opc-data-map,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Stopped-session activity/id keyset with optional engine, role, program/freestanding, activity_since, inactive_before, and newest_first predicates selected in SQL before full projection. Preserve default ASC order, unknown activity, cursor paging, and complete unfiltered retention/capture inventories through the existing stopped activity index, without a park or close predicate.,
    # ]
    @_query
    def stopped_sessions(
        self,
        *,
        engine: str | None = None,
        role: str | None = None,
        program: str | None = None,
        freestanding: bool = False,
        activity_since: float | None = None,
        inactive_before: float | None = None,
        newest_first: bool = False,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
        live: bool = True,
    ) -> dict[str, Any]:
        """Stopped members selected by stored role/program/window facts before activity/id paging and projection."""
        if engine is not None and engine not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        if role is not None:
            role = _non_empty_str(role, "role")
        if freestanding and program is not None:
            raise ValueError("freestanding cannot be combined with program")
        if program is not None:
            program = _ap_handle(program)
        if activity_since is not None:
            activity_since = _finite_number(activity_since, "activity_since")
        if inactive_before is not None:
            inactive_before = _finite_number(inactive_before, "inactive_before")
        if activity_since is not None and inactive_before is not None and activity_since > inactive_before:
            raise ValueError("activity_since must be <= inactive_before")
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        cursor_kind = "stopped_sessions_desc" if newest_first else "stopped_sessions"
        after = _uncursor(cursor_kind, cursor)
        where = ["live_state = 'stopped'"]
        args: list[Any] = []
        if activity_since is not None:
            where.append("last_activity_at >= ?")
            args.append(activity_since)
        if inactive_before is not None:
            where.append("last_activity_at <= ?")
            args.append(inactive_before)
        if engine is not None:
            where.append("engine = ?")
            args.append(engine)
        if role is not None:
            where.append("role = ?")
            args.append(role)
        if freestanding:
            where.append("program IS NULL")
        elif program is not None:
            where.append("program = ?")
            args.append(program)
        if after is not None:
            if not isinstance(after, list) or len(after) != 2 or not isinstance(after[1], str):
                raise ValueError("invalid cursor for this question")
            if newest_first:
                if after[0] is None:
                    where.append("(last_activity_at IS NULL AND id < ?)")
                    args.append(after[1])
                else:
                    where.append("(last_activity_at < ? OR (last_activity_at = ? AND id < ?) OR last_activity_at IS NULL)")
                    args.extend([after[0], after[0], after[1]])
            elif after[0] is None:
                where.append("(last_activity_at IS NOT NULL OR (last_activity_at IS NULL AND id > ?))")
                args.append(after[1])
            else:
                where.append("(last_activity_at > ? OR (last_activity_at = ? AND id > ?))")
                args.extend([after[0], after[0], after[1]])
        order_sql = "ORDER BY last_activity_at DESC, id DESC" if newest_first else "ORDER BY last_activity_at ASC, id ASC"
        sql = (
            "SELECT * FROM sessions INDEXED BY idx_sessions_stopped_activity "
            f"WHERE {' AND '.join(where)} {order_sql} LIMIT ?"
        )
        args.append(limit + 1)
        live_enabled = bool(live and tx is None)

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(sql, args, tx=reader)
            more = len(rows) > limit
            page = rows[:limit]
            items = []
            for row in page:
                item = self._project_session_view(
                    row, reader=reader, live_enabled=live_enabled, include_opencode_messages=False,
                )
                items.append(item)
            next_cursor = (
                _cursor(cursor_kind, [page[-1]["last_activity_at"], page[-1]["id"]])
                if (more and page) else None
            )
            return self._answer(items=items, more=more, cursor=next_cursor)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.stopped_undrained_sessions,
    #   slice_labels=opc-room-api,opc-data-map,opc-session-lifecycle,
    #   kind=ast,
    #   comment=The bounded lifecycle reconciliation population of act-stopped undrained Claude or Neon rows, read through idx_sessions_stopped_undrained and the purge primary key. Exclude recorded purged rows, project purge_state and fail unknown_coverage without purge coverage. A witnessed gone mark does not enter this cohort.,
    # ]
    @_query
    def stopped_undrained_sessions(self, engine: str, *, tx: Any = None) -> dict[str, Any]:
        """Read unpurged stop acts whose generations have not yet drained, with their purge state."""
        if engine not in ("claude", "antigravity"):
            raise ValueError("engine must be claude or antigravity")
        rows = self._sql_read(
            "SELECT s.*, p.state AS _purge_state FROM sessions AS s INDEXED BY idx_sessions_stopped_undrained "
            "LEFT JOIN purges AS p ON p.target = s.id "
            "WHERE s.live_state = 'stopped' AND s.engine IN ('claude', 'antigravity') "
            "AND s.stop_act_generation IS s.generation "
            "AND (s.drained_generation IS NULL OR s.drained_generation < s.generation) "
            "AND s.engine = ? AND (p.state IS NULL OR p.state != 'purged') ORDER BY s.id", (engine,), tx=tx,
        )
        return self._answer(
            items=[{**_project_session_core(row), "purge_state": row["_purge_state"]} for row in rows],
            more=False, cursor=None,
        )

    # @beacon[
    #   id=engine-room@Room.stood_down,
    #   slice_labels=opc-room-api,opc-session-lifecycle,opc-claude-host-sessions,opc-neon-host,
    #   kind=ast,
    #   comment=Check reader schema floors at entry, then read the existing standing-seat stand-down fact for this holder's exact seat_number. Seat-addressed mail holds on this fact; direct mail still wakes the session, and a later tenure is not stood down.,
    # ]
    def stood_down(self, row: Mapping[str, Any], tx: Any = None) -> bool:
        """True exactly for the holder's recorded stood-down standing tenure."""
        self.store.check_reader_floors()
        seat = row["seat"]
        if row["holds_seat"] != 1 or seat not in self._F8_STANDING_SEATS:
            return False
        ans = self.standing_stand_down(seat, tx=tx)
        if not ans.get("ok"):
            if ans.get("code") == "not_found":
                return False
            raise StoreError(f"standing_stand_down read failed: {ans.get('message')}")
        return int(ans["data"]["seat_number"]) == row["seat_number"]

    # @beacon[
    #   id=engine-room@Room.wake_candidates,
    #   slice_labels=opc-room-api,opc-session-lifecycle,opc-mail,
    #   kind=ast,
    #   comment=Mail- and owed-work-bounded Claude/Neon wake population. Exclude warm and away controls, purged sessions and stood-down seat mail, but keep direct mail; return stopped rows or I-9 gone processes without scanning session history. Excludes carried-away seat mail and relinquished seat_input on displaced_from_seat rows over idx_messages_owes_work.,
    # ]
    @_query
    def wake_candidates(self, engines: Sequence[str] = ("claude", "antigravity"), *, tx: Any = None) -> dict[str, Any]:
        """Read wake candidates from live work, never from all session history."""
        if not engines or any(engine not in ("claude", "antigravity") for engine in engines):
            raise ValueError("engines must contain only claude and antigravity")

        def run(reader: Any) -> dict[str, Any]:
            candidates: dict[str, Any] = {}
            for message in self._sql_read(
                "SELECT id, \"to\" FROM messages INDEXED BY idx_messages_state "
                "WHERE state = 'waiting' AND kind != 'away' "
                "AND (sender IS NULL OR sender != 'job:oc-base-warm')", tx=reader,
            ):
                rows = self._sql_read("SELECT * FROM sessions WHERE id = ?", (message["to"],), tx=reader)
                if not rows:
                    rows = self._sql_read(
                        "SELECT * FROM sessions WHERE seat = ? AND holds_seat = 1", (message["to"],), tx=reader,
                    )
                    if rows and self.stood_down(rows[0], tx=reader):
                        continue
                if rows:
                    candidates[rows[0]["id"]] = rows[0]
            for row in self._sql_read(
                "SELECT DISTINCT s.* FROM messages AS m INDEXED BY idx_messages_owes_work "
                "JOIN sessions AS s ON s.id = m.passed_to "
                "WHERE m.state = 'passed' AND (m.sender IS NULL OR m.sender != 'job:oc-base-warm') "
                "AND m.passed_seq > s.covered_seq "
                "AND NOT (s.seat IS NOT NULL AND s.seat_number IS NOT NULL AND s.holds_seat = 0 "
                'AND (m."to" = s.seat OR (s.seat_input IS NOT NULL AND m.id = s.seat_input)))',
                tx=reader,
            ):
                candidates[row["id"]] = row
            items = []
            for sid, row in sorted(candidates.items()):
                if row["engine"] not in engines:
                    continue
                purge = self._sql_read("SELECT state FROM purges WHERE target = ?", (sid,), tx=reader)
                if purge and purge[0]["state"] == "purged":
                    continue
                process = read_process(row["pid"], row["pid_start"], row["boot_id"])
                if row["live_state"] == "stopped" or process == "gone":
                    item = _project_session_core(row)
                    item.update(process=process, purge_state=purge[0]["state"] if purge else None)
                    items.append(item)
            return self._answer(items=items, more=False, cursor=None)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    def _purge_state(self, session: str, *, tx: Any = None) -> str | None:
        rows = self._sql_read("SELECT state FROM purges WHERE target = ?", (session,), tx=tx)
        return rows[0]["state"] if rows else None

    def _unclosed_sessions(
        self,
        predicate: str,
        *,
        engine: str | None,
        role: str | None,
        parent: str | None,
        socket: str | None,
        program: str | None,
        prompt_source: str | None,
        login: str | None,
        pool: str | None,
        tx: Any,
        live: bool,
        programs: Sequence[str | None] | None = None,
        rows: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        if engine is not None and engine not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        if role is not None:
            role = _non_empty_str(role, "role")
        if parent is not None:
            parent = _non_empty_str(parent, "parent")
        if socket is not None:
            socket = _ap_handle(socket)
        if program is not None:
            program = _ap_handle(program)
        if prompt_source is not None:
            prompt_source = _non_empty_str(prompt_source, "prompt_source")
        if login is not None:
            login = _non_empty_str(login, "login")

        where: list[str] = [predicate]
        args: list[Any] = []
        if engine is None and parent is None and socket is None and program is None and login is None:
            where.append("engine IN ('claude', 'opencode', 'antigravity')")
        if engine is not None:
            where.append("engine = ?")
            args.append(engine)
        if role is not None:
            where.append("role = ?")
            args.append(role)
        if rows is not None:
            if isinstance(rows, (str, bytes)):
                raise ValueError("rows must be a sequence of codebook row names")
            names = list(dict.fromkeys(_non_empty_str(row, "row") for row in rows))
            where.append("row IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(names))
        if parent is not None:
            where.append("parent = ?")
            args.append(parent)
        if socket is not None:
            where.append("socket = ?")
            args.append(socket)
        if program is not None:
            where.append("program = ?")
            args.append(program)
        if programs is not None:
            if program is not None or isinstance(programs, (str, bytes)):
                raise ValueError("programs must be a sequence, separate from program")
            ids = list(dict.fromkeys(_ap_handle(p) for p in programs if p is not None))
            parts = ["program IS NULL"] if None in programs else []
            if ids:
                parts.append(f"program IN ({','.join('?' for _ in ids)})")
                args.extend(ids)
            where.append("(" + " OR ".join(parts) + ")" if parts else "0")
        if prompt_source is not None:
            where.append("prompt_source = ?")
            args.append(prompt_source)
        if login is not None:
            where.append("login = ?")
            args.append(login)
        if pool is not None:
            where.append("pool = ?")
            args.append(_non_empty_str(pool, "pool"))

        sql = "SELECT * FROM sessions WHERE " + " AND ".join(where)
        live_enabled = bool(live and tx is None)

        def run(reader: Any) -> dict[str, Any]:
            rows = sorted(self._sql_read(sql, args, tx=reader), key=lambda r: r["id"])
            oc_active: set[str] | None = None
            oc_loaded = False
            if live_enabled and any(r["engine"] == "opencode" for r in rows):
                oc_active = _read_opencode_active()
                oc_loaded = True
            items = [
                self._project_session_view(
                    row,
                    reader=reader,
                    live_enabled=live_enabled,
                    include_opencode_messages=False,
                    opencode_active_loaded=oc_loaded,
                    opencode_active=oc_active,
                )
                for row in rows
            ]
            return self._answer(items=items)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.sessions,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Program-bounded session keyset page over idx_sessions_program_live_state, optionally filtered by running or stopped, default ordered by immutable id ASC or opt-in newest_first (last_activity_at DESC, id DESC with NULLs last) with limit at most 500. Preserve each row's independent process projection, existing default ASC order/cursor, and expose no retired close filter.,
    # ]
    @_query
    def sessions(
        self,
        *,
        program: str,
        live_state: str | None = None,
        newest_first: bool = False,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
        live: bool = True,
    ) -> dict[str, Any]:
        """Program-bounded keyset page, optionally filtered by recorded live state and opt-in newest_first order."""
        pid = _ap_handle(program)
        if live_state is not None and live_state not in ("running", "stopped"):
            raise ValueError("live_state must be running or stopped")
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")

        where = ["program = ?"]
        args: list[Any] = [pid]
        if live_state is not None:
            where.append("live_state = ?")
            args.append(live_state)
        if newest_first:
            after = _uncursor("sessions_desc", cursor)
            if after is not None:
                if not isinstance(after, list) or len(after) != 2 or not isinstance(after[1], str):
                    raise ValueError("invalid cursor for this question")
                if after[0] is None:
                    where.append("(last_activity_at IS NULL AND id < ?)")
                    args.append(after[1])
                else:
                    where.append("(last_activity_at < ? OR (last_activity_at = ? AND id < ?) OR last_activity_at IS NULL)")
                    args.extend([after[0], after[0], after[1]])
            order_sql = "ORDER BY last_activity_at DESC, id DESC"
        else:
            after_id = self._text_cursor("sessions", cursor)
            if after_id is not None:
                where.append("id > ?")
                args.append(after_id)
            order_sql = "ORDER BY id ASC"
        sql = (
            "SELECT * FROM sessions INDEXED BY idx_sessions_program_live_state "
            f"WHERE {' AND '.join(where)} {order_sql} LIMIT ?"
        )
        args.append(limit + 1)

        live_enabled = bool(live and tx is None)

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(sql, args, tx=reader)
            more = len(rows) > limit
            page = rows[:limit]
            oc_active: set[str] | None = None
            oc_loaded = False
            if live_enabled and any(r["engine"] == "opencode" for r in page):
                oc_active = _read_opencode_active()
                oc_loaded = True
            items = [
                self._project_session_view(
                    row,
                    reader=reader,
                    live_enabled=live_enabled,
                    include_opencode_messages=False,
                    opencode_active_loaded=oc_loaded,
                    opencode_active=oc_active,
                )
                for row in page
            ]
            if newest_first:
                next_cursor = (
                    _cursor("sessions_desc", [page[-1]["last_activity_at"], page[-1]["id"]])
                    if (more and page) else None
                )
            else:
                next_cursor = _cursor("sessions", items[-1]["id"]) if (more and items) else None
            return self._answer(items=items, more=more, cursor=next_cursor)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.sessions_by_parent,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Parent-bounded keyset-paged session reader over stored sessions.parent (open and closed children, optional role filter) via idx_sessions_parent_id (15-s15:56 Sub-sessions & [ap:MZAGJ0]): caps limit 1..500, orders id ASC with immutable cursor, zero scan/temp B-tree, projects _project_session_view incl. I-9 process.,
    # ]
    @_query
    def sessions_by_parent(
        self,
        parent: str,
        *,
        role: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
        live: bool = True,
    ) -> dict[str, Any]:
        """Parent-bounded keyset-paged sessions (open and closed children) via idx_sessions_parent_id."""
        parent = _non_empty_str(parent, "parent")
        if role is not None:
            role = _non_empty_str(role, "role")
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        after_id = self._text_cursor("sessions_by_parent", cursor)

        clauses = ["parent = ?", "parent IS NOT NULL"]
        args: list[Any] = [parent]
        if role is not None:
            clauses.append("role = ?")
            args.append(role)
        if after_id is not None:
            clauses.append("id > ?")
            args.append(after_id)
        sql = (
            "SELECT * FROM sessions INDEXED BY idx_sessions_parent_id WHERE "
            + " AND ".join(clauses)
            + " ORDER BY id ASC LIMIT ?"
        )
        args.append(limit + 1)

        live_enabled = bool(live and tx is None)

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(sql, args, tx=reader)
            more = len(rows) > limit
            page = rows[:limit]
            oc_active: set[str] | None = None
            oc_loaded = False
            if live_enabled and any(r["engine"] == "opencode" for r in page):
                oc_active = _read_opencode_active()
                oc_loaded = True
            items = [
                self._project_session_view(
                    row,
                    reader=reader,
                    live_enabled=live_enabled,
                    include_opencode_messages=False,
                    opencode_active_loaded=oc_loaded,
                    opencode_active=oc_active,
                )
                for row in page
            ]
            next_cursor = _cursor("sessions_by_parent", items[-1]["id"]) if (more and items) else None
            return self._answer(items=items, more=more, cursor=next_cursor)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.session_by_prefix,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=PK range seek on sessions(id) using upper-bound arithmetic, never a LIKE scan: returns the unique 51-column non-secret session dict, not_found on no match, or ambiguous_prefix with at most 20 match ids and a truncated flag.,
    # ]
    @_query
    def session_by_prefix(self, prefix: str, *, tx: Any = None) -> dict[str, Any]:
        """Resolve a unique session id prefix via PK range seek on sessions(id)."""
        upper = _prefix_upper_bound(prefix)
        rows = self._sql_read(
            "SELECT * FROM sessions WHERE id >= ? AND id < ? ORDER BY id ASC LIMIT 21",
            (prefix, upper),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"no session matches prefix {prefix!r}"))
        if len(rows) > 1:
            ids = [row["id"] for row in rows[:20]]
            return self._answer(
                data={"matches": ids, "truncated": len(rows) > 20},
                error=("ambiguous_prefix", f"prefix {prefix!r} matches more than one session"),
            )
        return self._answer(data=_project_session_core(rows[0]))

    # @beacon[
    #   id=engine-room@Room.session_by_label,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Resolve an exact label to its unique running row first, otherwise the stopped row newest by started_at then id, otherwise not_found. Stopped labels remain discoverable; the running-label index owns live uniqueness and resume is a separate act.,
    # ]
    @_query
    def session_by_label(self, label: str, *, tx: Any = None) -> dict[str, Any]:
        """Resolve an exact label to its running row, otherwise the stopped row newest by started_at then id."""
        target = _non_empty_str(label, "label")
        rows = self._sql_read(
            f"SELECT * FROM sessions WHERE {RUNNING_PREDICATE} AND label = ?",
            (target,),
            tx=tx,
        )
        if not rows:
            rows = self._sql_read(
                "SELECT * FROM sessions INDEXED BY idx_sessions_stopped_activity "
                "WHERE live_state = 'stopped' AND label = ? ORDER BY started_at DESC, id DESC LIMIT 1",
                (target,), tx=tx,
            )
        if not rows:
            return self._answer(error=("not_found", f"no session with label {target!r}"))
        return self._answer(data=_project_session_core(rows[0]))

    # @beacon[
    #   id=engine-room@Room.sessions_born,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Inclusive birth-window range seek over idx_sessions_started_at with optional stored role and engine predicates before projection and composite started_at/id paging. Preserve complete defaults, bound values and the existing time-bound refusals.,
    # ]
    @_query
    def sessions_born(
        self,
        since: float | None,
        until: float | None,
        *,
        role: str | None = None,
        engine: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Birth-window members selected by stored role and engine before started_at/id paging."""
        start_ts = _finite_number(since, "since")
        end_ts = _finite_number(until, "until")
        if start_ts > end_ts:
            raise ValueError("since must be <= until")
        if engine is not None and engine not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        if role is not None:
            role = _non_empty_str(role, "role")
        limit = _limit(limit)
        after = _uncursor("sessions_born", cursor)
        where = ["started_at >= ?", "started_at <= ?"]
        args: list[Any] = [start_ts, end_ts]
        if role is not None:
            where.append("role = ?")
            args.append(role)
        if engine is not None:
            where.append("engine = ?")
            args.append(engine)
        if after is not None:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and isinstance(after[0], (int, float))
                and not isinstance(after[0], bool)
                and math.isfinite(float(after[0]))
                and isinstance(after[1], str)
            ):
                raise ValueError("invalid cursor for this question")
            cursor_ts, cursor_id = float(after[0]), after[1]
            where.extend(["started_at >= ?", "(started_at > ? OR id > ?)"])
            args.extend([cursor_ts, cursor_ts, cursor_id])
        rows = self._sql_read(
            "SELECT * FROM sessions WHERE " + " AND ".join(where)
            + " ORDER BY started_at ASC, id ASC LIMIT ?", (*args, limit + 1), tx=tx,
        )
        more = len(rows) > limit
        items = [_project_session_core(row) for row in rows[:limit]]
        next_cursor = (
            _cursor("sessions_born", [items[-1]["started_at"], items[-1]["id"]]) if (more and items) else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.sessions_overlapping,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Activity-window reader preserves the existing signature and started_at/id paging. Its disjoint indexed arms select running rows started by the window end, and stopped rows whose last activity reaches the window start. No synthetic lifetime timestamp or retired close predicate is used.,
    # ]
    @_query
    def sessions_overlapping(
        self,
        since: float | None,
        until: float | None,
        *,
        engine: str | None = None,
        role: str | None = None,
        program: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Sessions overlapping [since, until] via disjoint indexed UNION ALL ordered (started_at ASC, id ASC)."""
        start_ts = _finite_number(since, "since")
        end_ts = _finite_number(until, "until")
        if start_ts > end_ts:
            raise ValueError("since must be <= until")
        if engine is not None and engine not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        if role is not None:
            role = _non_empty_str(role, "role")
        if program is not None:
            program = _ap_handle(program)
        limit = _limit(limit)
        if limit > 500:
            raise ValueError("limit must be at most 500")
        after = _uncursor("sessions_overlapping", cursor)
        cursor_ts: float | None = None
        cursor_id: str | None = None
        if after is not None:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and isinstance(after[0], (int, float))
                and not isinstance(after[0], bool)
                and math.isfinite(float(after[0]))
                and isinstance(after[1], str)
            ):
                raise ValueError("invalid cursor for this question")
            cursor_ts, cursor_id = float(after[0]), after[1]

        def _arm_filters(base_clauses: list[str], base_args: list[Any]) -> tuple[str, list[Any]]:
            clauses = list(base_clauses)
            args = list(base_args)
            if engine is not None:
                clauses.append("engine = ?")
                args.append(engine)
            if role is not None:
                clauses.append("role = ?")
                args.append(role)
            if program is not None:
                clauses.append("program = ?")
                args.append(program)
            if cursor_ts is not None and cursor_id is not None:
                clauses.append("started_at >= ?")
                clauses.append("(started_at > ? OR id > ?)")
                args.extend([cursor_ts, cursor_ts, cursor_id])
            return " AND ".join(clauses), args

        open_where, open_args = _arm_filters(
            ["live_state = 'running'", "started_at <= ?"],
            [end_ts],
        )
        closed_where, closed_args = _arm_filters(
            ["live_state = 'stopped'", "last_activity_at >= ?", "started_at <= ?"],
            [start_ts, end_ts],
        )
        sql = (
            f"SELECT * FROM sessions INDEXED BY idx_sessions_open_started_at WHERE {open_where} "
            f"UNION ALL "
            f"SELECT * FROM sessions INDEXED BY idx_sessions_stopped_activity WHERE {closed_where} "
            f"ORDER BY started_at ASC, id ASC LIMIT ?"
        )
        rows = self._sql_read(sql, (*open_args, *closed_args, limit + 1), tx=tx)
        more = len(rows) > limit
        items = [_project_session_core(row) for row in rows[:limit]]
        next_cursor = (
            _cursor("sessions_overlapping", [items[-1]["started_at"], items[-1]["id"]]) if (more and items) else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.sessions_by_engine_session_id,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Exact lookup through idx_sessions_engine_session_id returning all matching 51-column non-secret session rows, excluding binding_sha256, ordered by id ascending.,
    # ]
    @_query
    def sessions_by_engine_session_id(self, engine_session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Sessions sharing one engine_session_id via idx_sessions_engine_session_id."""
        esid = _non_empty_str(engine_session_id, "engine_session_id")
        rows = self._sql_read(
            "SELECT * FROM sessions WHERE engine_session_id = ?",
            (esid,),
            tx=tx,
        )
        items = [_project_session_core(row) for row in sorted(rows, key=lambda r: r["id"])]
        return self._answer(items=items)

    # @beacon[
    #   id=engine-room@Room.session_chain,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Bounded nearest-first chain probe: executes one PK SELECT on sessions(id) per supplied id stopping at the first rowed session, returning {found: True, id, role, program, parent, socket} or {found: False}.,
    # ]
    @_query
    def session_chain(self, ids: Sequence[str], *, tx: Any = None) -> dict[str, Any]:
        """Walk a nearest-first sequence of session ids with one PK lookup per id until the first hit."""
        if isinstance(ids, (str, bytes, bytearray)) or not isinstance(ids, Sequence) or len(ids) == 0:
            raise ValueError("ids must be a non-empty sequence of non-empty strings")
        cleaned = [_non_empty_str(item, "ids entry") for item in ids]
        for candidate in cleaned:
            rows = self._sql_read(
                "SELECT id, role, program, parent, socket FROM sessions WHERE id = ?",
                (candidate,),
                tx=tx,
            )
            if rows:
                row = rows[0]
                return self._answer(
                    data={
                        "found": True,
                        "id": row["id"],
                        "role": row["role"],
                        "program": row["program"],
                        "parent": row["parent"],
                        "socket": row["socket"],
                    }
                )
        return self._answer(data={"found": False})

    # @beacon[
    #   id=engine-room@Room.session_owes_work,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Verify session existence by PK sessions(id) (absent refuses not_found), then delegate directly to engine.state.sessions.owes_work over bounded partial indexes without duplicating SQL.,
    # ]
    @_query
    def session_owes_work(self, session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Whether one existing session still owes work, delegated directly to engine.state.sessions.owes_work."""
        sid = _non_empty_str(session_id, "session_id")

        def run(reader: Any, owes_reader: Any) -> dict[str, Any]:
            rows = self._sql_read("SELECT id FROM sessions WHERE id = ?", (sid,), tx=reader)
            if not rows:
                return self._answer(error=("not_found", f"session not found: {sid}"))
            owes = self._owes_work(owes_reader, sid)
            return self._answer(data={"session": sid, "owes_work": owes})

        if tx is not None:
            return run(tx, tx)
        with self.store.read_snapshot() as snap:
            return run(snap, _SnapshotTx(snap))

    # ------------------------------------------------------------------ 2c-hooks core-hook Room readers & state watch

    # @beacon[
    #   id=engine-room@Room.open_state_watch,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Arm-before-read kernel directory inotify watch (simplified CH-F3-1; zero poll, zero R36C-1): refuses in-memory stores with RoomWatchError, ensures 0-byte state.wake, watches store_dir for state.wake IN_ATTRIB and db/wal IN_CLOSE_WRITE (catching SIGKILL after WAL commit), raises RoomWatchError on dir delete/move/unwatch, and holds zero SQLite transaction or lock.,
    # ]
    def open_state_watch(self) -> _StateWatch:
        """Open a kernel directory-scoped inotify watch for file-backed store state commits."""
        if self.store.path is None:
            raise RoomWatchError("open_state_watch requires a file-backed store (in-memory stores are unsupported)")
        store_dir = self.store.path.parent
        wake_path = store_dir / "state.wake"
        try:
            init_fd = os.open(wake_path, os.O_CREAT | os.O_RDONLY | os.O_CLOEXEC, 0o644)
            os.close(init_fd)
        except OSError as err:
            raise RoomWatchError(f"cannot ensure {wake_path}: {err}") from err

        lib = _libc_inotify()
        in_fd = int(lib.inotify_init1(_IN_CLOEXEC | _IN_NONBLOCK))
        if in_fd < 0:
            err_no = ctypes.get_errno()
            raise RoomWatchError(f"inotify_init1 failed: {os.strerror(err_no)}")
        mask = _IN_ATTRIB | _IN_CLOSE_WRITE | _IN_DELETE_SELF | _IN_MOVE_SELF
        wd = int(lib.inotify_add_watch(in_fd, os.fsencode(store_dir), mask))
        if wd < 0:
            err_no = ctypes.get_errno()
            try:
                os.close(in_fd)
            except OSError:
                pass
            raise RoomWatchError(f"inotify_add_watch({store_dir}) failed: {os.strerror(err_no)}")
        db_name = self.store.path.name
        return _StateWatch(
            in_fd,
            wd,
            store_dir,
            wake_name="state.wake",
            db_names=frozenset({db_name, f"{db_name}-wal"}),
        )

    def _resolve_answer_chain(
        self,
        reader: Any,
        root_id: int,
    ) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
        """Resolve answer:<root_id> and its full supersedes chain via idx_messages_key and idx_messages_supersedes."""
        initial = self._sql_read(
            "SELECT * FROM messages WHERE key = ?",
            (f"answer:{root_id}",),
            tx=reader,
        )
        if not initial:
            return {
                "initial_answer": None,
                "latest_answer": None,
                "chain": [],
                "chain_len": 0,
                "returned_only": False,
            }, None
        first_row = initial[0]
        if first_row["kind"] != "answer" or first_row["reply_to"] != root_id:
            return None, ("corrupt_answer_chain", f"initial key answer:{root_id} does not belong to ask M-{root_id}")
        first = _project_message(first_row)
        chain: list[dict[str, Any]] = [first]
        cur = first
        visited: set[int] = {int(cur["id"])}
        while True:
            sup_rows = self._sql_read(
                "SELECT * FROM messages WHERE supersedes = ? ORDER BY id ASC",
                (int(cur["id"]),),
                tx=reader,
            )
            if not sup_rows:
                break
            fresh = [_project_message(r) for r in sup_rows if int(r["id"]) not in visited]
            if not fresh:
                break
            non_returned = [item for item in fresh if item["state"] != "returned"]
            nxt = non_returned[-1] if non_returned else fresh[-1]
            visited.add(int(nxt["id"]))
            chain.append(nxt)
            cur = nxt
        latest = chain[-1]
        return {
            "initial_answer": chain[0],
            "latest_answer": latest,
            "chain": chain,
            "chain_len": len(chain),
            "returned_only": latest["state"] == "returned",
        }, None

    # @beacon[
    #   id=engine-room@Room.active_answer_for,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Resolves answer:<root_id> and its supersedes chain via _resolve_answer_chain (corrupt_answer_chain on kind/reply_to mismatch), returning the latest non-returned answer or not_found; paired with Room.answers_for and Room.ask_obligation.,
    # ]
    @_query
    def active_answer_for(self, root_id: int | str, *, tx: Any = None) -> dict[str, Any]:
        """Return the latest non-returned answer for ask `root_id`, or not_found."""
        rid = _parse_message_id(root_id)

        def run(reader: Any) -> dict[str, Any]:
            info, err = self._resolve_answer_chain(reader, rid)
            if err is not None:
                return self._answer(error=err)
            assert info is not None
            latest = info["latest_answer"]
            if latest is None or info["returned_only"]:
                return self._answer(error=("not_found", f"no answer for ask M-{rid}"))
            return self._answer(data=latest)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    @_query
    def answers_for(
        self,
        root_id: int | str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Return the answer chain for ask `root_id`, paged."""
        rid = _parse_message_id(root_id)
        lim = _limit(limit)
        start = self._id_cursor("answers_for", cursor)
        if start is None:
            start = 0
        elif start < 0:
            raise ValueError("invalid cursor for this question")

        def run(reader: Any) -> dict[str, Any]:
            info, err = self._resolve_answer_chain(reader, rid)
            if err is not None:
                return self._answer(error=err)
            assert info is not None
            chain = info["chain"]
            page = chain[start : start + lim]
            more = (start + lim) < len(chain)
            next_cursor = _cursor("answers_for", start + lim) if (more and page) else None
            return self._answer(items=page, more=more, cursor=next_cursor)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.recipient_disposition,
    #   slice_labels=opc-room-api,opc-mail,opc-data-questions,
    #   kind=ast,
    #   comment=Sole delivery-aware Room disposition reader delegating structural eligibility to engine.msg.worker.inspect_recipient and projecting active operations.flood_holds via FloodGuard.active_hold_summary (including empty piles): overrides non-terminal disposition to flood_held/flood_global_stop (deliverable_now=False, action_needed='release_flood_hold', preserving underlying blocking_state), validates recipient and delivery, projects holder_state and scheduled_period_s, and derives orthogonal last_turn_failed advisories solely from the unified Room._neon_turn / Room.session projection (duplicate Neon SQL deleted).,
    # ]
    @_query
    def recipient_disposition(
        self,
        target: str,
        *,
        delivery: str = "steer",
        live: bool = True,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Evaluate delivery-aware recipient disposition via inspect_recipient plus FloodGuard.active_hold_summary."""
        from .desk.fillers import ALLOWED_SCHEDULED_SEATS, _load_scheduled_seats
        from .msg import vocab, worker
        from .msg.flood import FloodGuard

        try:
            canonical_target = vocab.parse_recipient(target)
        except vocab.InvalidRecipient as err:
            raise ValueError(str(err)) from None
        if not isinstance(delivery, str) or delivery not in vocab.DELIVERIES:
            raise ValueError(f"delivery must be 'steer' or 'queue', got {delivery!r}")

        live_enabled = bool(live) and tx is None

        def run(reader: Any, work_reader: Any) -> dict[str, Any]:
            insp = worker.inspect_recipient(work_reader, canonical_target, delivery=delivery)
            disposition = insp["disposition"]
            if disposition in ("no_program", "no_session_row"):
                return self._answer(error=("not_found", f"{disposition}: {canonical_target}"))

            flood_hold = FloodGuard.active_hold_summary(work_reader, canonical_target)
            deliverable_now = insp["deliverable_now"]
            blocking_state = insp["blocking_state"]
            action_needed = insp["action_needed"]
            if flood_hold is not None and disposition not in (
                "program_sealed",
                "lifecycle_not_recorded",
                "target_deleted",
            ):
                blocking_state = disposition if disposition != "deliverable" else None
                disposition = "flood_global_stop" if flood_hold["scope"] == "global" else "flood_held"
                deliverable_now = False
                action_needed = "release_flood_hold"

            holder_row = insp["holder_row"]
            holder_state = (
                self._project_session_view(
                    holder_row,
                    reader=reader,
                    live_enabled=live_enabled,
                    include_opencode_messages=live_enabled,
                )
                if holder_row is not None
                else None
            )

            scheduled_period_s: int | None = None
            if insp["target_kind"] == "standing_seat" and canonical_target in ALLOWED_SCHEDULED_SEATS:
                schedule = _load_scheduled_seats()
                scheduled_period_s = schedule.get(canonical_target)

            advisories: list[str] = []
            if holder_state is not None and holder_state.get("purge_state") != "purged":
                lto = holder_state.get("last_turn_outcome")
                if not live_enabled and holder_row is not None and holder_state.get("engine") == "antigravity":
                    _, lto = self._neon_turn(
                        holder_row,
                        holder_state["process"],
                        reader=reader,
                        include_outcome_when_not_alive=True,
                    )
                if lto == "failed" or (isinstance(lto, Mapping) and lto.get("outcome") == "failed"):
                    advisories.append("last_turn_failed")

            return self._answer(
                data={
                    "target": insp["target"],
                    "target_kind": insp["target_kind"],
                    "delivery": insp["delivery"],
                    "disposition": disposition,
                    "blocking_state": blocking_state,
                    "deliverable_now": deliverable_now,
                    "action_needed": action_needed,
                    "program": insp["program"],
                    "program_lifecycle": insp["program_lifecycle"],
                    "holder": insp["holder"],
                    "holder_state": holder_state,
                    "scheduled_period_s": scheduled_period_s,
                    "advisories": advisories,
                    "flood_hold": flood_hold,
                }
            )

        if tx is not None:
            return run(tx, tx)
        with self.store.read_snapshot() as snap:
            return run(snap, _SnapshotTx(snap))

    # @beacon[
    #   id=engine-room@Room.flood_status,
    #   slice_labels=opc-room-api,opc-mail,
    #   kind=ast,
    #   comment=Single read-only snapshot projection of operations.flood_holds (global_hold, held_recipients with live waiting breakdowns, top_waiting_recipients when global_hold is held, thresholds); absent flood_holds table fails closed with unknown_coverage via @_query.,
    # ]
    @_query
    def flood_status(self, *, tx: Any = None) -> dict[str, Any]:
        """Read-only snapshot of Keeper flood holds (`operations.flood_holds`) and live pile breakdowns."""
        from .msg.flood import GLOBAL_RECIPIENTS_LIMIT, GLOBAL_TARGET, PER_RECIPIENT_LIMIT

        def run(reader: Any) -> dict[str, Any]:
            g_rows = self._sql_read(
                "SELECT * FROM flood_holds WHERE target = ?",
                (GLOBAL_TARGET,),
                tx=reader,
            )
            global_hold = dict(g_rows[0]) if g_rows else None
            held_rows = self._sql_read(
                "SELECT * FROM flood_holds WHERE state = 'held' ORDER BY target ASC",
                (),
                tx=reader,
            )
            held_recipients: list[dict[str, Any]] = []
            for hrow in held_rows:
                tgt = str(hrow["target"])
                if tgt == GLOBAL_TARGET:
                    continue
                agg = self._sql_read(
                    'SELECT COUNT(*) AS cnt, MIN(id) AS min_id, MAX(id) AS max_id '
                    'FROM messages INDEXED BY idx_messages_to_state_id '
                    'WHERE "to" = ? AND state = \'waiting\' AND kind != \'away\'',
                    (tgt,),
                    tx=reader,
                )[0]
                sk_rows = self._sql_read(
                    'SELECT sender, kind, COUNT(*) AS cnt '
                    'FROM messages INDEXED BY idx_messages_to_state_id '
                    'WHERE "to" = ? AND state = \'waiting\' AND kind != \'away\' '
                    "GROUP BY sender, kind ORDER BY cnt DESC, sender ASC, kind ASC LIMIT 10",
                    (tgt,),
                    tx=reader,
                )
                held_recipients.append(
                    {
                        **dict(hrow),
                        "remaining_waiting": int(agg["cnt"]),
                        "min_message_id": int(agg["min_id"]) if agg["min_id"] is not None else None,
                        "max_message_id": int(agg["max_id"]) if agg["max_id"] is not None else None,
                        "top_senders": [
                            {"sender": r["sender"], "kind": r["kind"], "count": int(r["cnt"])}
                            for r in sk_rows
                        ],
                    }
                )

            top_waiting_recipients: list[dict[str, Any]] = []
            total_waiting: int | None = None
            if global_hold is not None and global_hold["state"] == "held":
                total_waiting = int(
                    self._sql_read(
                        "SELECT COUNT(*) AS cnt FROM messages INDEXED BY idx_messages_state "
                        "WHERE state = 'waiting' AND kind != 'away'",
                        (),
                        tx=reader,
                    )[0]["cnt"]
                )
                top_rows = self._sql_read(
                    'SELECT "to", COUNT(*) AS cnt, MIN(id) AS min_id, MAX(id) AS max_id '
                    "FROM messages INDEXED BY idx_messages_state "
                    "WHERE state = 'waiting' AND kind != 'away' "
                    'GROUP BY "to" ORDER BY cnt DESC, "to" ASC LIMIT 10',
                    (),
                    tx=reader,
                )
                for tr in top_rows:
                    top_waiting_recipients.append(
                        {
                            "target": str(tr["to"]),
                            "waiting_count": int(tr["cnt"]),
                            "min_message_id": int(tr["min_id"]) if tr["min_id"] is not None else None,
                            "max_message_id": int(tr["max_id"]) if tr["max_id"] is not None else None,
                        }
                    )

            return self._answer(
                data={
                    "thresholds": {
                        "per_recipient_limit": PER_RECIPIENT_LIMIT,
                        "global_recipients_limit": GLOBAL_RECIPIENTS_LIMIT,
                    },
                    "global_hold": global_hold,
                    "held_recipients": held_recipients,
                    "top_waiting_recipients": top_waiting_recipients,
                    "total_waiting": total_waiting,
                }
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.ask_obligation,
    #   slice_labels=opc-room-api,opc-mail,opc-data-questions,
    #   kind=ast,
    #   comment=Keep the seven ask-obligation priorities and their independent mail, coverage, custody and answer evidence. A qualifying recorded deleted-sender ruling supplies recorded_sender_deleted ahead of returned-answer evidence; native prompt replies are not semantic answers.,
    # ]
    @_query
    def ask_obligation(self, message_id: int | str, *, tx: Any = None) -> dict[str, Any]:
        """Return orthogonal mail state, coverage, custody, sender disposition, answer evidence, and Priority 1-7 obligation_state for an ask."""
        from .msg import vocab, worker

        mid = _parse_message_id(message_id)

        def run(reader: Any, work_reader: Any) -> dict[str, Any]:
            msg_rows = self._sql_read("SELECT * FROM messages WHERE id = ?", (mid,), tx=reader)
            if not msg_rows:
                return self._answer(error=("not_found", f"message not found: M-{mid}"))
            row = msg_rows[0]
            if row["carry_of"] is not None:
                root_rows = self._sql_read("SELECT * FROM messages WHERE id = ?", (int(row["carry_of"]),), tx=reader)
                if not root_rows:
                    return self._answer(error=("not_found", f"root message not found: M-{row['carry_of']}"))
                root = root_rows[0]
            else:
                root = row
            root_id = int(root["id"])
            if root["kind"] != "ask":
                return self._answer(
                    error=("invalid_argument", f"not_an_ask: message M-{root_id} has kind {root['kind']!r}, expected 'ask'")
                )

            carry_rows = self._sql_read(
                "SELECT * FROM messages WHERE carry_of = ? ORDER BY id DESC LIMIT 1",
                (root_id,),
                tx=reader,
            )
            latest_env = carry_rows[0] if carry_rows else root
            mail_state = {
                "state": latest_env["state"],
                "latest_message_id": int(latest_env["id"]),
                "passed_to": latest_env["passed_to"],
                "passed_seq": latest_env["passed_seq"],
                "passed_at": latest_env["passed_at"],
                "returned_why": latest_env["returned_why"],
            }

            env_state = latest_env["state"]
            covered: bool | None
            if env_state == "passed":
                if latest_env["passed_to"] is not None and latest_env["passed_seq"] is not None:
                    srows = self._sql_read(
                        "SELECT covered_seq FROM sessions WHERE id = ?",
                        (latest_env["passed_to"],),
                        tx=reader,
                    )
                    covered = (srows[0]["covered_seq"] >= latest_env["passed_seq"]) if srows else None
                else:
                    covered = False
            elif env_state in ("waiting", "passing"):
                covered = False
            else:
                covered = None

            relay_rows = self._sql_read(
                "SELECT to_seat FROM desk_relays INDEXED BY desk_relays_root "
                "WHERE root_message_id = ? ORDER BY seq DESC LIMIT 1",
                (root_id,),
                tx=reader,
            )
            custodian = relay_rows[0]["to_seat"] if relay_rows else root["to"]

            sender_disposition: str | None = None
            if root["sender"]:
                try:
                    sender_insp = worker.inspect_recipient(work_reader, root["sender"], delivery="steer")
                except vocab.InvalidRecipient:
                    sender_disposition = None
                else:
                    sender_disposition = sender_insp["disposition"]

            ans_info, ans_err = self._resolve_answer_chain(reader, root_id)
            if ans_err is not None:
                return self._answer(error=ans_err)
            assert ans_info is not None
            latest_answer = ans_info["latest_answer"]
            answer_id = int(latest_answer["id"]) if latest_answer is not None else None
            answer_state = latest_answer["state"] if latest_answer is not None else None
            answer_returned_why = latest_answer["returned_why"] if latest_answer is not None else None
            has_active_answer = latest_answer is not None and latest_answer["state"] != "returned"

            rec_rows = self._sql_read(
                "SELECT ruling_id FROM desk_rulings INDEXED BY desk_rulings_root "
                "WHERE root_message_id = ? AND deliver = 'recorded' AND found_answer_id IS NULL "
                "AND state NOT IN ('overruled', 'wiped') "
                "ORDER BY written_at_ms DESC, ruling_id DESC LIMIT 1",
                (root_id,),
                tx=reader,
            )
            recorded_ruling_id = rec_rows[0]["ruling_id"] if rec_rows else None

            # Normative Priority 1-7 precedence table ([ap:TDTYRZ] §3.6 / Tower B2):
            if root["state"] == "returned":
                obligation_state = "ask_returned"
            elif has_active_answer and latest_answer["state"] == "passed":
                obligation_state = "answered_passed"
            elif has_active_answer and latest_answer["state"] in ("waiting", "passing"):
                obligation_state = "answered_waiting"
            elif has_active_answer and latest_answer["state"] == "not known":
                obligation_state = "answer_not_known"
            elif (not has_active_answer) and recorded_ruling_id is not None:
                obligation_state = "recorded_sender_deleted"
            elif latest_answer is not None and recorded_ruling_id is None:
                obligation_state = "answer_returned"
            else:
                obligation_state = "unanswered"

            return self._answer(
                data={
                    "root_id": root_id,
                    "to": root["to"],
                    "sender": root["sender"],
                    "delivery": root["delivery"],
                    "created_at": root["created_at"],
                    "mail_state": mail_state,
                    "covered": covered,
                    "custodian": custodian,
                    "sender_disposition": sender_disposition,
                    "answer_id": answer_id,
                    "answer_state": answer_state,
                    "answer_returned_why": answer_returned_why,
                    "recorded_ruling_id": recorded_ruling_id,
                    "obligation_state": obligation_state,
                }
            )

        if tx is not None:
            return run(tx, tx)
        with self.store.read_snapshot() as snap:
            return run(snap, _SnapshotTx(snap))

    # @beacon[
    #   id=engine-room@Room.unanswered_asks,
    #   slice_labels=opc-room-api,opc-mail,
    #   kind=ast,
    #   comment=Own the existing bounded ask-page selection and its derived obligation filter in one snapshot. Reuse Room.messages keysets and the one Priority 1-7 ask_obligation implementation; retain cursor progress through filtered pages and both unanswered and answer_returned states.,
    # ]
    @_query
    def unanswered_asks(
        self, *, to: str | None = None, state: str | None = None, sender: str | None = None,
        wake: str | None = None, newest: bool = False, limit: int = 200,
        cursor: str | None = None, tx: Any = None,
    ) -> dict[str, Any]:
        """The existing merged ask page and obligation selection, now within one Room snapshot."""
        def run(reader: Any) -> dict[str, Any]:
            if state is not None or to is None:
                raw = self.messages(to=to, state=state, kind="ask", sender=sender, wake=wake,
                                    newest=newest, limit=limit, cursor=cursor, tx=reader)
                if not raw["ok"]:
                    return raw
                page_items = raw["items"]
                more, next_cursor = raw["has_more"], raw["next_cursor"]
            else:
                by_id = {}
                any_more = False
                for selected_state in ("waiting", "passing", "not known", "passed"):
                    part = self.messages(to=to, state=selected_state, kind="ask", sender=sender, wake=wake,
                                         newest=newest, limit=limit, cursor=cursor, tx=reader)
                    if not part["ok"]:
                        return part
                    any_more = any_more or part["has_more"]
                    by_id.update((int(item["id"]), item) for item in part["items"])
                merged = sorted(by_id.values(), key=lambda row: int(row["id"]), reverse=newest)
                more = len(merged) > limit or any_more
                page_items = merged[:limit]
                next_cursor = _cursor("messages", int(page_items[-1]["id"])) if more and page_items else None
            filtered = []
            work_reader = reader if hasattr(reader, "execute") else _SnapshotTx(reader)
            for item in page_items:
                obligation = self.ask_obligation(item["id"], tx=work_reader)
                if not obligation["ok"]:
                    return obligation
                data = obligation["data"]
                if data["obligation_state"] in ("unanswered", "answer_returned"):
                    filtered.append({**item, "obligation": data})
            return self._answer(items=filtered, more=more, cursor=next_cursor)
        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snapshot:
            return run(snapshot)

    @_query
    def recovery_work(self, session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Owed or due recovery work for one existing session, delegated directly to engine.state.sessions.recovery_work."""
        from .state.sessions import recovery_work as _sessions_recovery_work

        sid = _non_empty_str(session_id, "session_id")
        now_val = float(self.clock())

        def run(reader: Any, work_reader: Any) -> dict[str, Any]:
            rows = self._sql_read("SELECT id FROM sessions WHERE id = ?", (sid,), tx=reader)
            if not rows:
                return self._answer(error=("not_found", f"session not found: {sid}"))
            res = _sessions_recovery_work(work_reader, sid, now=now_val)
            return self._answer(data={"session": sid, **res})

        if tx is not None:
            return run(tx, tx)
        with self.store.read_snapshot() as snap:
            return run(snap, _SnapshotTx(snap))

    # @beacon[
    #   id=engine-room@Room.halt_recovery_session,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Single PK lookup on operations.halt_recovery_sessions(incident_id, session_id) for X-13 X21: validates non-empty strings, returns data or not_found, and fails closed unknown_coverage when halt_recovery_sessions table is absent (no table-existence probe).,
    # ]
    @_query
    def halt_recovery_session(
        self,
        incident_id: str,
        session_id: str,
        *,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Single PK lookup of one halt-recovery registration in operations.halt_recovery_sessions."""
        iid = _non_empty_str(incident_id, "incident_id")
        sid = _non_empty_str(session_id, "session_id")
        rows = self._sql_read(
            "SELECT incident_id, session_id, granted_by, granted_at "
            "FROM halt_recovery_sessions WHERE incident_id = ? AND session_id = ?",
            (iid, sid),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"halt recovery session not found: {iid}/{sid}"))
        return self._answer(data=dict(rows[0]))

    # @beacon[
    #   id=engine-room@Room.cutover,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=One-row PK lookup on cutover(id = 1) returning {boot_id, recorded_at} (omitting constant structural id) or not_found when absent.,
    # ]
    @_query
    def cutover(self, *, tx: Any = None) -> dict[str, Any]:
        """The singleton cutover record {boot_id, recorded_at}, or not_found."""
        rows = self._sql_read("SELECT boot_id, recorded_at FROM cutover WHERE id = 1", (), tx=tx)
        if not rows:
            return self._answer(error=("not_found", "cutover row is not recorded"))
        return self._answer(data={"boot_id": rows[0]["boot_id"], "recorded_at": rows[0]["recorded_at"]})

    # @beacon[
    #   id=engine-room@Room.message,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read one message by PK messages(id) (accepting int or M-<n>) through the declared message projection, or not_found when absent.,
    # ]
    @_query
    def message(self, message_id: int | str, *, tx: Any = None) -> dict[str, Any]:
        """Read one message by PK messages(id) through the declared message projection."""
        mid = _parse_message_id(message_id)
        rows = self._sql_read("SELECT * FROM messages WHERE id = ?", (mid,), tx=tx)
        if not rows:
            return self._answer(error=("not_found", f"message M-{mid} not found"))
        return self._answer(data=_project_message(rows[0]))

    # @beacon[
    #   id=engine-room@Room.message_by_key,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Exact lookup via UNIQUE idx_messages_key returning all 35 message columns (31 core + 4 F4 door/provenance) or not_found when absent.,
    # ]
    @_query
    def message_by_key(self, key: str, *, tx: Any = None) -> dict[str, Any]:
        """One message row (all 35 columns) by unique key via idx_messages_key."""
        target = _non_empty_str(key, "key")
        rows = self._sql_read("SELECT * FROM messages WHERE key = ?", (target,), tx=tx)
        if not rows:
            return self._answer(error=("not_found", f"message key not found: {target!r}"))
        return self._answer(data=_project_message(rows[0]))

    # @beacon[
    #   id=engine-room@Room.manager_away,
    #   slice_labels=opc-room-api,opc-away,
    #   kind=ast,
    #   comment=App/CLI status of the explicit hold: current mode, operation, away_since, held_count and arrived_since_release via the shared ManagerAway.is_held_now rule at self.clock() (matching ManagerAway.begin_catch_up), active descriptor and report by key, pending_batch_aliases via delivery_hold, pending release record via ManagerAway.pending_record, and control revision, control_id, control_sender and control_created_at (None when never held); no presence or deliverability inference.,
    # ]
    @_query
    def manager_away(self, *, tx: Any = None) -> dict[str, Any]:
        """Project explicit away and current control-revision facts through the shared hold predicates, in one read snapshot."""
        from .msg.away import ManagerAway

        now = float(self.clock())

        def run(reader):
            current = ManagerAway.current(reader)
            mode = current["mode"] if current is not None else "not_holding"
            operation = current["operation"] if current is not None else None
            descriptor = ManagerAway._descriptor(reader, operation) if mode == "catching_up" else None
            waiting = ManagerAway._waiting(reader)
            held_now = [row for row in waiting if ManagerAway.is_held_now(reader, row, now=now)]
            report = None
            if descriptor is not None:
                result = self.message_by_key(f"catch-up:{operation}", tx=reader)
                if result["ok"]:
                    report = {name: result["data"][name] for name in ("id", "state", "ref")}
                elif result["error"]["code"] != "not_found":
                    raise StoreError(result["error"]["message"])
            members = ManagerAway._member_ids(reader)
            return self._answer(data={
                "mode": mode, "operation": operation,
                "revision": int(current["revision"]) if current is not None else None,
                "control_id": int(current["id"]) if current is not None else None,
                "control_sender": str(current["sender"]) if current is not None else None,
                "control_created_at": float(current["created_at"]) if current is not None else None,
                "away_since": current["away_since"] if current is not None else None,
                "held_count": len(held_now),
                "through": descriptor["through"] if descriptor is not None else None,
                "member_count": len(descriptor["members"]) if descriptor is not None else 0,
                "report": report,
                "arrived_since_release": sum(
                    row["id"] > descriptor["through"] for row in held_now
                ) if descriptor is not None else 0,
                "pending_batch_aliases": sum(
                    row["kind"] == "carry" and row["id"] not in members
                    and ManagerAway.delivery_hold(reader, row) == "batch_alias_pending"
                    for row in waiting
                ),
                "record": ManagerAway.pending_record(reader),
            })
        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snapshot:
            return run(_SnapshotTx(snapshot))

    # @beacon[
    #   id=engine-room@Room.manager_away_batch,
    #   slice_labels=opc-room-api,opc-away,
    #   kind=ast,
    #   comment=One descriptor with each member's current state and passed_to; marks waiting former-primary concrete-address members as deferred_exact_session.,
    # ]
    @_query
    def manager_away_batch(self, operation: str, *, tx: Any = None) -> dict[str, Any]:
        """Read immutable release membership and current member outcomes without readdressing exact sessions."""
        from .msg.away import ManagerAway

        operation = _non_empty_str(operation, "operation")
        def run(reader):
            descriptor = ManagerAway._descriptor(reader, operation)
            if descriptor is None:
                return self._answer(error=("not_found", f"away batch not found: {operation}"))
            holder = ManagerAway._primary(reader)
            current_id = holder["id"] if holder is not None else None
            members = []
            for mid in descriptor["members"]:
                row = reader.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
                item = _project_message(row)
                item["disposition"] = (
                    "deferred_exact_session" if row["state"] == "waiting" and row["to"] not in ("role:primary", current_id)
                    else None
                )
                members.append(item)
            return self._answer(data={"descriptor": descriptor, "members": members})
        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snapshot:
            return run(_SnapshotTx(snapshot))

    # @beacon[
    #   id=engine-room@Room.messages,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Select messages through existing address/state, carry, ref, sender or exact record paths, including the exact recipient plus passed-to conjunction on its passed-to index. Native-id and record filters precede paging/projection; preserve away exclusions, defaults and no total-result cap.,
    # ]
    @_query
    def messages(
        self,
        *,
        to: str | None = None,
        wake: str | None = None,
        passed_to: str | None = None,
        state: str | None = None,
        kind: str | None = None,
        sender: str | None = None,
        carry_of: int | str | None = None,
        supersedes: int | str | None = None,
        ref: str | None = None,
        record: str | None = None,
        generation: int | None = None,
        after_seq: int | None = None,
        after_id: int | str | None = None,
        created_after: float | None = None,
        native_ids: Sequence[str] | None = None,
        native_id_required: str | None = None,
        is_carry: bool | None = None,
        newest: bool = False,
        limit: int | None = None,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Mail selection before projection, including exact recipient/passed-to, record and native-turn identities."""
        if state is not None and state not in _MESSAGE_STATES:
            raise ValueError(f"state must be one of {', '.join(_MESSAGE_STATES)}")
        if kind is not None and kind not in _MESSAGE_KINDS:
            raise ValueError(f"kind must be one of {', '.join(_MESSAGE_KINDS)}")
        if to is not None:
            to = _non_empty_str(to, "to")
        if wake is not None:
            wake = _non_empty_str(wake, "wake")
            if to is None:
                raise ValueError("messages(wake=...) requires to")
        if passed_to is not None:
            passed_to = _non_empty_str(passed_to, "passed_to")
            if wake is not None:
                raise ValueError("messages(wake=...) uses the to path, not the passed_to path")
        if sender is not None:
            sender = _non_empty_str(sender, "sender")
        if ref is not None:
            ref = _non_empty_str(ref, "ref")
        carry_of_id = _parse_message_id(carry_of) if carry_of is not None else None
        supersedes_id = _parse_message_id(supersedes) if supersedes is not None else None
        if generation is not None and (isinstance(generation, bool) or not isinstance(generation, int)):
            raise ValueError("generation must be an integer")
        if after_seq is not None and (isinstance(after_seq, bool) or not isinstance(after_seq, int) or after_seq < 0):
            raise ValueError("after_seq must be a non-negative integer")
        if created_after is not None:
            created_after = _finite_number(created_after, "created_after")
        native_selection = None
        if native_ids is not None:
            if isinstance(native_ids, (str, bytes)):
                raise ValueError("native_ids must be a sequence of non-empty strings")
            selected_ids = list(native_ids)
            if any(not isinstance(value, str) or not value for value in selected_ids):
                raise ValueError("native_ids must contain non-empty strings")
            selected_ids = list(dict.fromkeys(selected_ids))
            native_selection = json.dumps(selected_ids)
        if native_id_required not in (None, "not_null", "nonempty"):
            raise ValueError("native_id_required must be not_null or nonempty")
        if is_carry is not None and not isinstance(is_carry, bool):
            raise ValueError("is_carry must be bool or None")
        if limit is not None:
            limit = _limit(limit)
        if after_id is not None and cursor is not None:
            raise ValueError("pass either after_id or cursor, not both")
        cursor_id = self._id_cursor("messages", cursor)
        after_mid = _parse_message_id(after_id) if after_id is not None else None

        primaries = sum(x is not None for x in (passed_to, carry_of_id, supersedes_id, ref))
        primaries += int(to is not None and passed_to is None)
        if primaries > 1:
            raise ValueError(
                "conflicting primary selectors: choose at most one of passed_to, carry_of, supersedes, ref; "
                "to may accompany passed_to as its recipient filter, or be used alone "
                "(sender is a filter when combined with another primary)"
            )

        effective_newest = True if ref is not None else newest
        direction = "DESC" if effective_newest else "ASC"

        def extra_clauses(clauses: list[str], args: list[Any], *, include_sender: bool = True) -> None:
            if state not in _HISTORICAL_MESSAGE_STATES:
                clauses.append("kind != 'away'")
            if kind is not None:
                clauses.append("kind = ?")
                args.append(kind)
            if record is not None:
                clauses.append("record = ?")
                args.append(record)
            if passed_to is not None and to is not None:
                clauses.append('"to" = ?')
                args.append(to)
            if include_sender and sender is not None:
                clauses.append("sender = ?")
                args.append(sender)
            if generation is not None:
                clauses.append("generation = ?")
                args.append(generation)
            if after_seq is not None:
                clauses.append("passed_seq > ?")
                args.append(after_seq)
            if created_after is not None:
                clauses.append("created_at > ?")
                args.append(created_after)
            if native_selection is not None:
                clauses.append("native_id IN (SELECT value FROM json_each(?))")
                args.append(native_selection)
            if native_id_required is not None:
                clauses.append("native_id IS NOT NULL")
                if native_id_required == "nonempty":
                    clauses.append("native_id != ''")
            if is_carry is not None:
                clauses.append("carry_of IS NOT NULL" if is_carry else "carry_of IS NULL")
            if after_mid is not None:
                clauses.append("id > ?")
                args.append(after_mid)
            if cursor_id is not None:
                clauses.append("id < ?" if effective_newest else "id > ?")
                args.append(cursor_id)

        def finish(rows: list[sqlite3.Row]) -> dict[str, Any]:
            if limit is not None:
                more = len(rows) > limit
                selected = rows[:limit]
                items = [_project_message(r) for r in selected]
                next_cursor = _cursor("messages", items[-1]["id"]) if (more and items) else None
                return self._answer(items=items, more=more, cursor=next_cursor)
            items = [_project_message(r) for r in rows]
            return self._answer(items=items)

        # Path 1: to=
        if to is not None and passed_to is None:
            if wake is not None:
                if limit is None:
                    raise ValueError("messages(to=..., wake=...) requires a positive limit")
                if limit > 500:
                    raise ValueError("limit must be at most 500")
                clauses = ['"to" = ?', "wake = ?", "wake IS NOT NULL"]
                args = [to, wake]
                if state is not None:
                    clauses.append("state = ?")
                    args.append(state)
                extra_clauses(clauses, args)
                sql = (
                    "SELECT * FROM messages INDEXED BY idx_messages_to_wake_id WHERE "
                    + " AND ".join(clauses)
                    + f" ORDER BY id {direction} LIMIT ?"
                )
                args.append(limit + 1)
                return finish(self._sql_read(sql, args, tx=tx))

            if state is None:
                if not newest:
                    raise ValueError("messages(to=...) without state requires newest=True")

                def run_to_newest(reader: Any) -> dict[str, Any]:
                    best: sqlite3.Row | None = None
                    for st in _MESSAGE_STATES:
                        clauses = ['"to" = ?', "state = ?"]
                        args: list[Any] = [to, st]
                        extra_clauses(clauses, args)
                        found = self._sql_read(
                            "SELECT * FROM messages WHERE " + " AND ".join(clauses) + " ORDER BY id DESC LIMIT 1",
                            args,
                            tx=reader,
                        )
                        if found and (best is None or int(found[0]["id"]) > int(best["id"])):
                            best = found[0]
                    items = [_project_message(best)] if best is not None else []
                    return self._answer(items=items)

                if tx is not None:
                    return run_to_newest(tx)
                with self.store.read_snapshot() as snap:
                    return run_to_newest(snap)

            if state in _HISTORICAL_MESSAGE_STATES and limit is None:
                raise ValueError("historical message queries (passed/returned) require a positive limit")
            clauses = ['"to" = ?', "state = ?"]
            args = [to, state]
            extra_clauses(clauses, args)
            sql = "SELECT * FROM messages WHERE " + " AND ".join(clauses) + f" ORDER BY id {direction}"
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            return finish(self._sql_read(sql, args, tx=tx))

        # Path 2: passed_to=
        if passed_to is not None:
            if state is None:
                raise ValueError("messages(passed_to=...) requires state")
            if state in _HISTORICAL_MESSAGE_STATES and limit is None:
                raise ValueError("historical message queries (passed/returned) require a positive limit")
            if state == "passing":
                index_hint = "INDEXED BY idx_messages_passing_passed_to"
                clauses = ["passed_to = ?", "state = 'passing'"]
                args = [passed_to]
            else:
                index_hint = "INDEXED BY idx_messages_passed_to_state"
                clauses = ["passed_to = ?", "state = ?"]
                args = [passed_to, state]
            extra_clauses(clauses, args)
            sql = f"SELECT * FROM messages {index_hint} WHERE " + " AND ".join(clauses) + f" ORDER BY id {direction}"
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            return finish(self._sql_read(sql, args, tx=tx))

        # Path 3: carry_of=
        if carry_of_id is not None:
            def run_carry(reader: Any) -> dict[str, Any]:
                clauses = ["carry_of = ?"]
                args: list[Any] = [carry_of_id]
                if state is not None:
                    clauses.append("state = ?")
                    args.append(state)
                extra_clauses(clauses, args)
                if newest:
                    rows = self._sql_read(
                        "SELECT * FROM messages WHERE " + " AND ".join(clauses) + " ORDER BY id DESC LIMIT 1",
                        args,
                        tx=reader,
                    )
                    if rows:
                        return self._answer(items=[_project_message(rows[0])])
                    if cursor_id is None and after_mid is None:
                        root_clauses = ["id = ?"]
                        root_args: list[Any] = [carry_of_id]
                        if state is not None:
                            root_clauses.append("state = ?")
                            root_args.append(state)
                        extra_clauses(root_clauses, root_args)
                        root_rows = self._sql_read(
                            "SELECT * FROM messages WHERE " + " AND ".join(root_clauses),
                            root_args,
                            tx=reader,
                        )
                        if root_rows:
                            return self._answer(items=[_project_message(root_rows[0])])
                    return self._answer(items=[])
                sql = "SELECT * FROM messages WHERE " + " AND ".join(clauses) + " ORDER BY id ASC"
                if limit is not None:
                    sql += " LIMIT ?"
                    args.append(limit + 1)
                return finish(self._sql_read(sql, args, tx=reader))

            if tx is not None:
                return run_carry(tx)
            with self.store.read_snapshot() as snap:
                return run_carry(snap)

        # Path 4: supersedes=
        if supersedes_id is not None:
            clauses = ["supersedes = ?"]
            args = [supersedes_id]
            if state is not None:
                clauses.append("state = ?")
                args.append(state)
            extra_clauses(clauses, args)
            sql = "SELECT * FROM messages WHERE " + " AND ".join(clauses) + f" ORDER BY id {direction}"
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            return finish(self._sql_read(sql, args, tx=tx))

        # Path 5: ref= (D4-12 newest-first over partial index idx_messages_ref)
        if ref is not None:
            clauses = ["ref = ?", "ref IS NOT NULL"]
            args = [ref]
            if state is not None:
                clauses.append("state = ?")
                args.append(state)
            extra_clauses(clauses, args)
            sql = (
                "SELECT * FROM messages INDEXED BY idx_messages_ref WHERE "
                + " AND ".join(clauses)
                + " ORDER BY id DESC"
            )
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            return finish(self._sql_read(sql, args, tx=tx))

        # Path 6: sender= (CQ-U9-1 over idx_messages_sender_id)
        if sender is not None:
            clauses = ["sender = ?"]
            args = [sender]
            if state is not None:
                clauses.append("state = ?")
                args.append(state)
            extra_clauses(clauses, args, include_sender=False)
            sql = (
                "SELECT * FROM messages INDEXED BY idx_messages_sender_id WHERE "
                + " AND ".join(clauses)
                + f" ORDER BY id {direction}"
            )
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            return finish(self._sql_read(sql, args, tx=tx))

        # An exact recorded identity also bounds a historical question without an address.
        if record is not None:
            clauses, args = ["record IS NOT NULL"], []
            if state is not None:
                clauses.append("state = ?")
                args.append(state)
            extra_clauses(clauses, args)
            sql = "SELECT * FROM messages WHERE " + " AND ".join(clauses) + f" ORDER BY id {direction}"
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit + 1)
            return finish(self._sql_read(sql, args, tx=tx))

        # Path 7: active state alone
        if state is None:
            raise ValueError(
                "unbounded messages query refused: supply to, passed_to, carry_of, supersedes, ref, sender, or an active state"
            )
        if state not in _ACTIVE_MESSAGE_STATES:
            raise ValueError(
                "historical state queries (passed/returned) require to, passed_to, or sender (with a positive limit for to/passed_to)"
            )
        clauses = ["state = ?"]
        args = [state]
        extra_clauses(clauses, args)
        sql = "SELECT * FROM messages WHERE " + " AND ".join(clauses) + f" ORDER BY id {direction}"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit + 1)
        return finish(self._sql_read(sql, args, tx=tx))

    # @beacon[
    #   id=engine-room@Room.droppable_bodies,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Keyset-ordered retention candidates over idx_messages_drop_body, excluding kind away in every state. Requires a positive limit and preserves the body-present, passed/returned and after_id predicates; internal control and membership bodies are never candidates.,
    # ]
    @_query
    def droppable_bodies(self, *, limit: int, after_id: int = 0, tx: Any = None) -> dict[str, Any]:
        """Next batch of delivered-content bodies, excluding durable away state, via idx_messages_drop_body."""
        limit = _limit(limit)
        if isinstance(after_id, bool) or not isinstance(after_id, int) or after_id < 0:
            raise ValueError("after_id must be a non-negative integer")
        rows = self._sql_read(
            "SELECT * FROM messages INDEXED BY idx_messages_drop_body "
            "WHERE body IS NOT NULL AND state IN ('passed', 'returned') AND kind != 'away' AND id > ? "
            "ORDER BY id ASC LIMIT ?",
            (after_id, limit + 1),
            tx=tx,
        )
        more = len(rows) > limit
        items = [_project_message(row) for row in rows[:limit]]
        next_cursor = _cursor("droppable_bodies", items[-1]["id"]) if (more and items) else None
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.rings,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Bounded ring queries requiring waiter and/or waiting_on (refusing invalid_argument if neither): waiter seeks idx_messages_to_state_id for waiting rings, waiting_on seeks active rings via idx_messages_state matching gone:<S> or PK-resolved covered:<M> targets.,
    # ]
    @_query
    def rings(
        self,
        *,
        waiter: str | None = None,
        waiting_on: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Active ring rows filtered by waiter and/or waiting_on (never scanning historical messages)."""
        if waiter is None and waiting_on is None:
            raise ValueError("rings requires waiter or waiting_on")
        if waiter is not None:
            waiter = _non_empty_str(waiter, "waiter")
        if waiting_on is not None:
            waiting_on = _non_empty_str(waiting_on, "waiting_on")

        def matches_target(row: sqlite3.Row, target: str, reader: Any, msg_cache: dict[int, sqlite3.Row | None]) -> bool:
            wake = row["wake"] or ""
            if wake == f"gone:{target}":
                return True
            if wake.startswith("covered:"):
                raw_mid = wake[len("covered:"):].strip()
                try:
                    mid = _parse_message_id(raw_mid)
                except ValueError:
                    return False
                if mid not in msg_cache:
                    found = self._sql_read('SELECT "to", passed_to FROM messages WHERE id = ?', (mid,), tx=reader)
                    msg_cache[mid] = found[0] if found else None
                msg_row = msg_cache[mid]
                if msg_row is not None and (msg_row["to"] == target or msg_row["passed_to"] == target):
                    return True
            return False

        def run(reader: Any) -> dict[str, Any]:
            if waiter is not None:
                rows = self._sql_read(
                    'SELECT * FROM messages WHERE "to" = ? AND state = \'waiting\' AND kind = \'ring\' ORDER BY id ASC',
                    (waiter,),
                    tx=reader,
                )
            else:
                rows = self._sql_read(
                    "SELECT * FROM messages WHERE state IN ('waiting', 'passing') AND kind = 'ring' ORDER BY id ASC",
                    (),
                    tx=reader,
                )
            if waiting_on is not None:
                msg_cache: dict[int, sqlite3.Row | None] = {}
                rows = [row for row in rows if matches_target(row, waiting_on, reader, msg_cache)]
            items = [_project_message(row) for row in rows]
            return self._answer(items=items)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.trim_facts,
    #   slice_labels=opc-room-api,opc-data-map,opc-trim,
    #   kind=ast,
    #   comment=Bounded purge and trim facts for one session include live_state and last_activity_at, seat, process, program scope and indexed active Mail excluding away controls. Preserve rings, owed work, marks, purge and capture facts; missing source tables remain explicit unknown coverage.,
    # ]
    @_query
    def trim_facts(self, session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """First-class trim facts, with internal away records excluded from pending Mail and no absence guessed."""
        sid = _non_empty_str(session_id, "session_id")

        def run(reader: Any, owes_reader: Any) -> dict[str, Any]:
            rows = self._sql_read("SELECT * FROM sessions WHERE id = ?", (sid,), tx=reader)
            if not rows:
                return self._answer(error=("not_found", f"session not found: {sid}"))
            row = rows[0]
            proc_state = _session_process(row)
            holds_seat = bool(row["holds_seat"])
            seat = row["seat"]

            if row["program_kind"] == "program" and row["program"]:
                program_scope: tuple[str, str | None] = ("program", row["program"])
                prows = self._sql_read("SELECT lifecycle FROM programs WHERE id = ?", (row["program"],), tx=reader)
                program_lifecycle: str | None = (
                    prows[0]["lifecycle"] if (prows and prows[0]["lifecycle"] is not None) else "not_recorded"
                )
            elif row["program_kind"] == "freestanding":
                program_scope = ("freestanding", None)
                program_lifecycle = None
            else:
                program_scope = ("not_recorded", None)
                program_lifecycle = "not_recorded"

            has_active = bool(
                self._sql_read(
                    'SELECT 1 FROM messages WHERE "to" = ? AND kind != \'away\' AND state IN (\'waiting\', \'passing\', \'not known\') LIMIT 1',
                    (sid,),
                    tx=reader,
                )
            )
            if not has_active and holds_seat and seat:
                has_active = bool(
                    self._sql_read(
                        'SELECT 1 FROM messages WHERE "to" = ? AND kind != \'away\' AND state IN (\'waiting\', \'passing\', \'not known\') LIMIT 1',
                        (seat,),
                        tx=reader,
                    )
                )
            if not has_active:
                has_active = bool(
                    self._sql_read(
                        "SELECT 1 FROM messages INDEXED BY idx_messages_passing_passed_to "
                        "WHERE passed_to = ? AND state = 'passing' LIMIT 1",
                        (sid,),
                        tx=reader,
                    )
                )

            rings_res = self.rings(waiting_on=sid, tx=reader)
            if not rings_res["ok"]:
                return rings_res
            has_waiting_ring = bool(rings_res["items"])

            owes = self._owes_work(owes_reader, sid)

            star_res = self.marks(subject=f"session:{sid}", kind="star", limit=100, tx=reader)
            if not star_res["ok"]:
                return star_res
            keep_res = self.marks(subject=f"session:{sid}", kind="keep", limit=100, tx=reader)
            if not keep_res["ok"]:
                return keep_res
            mark_items = [*star_res["items"], *keep_res["items"]]
            if row["program"]:
                prog_star_res = self.marks(subject=f"program:{row['program']}", kind="star", limit=100, tx=reader)
                if not prog_star_res["ok"]:
                    return prog_star_res
                prog_keep_res = self.marks(subject=f"program:{row['program']}", kind="keep", limit=100, tx=reader)
                if not prog_keep_res["ok"]:
                    return prog_keep_res
                mark_items.extend(prog_star_res["items"])
                mark_items.extend(prog_keep_res["items"])
            marks_by_id = {int(item["id"]): item for item in mark_items}
            active_marks = [marks_by_id[mid] for mid in sorted(marks_by_id)]

            purge_rows = self._sql_read("SELECT * FROM purges WHERE target = ?", (sid,), tx=reader)
            purge_row = self._project_purge(purge_rows[0]) if purge_rows else None

            native_id = row["engine_session_id"] if row["engine"] == "antigravity" else sid
            if native_id is not None:
                use_rows = self._sql_read(
                    "SELECT * FROM purge_uses INDEXED BY purge_uses_active_idx "
                    "WHERE engine = ? AND source_native_id = ? AND state = 'active' "
                    "ORDER BY use_id ASC",
                    (row["engine"], native_id),
                    tx=reader,
                )
                active_uses = [self._project_purge_use(u) for u in use_rows]
            else:
                active_uses = []

            hc_rows = self._sql_read(
                "SELECT * FROM history_captures WHERE session_id = ?",
                (sid,),
                tx=reader,
            )
            history_capture_row = self._project_history_capture(hc_rows[0]) if hc_rows else None

            return self._answer(
                data={
                    "id": row["id"],
                    "holds_seat": holds_seat,
                    "covered_seq": row["covered_seq"],
                    "stop_kind": row["stop_kind"],
                    "live_state": row["live_state"],
                    "last_activity_at": row["last_activity_at"],
                    "engine": row["engine"],
                    "engine_session_id": row["engine_session_id"],
                    "transcript_path": row["transcript_path"],
                    "run_dir": row["run_dir"],
                    "run_scope": row["run_scope"],
                    "drained_generation": row["drained_generation"],
                    "generation": row["generation"],
                    "boot_id": row["boot_id"],
                    "process": proc_state,
                    "program_scope": program_scope,
                    "program_lifecycle": program_lifecycle,
                    "has_active_messages": has_active,
                    "has_waiting_ring": has_waiting_ring,
                    "owes_work": owes,
                    "marks": active_marks,
                    "purge": purge_row,
                    "purge_uses": active_uses,
                    "history_capture": history_capture_row,
                }
            )

        if tx is not None:
            return run(tx, tx)
        with self.store.read_snapshot() as snap:
            return run(snap, _SnapshotTx(snap))

    # ------------------------------------------------------------------ Retained: Allocator

    @staticmethod
    def _alloc_json(row: sqlite3.Row) -> dict[str, Any]:
        """Decode bounded allocator JSON columns whole in Python; corrupt JSON raises StoreError."""
        data = dict(row)
        for key in (
            "start_cmd_json",
            "window_ledger_json",
            "demand_exposure_json",
            "roles_json",
            "acting_on_json",
            "spend_seen_json",
            "login_stands_json",
            "closed_families_json",
            "credit_at_change_json",
            "line_credit_at_change_json",
            "detail_json",
        ):
            if isinstance(data.get(key), str):
                try:
                    data[key.removesuffix("_json")] = json.loads(data[key])
                except (TypeError, ValueError) as error:
                    raise StoreError(f"invalid allocator row: {key}: {error}") from error
        return data

    @staticmethod
    def _where(parts: Sequence[tuple[Any, ...]]) -> tuple[str, tuple[Any, ...]]:
        clauses: list[str] = []
        args: list[Any] = []
        for clause, value, *extra in parts:
            if value is None:
                continue
            clauses.append(clause)
            if value is not False:
                args.append(value)
                args.extend(extra)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(args)

    # @beacon[
    #   id=engine-room@allocator,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Read one program's alloc_program_policy row directly (program handle required; absent row returns not_found, absent table returns unknown_coverage); strips retired extra_seats, source, look fields and neon_validation_closed while keeping nullable columns null.,
    # ]
    @_query
    def allocator(self, program: str) -> dict[str, Any]:
        """One program's kept alloc_program_policy row; requires a canonical [ap:CORE] program handle."""
        pid = _ap_handle(program)
        rows = self.store.read("SELECT * FROM alloc_program_policy WHERE program = ?", (pid,))
        if not rows:
            return self._answer(error=("not_found", f"allocator policy not found for {pid}"))
        row = rows[0]
        try:
            closed = json.loads(row["closed_families"]) if row["closed_families"] is not None else None
            role_seats = json.loads(row["role_seats"]) if row["role_seats"] is not None else None
        except (TypeError, ValueError) as error:
            raise StoreError(f"invalid allocator policy JSON for {pid}: {error}") from error
        return self._answer(
            data={
                "program": row["program"],
                "state": row["state"],
                "closed_families": closed,
                "role_seats": role_seats,
                "lines_cap": row["lines_cap"],
                "line_summary": row["line_summary"],
                "updated_by": row["updated_by"],
                "updated_at": row["updated_at"],
                "version": row["version"],
            }
        )

    # @beacon[
    #   id=engine-room@allocator_queue,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Read alloc_queue directly inside one read-only snapshot ordered by sort_order then queue_key, with an optional exact stored queue_key predicate selected before JSON projection; preserve removed-row, program and class choices and fail closed with unknown_coverage when alloc_queue is absent.,
    # ]
    @_query
    def allocator_queue(
        self,
        *,
        queue_key: str | None = None,
        program: str | None = None,
        class_name: str | None = None,
        include_removed: bool = False,
    ) -> dict[str, Any]:
        """Typed allocator queue rows; exact queue_key/program/class selection precedes JSON projection; an absent alloc_queue table refuses unknown_coverage."""
        pid = _ap_handle(program) if program is not None else None
        with self.store.read_snapshot() as snap:
            where, args = self._where((
                ("queue_key=?", queue_key),
                ("program=?", pid),
                ("state!='removed'", False if not include_removed else None),
                ("class=?", str(class_name) if class_name is not None else None),
            ))
            rows = [
                self._alloc_json(r)
                for r in snap.read("SELECT * FROM alloc_queue" + where + " ORDER BY sort_order, queue_key", args)
            ]
        return self._answer(items=rows)

    # @beacon[
    #   id=engine-room@allocator_holds,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Select holds by stored queue key/program/active facts before projection and read blockers only for those selected hold identities in the same snapshot. Preserve retired-field stripping and nullable owner_seat/created_by without synthesis; absent coverage stays explicit.,
    # ]
    @_query
    def allocator_holds(
        self,
        *,
        queue_key: str | None = None,
        program: str | None = None,
        active_only: bool = True,
    ) -> dict[str, Any]:
        """Selected allocator holds and only their blockers, preserving nullable owner fields and existing ordering."""
        pid = _ap_handle(program) if program is not None else None
        with self.store.read_snapshot() as snap:
            where, args = self._where((
                ("queue_key=?", queue_key),
                ("program=?", pid),
                ("state='active'", False if active_only else None),
            ))
            raw_rows = snap.read("SELECT * FROM alloc_holds" + where + " ORDER BY held_at DESC, hold_id", args)
            blockers: dict[str, list[str]] = {}
            for brow in snap.read(
                "SELECT hold_id, blocker_program FROM alloc_hold_blockers "
                "WHERE hold_id IN (SELECT value FROM json_each(?)) ORDER BY rowid",
                (json.dumps([row["hold_id"] for row in raw_rows]),),
            ):
                blockers.setdefault(brow["hold_id"], []).append(brow["blocker_program"])
        rows: list[dict[str, Any]] = []
        for raw in raw_rows:
            keys = raw.keys()
            item = self._alloc_json(raw)
            item.pop("owner_kind", None)
            item["owner_seat"] = raw["owner_seat"] if "owner_seat" in keys else None
            item["created_by"] = raw["created_by"] if "created_by" in keys else None
            item["blockers"] = blockers.get(item["hold_id"], [])
            rows.append(item)
        return self._answer(items=rows)

    # @beacon[
    #   id=engine-room@Room.allocator_spikes,
    #   slice_labels=opc-room-api,opc-allocator,
    #   kind=ast,
    #   comment=Select stored active/family spike membership before JSON hydration, retaining the existing global meaning of an empty recorded family relation. Attach program/family rows only for selected spike ids, with unchanged full defaults and starts-at/id ordering.,
    # ]
    @_query
    def allocator_spikes(self, *, active_only: bool = False, family: str | None = None) -> dict[str, Any]:
        """Stored spike membership before projection, with only the selected population's program/family metadata."""
        with self.store.read_snapshot() as snap:
            where, args = self._where((("state IN ('pending','late','started')", False if active_only else None),))
            if family is not None:
                where += (" AND " if where else " WHERE ") + (
                    "(NOT EXISTS (SELECT 1 FROM alloc_spike_families f WHERE f.spike_id = alloc_spikes.spike_id) "
                    "OR EXISTS (SELECT 1 FROM alloc_spike_families f "
                    "WHERE f.spike_id = alloc_spikes.spike_id AND f.family = ?))"
                )
                args += (family,)
            spikes = [
                self._alloc_json(r)
                for r in snap.read("SELECT * FROM alloc_spikes" + where + " ORDER BY starts_at, spike_id", args)
            ]
            selected_ids = json.dumps([row["spike_id"] for row in spikes])
            programs: dict[str, list[str]] = {}
            families: dict[str, list[str]] = {}
            for row in snap.read(
                "SELECT spike_id, program FROM alloc_spike_programs "
                "WHERE spike_id IN (SELECT value FROM json_each(?)) ORDER BY rowid", (selected_ids,),
            ):
                programs.setdefault(row["spike_id"], []).append(row["program"])
            for row in snap.read(
                "SELECT spike_id, family FROM alloc_spike_families "
                "WHERE spike_id IN (SELECT value FROM json_each(?)) ORDER BY rowid", (selected_ids,),
            ):
                families.setdefault(row["spike_id"], []).append(row["family"])
        rows = [
            {
                **spike,
                "programs": programs.get(spike["spike_id"], []),
                "families": families.get(spike["spike_id"], []),
            }
            for spike in spikes
        ]
        return self._answer(items=rows)

    # @beacon[
    #   id=engine-room@allocator_ladders,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Select raw scope/identity or the actual enabled global/overlay/program resolution population before ladder JSON and rung hydration. Preserve exact bound selectors, raw versions, three-tier override order and the existing retired-field/rung exclusions without another ladder inventory.,
    # ]
    @_query
    def allocator_ladders(
        self,
        *,
        scope_kind: str | None = None,
        ladder_id: str | None = None,
        program: str | None = None,
        overlay_scope: str | None = None,
        resolved: bool = False,
    ) -> dict[str, Any]:
        """Allocator scope and identity selection before hydration, preserving raw rows and resolved tier composition."""
        prog = _ap_handle(program) if program is not None else None
        with self.store.read_snapshot() as snap:
            where, args = self._where((
                ("scope_kind=?", scope_kind),
                ("ladder_id=?", ladder_id),
            ))
            if resolved:
                scope_clauses = ["(scope_kind = 'global' AND scope_key = '*')"]
                scope_args = []
                if overlay_scope is not None:
                    scope_clauses.append("(scope_kind = 'crunch_overlay' AND scope_key = ?)")
                    scope_args.append(overlay_scope)
                if prog is not None:
                    scope_clauses.append("(scope_kind = 'program' AND scope_key = ?)")
                    scope_args.append(prog)
                where += (" AND " if where else " WHERE ") + "(" + " OR ".join(scope_clauses) + ") AND enabled = 1"
                args += tuple(scope_args)
            else:
                if prog is not None:
                    where += (" AND " if where else " WHERE ") + "scope_kind = 'program' AND scope_key = ?"
                    args += (prog,)
                if overlay_scope is not None:
                    where += (" AND " if where else " WHERE ") + "scope_kind = 'crunch_overlay' AND scope_key = ?"
                    args += (overlay_scope,)
            ladders = [
                self._alloc_json(r)
                for r in snap.read("SELECT * FROM alloc_ladders" + where + " ORDER BY ladder_id", args)
            ]
            rung_where = " WHERE ladder_id IN (SELECT ladder_id FROM alloc_ladders" + where + ")" if where else ""
            rung_args = args if where else ()
            rungs = [
                dict(r)
                for r in snap.read(
                    "SELECT * FROM alloc_ladder_rungs" + rung_where + " ORDER BY ladder_id, tier, ordinal",
                    rung_args,
                )
                if r["tier"] != "company_facing"
            ]
        for ladder in ladders:
            ladder.pop("no_chinese", None)
        if not resolved:
            items = [
                {**row, "rungs": [rung for rung in rungs if rung["ladder_id"] == row["ladder_id"]]}
                for row in ladders
            ]
            return self._answer(items=items)

        tiers = ("preferred", "acceptable", "last_resort")
        views: dict[str, dict[str, Any]] = {}
        for kind_scope, key in (("global", "*"), ("crunch_overlay", overlay_scope), ("program", prog)):
            if key is None:
                continue
            for row in ladders:
                if row["scope_kind"] != kind_scope or row["scope_key"] != key or not row["enabled"]:
                    continue
                name = row["ladder_name"]
                entry = views.setdefault(name, {"ladder_name": name, "roles": [], **{t: [] for t in tiers}})
                found: dict[str, list[str]] = {t: [] for t in tiers}
                for rung in rungs:
                    if rung["ladder_id"] != row["ladder_id"]:
                        continue
                    if rung.get("banned"):
                        continue
                    if rung["tier"] in found:
                        found[rung["tier"]].append(rung["agent"])
                if kind_scope == "crunch_overlay":
                    for tier in tiers:
                        entry[tier] = found[tier]
                else:
                    row_roles = list(row.get("roles") or [])
                    entry.update(found)
                    if kind_scope == "global" or row_roles:
                        entry["roles"] = row_roles
        roles: dict[str, str] = {}
        for name, entry in views.items():
            for role in entry["roles"]:
                roles.setdefault(role, name)
        items = list(views.values())
        return self._answer(items=items, data={"ladders": views, "roles": roles, "items": items})

    # @beacon[
    #   id=engine-room@allocator_directives,
    #   slice_labels=opc-room-api,opc-allocator,opc-engine,
    #   kind=ast,
    #   comment=Keyset-paged directive selection by exact identity or program/look/disposition, limit, and opaque (created_at, directive_id) cursor in created_at DESC, directive_id ASC order with limit+1 lookahead, then reads seat metadata only for the returned page in the same snapshot.,
    # ]
    @_query
    def allocator_directives(
        self,
        *,
        directive_id: str | None = None,
        program: str | None = None,
        look_id: str | None = None,
        disposition: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged allocator directive revisions and only their normalized seat rungs."""
        limit = _limit(limit)
        after = self._real_text_cursor("allocator_directives", cursor)
        pid = _ap_handle(program) if program is not None else None
        parts: list[tuple[Any, ...]] = [
            ("directive_id=?", directive_id),
            ("program=?", pid),
            ("look_id=?", look_id),
            ("disposition=?", disposition),
        ]
        if after is not None:
            parts.append(("(created_at < ? OR (created_at = ? AND directive_id > ?))", after[0], after[0], after[1]))
        with self.store.read_snapshot() as snap:
            where, args = self._where(parts)
            raw = snap.read(
                "SELECT * FROM alloc_directives" + where + " ORDER BY created_at DESC, directive_id ASC LIMIT ?",
                (*args, _fetch_limit(limit)),
            )
            more = len(raw) > limit
            rows = [self._alloc_json(r) for r in raw[:limit]]
            seats: dict[str, list[dict[str, Any]]] = {}
            if rows or directive_id is not None:
                seat_where = "directive_id = ?" if directive_id is not None else "directive_id IN (SELECT value FROM json_each(?))"
                seat_args = (directive_id,) if directive_id is not None else (json.dumps([row["directive_id"] for row in rows]),)
                seat_rows = snap.read(
                    "SELECT * FROM alloc_directive_seats WHERE " + seat_where + " ORDER BY directive_id, rank_order",
                    seat_args,
                )
                for srow in seat_rows:
                    seats.setdefault(srow["directive_id"], []).append(dict(srow))
        rows = [{**row, "seats": seats.get(row["directive_id"], [])} for row in rows]
        next_cursor = (
            _cursor("allocator_directives", [rows[-1]["created_at"], rows[-1]["directive_id"]])
            if (more and rows)
            else None
        )
        return self._answer(items=rows, more=more, cursor=next_cursor)

    # ------------------------------------------------------------------ Retained: Desk v4 (F6 + kept readers)

    @staticmethod
    def _desk_limit(value: Any, *, max_limit: int = 500) -> int:
        lim = _limit(value)
        if lim > max_limit:
            raise ValueError(f"limit must be at most {max_limit}")
        return lim

    def _hydrate_desk_rulings(self, reader: Any, rows: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
        return hydrate_rulings(reader, rows)

    # @beacon[
    #   id=engine-room@Room.rulings,
    #   slice_labels=opc-room-api,opc-desk-rulings,
    #   kind=ast,
    #   comment=Read desk_rulings and its four child tables directly inside one read-only snapshot and hydrate via shared engine.desk.store.hydrate_rulings (batched answer_message_id/ruling_message_id lookup, honest not known on missing rows, real SQL errors refuse unknown_coverage) without instantiating Desk or reading retired mailbox tables.,
    # ]
    @_query
    def rulings(
        self,
        *,
        since: float | None = None,
        program: str | None = None,
        outcome: str | None = None,
        state: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Cursor-paged Desk rulings hydrated via shared engine.desk.store.hydrate_rulings."""
        limit = _limit(limit)
        after = _uncursor("rulings", cursor)
        if after is not None and not (
            isinstance(after, list) and len(after) == 2 and type(after[0]) is int and isinstance(after[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        where: list[str] = []
        args: list[Any] = []
        page_key = _ap_handle(program) if program is not None else None
        if since is not None:
            value = _finite_number(since, "since")
            where.append("r.written_at_ms >= ?")
            args.append(int(value * 1000) if value < 1e11 else int(value))
        if page_key is not None:
            where.append("r.program_ap = ?")
            args.append(page_key)
        if outcome is not None:
            where.append("r.outcome = ?")
            args.append(outcome)
        if state is not None:
            where.append("r.state = ?")
            args.append(state)
        if after is not None:
            where.append("(r.written_at_ms < ? OR (r.written_at_ms = ? AND r.ruling_id < ?))")
            args.extend((after[0], after[0], after[1]))
        sql = "SELECT r.* FROM desk_rulings r" + (f" WHERE {' AND '.join(where)}" if where else "")
        sql += " ORDER BY r.written_at_ms DESC, r.ruling_id DESC LIMIT ?"

        with self.store.read_snapshot() as snap:
            rows = snap.read(sql, (*args, limit + 1))
            more, page = len(rows) > limit, rows[:limit]
            items = self._hydrate_desk_rulings(snap, page)

        return self._answer(
            data={"count": len(items), "since": since, "program": page_key, "outcome": outcome, "state": state},
            items=items,
            more=more,
            cursor=_cursor("rulings", [int(page[-1]["written_at_ms"]), page[-1]["ruling_id"]]) if more else None,
        )

    @_query
    def desk_relay_for_root(self, root_id: int | str, *, tx: Any = None) -> dict[str, Any]:
        """Latest desk_relays custody row for root_id via desk_relays_root (0..1)."""
        rid = _parse_message_id(root_id)
        rows = self._sql_read(
            "SELECT * FROM desk_relays INDEXED BY desk_relays_root "
            "WHERE root_message_id = ? ORDER BY seq DESC LIMIT 1",
            (rid,),
            tx=tx,
        )
        return self._answer(data=dict(rows[0]) if rows else None)

    @_query
    def desk_relays_for_message(
        self,
        relay_msg_id: int | str,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged desk_relays rows delivered by relay_msg_id via desk_relays_relay_msg (id ASC)."""
        mid = _parse_message_id(relay_msg_id)
        lim = self._desk_limit(limit)
        after_id = self._id_cursor("desk_relays_for_message", cursor)
        clauses = ["relay_message_id = ?"]
        args: list[Any] = [mid]
        if after_id is not None:
            clauses.append("id > ?")
            args.append(after_id)
        rows = self._sql_read(
            f"SELECT * FROM desk_relays INDEXED BY desk_relays_relay_msg "
            f"WHERE {' AND '.join(clauses)} ORDER BY id ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        return self._answer(
            items=[dict(r) for r in page],
            more=more,
            cursor=_cursor("desk_relays_for_message", int(page[-1]["id"])) if more else None,
        )

    @_query
    def desk_run(self, run_id: str, *, tx: Any = None) -> dict[str, Any]:
        """One desk_runs row by PK (0..1)."""
        rid = _non_empty_str(run_id, "run_id")
        rows = self._sql_read("SELECT * FROM desk_runs WHERE run_id = ?", (rid,), tx=tx)
        return self._answer(data=dict(rows[0]) if rows else None)

    @_query
    def desk_open_runs(
        self,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged open desk_runs via desk_runs_open ((started_at ASC, run_id ASC))."""
        lim = self._desk_limit(limit)
        after = _uncursor("desk_open_runs", cursor)
        if after is not None and not (
            isinstance(after, list)
            and len(after) == 2
            and not isinstance(after[0], bool)
            and isinstance(after[0], (int, float))
            and math.isfinite(float(after[0]))
            and isinstance(after[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        clauses = ["state = 'open'"]
        args: list[Any] = []
        if after is not None:
            clauses.append("(started_at > ? OR (started_at = ? AND run_id > ?))")
            args.extend((float(after[0]), float(after[0]), after[1]))
        rows = self._sql_read(
            f"SELECT * FROM desk_runs INDEXED BY desk_runs_open "
            f"WHERE {' AND '.join(clauses)} ORDER BY started_at ASC, run_id ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        return self._answer(
            items=[dict(r) for r in page],
            more=more,
            cursor=_cursor("desk_open_runs", [float(page[-1]["started_at"]), page[-1]["run_id"]]) if more else None,
        )

    # @beacon[
    #   id=engine-room@Room.desk_open_run_for_session,
    #   slice_labels=opc-room-api,opc-desk-rulings,opc-program-core,
    #   kind=ast,
    #   comment=Indexed 0..1 lookup of a session's active open desk_runs row via UNIQUE desk_runs_open_session (works on active Tx or ReadSnapshot; fails closed with unknown_coverage when desk_runs is absent).,
    # ]
    @_query
    def desk_open_run_for_session(self, session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Sole open desk_runs row for desk_session via UNIQUE desk_runs_open_session (0..1)."""
        sid = _non_empty_str(session_id, "session_id")
        rows = self._sql_read(
            "SELECT * FROM desk_runs INDEXED BY desk_runs_open_session "
            "WHERE desk_session = ? AND state = 'open' LIMIT 1",
            (sid,),
            tx=tx,
        )
        return self._answer(data=dict(rows[0]) if rows else None)

    @_query
    def desk_run_items(
        self,
        run_id: str,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged desk_run_items for run_id via PK (root_message_id ASC)."""
        rid = _non_empty_str(run_id, "run_id")
        lim = self._desk_limit(limit)
        after_root = self._id_cursor("desk_run_items", cursor)
        clauses = ["run_id = ?"]
        args: list[Any] = [rid]
        if after_root is not None:
            clauses.append("root_message_id > ?")
            args.append(after_root)
        rows = self._sql_read(
            f"SELECT * FROM desk_run_items WHERE {' AND '.join(clauses)} "
            f"ORDER BY root_message_id ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        return self._answer(
            items=[dict(r) for r in page],
            more=more,
            cursor=_cursor("desk_run_items", int(page[-1]["root_message_id"])) if more else None,
        )

    @_query
    def desk_open_item_for_root(self, root_id: int | str, *, tx: Any = None) -> dict[str, Any]:
        """Sole open desk_run_items row for root_id via UNIQUE desk_run_items_open_root (0..1)."""
        rid = _parse_message_id(root_id)
        rows = self._sql_read(
            "SELECT * FROM desk_run_items INDEXED BY desk_run_items_open_root "
            "WHERE root_message_id = ? AND state = 'open' LIMIT 1",
            (rid,),
            tx=tx,
        )
        return self._answer(data=dict(rows[0]) if rows else None)

    @_query
    def desk_items_for_source(
        self,
        source_id: int | str,
        *,
        state: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged desk_run_items for source_id via immutable keyset desk_run_items_source."""
        sid = _parse_message_id(source_id)
        lim = self._desk_limit(limit)
        if state is not None and state not in ("open", "done", "released"):
            raise ValueError(f"invalid desk_run_items state: {state!r}")
        after = _uncursor("desk_items_for_source", cursor)
        if after is not None and not (
            isinstance(after, list) and len(after) == 2 and type(after[0]) is int and isinstance(after[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        clauses = ["source_message_id = ?"]
        args: list[Any] = [sid]
        if state is not None:
            clauses.append("state = ?")
            args.append(state)
        if after is not None:
            clauses.append("(root_message_id > ? OR (root_message_id = ? AND run_id > ?))")
            args.extend((after[0], after[0], after[1]))
        rows = self._sql_read(
            f"SELECT * FROM desk_run_items INDEXED BY desk_run_items_source "
            f"WHERE {' AND '.join(clauses)} ORDER BY root_message_id ASC, run_id ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        return self._answer(
            items=[dict(r) for r in page],
            more=more,
            cursor=_cursor("desk_items_for_source", [int(page[-1]["root_message_id"]), page[-1]["run_id"]]) if more else None,
        )

    @_query
    def desk_released_roots(
        self,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged currently-released roots (newest row released, no open/done item) via declared desk_run_items indexes."""
        lim = self._desk_limit(limit)
        after_root = self._id_cursor("desk_released_roots", cursor)
        clauses = [
            "r.state = 'released'",
            (
                "NOT EXISTS ("
                "SELECT 1 FROM desk_run_items o INDEXED BY desk_run_items_open_root "
                "WHERE o.root_message_id = r.root_message_id AND o.state = 'open'"
                ")"
            ),
            (
                "NOT EXISTS ("
                "SELECT 1 FROM desk_run_items d INDEXED BY desk_run_items_root_source "
                "WHERE d.root_message_id = r.root_message_id "
                "AND d.source_message_id = r.source_message_id "
                "AND d.state IN ('open', 'done')"
                ")"
            ),
            (
                "NOT EXISTS ("
                "SELECT 1 FROM desk_run_items newer INDEXED BY desk_run_items_root_source "
                "WHERE newer.root_message_id = r.root_message_id "
                "AND newer.run_id > r.run_id"
                ")"
            ),
        ]
        args: list[Any] = []
        if after_root is not None:
            clauses.insert(1, "r.root_message_id > ?")
            args.append(after_root)
        rows = self._sql_read(
            "SELECT r.root_message_id, r.source_message_id, r.run_id AS prior_released_run_id "
            "FROM desk_run_items r INDEXED BY desk_run_items_root_released "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY r.root_message_id ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        items = [
            {
                "root_message_id": int(r["root_message_id"]),
                "source_message_id": int(r["source_message_id"]),
                "prior_released_run_id": r["prior_released_run_id"],
            }
            for r in page
        ]
        return self._answer(
            items=items,
            more=more,
            cursor=_cursor("desk_released_roots", int(page[-1]["root_message_id"])) if more else None,
        )

    @_query
    def desk_item_status(
        self,
        root_id: int | str,
        source_id: int | str,
        *,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Single (root_id, source_id) Desk run-item status via declared desk_run_items indexes."""
        rid = _parse_message_id(root_id)
        sid = _parse_message_id(source_id)
        rows = self._sql_read(
            "SELECT "
            "EXISTS("
            "SELECT 1 FROM desk_run_items INDEXED BY desk_run_items_root_source "
            "WHERE root_message_id = ? AND source_message_id = ? AND state = 'done'"
            ") AS is_done, "
            "EXISTS("
            "SELECT 1 FROM desk_run_items INDEXED BY desk_run_items_root_source "
            "WHERE root_message_id = ? AND source_message_id = ? AND state = 'open'"
            ") AS is_open_for_source, "
            "("
            "SELECT run_id FROM desk_run_items INDEXED BY desk_run_items_open_root "
            "WHERE root_message_id = ? AND state = 'open' LIMIT 1"
            ") AS open_run_id, "
            "("
            "SELECT run_id FROM desk_run_items INDEXED BY desk_run_items_root_released "
            "WHERE root_message_id = ? AND state = 'released' ORDER BY run_id DESC LIMIT 1"
            ") AS prior_released_run_id",
            (rid, sid, rid, sid, rid, rid),
            tx=tx,
        )
        row = rows[0]
        return self._answer(
            data={
                "root_message_id": rid,
                "source_message_id": sid,
                "done": bool(row["is_done"]),
                "open_for_source": bool(row["is_open_for_source"]),
                "open_run_id": row["open_run_id"],
                "prior_released_run_id": row["prior_released_run_id"],
            }
        )

    # @beacon[
    #   id=engine-room@Room.desk_explanations_active,
    #   slice_labels=opc-room-api,opc-desk-rulings,
    #   kind=ast,
    #   comment=Select explanation-owed rulings through the existing written-time/id index and optional configured outcome-or-show-Dan selection before paging. None retains the full owed inventory; an empty selection returns no members.,
    # ]
    @_query
    def desk_explanations_active(
        self,
        *,
        selection: Sequence[str] | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Explanation-owed rulings with optional outcome-or-show-Dan selection before the immutable keyset."""
        lim = self._desk_limit(limit)
        after = _uncursor("desk_explanations_active", cursor)
        if after is not None and not (
            isinstance(after, list) and len(after) == 2 and type(after[0]) is int and isinstance(after[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        clauses = ["report_ap IS NULL"]
        args: list[Any] = []
        if selection is not None:
            selected = list(selection)
            clauses.append("(outcome IN (SELECT value FROM json_each(?)) OR (? AND show_dan = 1))")
            args.extend([json.dumps(selected), int("show_dan" in selected)])
        if after is not None:
            clauses.append("(written_at_ms > ? OR (written_at_ms = ? AND ruling_id > ?))")
            args.extend((after[0], after[0], after[1]))
        rows = self._sql_read(
            f"SELECT * FROM desk_rulings INDEXED BY desk_rulings_explain_owed "
            f"WHERE {' AND '.join(clauses)} ORDER BY written_at_ms ASC, ruling_id ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        return self._answer(
            items=[dict(r) for r in page],
            more=more,
            cursor=_cursor("desk_explanations_active", [int(page[-1]["written_at_ms"]), page[-1]["ruling_id"]]) if more else None,
        )

    @_query
    def desk_ruling(self, ruling_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Single hydrated Desk ruling by PK ruling_id (0..1)."""
        rid = _non_empty_str(ruling_id, "ruling_id")

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read("SELECT r.* FROM desk_rulings r WHERE r.ruling_id = ?", (rid,), tx=reader)
            if not rows:
                return self._answer(data=None)
            return self._answer(data=self._hydrate_desk_rulings(reader, rows)[0])

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    @_query
    def desk_seq_witness(self, seq: int, *, tx: Any = None) -> dict[str, Any]:
        """Immutable sequence witness {store_id, ruling_seq, chain_hash, head_chain_hash}."""
        if type(seq) is not int or seq < 0:
            raise ValueError("seq must be a non-negative integer")

        def run(reader: Any) -> dict[str, Any]:
            counters = {
                r["key"]: r
                for r in self._sql_read(
                    "SELECT key, value, text_value FROM desk_counters "
                    "WHERE key IN ('ruling_seq', 'ruling_chain_hash', 'store_id')",
                    tx=reader,
                )
            }
            wrows = self._sql_read("SELECT chain_hash FROM desk_seq_log WHERE seq = ?", (seq,), tx=reader)
            chain_hash = wrows[0]["chain_hash"] if wrows else ("0" * 64 if seq == 0 else None)
            store_id = counters["store_id"]["text_value"] if "store_id" in counters else None
            ruling_seq = int(counters["ruling_seq"]["value"]) if "ruling_seq" in counters else 0
            head_chain = counters["ruling_chain_hash"]["text_value"] if "ruling_chain_hash" in counters else None
            return self._answer(
                data={
                    "store_id": store_id,
                    "ruling_seq": ruling_seq,
                    "chain_hash": chain_hash,
                    "head_chain_hash": head_chain,
                }
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    @_query
    def desk_settled_since(
        self,
        since_ms: int,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged hydrated settled/going-ahead/decided rulings via desk_rulings_settled."""
        if type(since_ms) is not int:
            raise ValueError("since_ms must be an integer")
        lim = self._desk_limit(limit)
        after = _uncursor("desk_settled_since", cursor)
        if after is not None and not (
            isinstance(after, list) and len(after) == 2 and type(after[0]) is int and isinstance(after[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        clauses = [
            "r.outcome IN ('settled','going-ahead','decided')",
            "r.state != 'wiped'",
            "r.written_at_ms >= ?",
        ]
        args: list[Any] = [since_ms]
        if after is not None:
            clauses.append("(r.written_at_ms < ? OR (r.written_at_ms = ? AND r.ruling_id < ?))")
            args.extend((after[0], after[0], after[1]))
        sql = (
            f"SELECT r.* FROM desk_rulings r INDEXED BY desk_rulings_settled "
            f"WHERE {' AND '.join(clauses)} ORDER BY r.written_at_ms DESC, r.ruling_id DESC LIMIT ?"
        )

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(sql, (*args, lim + 1), tx=reader)
            more, page = len(rows) > lim, rows[:lim]
            items = self._hydrate_desk_rulings(reader, page)
            return self._answer(
                items=items,
                more=more,
                cursor=_cursor("desk_settled_since", [int(page[-1]["written_at_ms"]), page[-1]["ruling_id"]]) if more else None,
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    @_query
    def desk_history(
        self,
        *,
        since_ms: int | None = None,
        ruling_id: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Single-id or cursor-paged hydrated Desk history via desk_rulings_written_at."""
        lim = self._desk_limit(limit)
        if ruling_id is not None:
            rid = _non_empty_str(ruling_id, "ruling_id")
            if cursor is not None:
                raise ValueError("cursor cannot be combined with ruling_id")

            def run_one(reader: Any) -> dict[str, Any]:
                rows = self._sql_read("SELECT r.* FROM desk_rulings r WHERE r.ruling_id = ?", (rid,), tx=reader)
                items = self._hydrate_desk_rulings(reader, rows)
                return self._answer(items=items, more=False, cursor=None)

            if tx is not None:
                return run_one(tx)
            with self.store.read_snapshot() as snap:
                return run_one(snap)

        if since_ms is not None and type(since_ms) is not int:
            raise ValueError("since_ms must be an integer")
        after = _uncursor("desk_history", cursor)
        if after is not None and not (
            isinstance(after, list) and len(after) == 2 and type(after[0]) is int and isinstance(after[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        clauses: list[str] = []
        args: list[Any] = []
        if since_ms is not None:
            clauses.append("r.written_at_ms >= ?")
            args.append(since_ms)
        if after is not None:
            clauses.append("(r.written_at_ms < ? OR (r.written_at_ms = ? AND r.ruling_id < ?))")
            args.extend((after[0], after[0], after[1]))
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT r.* FROM desk_rulings r INDEXED BY desk_rulings_written_at{where_sql} "
            f"ORDER BY r.written_at_ms DESC, r.ruling_id DESC LIMIT ?"
        )

        def run_many(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(sql, (*args, lim + 1), tx=reader)
            more, page = len(rows) > lim, rows[:lim]
            items = self._hydrate_desk_rulings(reader, page)
            return self._answer(
                items=items,
                more=more,
                cursor=_cursor("desk_history", [int(page[-1]["written_at_ms"]), page[-1]["ruling_id"]]) if more else None,
            )

        if tx is not None:
            return run_many(tx)
        with self.store.read_snapshot() as snap:
            return run_many(snap)

    @_query
    def desk_changes_since(
        self,
        after_seq: int,
        *,
        limit: int = 200,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Incremental Desk ruling changes via UNIQUE desk_rulings_updated_seq."""
        if type(after_seq) is not int or after_seq < 0:
            raise ValueError("after_seq must be a non-negative integer")
        lim = self._desk_limit(limit)

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(
                "SELECT r.* FROM desk_rulings r INDEXED BY desk_rulings_updated_seq "
                "WHERE r.updated_seq > ? ORDER BY r.updated_seq ASC LIMIT ?",
                (after_seq, lim + 1),
                tx=reader,
            )
            more, page = len(rows) > lim, rows[:lim]
            counters = {
                r["key"]: r
                for r in self._sql_read(
                    "SELECT key, value, text_value FROM desk_counters WHERE key IN ('ruling_seq', 'store_id')",
                    tx=reader,
                )
            }
            head_seq = int(counters["ruling_seq"]["value"]) if "ruling_seq" in counters else 0
            end_seq = int(page[-1]["updated_seq"]) if page else head_seq
            wrows = self._sql_read("SELECT chain_hash FROM desk_seq_log WHERE seq = ?", (end_seq,), tx=reader)
            chain_hash = wrows[0]["chain_hash"] if wrows else ("0" * 64 if end_seq == 0 else None)
            store_id = counters["store_id"]["text_value"] if "store_id" in counters else None
            items = self._hydrate_desk_rulings(reader, page)
            return self._answer(
                data={
                    "items": items,
                    "end_seq": end_seq,
                    "chain_hash": chain_hash,
                    "store_id": store_id,
                    "has_more": more,
                },
                items=items,
                more=more,
                cursor=None,
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    @_query
    def desk_modes(
        self,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Paged desk_modes rows via PK scope ASC."""
        lim = self._desk_limit(limit)
        after_scope = self._text_cursor("desk_modes", cursor)
        clauses: list[str] = []
        args: list[Any] = []
        if after_scope is not None:
            clauses.append("scope > ?")
            args.append(after_scope)
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._sql_read(
            f"SELECT scope, bar_json, grill_mode, set_by, set_at_ms FROM desk_modes{where_sql} "
            f"ORDER BY scope ASC LIMIT ?",
            (*args, lim + 1),
            tx=tx,
        )
        more, page = len(rows) > lim, rows[:lim]
        items = [
            {
                "scope": r["scope"],
                "bar": json.loads(r["bar_json"]),
                "grill_mode": r["grill_mode"],
                "set_by": r["set_by"],
                "set_at_ms": int(r["set_at_ms"]),
            }
            for r in page
        ]
        return self._answer(
            items=items,
            more=more,
            cursor=_cursor("desk_modes", page[-1]["scope"]) if more else None,
        )

    # ------------------------------------------------------------------ Retained: Marks

    @staticmethod
    def _mark_item(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "subject": row["subject"],
            "kind": row["kind"],
            "value": row["value"],
            "meta": json.loads(row["meta_json"]),
            "set_at": float(row["set_at"]),
            "cleared_at": float(row["cleared_at"]) if row["cleared_at"] is not None else None,
            "version": int(row["version"]),
        }

    @staticmethod
    def _note_item(row: sqlite3.Row) -> dict[str, Any]:
        raw_meta = row["capture_meta_json"]
        return {
            "id": int(row["id"]),
            "subject": row["subject"],
            "subject_kind": row["subject_kind"],
            "subject_id": row["subject_id"],
            "text": row["text"],
            "capture_meta": json.loads(raw_meta) if raw_meta else None,
            "captured_sha256": row["captured_sha256"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "noted_at": float(row["noted_at"]) if row["noted_at"] is not None else None,
            "state": row["state"],
            "version": int(row["version"]),
        }

    @staticmethod
    def _part_item(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "seq": int(row["seq"]),
            "kind": row["kind"],
            "authorship_source": row["authorship_source"],
            "text": row["text"],
            "source_refs": json.loads(row["source_refs_json"]),
        }

    @staticmethod
    def _view_item(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "view_id": row["view_id"],
            "root_kind": row["root_kind"],
            "root_ref": row["root_ref"],
            "render_spec": json.loads(row["render_spec_json"]),
            "root_title": row["root_title"],
            "root_description": row["root_description"],
            "saved": bool(row["saved"]),
            "saved_at": float(row["saved_at"]) if row["saved_at"] is not None else None,
            "saved_device": row["saved_device"],
            "last_opened_at": float(row["last_opened_at"]) if row["last_opened_at"] is not None else None,
            "last_device": row["last_device"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "cleared_at": float(row["cleared_at"]) if row["cleared_at"] is not None else None,
            "version": int(row["version"]),
        }

    # @beacon[
    #   id=engine-room@Room.marks,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read mark_marks directly with id keysets and kind, exact subject, literal prefix or an exact subject set selected before hydration without normalizing stored identities. Empty sets stay empty and defaults stay complete; tag definitions and tx reads retain their contracts with no bind cap, cache or migration probe.,
    # ]
    @_query
    def marks(
        self,
        *,
        kind: str | None = None,
        subject: str | None = None,
        subject_prefix: str | None = None,
        subjects: Sequence[str] | None = None,
        include_cleared: bool = False,
        include_tag_defs: bool = False,
        limit: int = 20,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Marks selected by stored subject predicates before paging; an empty subject set stays empty."""
        limit = _limit(limit)
        after = self._id_cursor("marks", cursor)
        where: list[str] = []
        args: list[Any] = []
        if kind is not None:
            if not isinstance(kind, str) or not kind:
                raise ValueError("kind must be a non-empty string")
            where.append("kind=?")
            args.append(kind)
        if subject is not None:
            where.append("subject=?")
            args.append(subject)
        if subjects is not None:
            if isinstance(subjects, (str, bytes)):
                raise ValueError("subjects must be a sequence of non-empty strings")
            selected_subjects = list(subjects)
            if any(not isinstance(value, str) or not value for value in selected_subjects):
                raise ValueError("subjects must contain non-empty strings")
            selected_subjects = list(dict.fromkeys(selected_subjects))
            where.append("subject IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(selected_subjects))
        if subject_prefix is not None:
            if not isinstance(subject_prefix, str) or not subject_prefix:
                raise ValueError("subject_prefix must be a non-empty string")
            where.append("substr(subject, 1, ?)=?")
            args.extend((len(subject_prefix), subject_prefix))
        if not include_cleared:
            where.append("cleared_at IS NULL")
        if after is not None:
            where.append("id > ?")
            args.append(after)
        sql = "SELECT * FROM mark_marks" + (f" WHERE {' AND '.join(where)}" if where else "")
        rows = self._sql_read(sql + " ORDER BY id ASC LIMIT ?", (*args, limit + 1), tx=tx)
        more, selected = len(rows) > limit, rows[:limit]
        items = [self._mark_item(row) for row in selected]
        data = None
        if include_tag_defs:
            tag_rows = self._sql_read(
                "SELECT * FROM mark_tag_defs"
                + ("" if include_cleared else " WHERE cleared_at IS NULL")
                + " ORDER BY tag_id",
                (),
                tx=tx,
            )
            data = {
                "tag_defs": [
                    {
                        "tag_id": row["tag_id"],
                        "name": row["name"],
                        "color": row["color"],
                        "created_at": float(row["created_at"]),
                        "updated_at": float(row["updated_at"]),
                        "cleared_at": float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                        "version": int(row["version"]),
                    }
                    for row in tag_rows
                ]
            }
        return self._answer(
            data=data,
            items=items,
            more=more,
            cursor=_cursor("marks", items[-1]["id"]) if (more and items) else None,
        )

    # @beacon[
    #   id=engine-room@Room.mark_revisions,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read recorded mark_meta revisions directly with zero default-to-zero synthesis: refuses not_found when any explicitly requested kind/shard is absent (or when default kinds have no rows), and refuses unknown_coverage when mark_meta is absent.,
    # ]
    @_query
    def mark_revisions(self, kinds=None, *, shard: str | None = None) -> dict[str, Any]:
        """Read recorded mark_meta revisions; absent rows refuse not_found (never defaulted to zero)."""
        explicit_kinds = kinds is not None
        if not explicit_kinds:
            wanted_kinds = _DEFAULT_MARK_REVISION_KINDS
        else:
            if isinstance(kinds, (str, bytes)):
                raise ValueError("kinds must be an iterable of non-empty strings")
            try:
                wanted_kinds = tuple(kinds)
            except TypeError as error:
                raise ValueError("kinds must be an iterable of non-empty strings") from error
            if any(not isinstance(kind, str) or not kind for kind in wanted_kinds):
                raise ValueError("kinds must be an iterable of non-empty strings")
            if not wanted_kinds and shard is None:
                raise ValueError("kinds must be non-empty when shard is not given")
        if shard is not None and (not isinstance(shard, str) or not shard):
            raise ValueError("shard must be a non-empty string")
        keys = [f"rev:{kind}" for kind in wanted_kinds]
        if shard is not None:
            keys.append(f"rev:round-reads:{shard}")
        wanted = ["round_reads_since", *keys]
        values = {
            row["key"]: row["value"]
            for row in self.store.read(
                f"SELECT key, value FROM mark_meta WHERE key IN ({','.join('?' for _ in wanted)})",
                tuple(wanted),
            )
        }
        since_raw = values.get("round_reads_since")
        since = float(since_raw) if since_raw not in (None, "") else None
        if shard is not None and f"rev:round-reads:{shard}" not in values:
            return self._answer(error=("not_found", f"mark revision not recorded: rev:round-reads:{shard}"))
        if explicit_kinds:
            missing = [f"rev:{k}" for k in wanted_kinds if f"rev:{k}" not in values]
            if missing:
                return self._answer(error=("not_found", f"mark revision not recorded: {', '.join(missing)}"))
            revisions = {k: int(values[f"rev:{k}"]) for k in wanted_kinds}
        else:
            revisions = {k: int(values[f"rev:{k}"]) for k in wanted_kinds if f"rev:{k}" in values}
        if shard is not None:
            revisions[f"round-reads:{shard}"] = int(values[f"rev:round-reads:{shard}"])
        if not revisions:
            return self._answer(error=("not_found", "no mark revisions recorded in mark_meta"))
        return self._answer(data={"round_reads_since": since, "revisions": revisions})

    # @beacon[
    #   id=engine-room@Room.notes,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read mark_notes through the current explicit non-captured column list with standard filters and optional parts; absent tables or capture metadata columns report unknown_coverage with no legacy reader fallback.,
    # ]
    @_query
    def notes(
        self,
        *,
        subject: str | None = None,
        subject_kind: str | None = None,
        state: str = "live",
        include_empty: bool = False,
        include_parts: bool = False,
        subject_prefix: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Read current-schema note metadata without captured bodies; schema gaps remain unknown coverage."""
        limit = _limit(limit)
        if state not in ("live", "deleted", "all"):
            raise ValueError("state must be live, deleted or all")
        after = self._id_cursor("notes", cursor)
        where: list[str] = []
        args: list[Any] = []
        if state != "all":
            where.append("state=?")
            args.append(state)
        if subject is not None:
            where.append("subject=?")
            args.append(subject)
        if subject_kind is not None:
            where.append("subject_kind=?")
            args.append(subject_kind)
        if subject_prefix is not None:
            if not isinstance(subject_prefix, str) or not subject_prefix:
                raise ValueError("subject_prefix must be a non-empty string")
            where.append("substr(subject, 1, ?)=?")
            args.extend((len(subject_prefix), subject_prefix))
        if not include_empty:
            where.append("(state='deleted' OR length(trim(text)) > 0)")
        if after is not None:
            where.append("id > ?")
            args.append(after)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        tail = clause + " ORDER BY id ASC LIMIT ?"
        rows = self.store.read(f"SELECT {_MARK_NOTES_COLS_12} FROM mark_notes{tail}", (*args, limit + 1))
        more, selected = len(rows) > limit, rows[:limit]
        items = [self._note_item(row) for row in selected]
        if include_parts and items:
            ids = [item["id"] for item in items]
            parts: dict[int, list[dict[str, Any]]] = {}
            for row in self.store.read(
                f"SELECT * FROM mark_note_parts WHERE note_id IN ({','.join('?' for _ in ids)}) "
                "ORDER BY note_id, seq",
                tuple(ids),
            ):
                parts.setdefault(int(row["note_id"]), []).append(self._part_item(row))
            for item in items:
                item["parts"] = parts.get(item["id"], [])
        return self._answer(
            items=items,
            more=more,
            cursor=_cursor("notes", items[-1]["id"]) if (more and items) else None,
        )

    @_query
    def note(
        self,
        subject_kind: str,
        subject_id: str,
        *,
        include_parts: bool = True,
        include_captured: bool = False,
    ) -> dict[str, Any]:
        """One note by kind and id directly from mark_notes; captured body only when requested."""
        if not isinstance(subject_kind, str) or not subject_kind:
            raise ValueError("subject_kind must be a non-empty string")
        if not isinstance(subject_id, str) or not subject_id:
            raise ValueError("subject_id must be a non-empty string")
        rows = self.store.read(
            "SELECT * FROM mark_notes WHERE subject_kind=? AND subject_id=?",
            (subject_kind, subject_id),
        )
        if not rows:
            raise MarkNotFoundError(f"no note for {subject_kind}:{subject_id}")
        row = rows[0]
        data = self._note_item(row)
        if include_captured:
            data["captured"] = row["captured"]
        if include_parts:
            data["parts"] = [
                self._part_item(part)
                for part in self.store.read("SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq", (row["id"],))
            ]
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.note_versions,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read C8 note versions and history directly in one snapshot over mark_notes, mark_history, and mark_meta without migration probes; returns snapshotRevision None (never '0') when rev:<subject_kind> is absent and refuses unknown_coverage when mark_* tables are absent.,
    # ]
    @_query
    def note_versions(self, subject_kind: str, subject_id: str) -> dict[str, Any]:
        """Inlined read-only C8 note versions projection returning snapshotRevision=None when absent."""
        subject = subject_for_note(subject_kind, subject_id)
        entity_id = f"{subject_kind}:{subject_id}"
        with self.store.read_snapshot() as snap:
            rows = snap.read(
                "SELECT * FROM mark_notes WHERE subject_kind=? AND subject_id=?",
                (subject_kind, subject_id),
            )
            note = rows[0] if rows else None
            current = note["text"] if (note is not None and note["state"] == "live") else ""
            found = {note_version_id(current): current} if current else {}
            evidence: list[dict[str, Any]] = []
            history = snap.read(
                "SELECT * FROM mark_history WHERE entity_kind='note' AND entity_id IN (?,?) ORDER BY id ASC",
                (entity_id, subject),
            )
            for record in history:
                payload = json.loads(record["payload_json"]) if record["payload_json"] else {}
                evidence.append({
                    "id": int(record["id"]),
                    "action": record["action"],
                    "version": int(record["version"]),
                    "operation_id": record["operation_id"],
                    "payload": payload,
                    "recorded_at": float(record["recorded_at"]),
                })
                texts = [payload[k] for k in _NOTE_PAYLOAD_KEYS if isinstance(payload.get(k), str)]
                for attempt in payload.get("attempts") or ():
                    if isinstance(attempt, dict):
                        texts.extend(attempt[k] for k in _ATTEMPT_KEYS if isinstance(attempt.get(k), str))
                for txt in texts:
                    found.setdefault(note_version_id(txt), txt)
            revision = snap.read("SELECT value FROM mark_meta WHERE key=?", (f"rev:{subject_kind}",))
        data = {
            "schemaVersion": 1,
            "kind": subject_kind,
            "entityKey": to_wire(subject),
            "current": current,
            "snapshotRevision": revision[0]["value"] if revision else None,
            "versionCount": len(found),
            "versions": [{"id": vid, "text": txt} for vid, txt in found.items()],
            "evidence": evidence,
        }
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.views,
    #   slice_labels=opc-room-api,opc-marks,
    #   kind=ast,
    #   comment=Read saved and recent mark_views rows directly with standard limit and view_id keyset (cleared rows excluded); absent mark_views refuses unknown_coverage without migration probes.,
    # ]
    @_query
    def views(
        self,
        *,
        saved: bool | None = None,
        recent: bool = False,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Saved and/or recently opened view rows directly from mark_views."""
        limit = _limit(limit)
        after = self._text_cursor("views", cursor)
        where, args = ["cleared_at IS NULL"], []
        if saved is not None:
            where.append("saved=?")
            args.append(1 if saved else 0)
        if recent:
            where.append("last_opened_at IS NOT NULL")
        if after is not None:
            where.append("view_id > ?")
            args.append(after)
        rows = self.store.read(
            "SELECT * FROM mark_views WHERE " + " AND ".join(where) + " ORDER BY view_id ASC LIMIT ?",
            (*args, limit + 1),
        )
        more, selected = len(rows) > limit, rows[:limit]
        items = [self._view_item(row) for row in selected]
        return self._answer(
            items=items,
            more=more,
            cursor=_cursor("views", items[-1]["view_id"]) if (more and items) else None,
        )

    @_query
    def view(self, view_id: str) -> dict[str, Any]:
        """One view by view_id directly from mark_views."""
        if not isinstance(view_id, str) or not view_id:
            raise ValueError("view_id must be a non-empty string")
        rows = self.store.read("SELECT * FROM mark_views WHERE view_id=?", (view_id,))
        if not rows:
            raise MarkNotFoundError(f"no view {view_id}")
        return self._answer(data=self._view_item(rows[0]))

    @_query
    def mark_history(
        self,
        *,
        entity_kind: str | None = None,
        entity_id: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Newest mark_history rows first, directly from mark_history."""
        limit = _limit(limit)
        after = self._id_cursor("mark_history", cursor)
        where: list[str] = []
        args: list[Any] = []
        if entity_kind is not None:
            where.append("entity_kind=?")
            args.append(entity_kind)
        if entity_id is not None:
            where.append("entity_id=?")
            args.append(entity_id)
        if after is not None:
            where.append("id < ?")
            args.append(after)
        sql = "SELECT * FROM mark_history" + (f" WHERE {' AND '.join(where)}" if where else "")
        rows = self.store.read(sql + " ORDER BY id DESC LIMIT ?", (*args, limit + 1))
        more, selected = len(rows) > limit, rows[:limit]
        items = [
            {
                "id": int(row["id"]),
                "entity_kind": row["entity_kind"],
                "entity_id": row["entity_id"],
                "action": row["action"],
                "version": int(row["version"]),
                "operation_id": row["operation_id"],
                "payload": json.loads(row["payload_json"]),
                "recorded_at": float(row["recorded_at"]),
            }
            for row in selected
        ]
        return self._answer(
            items=items,
            more=more,
            cursor=_cursor("mark_history", items[-1]["id"]) if (more and items) else None,
        )

    # ------------------------------------------------------------------ Retained: Boom

    # @beacon[
    #   id=engine-room@Room.boom_request_run,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Select one request candidate by recorded program/account/configuration: prefer active work through its partial index, otherwise the newest failed completed-writer pending publication with a generation hash when refresh is false. Project only that winner through existing Boom helpers, never a history drain.,
    # ]
    @_query
    def boom_request_run(
        self, handle: str, *, account_key: str, model: str, effort: str, policy: str,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """One actual active or publication-recovery winner, using the existing run projection and vocabulary."""
        now = float(self.clock())
        with self.store.read_snapshot() as snapshot:
            resolved, error = _resolve_boom_program_inner(snapshot, handle)
            if error is not None:
                return self._answer(error=error)
            args = (resolved["program_uuid"], account_key, model, effort, policy)
            membership = "program_uuid = ? AND account_key = ? AND config_model = ? AND config_effort = ? AND config_policy = ?"
            rows = self._sql_read(
                "SELECT * FROM prog_boom_runs INDEXED BY prog_boom_runs_one_active WHERE " + membership
                + " AND state NOT IN ('ready', 'failed', 'cancelled') "
                "ORDER BY started_at DESC, run_id DESC LIMIT 1", args, tx=snapshot,
            )
            if not rows and not refresh:
                rows = self._sql_read(
                    "SELECT * FROM prog_boom_runs INDEXED BY prog_boom_runs_account_started WHERE " + membership
                    + " AND state = 'failed' AND writer_state = 'completed' AND publication_state = 'pending' "
                    "AND generation_sha256 IS NOT NULL AND generation_sha256 != '' "
                    "ORDER BY started_at DESC, run_id DESC LIMIT 1", args, tx=snapshot,
                )
            if not rows:
                return self._answer(data=None)
            row = rows[0]
            waiters = self._sql_read("SELECT * FROM prog_boom_waiters WHERE run_id = ?", (row["run_id"],), tx=snapshot)
            item = _project_boom_run(
                row, waiters=waiters, retry_eligibility=_boom_retry_eligibility(row["retry_eligible_at"], now),
            )
        return self._answer(data=item)

    # @beacon[
    #   id=engine-room@Room.resolve_boom_program,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Resolve one Boom program strictly from prog_boom_aliases and prog_boom_programs (zero legacy index fallback and zero migration probes); ambiguous hex prefix returns invalid_argument, miss returns not_found, absent tables return unknown_coverage.,
    # ]
    @_query
    def resolve_boom_program(self, handle: str) -> dict[str, Any]:
        """Resolve one Boom program strictly from prog_boom_aliases and prog_boom_programs."""
        with self.store.read_snapshot() as snapshot:
            data, error = _resolve_boom_program_inner(snapshot, handle)
        if error is not None:
            return self._answer(error=error)
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.boom,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Read unchanged standing defaults or one exact keyed Boom account and its own retry/publication facts; project real run/process facts and verify requested content off-snapshot through the single Boom verifier.,
    # ]
    @_query
    def boom(
        self, handle: str, *, include_runs: bool = False, body: bool = False,
        account_key: str | None = None,
    ) -> dict[str, Any]:
        """Standing defaults or one actual account; optional content verification runs off-snapshot."""
        if account_key is not None:
            account_key = _non_empty_str(account_key, "account_key")
        now = float(self.clock())
        with self.store.read_snapshot() as snapshot:
            resolved, error = _resolve_boom_program_inner(snapshot, handle)
            if error is not None:
                return self._answer(error=error)
            program_uuid = resolved["program_uuid"]
            programs = snapshot.read("SELECT * FROM prog_boom_programs WHERE program_uuid = ?", (program_uuid,))
            account_where = "is_standing = 1" if account_key is None else "account_key = ?"
            account_args = (program_uuid,) if account_key is None else (program_uuid, account_key)
            account_rows = snapshot.read(
                "SELECT * FROM prog_boom_accounts WHERE program_uuid = ? AND " + account_where,
                account_args,
            )
            latest_rows = snapshot.read(
                "SELECT * FROM prog_boom_runs WHERE program_uuid = ? AND " + account_where
                + " ORDER BY started_at DESC, run_id DESC LIMIT 1",
                account_args,
            )
            latest = latest_rows[0] if latest_rows else None
            latest_waiters = (
                snapshot.read("SELECT * FROM prog_boom_waiters WHERE run_id = ?", (latest["run_id"],))
                if latest is not None
                else []
            )
            recent = (
                snapshot.read(
                    "SELECT * FROM prog_boom_runs WHERE program_uuid = ? "
                    + ("AND account_key = ? " if account_key is not None else "")
                    + "ORDER BY started_at DESC, run_id DESC LIMIT 20",
                    account_args,
                )
                if include_runs
                else []
            )
            waiters_by_run: dict[str, list[sqlite3.Row]] = {}
            if recent:
                marks = ",".join("?" for _ in recent)
                for waiter in snapshot.read(
                    "SELECT * FROM prog_boom_waiters WHERE run_id IN (" + marks + ")",
                    tuple(item["run_id"] for item in recent),
                ):
                    waiters_by_run.setdefault(waiter["run_id"], []).append(waiter)
            answer_meta = None
            if body and account_rows and account_rows[0]["published_run_id"]:
                answer_meta = _boom_read_account_meta(snapshot, program_uuid, account_rows[0]["published_run_id"])
        account = account_rows[0] if account_rows else None
        body_text = None
        answer = None
        if answer_meta is not None:
            answer = Boom.verify_and_load_answer(answer_meta)
            if answer_meta["is_standing"]:
                body_text = answer["body"]
        data: dict[str, Any] = {
            "program_uuid": program_uuid,
            "program": resolved["program"],
            "aliases": resolved["aliases"],
            "source": resolved["source"],
            "program_record": dict(programs[0]) if programs else None,
            "account": dict(account) if account is not None else None,
            "latest_run": (
                _project_boom_run(
                    latest,
                    waiters=latest_waiters,
                    retry_eligibility=_boom_retry_eligibility(latest["retry_eligible_at"], now),
                )
                if latest is not None
                else None
            ),
            "retry_eligibility": _boom_retry_eligibility(
                account["retry_eligible_at"] if account is not None else None,
                now,
            ) if account is not None or account_key is None else None,
        }
        if account_key is not None and answer is not None:
            data["answer"] = answer
        if body_text is not None:
            data["body"] = body_text
        if include_runs:
            data["runs"] = [
                _project_boom_run(
                    item,
                    waiters=waiters_by_run.get(item["run_id"], ()),
                    retry_eligibility=_boom_retry_eligibility(item["retry_eligible_at"], now),
                )
                for item in recent
            ]
        return self._answer(data=data)

    # @beacon[
    #   id=engine-room@Room.boom_run,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Read one Boom run directly by run_id or operation_id with three-value owner_process and waiter_process_counts from read_process (no no_chinese), account retry_eligibility, and detail_json provenance; unknown id returns not_found and absent tables return unknown_coverage.,
    # ]
    @_query
    def boom_run(self, run_or_op_id: str) -> dict[str, Any]:
        """One Boom run by run_id or operation_id directly from prog_boom_* tables."""
        ident = _non_empty_str(run_or_op_id, "run_or_op_id")
        now = float(self.clock())
        with self.store.read_snapshot() as snapshot:
            rows = snapshot.read("SELECT * FROM prog_boom_runs WHERE run_id = ?", (ident,))
            operation_id = None
            if rows:
                op_rows = snapshot.read(
                    "SELECT operation_id FROM prog_boom_operations WHERE run_id = ? ORDER BY created_at DESC LIMIT 1",
                    (ident,),
                )
                operation_id = op_rows[0]["operation_id"] if op_rows else None
            else:
                rows = snapshot.read(
                    "SELECT r.*, o.operation_id AS _op_id FROM prog_boom_operations o "
                    "JOIN prog_boom_runs r ON r.run_id = o.run_id WHERE o.operation_id = ?",
                    (ident,),
                )
                operation_id = rows[0]["_op_id"] if rows else None
            if not rows:
                return self._answer(error=("not_found", f"no boom run or operation {ident!r}"))
            run = rows[0]
            waiters = snapshot.read("SELECT * FROM prog_boom_waiters WHERE run_id = ?", (run["run_id"],))
            account = snapshot.read(
                "SELECT retry_eligible_at FROM prog_boom_accounts WHERE program_uuid = ? AND account_key = ?",
                (run["program_uuid"], run["account_key"]),
            )
            retry_at = account[0]["retry_eligible_at"] if account else None
        return self._answer(
            data=_project_boom_run(
                run,
                waiters=waiters,
                operation_id=operation_id,
                retry_eligibility=_boom_retry_eligibility(retry_at, now),
            )
        )

    # @beacon[
    #   id=engine-room@Room.await_boom_runs,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Arm-before-read Linux inotify wait on 0-byte <store_dir>/boom.wake until every requested Boom run enters TERMINAL_STATES (ready, failed, cancelled): checks Store.check_reader_floors, holds zero read_snapshot or Store lock while blocking, handles IN_Q_OVERFLOW by re-reading, and raises RoomWatchError or BoomRunNotFoundError loudly with zero sleep or polling.,
    # ]
    def await_boom_runs(self, run_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Block via Linux inotify on <store_dir>/boom.wake until every requested Boom run is terminal."""
        if isinstance(run_ids, (str, bytes)) or not isinstance(run_ids, Sequence):
            raise ValueError("invalid_argument: run_ids must be a non-empty sequence of run ids")
        ordered: list[str] = []
        seen: set[str] = set()
        for raw in run_ids:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError(f"invalid_argument: run_id must be a non-empty string, got {raw!r}")
            rid = raw.strip()
            if rid not in seen:
                seen.add(rid)
                ordered.append(rid)
        if not ordered:
            raise ValueError("invalid_argument: run_ids must not be empty")

        self.store.check_reader_floors()
        if self.store.path is None:
            raise RoomWatchError("await_boom_runs requires a file-backed store (in-memory stores are unsupported)")

        wake_path = Path(self.store.path).parent / "boom.wake"
        try:
            init_fd = os.open(wake_path, os.O_CREAT | os.O_RDONLY | os.O_CLOEXEC, 0o644)
            os.close(init_fd)
        except OSError as err:
            raise RoomWatchError(f"cannot ensure {wake_path}: {err}") from err

        lib = _libc_inotify()
        in_fd = int(lib.inotify_init1(_IN_CLOEXEC))
        if in_fd < 0:
            err_no = ctypes.get_errno()
            raise RoomWatchError(f"inotify_init1 failed: {os.strerror(err_no)}")
        mask = _IN_ATTRIB | _IN_CLOSE_WRITE | _IN_DELETE_SELF | _IN_MOVE_SELF
        wd = int(lib.inotify_add_watch(in_fd, os.fsencode(wake_path), mask))
        if wd < 0:
            err_no = ctypes.get_errno()
            try:
                os.close(in_fd)
            except OSError:
                pass
            raise RoomWatchError(f"inotify_add_watch({wake_path}) failed: {os.strerror(err_no)}")

        try:
            finished: dict[str, dict[str, Any]] = {}
            pending: list[str] = list(ordered)
            while True:
                missing: list[str] = []
                still_pending: list[str] = []
                for rid in pending:
                    ans = self.boom_run(rid)
                    if not ans.get("ok"):
                        err_obj = ans.get("error") or {}
                        code = ans.get("code") or err_obj.get("code") or "unknown_coverage"
                        msg = ans.get("message") or err_obj.get("message") or f"boom_run({rid!r}) failed"
                        if code == "not_found":
                            missing.append(rid)
                            continue
                        raise StoreError(f"{code}: {msg}")
                    row = ans["data"]
                    if row.get("state") in _BOOM_TERMINAL_STATES:
                        finished[rid] = row
                    else:
                        still_pending.append(rid)
                if missing:
                    raise BoomRunNotFoundError(f"boom run not found: {', '.join(missing)}")
                if not still_pending:
                    return {rid: finished[rid] for rid in ordered}
                pending = still_pending

                # Zero read_snapshot(), zero SQLite transaction, and zero Store lock held while blocking.
                try:
                    buf = os.read(in_fd, 4096)
                except OSError as err:
                    raise RoomWatchError(f"inotify read failed on {wake_path}: {err}") from err
                if not buf:
                    raise RoomWatchError(f"inotify watch on {wake_path} returned EOF")
                offset = 0
                total = len(buf)
                while offset + _INOTIFY_EVENT_HDR.size <= total:
                    _wd, ev_mask, _cookie, name_len = _INOTIFY_EVENT_HDR.unpack_from(buf, offset)
                    offset += _INOTIFY_EVENT_HDR.size + name_len
                    if ev_mask & (_IN_DELETE_SELF | _IN_MOVE_SELF | _IN_IGNORED):
                        raise RoomWatchError(
                            f"boom wake doorbell {wake_path} was deleted, moved, or unwatched (mask=0x{ev_mask:x})"
                        )
                    # IN_Q_OVERFLOW, IN_ATTRIB, and IN_CLOSE_WRITE all trigger a full re-read pass.
        finally:
            try:
                os.close(in_fd)
            except OSError:
                pass

    # @beacon[
    #   id=engine-room@Room.boom_runs,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Page one program's Boom runs newest-first by (started_at, run_id) directly from prog_boom_* tables with three-value process projections (no no_chinese) and opaque boom_runs keyset cursor; absent tables refuse unknown_coverage.,
    # ]
    @_query
    def boom_runs(self, handle: str, *, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        """Page a program's Boom runs newest (started_at, run_id) first."""
        limit = _limit(limit)
        key = _uncursor("boom_runs", cursor)
        if key is not None and not (
            isinstance(key, list)
            and len(key) == 2
            and isinstance(key[0], (int, float))
            and not isinstance(key[0], bool)
            and isinstance(key[1], str)
        ):
            raise ValueError("invalid cursor for this question")
        now = float(self.clock())
        with self.store.read_snapshot() as snapshot:
            resolved, error = _resolve_boom_program_inner(snapshot, handle)
            if error is not None:
                return self._answer(error=error)
            where, args = ["program_uuid = ?"], [resolved["program_uuid"]]
            if key is not None:
                where.append("(started_at < ? OR (started_at = ? AND run_id < ?))")
                args.extend([float(key[0]), float(key[0]), key[1]])
            rows = snapshot.read(
                "SELECT * FROM prog_boom_runs WHERE "
                + " AND ".join(where)
                + " ORDER BY started_at DESC, run_id DESC LIMIT ?",
                (*args, limit + 1),
            )
            waiters_by_run: dict[str, list[sqlite3.Row]] = {}
            if rows:
                marks = ",".join("?" for _ in rows)
                for waiter in snapshot.read(
                    "SELECT * FROM prog_boom_waiters WHERE run_id IN (" + marks + ")",
                    tuple(item["run_id"] for item in rows),
                ):
                    waiters_by_run.setdefault(waiter["run_id"], []).append(waiter)
        more = len(rows) > limit
        items = [
            _project_boom_run(
                item,
                waiters=waiters_by_run.get(item["run_id"], ()),
                retry_eligibility=_boom_retry_eligibility(item["retry_eligible_at"], now),
            )
            for item in rows[:limit]
        ]
        next_cursor = _cursor("boom_runs", [items[-1]["started_at"], items[-1]["run_id"]]) if more else None
        return self._answer(
            data={"program_uuid": resolved["program_uuid"], "program": resolved["program"]},
            items=items,
            more=more,
            cursor=next_cursor,
        )

    # @beacon[
    #   id=engine-room@Room.boom_answer,
    #   slice_labels=opc-room-api,opc-boom,
    #   kind=ast,
    #   comment=Resolve exact run or record identity in one snapshot, then verify permanent content off-snapshot, including pruned records in the registered inventory; preserve actual errors and unknown managed metadata.,
    # ]
    @_query
    def boom_answer(self, program: str | None, key: str, *, root: Path | None = None) -> dict[str, Any]:
        """Detach exact answer identity and verify content after releasing the snapshot."""
        with self.store.read_snapshot() as snapshot:
            meta = _boom_read_account_meta(snapshot, program, key)
        verified = Boom.verify_and_load_answer(meta, root=root)
        return self._answer(data=verified)

    # ------------------------------------------------------------------ Retained: Fork reports & Prog

    @_query
    def fork_report(self, fork_session: str) -> dict[str, Any]:
        """One fork report and its seats_fork_programs rows directly from SQLite."""
        sid = _non_empty_str(fork_session, "fork_session")
        with self.store.read_snapshot() as snap:
            found = snap.read("SELECT * FROM seats_fork_reports WHERE fork_session = ?", (sid,))
            if not found:
                return self._answer(error=("not_found", f"fork report not found: {sid}"))
            report = dict(found[0])
            report["programs"] = [
                dict(item)
                for item in snap.read(
                    "SELECT seq, program_ap, disposition, note FROM seats_fork_programs "
                    "WHERE fork_session = ? ORDER BY seq",
                    (sid,),
                )
            ]
        return self._answer(data=report)

    # @beacon[
    #   id=engine-room@Room.fork_reports,
    #   slice_labels=opc-room-api,opc-engine,opc-fork-lane,
    #   kind=ast,
    #   comment=Keyset-paged read of seats_fork_reports (manager_session_num DESC, manager_session_sub ASC, reported_at DESC, fork_session ASC) and seats_fork_programs in two batched SELECTs inside one snapshot with limit+1 lookahead and zero table-presence probes; absent tables refuse unknown_coverage.,
    # ]
    @_query
    def fork_reports(
        self,
        *,
        manager_session_num: int | None = None,
        program_ap: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged newest fork reports with one batched read of seats_fork_programs."""
        limit = _limit(limit)
        after_raw = _uncursor("fork_reports", cursor)
        after: tuple[int, str, float, str] | None = None
        if after_raw is not None:
            if not (
                isinstance(after_raw, list)
                and len(after_raw) == 4
                and type(after_raw[0]) is int
                and isinstance(after_raw[1], str)
                and self._is_finite_real(after_raw[2])
                and isinstance(after_raw[3], str)
            ):
                raise ValueError("invalid cursor for this question")
            after = (after_raw[0], after_raw[1], float(after_raw[2]), after_raw[3])
        where: list[str] = []
        args: list[Any] = []
        if manager_session_num is not None:
            where.append("r.manager_session_num = ?")
            args.append(manager_session_num)
        if program_ap is not None:
            where.append("r.fork_session IN (SELECT fork_session FROM seats_fork_programs WHERE program_ap = ?)")
            args.append(_ap_handle(program_ap))
        if after is not None:
            where.append(
                "(r.manager_session_num < ? OR (r.manager_session_num = ? AND "
                "(r.manager_session_sub > ? OR (r.manager_session_sub = ? AND "
                "(r.reported_at < ? OR (r.reported_at = ? AND r.fork_session > ?))))))"
            )
            args.extend((after[0], after[0], after[1], after[1], after[2], after[2], after[3]))
        clause = " WHERE " + " AND ".join(where) if where else ""
        with self.store.read_snapshot() as snap:
            raw = snap.read(
                "SELECT r.* FROM seats_fork_reports r"
                + clause
                + " ORDER BY r.manager_session_num DESC, r.manager_session_sub ASC, r.reported_at DESC, r.fork_session ASC LIMIT ?",
                (*args, _fetch_limit(limit)),
            )
            more = len(raw) > limit
            items = [dict(row) for row in raw[:limit]]
            by_session: dict[str, list[dict[str, Any]]] = {item["fork_session"]: [] for item in items}
            if items:
                marks = ",".join("?" for _ in items)
                for row in snap.read(
                    "SELECT fork_session, seq, program_ap, disposition, note FROM seats_fork_programs "
                    "WHERE fork_session IN (" + marks + ") ORDER BY fork_session, seq",
                    tuple(by_session),
                ):
                    by_session[row["fork_session"]].append(
                        {k: row[k] for k in ("seq", "program_ap", "disposition", "note")}
                    )
            for item in items:
                item["programs"] = by_session[item["fork_session"]]
        next_cursor = (
            _cursor(
                "fork_reports",
                [
                    items[-1]["manager_session_num"],
                    items[-1]["manager_session_sub"],
                    items[-1]["reported_at"],
                    items[-1]["fork_session"],
                ],
            )
            if (more and items)
            else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.prog_records,
    #   slice_labels=opc-room-api,opc-engine,opc-program-core,
    #   kind=ast,
    #   comment=Read one program's prog_records rows directly as a keyset page (limit, opaque (program, kind, id) cursor, optional kind/open_only filters) with zero migration probes; absent prog_records refuses unknown_coverage.,
    # ]
    @_query
    def prog_records(
        self,
        program: str,
        *,
        kind: str | None = None,
        open_only: bool = False,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """One program's prog_records rows, oldest key first, keyset-paged directly from SQLite."""
        pid = _ap_handle(program)
        limit = _limit(limit)
        after = _uncursor("prog_records", cursor)
        if after is not None:
            if not (isinstance(after, list) and len(after) == 3 and all(isinstance(v, str) for v in after)):
                raise ValueError("invalid cursor for this question")
        where: list[str] = ["program = ?"]
        args: list[Any] = [pid]
        if kind is not None:
            if kind not in RECORD_KINDS:
                raise ValueError(f"{kind!r} is not a program record kind")
            where.append("kind = ?")
            args.append(kind)
        if open_only:
            where.append("ended_at IS NULL")
        if after is not None:
            first, second, third = after
            where.append("(program > ? OR (program = ? AND (kind > ? OR (kind = ? AND id > ?))))")
            args.extend([first, first, second, second, third])
        rows = self.store.read(
            "SELECT * FROM prog_records WHERE "
            + " AND ".join(where)
            + " ORDER BY program ASC, kind ASC, id ASC LIMIT ?",
            (*args, limit + 1),
        )
        more = len(rows) > limit
        items = [
            {
                "program": row["program"],
                "kind": row["kind"],
                "id": row["id"],
                "subkind": row["subkind"],
                "opened_at": row["opened_at"],
                "ended_at": row["ended_at"],
                "ending": row["ending"],
                "due_at": row["due_at"],
                "body": json.loads(row["body"]) if row["body"] else {},
                "updated_at": row["updated_at"],
                "version": row["version"],
                "open": row["ended_at"] is None,
            }
            for row in rows[:limit]
        ]
        next_cursor = (
            _cursor("prog_records", [items[-1]["program"], items[-1]["kind"], items[-1]["id"]])
            if (more and items)
            else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    def _query_owed_rows(
        self,
        reader: Any,
        *,
        program: str | None = None,
        state: str | None = None,
        actor: str | None = None,
        exclude_action_kinds: Sequence[str] = (),
        limit: int = 20,
        after: tuple[str, float, str] | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        count = _limit(limit)
        where: list[str] = []
        args: list[Any] = []
        if program is not None:
            where.append("o.program = ?")
            args.append(_ap_handle(program))
        if state is not None:
            if state not in _OWED_STATES:
                raise ValueError(f"state must be one of {', '.join(_OWED_STATES)}")
            where.append("o.state = ?")
            args.append(state)
        if actor is not None:
            norm_actor = normalize_owed_owners([actor])[0]
            where.append(
                "EXISTS (SELECT 1 FROM prog_owed_owners ow WHERE ow.program = o.program "
                "AND ow.owed_id = o.owed_id AND ow.actor = ?)"
            )
            args.append(norm_actor)
        if isinstance(exclude_action_kinds, (str, bytes)):
            raise ValueError("exclude_action_kinds must be an iterable of action kinds, not one string")
        excluded = tuple(exclude_action_kinds or ())
        for entry in excluded:
            if entry not in _OWED_ACTION_KINDS:
                raise ValueError(f"exclude_action_kinds entry {entry!r} is invalid")
        if excluded:
            where.append("o.action_kind NOT IN (" + ", ".join("?" for _ in excluded) + ")")
            args.extend(excluded)
        if after is not None:
            where.append(
                "(o.program > ? OR (o.program = ? AND (o.created_at > ? OR (o.created_at = ? AND o.owed_id > ?))))"
            )
            args.extend((after[0], after[0], after[1], after[1], after[2]))
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = self._sql_read(
            "SELECT r.program, r.owed_id, r.action_kind, r.text, r.state, r.urgency, r.source_ref, "
            "r.created_at, r.updated_at, r.version, ow.actor "
            "FROM (SELECT o.program, o.owed_id, o.action_kind, o.text, o.state, o.urgency, o.source_ref, "
            "o.created_at, o.updated_at, o.version FROM prog_owed o"
            + clause
            + " ORDER BY o.program ASC, o.created_at ASC, o.owed_id ASC LIMIT ?) r "
            "LEFT JOIN prog_owed_owners ow ON ow.program = r.program AND ow.owed_id = r.owed_id "
            "ORDER BY r.program ASC, r.created_at ASC, r.owed_id ASC, ow.actor ASC",
            (*args, _fetch_limit(count)),
            tx=reader,
        )
        items: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            key = (row["program"], row["owed_id"])
            item = items.get(key)
            if item is None:
                item = {col: row[col] for col in row.keys() if col != "actor"}
                item["owners"] = []
                items[key] = item
            if row["actor"] is not None:
                item["owners"].append(row["actor"])
        all_items = list(items.values())
        more = len(all_items) > count
        return all_items[:count], more

    def _query_report_rows(
        self,
        reader: Any,
        *,
        home_program: str | None = None,
        include_also: bool = False,
        state: str | None = None,
        report_kind: str | None = None,
        limit: int = 20,
        after: tuple[float, str] | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        count = _limit(limit)
        where: list[str] = []
        args: list[Any] = []
        if home_program is not None:
            home = _ap_handle(home_program)
            if include_also:
                where.append(
                    "(home_program = ? OR EXISTS (SELECT 1 FROM prog_report_links l "
                    "WHERE l.report_ap = prog_reports.report_ap AND l.target_ap = ? "
                    "AND l.link_kind = 'also_program'))"
                )
                args.extend((home, home))
            else:
                where.append("home_program = ?")
                args.append(home)
        if state is not None:
            if state not in _REPORT_STATES:
                raise ValueError(f"state must be one of {', '.join(_REPORT_STATES)}")
            where.append("state = ?")
            args.append(state)
        if report_kind is not None:
            if report_kind not in ("program", "standalone"):
                raise ValueError("report_kind must be one of program, standalone")
            where.append("report_kind = ?")
            args.append(report_kind)
        if after is not None:
            where.append("(created_at < ? OR (created_at = ? AND report_ap > ?))")
            args.extend((after[0], after[0], after[1]))
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = self._sql_read(
            "SELECT * FROM prog_reports" + clause + " ORDER BY created_at DESC, report_ap ASC LIMIT ?",
            (*args, _fetch_limit(count)),
            tx=reader,
        )
        more = len(rows) > count
        return [_project_report(row) for row in rows[:count]], more

    def _attach_program_kind(self, card: dict[str, Any], *, reader: Any) -> dict[str, Any] | None:
        res = self.program_kind(card["program"], tx=reader)
        if res["ok"]:
            card["kind"] = res["data"]["kind"]
            return None
        if res["code"] in ("no_program", "not_recorded"):
            card["kind"] = None
            return None
        return res

    @_query
    def card(self, program: str) -> dict[str, Any]:
        """One program card directly from prog_cards with kind delegated to Room.program_kind, plus owed and reports."""
        pid = _ap_handle(program)
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM prog_cards WHERE program = ?", (pid,))
            if not rows:
                return self._answer(error=("not_found", f"program card not found: {pid}"))
            card = _project_prog_card(rows[0])
            err = self._attach_program_kind(card, reader=snap)
            if err is not None:
                return err
            owed, _ = self._query_owed_rows(snap, program=pid, limit=100)
            reports, _ = self._query_report_rows(snap, home_program=pid, include_also=True, limit=10)
        return self._answer(data={**card, "owed": {"items": owed}, "reports": reports})

    # @beacon[
    #   id=engine-room@Room.program_cards,
    #   slice_labels=opc-room-api,opc-engine,opc-cards-reports,
    #   kind=ast,
    #   comment=Keyset-paged read of prog_cards (updated_at DESC, program ASC) with opaque cursor and lookahead, stripping prog_cards.kind and delegating program kind and kind= filtering strictly to Room.program_kind; absent tables refuse unknown_coverage.,
    # ]
    @_query
    def program_cards(
        self,
        *,
        kind: str | None = None,
        programs: Sequence[str] | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged program cards directly from prog_cards; kind delegates strictly to Room.program_kind."""
        limit = _limit(limit)
        after = self._real_text_cursor("program_cards", cursor)
        if kind is not None and kind not in _PROGRAM_KINDS:
            raise ValueError(f"kind must be one of {', '.join(_PROGRAM_KINDS)}")
        where: list[str] = []
        args: list[Any] = []
        if programs is not None:
            handles = [_ap_handle(p) for p in programs]
            if handles:
                where.append("program IN (" + ",".join("?" for _ in handles) + ")")
                args.extend(handles)
            else:
                where.append("0")
        if after is not None:
            where.append("(updated_at < ? OR (updated_at = ? AND program > ?))")
            args.extend((after[0], after[0], after[1]))
        clause = " WHERE " + " AND ".join(where) if where else ""
        with self.store.read_snapshot() as snap:
            items: list[dict[str, Any]] = []
            if kind is None:
                rows = snap.read(
                    "SELECT * FROM prog_cards" + clause + " ORDER BY updated_at DESC, program ASC LIMIT ?",
                    (*args, _fetch_limit(limit)),
                )
                more = len(rows) > limit
                for row in rows[:limit]:
                    card = _project_prog_card(row)
                    err = self._attach_program_kind(card, reader=snap)
                    if err is not None:
                        return err
                    items.append(card)
            else:
                rows = snap.read(
                    "SELECT * FROM prog_cards" + clause + " ORDER BY updated_at DESC, program ASC",
                    tuple(args),
                )
                more = False
                for row in rows:
                    card = _project_prog_card(row)
                    err = self._attach_program_kind(card, reader=snap)
                    if err is not None:
                        return err
                    if card["kind"] != kind:
                        continue
                    if len(items) >= limit:
                        more = True
                        break
                    items.append(card)
        next_cursor = (
            _cursor("program_cards", [items[-1]["updated_at"], items[-1]["program"]])
            if (more and items)
            else None
        )
        return self._answer(
            data={"count": len(items), "items": items, "kind": kind},
            items=items,
            more=more,
            cursor=next_cursor,
        )

    # @beacon[
    #   id=engine-room@Room.cards,
    #   slice_labels=opc-room-api,opc-engine,opc-cards-reports,
    #   kind=ast,
    #   comment=Keyset-paged read of prog_cards strictly through Room.program_cards (zero desk_cards routing and zero table-presence probes); forwards opaque cursor and refuses invalid_argument on bad cursor or conflicting program/programs.,
    # ]
    @_query
    def cards(
        self,
        *,
        kind: str | None = None,
        program: str | None = None,
        programs: Sequence[str] | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Program cards only; delegates strictly to program_cards with keyset cursor forwarding and zero Desk routing."""
        _limit(limit)
        if program is not None and programs is not None:
            raise ValueError("pass either program or programs, not both")
        if program is not None:
            return self.program_cards(kind=kind, programs=[program], limit=limit, cursor=cursor)
        return self.program_cards(kind=kind, programs=programs, limit=limit, cursor=cursor)

    @_query
    def owed(
        self,
        *,
        program: str | None = None,
        state: str | None = None,
        actor: str | None = None,
        exclude_action_kinds: Sequence[str] = (),
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged Owed items and prog_owed_owners directly from SQLite."""
        after_raw = _uncursor("owed", cursor)
        after: tuple[str, float, str] | None = None
        if after_raw is not None:
            if not (
                isinstance(after_raw, list)
                and len(after_raw) == 3
                and isinstance(after_raw[0], str)
                and self._is_finite_real(after_raw[1])
                and isinstance(after_raw[2], str)
            ):
                raise ValueError("invalid cursor for this question")
            after = (after_raw[0], float(after_raw[1]), after_raw[2])
        with self.store.read_snapshot() as snap:
            items, more = self._query_owed_rows(
                snap,
                program=program,
                state=state,
                actor=actor,
                exclude_action_kinds=exclude_action_kinds,
                limit=limit,
                after=after,
            )
        next_cursor = (
            _cursor("owed", [items[-1]["program"], items[-1]["created_at"], items[-1]["owed_id"]])
            if (more and items)
            else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.report,
    #   slice_labels=opc-room-api,opc-engine,opc-cards-reports,opc-html-report,
    #   kind=ast,
    #   comment=Read one report directly from prog_reports, prog_report_links, and prog_report_briefs inside one snapshot (zero migration probes), projecting report_kind as not_recorded when null/absent; absent report returns not_found, absent tables refuse unknown_coverage.,
    # ]
    @_query
    def report(self, report_ap: str) -> dict[str, Any]:
        """One report with links and briefs directly from prog_reports*; null report_kind reads not_recorded."""
        handle = _ap_handle(report_ap)
        with self.store.read_snapshot() as snap:
            rows = snap.read("SELECT * FROM prog_reports WHERE report_ap = ?", (handle,))
            if not rows:
                return self._answer(error=("not_found", f"report not found: {handle}"))
            item = _project_report(rows[0])
            item["links"] = [
                {"target_ap": row["target_ap"], "link_kind": row["link_kind"]}
                for row in snap.read(
                    "SELECT target_ap, link_kind FROM prog_report_links WHERE report_ap = ? "
                    "ORDER BY link_kind ASC, target_ap ASC",
                    (handle,),
                )
            ]
            item["briefs"] = [
                dict(row)
                for row in snap.read(
                    "SELECT * FROM prog_report_briefs WHERE report_ap = ? ORDER BY seq ASC",
                    (handle,),
                )
            ]
        return self._answer(data=item)

    @_query
    def reports(
        self,
        *,
        home_program: str | None = None,
        program: str | None = None,
        include_also: bool = False,
        include_briefs: bool = False,
        state: str | None = None,
        report_kind: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged reports with batched links and optional briefs directly from prog_reports*."""
        target = home_program if home_program is not None else program
        after = self._real_text_cursor("reports", cursor)
        with self.store.read_snapshot() as snap:
            items, more = self._query_report_rows(
                snap,
                home_program=target,
                include_also=include_also,
                state=state,
                report_kind=report_kind,
                limit=limit,
                after=after,
            )
            if items:
                by_report: dict[str, list[dict[str, Any]]] = {item["report_ap"]: [] for item in items}
                marks = ",".join("?" for _ in items)
                for row in snap.read(
                    "SELECT report_ap, target_ap, link_kind FROM prog_report_links WHERE report_ap IN ("
                    + marks
                    + ") ORDER BY report_ap, link_kind, target_ap",
                    tuple(by_report),
                ):
                    by_report[row["report_ap"]].append(
                        {"target_ap": row["target_ap"], "link_kind": row["link_kind"]}
                    )
                for item in items:
                    item["links"] = by_report[item["report_ap"]]
            if items and include_briefs:
                briefs_by_report: dict[str, list[dict[str, Any]]] = {item["report_ap"]: [] for item in items}
                marks = ",".join("?" for _ in items)
                for row in snap.read(
                    "SELECT report_ap, seq, opened_at, opened_by, words_since_at, brief_text, writer_result_text "
                    "FROM prog_report_briefs WHERE report_ap IN (" + marks + ") ORDER BY report_ap ASC, seq ASC",
                    tuple(briefs_by_report),
                ):
                    briefs_by_report[row["report_ap"]].append(dict(row))
                for item in items:
                    item["briefs"] = briefs_by_report[item["report_ap"]]
        next_cursor = (
            _cursor("reports", [items[-1]["created_at"], items[-1]["report_ap"]])
            if (more and items)
            else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # ------------------------------------------------------------------ Retained: Relay

    @_query
    def relay_series(
        self,
        *,
        series_ap: str | None = None,
        program_ap: str | None = None,
        state: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged relay series delegating to RelayStore.list_series with zero migration probes."""
        limit = _limit(limit)
        after = self._real_text_cursor("relay_series", cursor)
        fetch = None if limit >= _SQLITE_MAX_INT else limit + 1
        rows = RelayStore.list_series(
            self.store,
            series_ap=series_ap,
            program_ap=program_ap,
            state=state,
            limit=fetch,
            after=after,
        )
        more = len(rows) > limit
        items = rows[:limit]
        next_cursor = (
            _cursor("relay_series", [items[-1]["updated_at"], items[-1]["series_ap"]])
            if (more and items)
            else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.relay_status,
    #   slice_labels=opc-room-api,opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=Project relay outcomes, cancel and ruling state, audit status, credited head, and UTC stop identity directly from v2 relay_series without legacy owner_* columns or migration probes.,
    # ]
    @_query
    def relay_status(self, series_ap: str) -> dict[str, Any]:
        """Relay return-lane projection directly from v2 relay_series."""
        row = RelayStore.get_series(self.store, series_ap)
        if row is None:
            return self._answer(error=("not_found", f"relay series not found: {canon_ap(series_ap)}"))
        ended = (
            datetime.fromtimestamp(float(row["finished_at"]), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if row["finished_at"] is not None
            else None
        )
        outcome = (
            {
                "code": row["outcome_code"],
                "reason": row["outcome_reason"],
                "detail": row["outcome_detail"] or "",
                **({"landing_stop": row["outcome_landing_stop"]} if row["outcome_landing_stop"] else {}),
            }
            if row["outcome_reason"] is not None
            else None
        )
        interim = (
            {
                "outcome": {
                    "code": 0,
                    "reason": row["interim_outcome_reason"],
                    "detail": "The clean series audit is running",
                },
                "report": row["interim_report_ap"],
                "consumed": bool(row["interim_consumed"]),
            }
            if row["interim_outcome_reason"] is not None or row["interim_report_ap"] is not None
            else None
        )
        data: dict[str, Any] = {
            key: row[key]
            for key in (
                "program_ap",
                "state",
                "stop_reason",
                "worktree_path",
                "scratch_path",
                "branch",
                "base_sha",
                "head_sha",
                "report_ap",
                "report_error",
                "started_at",
                "updated_at",
                "finished_at",
                "cancel_requested",
                "ruling_ap",
                "audit_status",
                "credited_head_sha",
                "version",
            )
        }
        data.update(
            series=row["series_ap"],
            ended=ended,
            stop_generation=ended if ended is not None else f"v{row['version']}",
            outcome=outcome,
            interim_return=interim,
            cancel_requested=bool(row["cancel_requested"]),
        )
        return self._answer(data=data)

    @_query
    def relay_legs(self, series_ap: str) -> dict[str, Any]:
        """All legs of one relay series directly from relay_legs."""
        canonical = canon_ap(series_ap)
        items = RelayStore.list_legs(self.store, canonical)
        for item in items:
            item["own_sessions"] = json.loads(item["own_sessions_json"] or "[]")
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items)

    @_query
    def relay_audit(self, series_ap: str) -> dict[str, Any]:
        """All audits of one relay series directly from relay_audits."""
        canonical = canon_ap(series_ap)
        items = RelayStore.list_audits(self.store, canonical)
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items)

    # @beacon[
    #   id=engine-room@Room.relay_roots,
    #   slice_labels=opc-room-api,opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=Resolve relay series roots by one exact indexed relay_legs.session_id JOIN relay_series lookup (resolving a sequence chain via Room.session_chain first, zero own_sessions_json whole-table scan and zero migration probes), returning both items list and found/reason data.,
    # ]
    @_query
    def relay_roots(self, session_id: str | Sequence[str], *, tx: Any = None) -> dict[str, Any]:
        """Resolve relay worktree/scratch roots for a session id or session chain without scanning own_sessions_json."""
        if isinstance(session_id, str):
            sid = _non_empty_str(session_id, "session_id")
        elif isinstance(session_id, Sequence) and not isinstance(session_id, (bytes, bytearray)):
            chain = self.session_chain(session_id, tx=tx)
            if not chain["ok"]:
                return chain
            if not chain["data"]["found"]:
                return self._answer(items=[], data={"found": False, "reason": "not_found"})
            sid = chain["data"]["id"]
        else:
            raise ValueError("session_id must be a non-empty string or sequence of session ids")

        matches = self._sql_read(
            "SELECT DISTINCT s.series_ap, s.worktree_path, s.scratch_path "
            "FROM relay_legs l JOIN relay_series s ON s.series_ap = l.series_ap "
            "WHERE l.session_id = ? ORDER BY s.series_ap ASC",
            (sid,),
            tx=tx,
        )
        items = [
            {"series_ap": row["series_ap"], "worktree": row["worktree_path"], "scratch": row["scratch_path"]}
            for row in matches
        ]
        if len(items) == 1:
            data: dict[str, Any] = {
                "found": True,
                "series_ap": items[0]["series_ap"],
                "worktree": items[0]["worktree"],
                "scratch": items[0]["scratch"],
            }
        else:
            data = {"found": False, "reason": "ambiguous" if items else "not_found"}
        return self._answer(data=data, items=items)

    @_query
    def relay_pieces(self, series_ap: str) -> dict[str, Any]:
        """All typed plan rows of one relay series directly from relay_pieces."""
        canonical = canon_ap(series_ap)
        items = RelayStore.list_pieces(self.store, canonical)
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items)

    @_query
    def relay_standing_lines(self, series_ap: str) -> dict[str, Any]:
        """Standing lines of one relay series directly from relay_standing_lines."""
        canonical = canon_ap(series_ap)
        items = RelayStore.list_standing_lines(self.store, canonical)
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items)

    @_query
    def relay_handups(self, series_ap: str, *, leg_num: int | None = None) -> dict[str, Any]:
        """Structured hand-ups and refs directly from relay_leg_handups/relay_leg_refs."""
        canonical = canon_ap(series_ap)
        items = RelayStore.list_handups(self.store, canonical, leg_num=leg_num)
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items)

    @_query
    def relay_evaluations(self, series_ap: str, *, leg_num: int | None = None) -> dict[str, Any]:
        """Typed evaluation metadata directly from relay_evaluations."""
        canonical = canon_ap(series_ap)
        items = RelayStore.list_evaluations(self.store, canonical, leg_num=leg_num)
        return self._answer(data={"series": canonical, "count": len(items), "items": items}, items=items)

    @_query
    def relay_piece_checks(
        self,
        series_ap: str,
        *,
        piece_id: str | None = None,
        leg_num: int | None = None,
    ) -> dict[str, Any]:
        """Piece check phase and rows directly from relay_piece_check* tables."""
        canonical = canon_ap(series_ap)
        phase = RelayStore.get_piece_check_phase(self.store, canonical)
        items = RelayStore.list_piece_checks(self.store, canonical, piece_id=piece_id, leg_num=leg_num)
        return self._answer(
            data={"series": canonical, "phase": phase, "count": len(items), "items": items},
            items=items,
        )

    @_query
    def relay_test_runs(
        self,
        series_ap: str,
        *,
        leg_num: int | None = None,
        scope_kind: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Keyset-paged structured test runs delegating to RelayStore.list_test_runs."""
        limit = _limit(limit)
        after = self._real_text_cursor("relay_test_runs", cursor)
        canonical = canon_ap(series_ap)
        fetch = None if limit >= _SQLITE_MAX_INT else limit + 1
        rows = RelayStore.list_test_runs(
            self.store,
            canonical,
            leg_num=leg_num,
            scope_kind=scope_kind,
            limit=fetch,
            after=after,
        )
        more = len(rows) > limit
        items = rows[:limit]
        next_cursor = (
            _cursor("relay_test_runs", [items[-1]["recorded_at"], items[-1]["run_id"]])
            if (more and items)
            else None
        )
        return self._answer(
            data={"series": canonical, "count": len(items), "items": items},
            items=items,
            more=more,
            cursor=next_cursor,
        )

    # @beacon[
    #   id=engine-room@Room.relay_snapshot,
    #   slice_labels=opc-room-api,opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=Read the complete normalized relay graph directly through RelayStore.load_series_snapshot inside one consistent fixed-query snapshot with optional 1-CTE lump chain and zero migration probes; absent series returns not_found and absent tables refuse unknown_coverage.,
    # ]
    @_query
    def relay_snapshot(self, series_ap: str, *, include_lumped: bool = False) -> dict[str, Any]:
        """Complete normalized relay graph directly from relay_* tables."""
        data = RelayStore.load_series_snapshot(self.store, series_ap, include_lumped=include_lumped)
        if data["series"] is None:
            return self._answer(error=("not_found", f"relay series not found: {canon_ap(series_ap)}"))
        return self._answer(data=data)

    # --- Retained: F2 (purge, dev_roots, snapshots)

    _F2_PURGE_ACTIVE_STATES: tuple[str, ...] = (
        "pending",
        "planned",
        "withdrawn",
        "plan_returned",
        "deleting",
    )
    _F2_DEV_ROOT_STATES: tuple[str, ...] = ("active", "removed")
    _F2_SNAPSHOT_MODES: tuple[str, ...] = ("program", "shelves", "scoped")

    @staticmethod
    def _f2_limit(value: Any, *, max_limit: int = 500) -> int:
        lim = _limit(value)
        if lim > max_limit:
            raise ValueError(f"limit must be at most {max_limit}")
        return lim

    @staticmethod
    def _f2_engine(value: Any) -> str:
        eng = _non_empty_str(value, "engine")
        if eng not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        return eng

    @staticmethod
    def _project_purge(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "target": row["target"],
            "engine": row["engine"],
            "engine_session_id": row["engine_session_id"],
            "state": row["state"],
            "plan_count": int(row["plan_count"]),
            "planned_at": row["planned_at"],
            "plan_notice_key": row["plan_notice_key"],
            "archive_path": row["archive_path"],
            "archive_sha256": row["archive_sha256"],
            "members_json": row["members_json"],
            "started_at": row["started_at"],
            "started_by": row["started_by"],
            "ended_at": row["ended_at"],
            "why": row["why"],
            "restored_at": row["restored_at"],
            "restored_by": row["restored_by"],
        }

    @staticmethod
    def _project_purge_use(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "use_id": row["use_id"],
            "engine": row["engine"],
            "source_native_id": row["source_native_id"],
            "started_session": row["started_session"],
            "started_generation": row["started_generation"],
            "boot_id": row["boot_id"],
            "state": row["state"],
            "created_at": row["created_at"],
            "ended_at": row["ended_at"],
            "ended_why": row["ended_why"],
        }

    @staticmethod
    def _project_history_capture(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "engine": row["engine"],
            "engine_session_id": row["engine_session_id"],
            "status": row["status"],
            "source_path": row["source_path"],
            "source_sha256": row["source_sha256"],
            "source_size": row["source_size"],
            "archive_key": row["archive_key"],
            "body_sha256": row["body_sha256"],
            "recorded_at": row["recorded_at"],
            "recorded_by": row["recorded_by"],
        }

    @staticmethod
    def _project_dev_root(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "root_path": row["root_path"],
            "program": row["program"],
            "kind": row["kind"],
            "repo_path": row["repo_path"],
            "state": row["state"],
            "created_by": row["created_by"],
            "created_at": row["created_at"],
            "removed_at": row["removed_at"],
            "removed_by": row["removed_by"],
        }

    @staticmethod
    def _project_snapshot(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "handle": row["handle"],
            "dock": row["dock"],
            "mode": row["mode"],
            "scope_key": row["scope_key"],
            "root_uuid": row["root_uuid"],
            "created_at": row["created_at"],
            "created_by": row["created_by"],
            "etched_at": row["etched_at"],
        }

    # @beacon[
    #   id=engine-room@Room.purge,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=PK lookup on F2 purges(target) returning not_found when absent and unknown_coverage when purges table is absent.,
    # ]
    @_query
    def purge(self, target: str, *, tx: Any = None) -> dict[str, Any]:
        """Read one `purges` row by primary key `target`."""
        tgt = _non_empty_str(target, "target")
        rows = self._sql_read("SELECT * FROM purges WHERE target = ?", (tgt,), tx=tx)
        if not rows:
            return self._answer(error=("not_found", f"purge not found: {tgt}"))
        return self._answer(data=self._project_purge(rows[0]))

    # @beacon[
    #   id=engine-room@Room.purges_active,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Page active purges through purges_active_idx with optional stored engine and exact foreign namespace exclusion before projection. Preserve state/target keysets, full defaults and the existing page-size rule for capture and retention readers.,
    # ]
    @_query
    def purges_active(
        self,
        *,
        engine: str | None = None,
        rowed_only: bool = False,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Page selected active purge facts, with engine and rowed-target predicates before keyset projection."""
        if engine is not None and engine not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        lim = self._f2_limit(limit)
        after = _uncursor("purges_active", cursor)
        where = ["state IN ('pending', 'planned', 'withdrawn', 'plan_returned', 'deleting')"]
        args: list[Any] = []
        if engine is not None:
            where.append("engine = ?")
            args.append(engine)
        if rowed_only:
            where.append("substr(target, 1, 8) != 'foreign:'")
        if after is not None:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and isinstance(after[0], str)
                and after[0] in self._F2_PURGE_ACTIVE_STATES
                and isinstance(after[1], str)
            ):
                raise ValueError("invalid cursor for this question")
            after_state, after_target = after[0], after[1]
            where.append("(state, target) > (?, ?)")
            args.extend([after_state, after_target])
        rows = self._sql_read(
            "SELECT * FROM purges INDEXED BY purges_active_idx WHERE " + " AND ".join(where)
            + " ORDER BY state ASC, target ASC LIMIT ?", (*args, lim + 1), tx=tx,
        )
        more = len(rows) > lim
        items = [self._project_purge(r) for r in rows[:lim]]
        next_cursor = (
            _cursor("purges_active", [items[-1]["state"], items[-1]["target"]]) if (more and items) else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.purges_by_native,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Indexed lookup over F2 purges_native_idx refusing null or empty engine_session_id so NULL rows are never grouped.,
    # ]
    @_query
    def purges_by_native(self, engine: str, engine_session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Read `purges` rows sharing `(engine, engine_session_id)` via `purges_native_idx`, refusing null ids."""
        eng = self._f2_engine(engine)
        esid = _non_empty_str(engine_session_id, "engine_session_id")
        rows = self._sql_read(
            "SELECT * FROM purges INDEXED BY purges_native_idx "
            "WHERE engine = ? AND engine_session_id = ? AND engine_session_id IS NOT NULL "
            "ORDER BY target ASC",
            (eng, esid),
            tx=tx,
        )
        return self._answer(items=[self._project_purge(r) for r in rows])

    # @beacon[
    #   id=engine-room@Room.purge_uses_active,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Indexed lookup of active purge_uses rows for one (engine, source_native_id) via purge_uses_active_idx, refusing null or empty source_native_id.,
    # ]
    @_query
    def purge_uses_active(self, engine: str, source_native_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Read active `purge_uses` rows for `(engine, source_native_id)` via `purge_uses_active_idx`."""
        eng = self._f2_engine(engine)
        snid = _non_empty_str(source_native_id, "source_native_id")
        rows = self._sql_read(
            "SELECT * FROM purge_uses INDEXED BY purge_uses_active_idx "
            "WHERE engine = ? AND source_native_id = ? AND state = 'active' "
            "ORDER BY use_id ASC",
            (eng, snid),
            tx=tx,
        )
        return self._answer(items=[self._project_purge_use(r) for r in rows])

    # @beacon[
    #   id=engine-room@Room.history_capture,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=PK lookup on F2 history_captures(session_id) returning not_found when absent and unknown_coverage when history_captures table is absent.,
    # ]
    @_query
    def history_capture(self, session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Read one `history_captures` row by primary key `session_id`."""
        sid = _non_empty_str(session_id, "session_id")
        rows = self._sql_read("SELECT * FROM history_captures WHERE session_id = ?", (sid,), tx=tx)
        if not rows:
            return self._answer(error=("not_found", f"history capture not found: {sid}"))
        return self._answer(data=self._project_history_capture(rows[0]))

    # @beacon[
    #   id=engine-room@Room.history_captures_by_native,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Indexed lookup over F2 history_captures_native_idx refusing null or empty engine_session_id so NULL rows are never grouped.,
    # ]
    @_query
    def history_captures_by_native(self, engine: str, engine_session_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Read `history_captures` rows sharing `(engine, engine_session_id)` via `history_captures_native_idx`."""
        eng = self._f2_engine(engine)
        esid = _non_empty_str(engine_session_id, "engine_session_id")
        rows = self._sql_read(
            "SELECT * FROM history_captures INDEXED BY history_captures_native_idx "
            "WHERE engine = ? AND engine_session_id = ? AND engine_session_id IS NOT NULL "
            "ORDER BY session_id ASC",
            (eng, esid),
            tx=tx,
        )
        return self._answer(items=[self._project_history_capture(r) for r in rows])

    # @beacon[
    #   id=engine-room@Room.dev_roots,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Keyset-paginated reader over F2 dev_roots by PK root_path or dev_roots_program_state_idx (program required when root_path is omitted; refuses unbounded calls and invalid cursors; cap 500).,
    # ]
    @_query
    def dev_roots(
        self,
        *,
        program: str | None = None,
        state: str | None = None,
        root_path: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Page owned `dev_roots` rows by PK `root_path` or indexed `program` (+ optional `state`); refuses unbounded calls."""
        lim = self._f2_limit(limit)
        if state is not None and state not in self._F2_DEV_ROOT_STATES:
            raise ValueError("state must be 'active' or 'removed'")
        if root_path is None and program is None:
            raise ValueError("dev_roots requires either root_path or program")
        if root_path is not None:
            if cursor is not None:
                raise ValueError("invalid cursor for this question")
            rp = _non_empty_str(root_path, "root_path")
            clauses = ["root_path = ?"]
            args: list[Any] = [rp]
            if program is not None:
                clauses.append("program = ?")
                args.append(_ap_handle(program))
            if state is not None:
                clauses.append("state = ?")
                args.append(state)
            rows = self._sql_read(
                f"SELECT * FROM dev_roots WHERE {' AND '.join(clauses)}",
                args,
                tx=tx,
            )
            return self._answer(items=[self._project_dev_root(r) for r in rows], more=False, cursor=None)

        pid = _ap_handle(program)
        after = _uncursor("dev_roots", cursor)
        if after is not None:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and isinstance(after[0], str)
                and after[0] in self._F2_DEV_ROOT_STATES
                and isinstance(after[1], str)
                and bool(after[1])
            ):
                raise ValueError("invalid cursor for this question")
            if state is not None and after[0] != state:
                raise ValueError("invalid cursor for this question")
            after_state, after_root_path = after[0], after[1]
            if state is not None:
                rows = self._sql_read(
                    "SELECT * FROM dev_roots INDEXED BY dev_roots_program_state_idx "
                    "WHERE program = ? AND state = ? AND root_path > ? "
                    "ORDER BY root_path ASC LIMIT ?",
                    (pid, state, after_root_path, lim + 1),
                    tx=tx,
                )
            else:
                rows = self._sql_read(
                    "SELECT * FROM dev_roots INDEXED BY dev_roots_program_state_idx "
                    "WHERE program = ? AND (state, root_path) > (?, ?) "
                    "ORDER BY state ASC, root_path ASC LIMIT ?",
                    (pid, after_state, after_root_path, lim + 1),
                    tx=tx,
                )
        elif state is not None:
            rows = self._sql_read(
                "SELECT * FROM dev_roots INDEXED BY dev_roots_program_state_idx "
                "WHERE program = ? AND state = ? ORDER BY root_path ASC LIMIT ?",
                (pid, state, lim + 1),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                "SELECT * FROM dev_roots INDEXED BY dev_roots_program_state_idx "
                "WHERE program = ? ORDER BY state ASC, root_path ASC LIMIT ?",
                (pid, lim + 1),
                tx=tx,
            )
        more = len(rows) > lim
        items = [self._project_dev_root(r) for r in rows[:lim]]
        next_cursor = (
            _cursor("dev_roots", [items[-1]["state"], items[-1]["root_path"]]) if (more and items) else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.dev_artifacts,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Unit 5 B6 thin read-only alias over Room.dev_roots(program=P) for seal account listing: checks reader floors via @_query and projects path=root_path and need=kind alongside all dev_roots fields with zero duplicated SQL.,
    # ]
    @_query
    def dev_artifacts(
        self,
        *,
        program: str,
        state: str | None = "active",
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Unit 5 B6 program dev-root reader delegating strictly to `Room.dev_roots`."""
        res = self.dev_roots(program=program, state=state, limit=limit, cursor=cursor, tx=tx)
        if not res.get("ok"):
            return res
        items = [
            {
                **row,
                "path": row["root_path"],
                "root": row["root_path"],
                "need": row["kind"],
            }
            for row in (res.get("items") or ())
        ]
        return self._answer(items=items, more=bool(res.get("has_more")), cursor=res.get("next_cursor"))

    # @beacon[
    #   id=engine-room@Room.snapshots,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=Keyset-paginated indexed lookup over F2 snapshots_scope_idx by (dock, mode, scope_key), newest created_at first with handle ASC tie-break (refuses invalid cursors; cap 500).,
    # ]
    @_query
    def snapshots(
        self,
        dock: str,
        mode: str,
        scope_key: str = "",
        *,
        limit: int = 100,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Page `snapshots` rows for `(dock, mode, scope_key)` via `snapshots_scope_idx`."""
        d = _non_empty_str(dock, "dock")
        if mode not in self._F2_SNAPSHOT_MODES:
            raise ValueError("mode must be 'program', 'shelves', or 'scoped'")
        if not isinstance(scope_key, str):
            raise ValueError("scope_key must be a string")
        lim = self._f2_limit(limit)
        after = _uncursor("snapshots", cursor)
        if after is not None:
            if not (
                isinstance(after, list)
                and len(after) == 2
                and isinstance(after[0], str)
                and bool(after[0])
                and isinstance(after[1], str)
                and bool(after[1])
            ):
                raise ValueError("invalid cursor for this question")
            after_created, after_handle = after[0], after[1]
            rows = self._sql_read(
                "SELECT * FROM snapshots INDEXED BY snapshots_scope_idx "
                "WHERE dock = ? AND mode = ? AND scope_key = ? "
                "AND (created_at < ? OR (created_at = ? AND handle > ?)) "
                "ORDER BY created_at DESC, handle ASC LIMIT ?",
                (d, mode, scope_key, after_created, after_created, after_handle, lim + 1),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                "SELECT * FROM snapshots INDEXED BY snapshots_scope_idx "
                "WHERE dock = ? AND mode = ? AND scope_key = ? "
                "ORDER BY created_at DESC, handle ASC LIMIT ?",
                (d, mode, scope_key, lim + 1),
                tx=tx,
            )
        more = len(rows) > lim
        items = [self._project_snapshot(r) for r in rows[:lim]]
        next_cursor = (
            _cursor("snapshots", [items[-1]["created_at"], items[-1]["handle"]]) if (more and items) else None
        )
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.snapshot,
    #   slice_labels=opc-room-api,opc-trim,opc-engine-stores,
    #   kind=ast,
    #   comment=PK lookup on F2 snapshots(handle) validating canonical [ap:CORE] handle and returning not_found when absent.,
    # ]
    @_query
    def snapshot(self, handle: str, *, tx: Any = None) -> dict[str, Any]:
        """Read one `snapshots` row by primary key `[ap:CORE]` `handle`."""
        h = _ap_handle(handle)
        rows = self._sql_read("SELECT * FROM snapshots WHERE handle = ?", (h,), tx=tx)
        if not rows:
            return self._answer(error=("not_found", f"snapshot not found: {h}"))
        return self._answer(data=self._project_snapshot(rows[0]))

    # ------------------------------------------------------------------ Supervision readers (F5)

    @_query
    def deadline(self, session: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup on session_supervision(session) + PK lookup of messages(deadline_id)."""
        sid = _non_empty_str(session, "session")

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(
                "SELECT session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at "
                "FROM session_supervision WHERE session = ?",
                (sid,),
                tx=reader,
            )
            if not rows:
                return self._answer(error=("not_found", f"session supervision row not found: {sid}"))
            sup = rows[0]
            deadline_id = sup["deadline_id"]
            msg_data: dict[str, Any] | None = None
            if deadline_id is not None:
                msg_rows = self._sql_read(
                    "SELECT * FROM messages WHERE id = ?",
                    (int(deadline_id),),
                    tx=reader,
                )
                if msg_rows:
                    msg_data = _project_message(msg_rows[0])
            return self._answer(
                data={
                    "session": sup["session"],
                    "deadline_n": int(sup["deadline_n"]),
                    "deadline_id": int(deadline_id) if deadline_id is not None else None,
                    "base_gone_id": int(sup["base_gone_id"]) if sup["base_gone_id"] is not None else None,
                    "auto_resume_on_mail": (
                        int(sup["auto_resume_on_mail"]) if sup["auto_resume_on_mail"] is not None else None
                    ),
                    "last_checkin_at": (
                        float(sup["last_checkin_at"]) if sup["last_checkin_at"] is not None else None
                    ),
                    "message": msg_data,
                }
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    @_query
    def auto_resume_intent(self, session: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of recorded auto_resume_on_mail intent on session_supervision(session)."""
        sid = _non_empty_str(session, "session")
        rows = self._sql_read(
            "SELECT session, auto_resume_on_mail FROM session_supervision WHERE session = ?",
            (sid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"session supervision row not found: {sid}"))
        val = rows[0]["auto_resume_on_mail"]
        return self._answer(
            data={
                "session": rows[0]["session"],
                "auto_resume_on_mail": int(val) if val is not None else None,
            }
        )

    @_query
    def recovered_generation(self, session: str, generation: int, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup on recovered_generations(session, generation)."""
        sid = _non_empty_str(session, "session")
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
            raise ValueError("generation must be a positive integer")
        rows = self._sql_read(
            "SELECT session, generation, source_generation "
            "FROM recovered_generations WHERE session = ? AND generation = ?",
            (sid, generation),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"recovered generation not found: {sid}@{generation}"))
        row = rows[0]
        return self._answer(
            data={
                "session": row["session"],
                "generation": int(row["generation"]),
                "source_generation": int(row["source_generation"]),
            }
        )

    @_query
    def unit_notice(self, manager: str, unit: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup on unit_notices(manager, unit)."""
        mgr = _non_empty_str(manager, "manager")
        unit_name = _non_empty_str(unit, "unit")
        rows = self._sql_read(
            "SELECT manager, unit, message_id, meaning, reason, source, "
            "invocation_id, service_result, exit_code, exit_status, "
            "active_state, sub_state, error_code, native_facts_json, observed_at "
            "FROM unit_notices WHERE manager = ? AND unit = ?",
            (mgr, unit_name),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"unit notice not found: {mgr}/{unit_name}"))
        return self._answer(data=dict(rows[0]))

    # ------------------------------------------------------------------
    # F1 login module readers (Design §3.7 & §3.8, I-4)
    # ------------------------------------------------------------------

    # @beacon[
    #   id=engine-room@Room.login_selection,
    #   slice_labels=opc-room-api,opc-claude-seats,
    #   kind=ast,
    #   comment=Read the singleton Claude login_selection row from Store module login (None when no selection is recorded yet); zero fallback to files or defaults.,
    # ]
    @_query
    def login_selection(self, *, tx: Any = None) -> dict[str, Any]:
        """Read the singleton `login_selection` row for Claude (`None` if not yet recorded)."""
        rows = self._sql_read(
            "SELECT engine, label, config_dir, identity, scope, version, selected_at "
            "FROM login_selection WHERE engine = 'claude'",
            (),
            tx=tx,
        )
        return self._answer(data=dict(rows[0]) if rows else None)

    # ------------------------------------------------------------------
    # F3 neon_gate module reader (Design §3.11, I-4)
    # ------------------------------------------------------------------

    # @beacon[
    #   id=engine-room@Room.neon_gate,
    #   slice_labels=opc-room-api,opc-neon-host,
    #   kind=ast,
    #   comment=Sole read path for the singleton neon_gate row from Store module neon_gate via PK lookup (WHERE id = 1); returns 4-field dict or None when empty, and unknown_coverage when table is absent.,
    # ]
    @_query
    def neon_gate(self, *, tx: Any = None) -> dict[str, Any]:
        """Read the singleton `neon_gate` row (`None` if no row is recorded yet; `unknown_coverage` if table absent)."""
        rows = self._sql_read(
            "SELECT state, set_at, set_by, version FROM neon_gate WHERE id = 1",
            (),
            tx=tx,
        )
        return self._answer(data=dict(rows[0]) if rows else None)

    # @beacon[
    #   id=engine-room@Room.login_signins,
    #   slice_labels=opc-room-api,opc-claude-seats,
    #   kind=ast,
    #   comment=Read all recorded interactive Claude login_signins rows ordered by label from Store module login.,
    # ]
    @_query
    def login_signins(self, *, tx: Any = None) -> dict[str, Any]:
        """Read all interactive sign-in rows from `login_signins` ordered by label."""
        rows = self._sql_read(
            "SELECT label, signed_in_at FROM login_signins ORDER BY label ASC",
            (),
            tx=tx,
        )
        items = [dict(r) for r in rows]
        return self._answer(data={"items": items}, items=items)

    # @beacon[
    #   id=engine-room@Room.login_watch_health,
    #   slice_labels=opc-room-api,opc-claude-seats,
    #   kind=ast,
    #   comment=Single read_snapshot() over login_watch_registry and 4-state login_watch_health returning one deterministic shape (enrollment_status in not_recorded|unknown|ready, checked_at, detail, accounts) with zero problem_started_at or 5-minute delay.,
    # ]
    @_query
    def login_watch_health(self, *, tx: Any = None) -> dict[str, Any]:
        """Read `login_watch_registry` + `login_watch_health` in one `read_snapshot()` (§3.8)."""
        def run(reader: Any) -> dict[str, Any]:
            reg_rows = self._sql_read(
                "SELECT id, status, checked_at, detail FROM login_watch_registry WHERE id = 1",
                (),
                tx=reader,
            )
            if not reg_rows:
                return self._answer(
                    data={
                        "enrollment_status": "not_recorded",
                        "checked_at": None,
                        "detail": None,
                        "accounts": [],
                    }
                )
            reg = dict(reg_rows[0])
            if reg["status"] == "unknown":
                return self._answer(
                    data={
                        "enrollment_status": "unknown",
                        "checked_at": reg["checked_at"],
                        "detail": reg["detail"],
                        "accounts": [],
                    }
                )
            health_rows = self._sql_read(
                "SELECT label, status, checked_at, login_expires_at, detail "
                "FROM login_watch_health ORDER BY label ASC",
                (),
                tx=reader,
            )
            return self._answer(
                data={
                    "enrollment_status": "ready",
                    "checked_at": reg["checked_at"],
                    "detail": None,
                    "accounts": [dict(r) for r in health_rows],
                }
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.open_counted,
    #   slice_labels=opc-room-api,opc-claude-seats,
    #   kind=ast,
    #   comment=List recorded running sessions for the selected engine (default claude) whose roles are declared concurrency_capped in config/seat_roles.toml, matching fillers._counted_claude_roles. Read through the running partial index idx_sessions_open_engine_role and return id-sorted non-secret core projections; an empty role set returns no rows.,
    # ]
    @_query
    def open_counted(self, engine: str = "claude", *, tx: Any = None) -> dict[str, Any]:
        """Recorded running sessions of the selected engine and declared concurrency_capped roles, sorted by id."""
        import seat_roles

        if engine not in _ENGINES:
            raise ValueError(f"engine must be one of {', '.join(_ENGINES)}")
        counted = list(seat_roles.concurrency_capped_roles())
        if not counted:
            return self._answer(items=[])
        marks = ", ".join("?" for _ in counted)
        sql = (
            f"SELECT * FROM sessions WHERE {RUNNING_PREDICATE} "
            f"AND engine = ? AND role IN ({marks})"
        )

        def run(reader: Any) -> dict[str, Any]:
            rows = sorted(self._sql_read(sql, (engine, *counted), tx=reader), key=lambda r: r["id"])
            items = [_project_session_core(row) for row in rows]
            return self._answer(items=items)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.open_forks_for_curation,
    #   slice_labels=opc-room-api,opc-claude-seats,
    #   kind=ast,
    #   comment=List logically open manager_fork sessions (idle forks stay curatable, everyday forks drop out) across all engines whose parent is not primary_id via idx_sessions_open_engine_role, joined with each parent's seat, holds_seat, and close_requested_at.,
    # ]
    @_query
    def open_forks_for_curation(self, primary_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Open `manager_fork` rows across all engines with `parent != primary_id` and parent seat/close facts."""
        primary_id = _non_empty_str(primary_id, "primary_id")

        def run(reader: Any) -> dict[str, Any]:
            forks: list[dict[str, Any]] = []
            for eng in _ENGINES:
                rows = self._sql_read(
                    f"SELECT * FROM sessions WHERE {RUNNING_PREDICATE} "
                    "AND engine = ? AND role = 'manager_fork'",
                    (eng,),
                    tx=reader,
                )
                for row in rows:
                    if row["parent"] == primary_id:
                        continue
                    item = _project_session_core(row)
                    parent_id = row["parent"]
                    if parent_id is not None:
                        prows = self._sql_read(
                            "SELECT id, seat, holds_seat, live_state FROM sessions WHERE id = ?",
                            (parent_id,),
                            tx=reader,
                        )
                        if prows:
                            pr = prows[0]
                            item["parent_seat"] = pr["seat"]
                            item["parent_holds_seat"] = bool(pr["holds_seat"])
                            item["parent_live_state"] = pr["live_state"]
                        else:
                            item["parent_seat"] = None
                            item["parent_holds_seat"] = False
                            item["parent_live_state"] = None
                    else:
                        item["parent_seat"] = None
                        item["parent_holds_seat"] = False
                        item["parent_live_state"] = None
                    forks.append(item)
            forks.sort(key=lambda r: r["id"])
            return self._answer(items=forks)

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # F8 operations module readers (Design §5.1, §11.5, I-4)

    _F8_RESTART_ADMISSION_STATES: tuple[str, ...] = ("waiting", "ready", "assigned", "cancelled")
    _F8_RESTART_RUN_STATES: tuple[str, ...] = ("started", "completed", "refused", "not known")
    _F8_STANDING_SEATS: tuple[str, ...] = ("role:inbox", "role:desk", "role:allocator")
    _F8_RESTART_REQUEST_SELECT: str = (
        "SELECT r.id, r.requested_by, r.requested_at, r.admission_state, "
        "r.ready_at, r.stop_generation, r.run_id, "
        "r.cancelled_at, r.cancelled_by, r.cancel_reason, "
        "run.id AS run__id, run.boot_id AS run__boot_id, run.state AS run__state, "
        "run.started_at AS run__started_at, run.finished_at AS run__finished_at, "
        "run.answer_json AS run__answer_json "
    )

    @staticmethod
    def _f8_limit(value: Any, *, max_limit: int = 500) -> int:
        lim = _limit(value)
        if lim > max_limit:
            raise ValueError(f"limit must be at most {max_limit}")
        return lim

    @staticmethod
    def _project_opencode_restart_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "boot_id": row["boot_id"],
            "state": row["state"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "answer_json": row["answer_json"],
        }

    @staticmethod
    def _project_opencode_restart_request(row: sqlite3.Row) -> dict[str, Any]:
        run_id_joined = row["run__id"]
        run_dict: dict[str, Any] | None = (
            {
                "id": run_id_joined,
                "boot_id": row["run__boot_id"],
                "state": row["run__state"],
                "started_at": row["run__started_at"],
                "finished_at": row["run__finished_at"],
                "answer_json": row["run__answer_json"],
            }
            if run_id_joined is not None
            else None
        )
        admission_state = row["admission_state"]
        effective_state = (
            run_dict["state"]
            if admission_state == "assigned" and run_dict is not None
            else admission_state
        )
        return {
            "id": row["id"],
            "requested_by": row["requested_by"],
            "requested_at": row["requested_at"],
            "admission_state": admission_state,
            "effective_state": effective_state,
            "ready_at": row["ready_at"],
            "stop_generation": row["stop_generation"],
            "run_id": row["run_id"],
            "cancelled_at": row["cancelled_at"],
            "cancelled_by": row["cancelled_by"],
            "cancel_reason": row["cancel_reason"],
            "run": run_dict,
        }

    # @beacon[
    #   id=engine-room@Room.opencode_restart_request,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=PK lookup on operations.opencode_restart_requests LEFT JOIN opencode_restart_runs projecting effective_state (run state when assigned, else admission_state) and run dict; returns not_found when absent and unknown_coverage when tables are absent.,
    # ]
    @_query
    def opencode_restart_request(self, request_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of one OpenCode restart request joined with its optional run."""
        rid = _non_empty_str(request_id, "request_id")
        rows = self._sql_read(
            self._F8_RESTART_REQUEST_SELECT
            + "FROM opencode_restart_requests AS r "
            + "LEFT JOIN opencode_restart_runs AS run ON run.id = r.run_id "
            + "WHERE r.id = ?",
            (rid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"opencode restart request not found: {rid}"))
        return self._answer(data=self._project_opencode_restart_request(rows[0]))

    # @beacon[
    #   id=engine-room@Room.opencode_restart_requests,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Bounded keyset-paged reader over operations.opencode_restart_requests (cap 500) using opencode_restart_requests_state_id when admission_state is given or PK index when omitted, LEFT JOIN opencode_restart_runs projecting effective_state.,
    # ]
    @_query
    def opencode_restart_requests(
        self,
        *,
        admission_state: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Keyset-paged listing of OpenCode restart requests optionally filtered by `admission_state`."""
        if admission_state is not None and (
            not isinstance(admission_state, str) or admission_state not in self._F8_RESTART_ADMISSION_STATES
        ):
            raise ValueError(
                f"admission_state must be one of {', '.join(self._F8_RESTART_ADMISSION_STATES)}"
            )
        lim = self._f8_limit(limit)
        after_id = self._text_cursor("opencode_restart_requests", cursor)
        if admission_state is not None:
            if after_id is None:
                rows = self._sql_read(
                    self._F8_RESTART_REQUEST_SELECT
                    + "FROM opencode_restart_requests AS r INDEXED BY opencode_restart_requests_state_id "
                    + "LEFT JOIN opencode_restart_runs AS run ON run.id = r.run_id "
                    + "WHERE r.admission_state = ? ORDER BY r.id ASC LIMIT ?",
                    (admission_state, lim + 1),
                    tx=tx,
                )
            else:
                rows = self._sql_read(
                    self._F8_RESTART_REQUEST_SELECT
                    + "FROM opencode_restart_requests AS r INDEXED BY opencode_restart_requests_state_id "
                    + "LEFT JOIN opencode_restart_runs AS run ON run.id = r.run_id "
                    + "WHERE r.admission_state = ? AND r.id > ? ORDER BY r.id ASC LIMIT ?",
                    (admission_state, after_id, lim + 1),
                    tx=tx,
                )
        else:
            if after_id is None:
                rows = self._sql_read(
                    self._F8_RESTART_REQUEST_SELECT
                    + "FROM opencode_restart_requests AS r "
                    + "LEFT JOIN opencode_restart_runs AS run ON run.id = r.run_id "
                    + "WHERE r.id >= '' ORDER BY r.id ASC LIMIT ?",
                    (lim + 1,),
                    tx=tx,
                )
            else:
                rows = self._sql_read(
                    self._F8_RESTART_REQUEST_SELECT
                    + "FROM opencode_restart_requests AS r "
                    + "LEFT JOIN opencode_restart_runs AS run ON run.id = r.run_id "
                    + "WHERE r.id > ? ORDER BY r.id ASC LIMIT ?",
                    (after_id, lim + 1),
                    tx=tx,
                )
        more = len(rows) > lim
        items = [self._project_opencode_restart_request(r) for r in rows[:lim]]
        next_cursor = _cursor("opencode_restart_requests", items[-1]["id"]) if (more and items) else None
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.opencode_restart_run,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=PK lookup on operations.opencode_restart_runs(id) returning {id, boot_id, state, started_at, finished_at, answer_json} or not_found.,
    # ]
    @_query
    def opencode_restart_run(self, run_id: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of one OpenCode restart run."""
        rid = _non_empty_str(run_id, "run_id")
        rows = self._sql_read(
            "SELECT id, boot_id, state, started_at, finished_at, answer_json "
            "FROM opencode_restart_runs WHERE id = ?",
            (rid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"opencode restart run not found: {rid}"))
        return self._answer(data=self._project_opencode_restart_run(rows[0]))

    # @beacon[
    #   id=engine-room@Room.opencode_restart_runs,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Bounded keyset-paged reader over operations.opencode_restart_runs (cap 500): uses opencode_restart_runs_state with rowid cursor (zero temp B-tree) when state is given, or PK index when omitted.,
    # ]
    @_query
    def opencode_restart_runs(
        self,
        *,
        state: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Keyset-paged listing of OpenCode restart runs optionally filtered by `state`."""
        if state is not None and (
            not isinstance(state, str) or state not in self._F8_RESTART_RUN_STATES
        ):
            raise ValueError(f"state must be one of {', '.join(self._F8_RESTART_RUN_STATES)}")
        lim = self._f8_limit(limit)
        if state is not None:
            after_rid = self._id_cursor("opencode_restart_runs_state", cursor)
            if after_rid is None:
                rows = self._sql_read(
                    "SELECT rowid AS _rid, id, boot_id, state, started_at, finished_at, answer_json "
                    "FROM opencode_restart_runs INDEXED BY opencode_restart_runs_state "
                    "WHERE state = ? ORDER BY rowid ASC LIMIT ?",
                    (state, lim + 1),
                    tx=tx,
                )
            else:
                rows = self._sql_read(
                    "SELECT rowid AS _rid, id, boot_id, state, started_at, finished_at, answer_json "
                    "FROM opencode_restart_runs INDEXED BY opencode_restart_runs_state "
                    "WHERE state = ? AND rowid > ? ORDER BY rowid ASC LIMIT ?",
                    (state, after_rid, lim + 1),
                    tx=tx,
                )
            more = len(rows) > lim
            page_rows = rows[:lim]
            items = [self._project_opencode_restart_run(r) for r in page_rows]
            next_cursor = (
                _cursor("opencode_restart_runs_state", int(page_rows[-1]["_rid"]))
                if (more and page_rows)
                else None
            )
            return self._answer(items=items, more=more, cursor=next_cursor)

        after_id = self._text_cursor("opencode_restart_runs", cursor)
        if after_id is None:
            rows = self._sql_read(
                "SELECT id, boot_id, state, started_at, finished_at, answer_json "
                "FROM opencode_restart_runs WHERE id >= '' ORDER BY id ASC LIMIT ?",
                (lim + 1,),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                "SELECT id, boot_id, state, started_at, finished_at, answer_json "
                "FROM opencode_restart_runs WHERE id > ? ORDER BY id ASC LIMIT ?",
                (after_id, lim + 1),
                tx=tx,
            )
        more = len(rows) > lim
        items = [self._project_opencode_restart_run(r) for r in rows[:lim]]
        next_cursor = _cursor("opencode_restart_runs", items[-1]["id"]) if (more and items) else None
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.standing_stand_down,
    #   slice_labels=opc-room-api,opc-data-map,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=PK lookup on operations.standing_stand_downs(seat) for canonical standing seats (role:inbox, role:desk, role:allocator), returning seat_number-scoped stand-down fact or not_found.,
    # ]
    @_query
    def standing_stand_down(self, seat: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of one standing seat's `seat_number`-scoped stand-down declaration."""
        if not isinstance(seat, str) or seat not in self._F8_STANDING_SEATS:
            raise ValueError(f"seat must be one of {', '.join(self._F8_STANDING_SEATS)}")
        rows = self._sql_read(
            "SELECT seat, seat_number, stood_down_at, stood_down_by "
            "FROM standing_stand_downs WHERE seat = ?",
            (seat,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"standing stand-down not found: {seat}"))
        row = rows[0]
        return self._answer(
            data={
                "seat": row["seat"],
                "seat_number": int(row["seat_number"]),
                "stood_down_at": row["stood_down_at"],
                "stood_down_by": row["stood_down_by"],
            }
        )

    # @beacon[
    #   id=engine-room@Room.program_wait,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=PK lookup on operations.program_waits(program) validating canonical [ap:CORE] handle and returning {program, waited_on_at, waited_on_by} or not_found.,
    # ]
    @_query
    def program_wait(self, program: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of a program's Dan-waits-on declaration."""
        pid = _ap_handle(program)
        rows = self._sql_read(
            "SELECT program, waited_on_at, waited_on_by FROM program_waits WHERE program = ?",
            (pid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"program wait not found: {pid}"))
        return self._answer(data=dict(rows[0]))

    # @beacon[
    #   id=engine-room@Room.program_waits,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Bounded keyset-paged PK scan over operations.program_waits (cap 500, ORDER BY program ASC) for oc.sh managers.,
    # ]
    @_query
    def program_waits(
        self,
        *,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Keyset-paged listing of active `program_waits` declarations in `program ASC` order."""
        lim = self._f8_limit(limit)
        after_prog = self._text_cursor("program_waits", cursor)
        if after_prog is None:
            rows = self._sql_read(
                "SELECT program, waited_on_at, waited_on_by "
                "FROM program_waits WHERE program >= '' ORDER BY program ASC LIMIT ?",
                (lim + 1,),
                tx=tx,
            )
        else:
            rows = self._sql_read(
                "SELECT program, waited_on_at, waited_on_by "
                "FROM program_waits WHERE program > ? ORDER BY program ASC LIMIT ?",
                (after_prog, lim + 1),
                tx=tx,
            )
        more = len(rows) > lim
        items = [dict(r) for r in rows[:lim]]
        next_cursor = _cursor("program_waits", items[-1]["program"]) if (more and items) else None
        return self._answer(items=items, more=more, cursor=next_cursor)

    # @beacon[
    #   id=engine-room@Room.delete_guard_mode,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Singleton PK lookup on operations.delete_guard_mode(id = 1) returning {mode, version, set_at, set_by} (omitting constant structural id) or not_found.,
    # ]
    @_query
    def delete_guard_mode(self, *, tx: Any = None) -> dict[str, Any]:
        """Singleton delete-guard mode `{mode, version, set_at, set_by}`, or `not_found`."""
        rows = self._sql_read(
            "SELECT mode, version, set_at, set_by FROM delete_guard_mode WHERE id = 1",
            (),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", "delete_guard_mode is not recorded"))
        row = rows[0]
        return self._answer(
            data={
                "mode": row["mode"],
                "version": int(row["version"]),
                "set_at": row["set_at"],
                "set_by": row["set_by"],
            }
        )

    # @beacon[
    #   id=engine-room@Room.backup_deadline,
    #   slice_labels=opc-room-api,opc-data-map,opc-mail,
    #   kind=ast,
    #   comment=Single-snapshot PK lookup on operations.backup_deadlines(key) + PK lookup of messages(message_id) projecting {key, n, message_id, message} (matching Room.deadline) or not_found.,
    # ]
    @_query
    def backup_deadline(self, key: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of one `backup_deadlines` head pointer and its projected `messages` row."""
        bkey = _non_empty_str(key, "key")

        def run(reader: Any) -> dict[str, Any]:
            rows = self._sql_read(
                "SELECT key, n, message_id FROM backup_deadlines WHERE key = ?",
                (bkey,),
                tx=reader,
            )
            if not rows:
                return self._answer(error=("not_found", f"backup deadline not found: {bkey}"))
            row = rows[0]
            mid = int(row["message_id"])
            msg_rows = self._sql_read(
                "SELECT * FROM messages WHERE id = ?",
                (mid,),
                tx=reader,
            )
            msg_data = _project_message(msg_rows[0]) if msg_rows else None
            return self._answer(
                data={
                    "key": row["key"],
                    "n": int(row["n"]),
                    "message_id": mid,
                    "message": msg_data,
                }
            )

        if tx is not None:
            return run(tx)
        with self.store.read_snapshot() as snap:
            return run(snap)

    # @beacon[
    #   id=engine-room@Room.archive_target,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=PK lookup on operations.archive_targets(program) validating canonical [ap:CORE] handle and returning {program, dock, set_by, set_at} or not_found.,
    # ]
    @_query
    def archive_target(self, program: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of a program's recorded earlier-record Dock handle."""
        pid = _ap_handle(program)
        rows = self._sql_read(
            "SELECT program, dock, set_by, set_at FROM archive_targets WHERE program = ?",
            (pid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"archive target not found: {pid}"))
        return self._answer(data=dict(rows[0]))

    # @beacon[
    #   id=engine-room@Room.program_archive,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=PK lookup on operations.program_archives(program) validating canonical [ap:CORE] handle and returning {program, archive_path, archive_sha256, observed_by, observed_at, basis} or not_found.,
    # ]
    @_query
    def program_archive(self, program: str, *, tx: Any = None) -> dict[str, Any]:
        """Single PK lookup of a program's recorded whole-program archive fact."""
        pid = _ap_handle(program)
        rows = self._sql_read(
            "SELECT program, archive_path, archive_sha256, observed_by, observed_at, basis "
            "FROM program_archives WHERE program = ?",
            (pid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"program archive not found: {pid}"))
        return self._answer(data=dict(rows[0]))

    # O1 standing seat latest-number reader (F8 N-1, U8-P4)
    # @beacon[
    #   id=engine-room@Room.seat_latest_number,
    #   slice_labels=opc-room-api,opc-data-map,
    #   kind=ast,
    #   comment=Read a seat's largest recorded seat_number strictly via covering partial index idx_sessions_seat_seat_number (filtering seat_number IS NOT NULL so crashed starts return None), zero table lookup and zero scan.,
    # ]
    @_query
    def seat_latest_number(self, seat: str, *, tx: Any = None) -> dict[str, Any]:
        """Largest recorded seat_number for `seat` via covering index idx_sessions_seat_seat_number, or None."""
        target = _non_empty_str(seat, "seat")
        rows = self._sql_read(
            "SELECT seat_number FROM sessions INDEXED BY idx_sessions_seat_seat_number "
            "WHERE seat = ? AND seat IS NOT NULL AND seat_number IS NOT NULL "
            "ORDER BY seat_number DESC LIMIT 1",
            (target,),
            tx=tx,
        )
        return self._answer(
            data={
                "seat": target,
                "seat_number": int(rows[0]["seat_number"]) if rows else None,
            }
        )

    # @beacon[
    #   id=engine-room@Room.lifecycle_disposition,
    #   slice_labels=opc-room-api,opc-data-map,opc-session-lifecycle,
    #   kind=ast,
    #   comment=PK lookup on operations.lifecycle_dispositions joined to sessions on d.session = s.id (active iff d.generation = s.generation); returns not_found when absent or inactive under active_only=True, and fails closed unknown_coverage when lifecycle_dispositions is absent.,
    # ]
    @_query
    def lifecycle_disposition(
        self,
        session_id: str,
        *,
        active_only: bool = True,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Single PK lookup of a Claude/Neon session's recorded lifecycle disposition."""
        sid = _non_empty_str(session_id, "session_id")
        if not isinstance(active_only, bool):
            raise ValueError("active_only must be bool")
        rows = self._sql_read(
            "SELECT d.session, d.generation, d.disposition, d.reason, d.decided_by, d.decided_at, "
            "s.generation AS session_generation "
            "FROM lifecycle_dispositions AS d "
            "JOIN sessions AS s ON s.id = d.session "
            "WHERE d.session = ?",
            (sid,),
            tx=tx,
        )
        if not rows:
            return self._answer(error=("not_found", f"lifecycle disposition not found: {sid}"))
        row = rows[0]
        active = row["generation"] == row["session_generation"]
        if active_only and not active:
            return self._answer(error=("not_found", f"lifecycle disposition not active: {sid}"))
        return self._answer(
            data={
                "session": row["session"],
                "generation": int(row["generation"]),
                "disposition": row["disposition"],
                "reason": row["reason"],
                "decided_by": row["decided_by"],
                "decided_at": row["decided_at"],
                "active": active,
            }
        )

    # @beacon[
    #   id=engine-room@Room.lifecycle_dispositions,
    #   slice_labels=opc-room-api,opc-data-map,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Bounded keyset-paged PK scan over operations.lifecycle_dispositions joined to sessions (ORDER BY d.session ASC, cap 500, zero scan or temp B-tree); defaults to active_only=True (d.generation = s.generation) with optional disposition filter ('settled'|'kept') and fails closed unknown_coverage when absent.,
    # ]
    @_query
    def lifecycle_dispositions(
        self,
        *,
        active_only: bool = True,
        disposition: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        """Keyset-paged listing of recorded `lifecycle_dispositions` rows in `d.session ASC` order."""
        if not isinstance(active_only, bool):
            raise ValueError("active_only must be bool")
        if disposition is not None and (
            not isinstance(disposition, str) or disposition not in ("settled", "kept")
        ):
            raise ValueError("disposition must be 'settled' or 'kept'")
        lim = self._f8_limit(limit)
        after_sid = self._text_cursor("lifecycle_dispositions", cursor)
        where = ["d.session >= ''" if after_sid is None else "d.session > ?"]
        params: list[Any] = [] if after_sid is None else [after_sid]
        if active_only:
            where.append("d.generation = s.generation")
        if disposition is not None:
            where.append("d.disposition = ?")
            params.append(disposition)
        params.append(lim + 1)
        sql = (
            "SELECT d.session, d.generation, d.disposition, d.reason, d.decided_by, d.decided_at, "
            "s.generation AS session_generation "
            "FROM lifecycle_dispositions AS d "
            "JOIN sessions AS s ON s.id = d.session "
            f"WHERE {' AND '.join(where)} "
            "ORDER BY d.session ASC LIMIT ?"
        )
        rows = self._sql_read(sql, tuple(params), tx=tx)
        more = len(rows) > lim
        items = [
            {
                "session": r["session"],
                "generation": int(r["generation"]),
                "disposition": r["disposition"],
                "reason": r["reason"],
                "decided_by": r["decided_by"],
                "decided_at": r["decided_at"],
                "active": r["generation"] == r["session_generation"],
            }
            for r in rows[:lim]
        ]
        next_cursor = _cursor("lifecycle_dispositions", items[-1]["session"]) if (more and items) else None
        return self._answer(items=items, more=more, cursor=next_cursor)
