#!/usr/bin/env python3
"""oc_seat.py — Destination 2 seat lifecycle CLI over locked Core I-1..I-16, RB-3/RB-4, R22, R9, and Desk D-648 pt 2.

Every fresh start calls `oc_backend.backend_for` once and runs Core X11 admission across all three engines
(claude, opencode, antigravity). Every existing session's engine comes from `Room.session(S)['engine']`.
Dispatch writes two transactions (`sessions.start`, then `M1` + dispatcher's `I-10` ring) and confirms M1
delivery via `await_first_input_delivery` (arming `Room.open_state_watch()` before reading, zero timer/poll).
Self-forks enforce LOCKED `R9` (`fork_context_limit` direct from `scripts/.oc_config.json`, zero code default,
`--override-context`) and LOCKED `R22` (OpenCode `--before <messageID>` four-step contract; bare shell refuses
`before_message_required`).
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import math
import os
import re
import selectors
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import agent_catalog  # noqa: E402
import allocator_providers  # noqa: E402
import background_seat_policy  # noqa: E402
import gpt62_launch_guard  # noqa: E402
import model_catalog  # noqa: E402
import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_receipt  # noqa: E402
import oc_seat_posture  # noqa: E402
import seat_roles  # noqa: E402
import session_ids  # noqa: E402
from engine import identity, state as state_pkg  # noqa: E402
from engine.alloc import fillers as f3_fillers  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.operations import fillers as ops_fillers  # noqa: E402
from engine.refusals.store import record_refusal_after_rollback  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    StateRefused,
    messages as state_messages,
    park_write_modules,
    resume_write_modules,
    sessions as state_sessions,
)
from engine.store import StaleBuildError, Store  # noqa: E402


def read_text_source(path: str | None, *, strip: bool = True, allow_empty: bool = False) -> str:
    """Read literal UTF-8 from a path or stdin (-); refuse empty input unless allow_empty."""
    if not path:
        raise SystemExit("give the text with --file PATH (or --file - for stdin)")
    if path == "-":
        source = getattr(sys.stdin, "buffer", sys.stdin).read()
        data = source.decode("utf-8-sig", "replace") if isinstance(source, bytes) else source
    else:
        p = Path(path)
        if not p.exists():
            raise SystemExit(f"--file {path}: not found")
        data = p.read_text(encoding="utf-8-sig")
    if not allow_empty and not data.strip():
        raise SystemExit(f"--file {path}: empty")
    return data.strip() if strip else data


def prose_flag(parser, flag, *, file_flags=(), group=None, required=False, strip=True, allow_empty=False, **kwargs):
    """Add --X TEXT / --X-file PATH (- is stdin), preserving argparse semantics."""
    positional = not flag.startswith("-")
    files = file_flags or (("--" if positional else "") + flag.replace("_", "-") + "-file",)
    if positional:
        kwargs.update(nargs="?", default=argparse.SUPPRESS)

    def from_file(path):
        try:
            return read_text_source(path, strip=strip, allow_empty=allow_empty)
        except (OSError, UnicodeError, SystemExit) as error:
            parser.exit(2, f"{parser.prog}: error: {files[0]} {path!r}: {error}\n")

    target = group if group is not None else parser.add_mutually_exclusive_group(required=required)
    inline = target.add_argument(flag, **kwargs)
    file_options = dict(kwargs)
    file_options.pop("nargs", None)
    file_options.update(
        dest=inline.dest,
        default=argparse.SUPPRESS,
        metavar="PATH",
        type=from_file,
        help=f"{kwargs.get('help', 'the same text')}; UTF-8 file, or - for stdin.",
    )
    target.add_argument(*files, **file_options)
    return inline


def _workflowy_http_cls():
    from oc_common import WorkflowyHTTP

    return WorkflowyHTTP

REPO = HERE.parent
CONFIG_PATH = HERE / ".oc_config.json"
DEFAULT_CATALOG_PATH = REPO / "config" / "allocator-providers.json"
VARIANTS: tuple[str, ...] = model_catalog.canonical_efforts()
QUICK_DIR = agent_catalog.QUICK_WORKER_DIR
CAST_CWD = QUICK_DIR

_AUTO_RESUME_ROLES = frozenset({
    "conductor",
    "conductor_fork",
    "worker",
    "helper",
    "seat",
    "relay-leg",
    "relay-auditor",
    "manager_fork",
})
_NO_AUTO_RESUME_ROLES = frozenset({"base", "standing"})


# ------------------------------------------------------------------------------------ configuration & catalog helpers

def load_provider_catalog(path: Path | None = None) -> dict[str, Any] | None:
    """Load exact provider/model/rule catalog JSON (returns None if absent/unreadable so X11 fails closed)."""
    target = DEFAULT_CATALOG_PATH if path is None else Path(path)
    if not target.exists():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _read_config_json(config_path: Path | None = None) -> tuple[dict[str, Any], Path]:
    target = CONFIG_PATH if config_path is None else Path(config_path)
    if not target.exists():
        raise oc_backend.SeatError(
            f"❌ configuration file {target} is missing",
            oc_backend.EXIT_ERROR,
            code="missing_config_file",
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise oc_backend.SeatError(
            f"❌ configuration file {target} is unreadable ({exc})",
            oc_backend.EXIT_ERROR,
            code="invalid_config_file",
        ) from None
    if not isinstance(raw, dict):
        raise oc_backend.SeatError(
            f"❌ configuration file {target} must hold a JSON object",
            oc_backend.EXIT_ERROR,
            code="invalid_config_file",
        )
    return raw, target


def read_self_fork_config_float(key: str, *, config_path: Path | None = None) -> float:
    """Read a required (0, 1] fraction key directly from scripts/.oc_config.json (zero default, zero env override)."""
    data, target = _read_config_json(config_path)
    if key not in data or data[key] is None:
        raise oc_backend.SeatError(
            f"❌ required self-fork configuration key {key!r} is missing from {target}",
            oc_backend.EXIT_ERROR,
            code="missing_config_key",
        )
    raw = data[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise oc_backend.SeatError(
            f"❌ invalid self-fork configuration key {key!r}={raw!r} in {target}: expected a fraction in (0, 1]",
            oc_backend.EXIT_ERROR,
            code="invalid_config_value",
        )
    val = float(raw)
    if not (math.isfinite(val) and 0.0 < val <= 1.0):
        raise oc_backend.SeatError(
            f"❌ invalid self-fork configuration key {key!r}={raw!r} in {target}: expected a fraction in (0, 1]",
            oc_backend.EXIT_ERROR,
            code="invalid_config_value",
        )
    return val


def read_self_fork_config_int(key: str, *, config_path: Path | None = None) -> int:
    """Read a required positive integer key directly from scripts/.oc_config.json (zero default, zero env override)."""
    data, target = _read_config_json(config_path)
    if key not in data or data[key] is None:
        raise oc_backend.SeatError(
            f"❌ required self-fork configuration key {key!r} is missing from {target}",
            oc_backend.EXIT_ERROR,
            code="missing_config_key",
        )
    raw = data[key]
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise oc_backend.SeatError(
            f"❌ invalid self-fork configuration key {key!r}={raw!r} in {target}: expected a positive integer",
            oc_backend.EXIT_ERROR,
            code="invalid_config_value",
        )
    return int(raw)


def auto_resume_default(
    role: str,
    *,
    engine: str,
    standing_role: str | None = None,
    attested_job: bool = False,
    no_auto_resume: bool = False,
) -> int:
    """F5 locked auto_resume_on_mail default (1 on Claude/Neon for active work roles; 0 otherwise)."""
    if no_auto_resume or engine not in ("claude", "antigravity"):
        return 0
    if standing_role is not None or attested_job or role in _NO_AUTO_RESUME_ROLES:
        return 0
    return 1 if role in _AUTO_RESUME_ROLES else 0


def _open_store_and_room(
    store: Store | None = None,
    room: Room | None = None,
) -> tuple[Store, Room, bool]:
    if room is not None:
        return room.store, room, False
    if store is not None:
        return store, Room.over(store), False
    opened = Store.open()
    return opened, Room.over(opened), True


def _close_if_owned(store: Store, owned: bool) -> None:
    if owned:
        store.close()


def _require_room_session(room: Room, session_id: str, *, live: bool = False) -> dict[str, Any]:
    """Read exact PK session row from Room; absent row refuses `no_session_row` by name."""
    ans = room.session(session_id, live=live)
    if not isinstance(ans, dict) or ans.get("ok") is not True or not isinstance(ans.get("data"), dict):
        err = ans.get("error") if isinstance(ans, dict) and isinstance(ans.get("error"), dict) else {}
        code = (
            (ans.get("code") if isinstance(ans, dict) else None)
            or err.get("code")
            or ("room_unreadable" if isinstance(ans, dict) and ans.get("ok") is True else "no_session_row")
        )
        if code == "not_found":
            code = "no_session_row"
        msg = (
            (ans.get("message") if isinstance(ans, dict) else None)
            or err.get("message")
            or (
                f"Room.session({session_id!r}) returned malformed data"
                if isinstance(ans, dict) and ans.get("ok") is True
                else f"session {session_id!r} has no row"
            )
        )
        raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
    return dict(ans["data"])


def _require_room_program(room: Room, program: str) -> dict[str, Any]:
    """Read exact PK program row from Room; absent row refuses `no_program` by name."""
    ans = room.program(program, live=False)
    if not isinstance(ans, dict) or ans.get("ok") is not True:
        err = (ans or {}).get("error") if isinstance(ans, dict) else {}
        code = (err or {}).get("code") or "no_program"
        if code == "not_found":
            code = "no_program"
        msg = (err or {}).get("message") or f"program {program!r} has no row"
        raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
    return dict(ans["data"])


def seal_warning(program: str | None, *, room: Room | None = None) -> str | None:
    """Read program lifecycle strictly from Room.program; warn on sealed or not recorded."""
    if not program:
        return None
    store, target_room, owned = _open_store_and_room(room=room)
    try:
        ans = target_room.program(program, live=False)
        if not isinstance(ans, dict) or ans.get("ok") is not True:
            err = (ans or {}).get("error") if isinstance(ans, dict) else {}
            return f"⚠️ program {program}: {(err or {}).get('code') or 'unreadable'}"
        lifecycle = (ans.get("data") or {}).get("lifecycle")
        if lifecycle == "sealed":
            return f"⚠️ program {program} is sealed"
        if lifecycle is None:
            return f"⚠️ program {program} lifecycle is not recorded"
        return None
    finally:
        _close_if_owned(store, owned)


def root_is_quick(program: str, *, room: Room | None = None) -> bool:
    """Return True if Room.program_kind(program) is 'quick', False if 'full'; raise SeatError on typed refusal."""
    store, target_room, owned = _open_store_and_room(room=room)
    try:
        ans = target_room.program_kind(program)
        if not isinstance(ans, dict) or ans.get("ok") is not True:
            err = (ans or {}).get("error") if isinstance(ans, dict) else {}
            code = (err or {}).get("code") or "not_recorded"
            msg = (err or {}).get("message") or f"kind for {program} is not recorded"
            raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
        return ans["data"]["kind"] == "quick"
    finally:
        _close_if_owned(store, owned)


# ------------------------------------------------------------------------------------ Desk D-648 point 2 delivery watch

# @beacon[
#   id=oc-seat@await_first_input_delivery,
#   slice_labels=opc-seat-lifecycle,opc-claude-seats,
#   kind=ast,
#   comment=Desk D-648 point 2 shared first-input delivery watch: arms Room.open_state_watch() BEFORE reading Room.message(M1), blocks in selectors with zero timer/sleep/poll until M1 enters passed/returned/not known or target session closes while waiting, and reports watch errors or cancellation with the last observed state and zero resend.,
# ]
def await_first_input_delivery(
    room: Any,
    m1_id: int | str,
    session_id: str,
    *,
    stop_fd: int | None = None,
) -> dict[str, Any]:
    """Arm Room.open_state_watch() before first read; block via selectors with zero timer, sleep, or poll."""
    open_watch = getattr(room, "open_state_watch", None)
    if not callable(open_watch):
        raise oc_backend.SeatError(
            "❌ state watch unavailable: Room.open_state_watch is required (pending 2c-hooks)",
            oc_backend.EXIT_UNKNOWN,
            code="state_watch_unavailable",
        )
    watch = open_watch()
    last_row: dict[str, Any] | None = None

    def _read_last_observed() -> dict[str, Any] | None:
        try:
            ans = room.message(m1_id)
            if isinstance(ans, dict) and ans.get("ok") is True and isinstance(ans.get("data"), dict):
                return dict(ans["data"])
        except Exception:  # noqa: BLE001 — fall back only to already-observed state when reporting watch failure
            pass
        return last_row

    try:
        while True:
            msg_ans = room.message(m1_id)
            if not isinstance(msg_ans, dict) or msg_ans.get("ok") is not True:
                err = (msg_ans or {}).get("error") if isinstance(msg_ans, dict) else {}
                code = (err or {}).get("code") or "message_unreadable"
                msg = (err or {}).get("message") or f"message {m1_id} unreadable"
                raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_UNKNOWN, code=code)
            row = dict(msg_ans["data"])
            last_row = row
            state = row.get("state")
            if state == "passed":
                return {
                    "ok": True,
                    "state": "passed",
                    "id": row["id"],
                    "passed_to": row.get("passed_to"),
                    "native_id": row.get("native_id"),
                    "passed_seq": row.get("passed_seq"),
                }
            if state == "returned":
                return {
                    "ok": False,
                    "state": "returned",
                    "id": row["id"],
                    "returned_why": row.get("returned_why"),
                }
            if state == "not known":
                return {
                    "ok": False,
                    "state": "not known",
                    "id": row["id"],
                }
            sess_ans = room.session(session_id, live=False)
            sess = (
                sess_ans.get("data")
                if isinstance(sess_ans, dict) and sess_ans.get("ok") is True
                else None
            )
            if state == "waiting" and isinstance(sess, dict) and sess.get("purge_state") == "purged":
                return {
                    "ok": False,
                    "state": "waiting",
                    "id": row["id"],
                    "reason": "session_deleted",
                }
            if state not in ("waiting", "passing"):
                return {
                    "ok": False,
                    "state": state,
                    "id": row["id"],
                }
            try:
                watch_fd = watch.fileno()
                with selectors.DefaultSelector() as sel:
                    sel.register(watch_fd, selectors.EVENT_READ, data="watch")
                    if stop_fd is not None:
                        sel.register(stop_fd, selectors.EVENT_READ, data="stop")
                    events = sel.select()
                fired = {key.data for key, _mask in events}
                if "stop" in fired:
                    observed = _read_last_observed() or row
                    return {
                        "ok": False,
                        "state": observed.get("state"),
                        "id": observed.get("id", m1_id),
                        "cancelled": True,
                    }
                drain = getattr(watch, "drain", None)
                if callable(drain):
                    drain()
                else:
                    os.read(watch_fd, 4096)
            except KeyboardInterrupt:
                observed = _read_last_observed()
                obs_state = observed.get("state") if observed else "unknown"
                raise oc_backend.SeatError(
                    f"❌ delivery watch cancelled for M-{m1_id} (last observed state: {obs_state}); M1 was NOT resent",
                    oc_backend.EXIT_UNKNOWN,
                    code="watch_cancelled",
                    error={
                        "code": "watch_cancelled",
                        "message": f"delivery watch cancelled (last observed state: {obs_state})",
                        "extra": {"id": m1_id, "last_state": obs_state},
                    },
                ) from None
            except Exception as exc:  # noqa: BLE001 — RoomWatchError or OS watch error: report loudly, zero poll fallback
                observed = _read_last_observed()
                obs_state = observed.get("state") if observed else "unknown"
                raise oc_backend.SeatError(
                    f"❌ delivery watch failed ({type(exc).__name__}: {exc}) for M-{m1_id} "
                    f"(last observed state: {obs_state}); M1 was NOT resent",
                    oc_backend.EXIT_UNKNOWN,
                    code="watch_error",
                    error={
                        "code": "watch_error",
                        "message": f"{type(exc).__name__}: {exc} (last observed state: {obs_state})",
                        "extra": {"id": m1_id, "last_state": obs_state},
                    },
                ) from None
    finally:
        close_fn = getattr(watch, "close", None)
        if callable(close_fn):
            close_fn()


# ------------------------------------------------------------------------------------ seat choice & admission


def _normalize_standing_role_cli(raw: str | None) -> str | None:
    """Normalize CLI --standing-role at the parser boundary to exact Design §3.5 'role:<name>'."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    return text if text.startswith("role:") else f"role:{text}"


def _check_neon_allowed(**kwargs: Any) -> bool:
    """Evaluate background_seat_policy.neon_allowed, mapping BackgroundSeatError to SeatError."""
    try:
        return background_seat_policy.neon_allowed(**kwargs)
    except background_seat_policy.BackgroundSeatError as exc:
        raise oc_backend.SeatError(f"❌ {exc}", oc_backend.EXIT_ERROR, code=exc.code) from exc


# @beacon[
#   id=oc-seat@agent_installed,
#   slice_labels=opc-basic,opc-agents-prompts,opc-opencode-sessions,
#   kind=ast,
#   comment=Read a named agent from its explicit intended native Location through a URL-encoded directory query; failed or malformed reads refuse loudly with no fallback or default timeout.,
# ]
def agent_installed(agent: str, *, directory: str) -> bool:
    """Read the intended Location's agents; preserve loud errors and no fallback."""
    try:
        agents = oc_client.oc_get("/api/agent?" + urllib.parse.urlencode({"location[directory]": directory}))
    except Exception as exc:  # noqa: BLE001
        raise oc_backend.SeatError(
            f"❌ OpenCode /api/agent read failed while checking {agent!r}: {exc}",
            oc_backend.EXIT_ERROR,
            code="opencode_agent_check_failed",
        ) from None
    if not isinstance(agents, list):
        raise oc_backend.SeatError(
            f"❌ OpenCode /api/agent returned unexpected payload for {agent!r}",
            oc_backend.EXIT_ERROR,
            code="opencode_agent_check_failed",
        )
    names = {str(item.get("name") or "") for item in agents if isinstance(item, dict)}
    return agent in names


# @beacon[
#   id=oc-seat@validate_quick_runtime,
#   slice_labels=opc-basic,opc-agents-prompts,opc-opencode-sessions,
#   kind=ast,
#   comment=Check exact provider/model presence and the existing optional agent at one caller-supplied intended native directory; preserve agent-before-model order, absence/error meanings and no default catalog substitution.,
# ]
def validate_quick_runtime(
    model_ref: dict[str, Any] | str, *, directory: str, agent: str | None = None,
) -> dict[str, Any]:
    """Check exact model and optional agent at the intended Location, preserving errors and order."""
    parts = oc_backend.model_parts(model_ref)
    if agent is not None and not agent_installed(agent, directory=directory):
        raise oc_backend.SeatError(
            f"❌ OpenCode agent {agent!r} is not installed in /api/agent",
            oc_backend.EXIT_ERROR,
            code="agent_not_installed",
        )
    try:
        models = oc_client.oc_models(directory=directory)
    except Exception as exc:  # noqa: BLE001
        raise oc_backend.SeatError(
            f"❌ OpenCode /api/model read failed: {exc}",
            oc_backend.EXIT_ERROR,
            code="opencode_model_check_failed",
        ) from None
    if not isinstance(models, list):
        raise oc_backend.SeatError(
            "❌ OpenCode /api/model returned unexpected payload",
            oc_backend.EXIT_ERROR,
            code="opencode_model_check_failed",
        )
    for entry in models:
        if (
            isinstance(entry, dict)
            and entry.get("providerID") == parts["provider"]
            and entry.get("id") == parts["model"]
        ):
            return entry
    raise oc_backend.SeatError(
        f"❌ OpenCode /api/model does not list {parts['provider']}/{parts['model']}",
        oc_backend.EXIT_ERROR,
        code="model_not_in_opencode",
    )


def _validate_engine_launch_choice(
    engine: str,
    *,
    agent: str | None,
    model: str | None,
    variant: str | None,
    allow_gpt62: bool = False,
) -> dict[str, Any]:
    """Validate launch choice for the single RB-3 engine answer (returns canonical_model + effort)."""
    if engine == "claude":
        return oc_backend.claude_launch_choice(agent=agent, model=model, variant=variant)
    if engine == "antigravity":
        inherited = None
        if agent and (native := oc_backend.native_quick_worker(agent)):
            inherited = native.get("effort")
            model = model or f"antigravity/{native['model']}"
        return oc_backend.agy_launch_choice(model or "", variant, inherited_variant=inherited)
    if model and "gpt-6.2" in model.lower() and not allow_gpt62:
        gpt62_launch_guard.check_launch(model, allow_gpt62=allow_gpt62)
    canonical = (
        oc_backend.canonical_model_id("opencode", model.split("#", 1)[0])
        if (isinstance(model, str) and "/" in model)
        else model
    )
    return {"model": model, "canonical_model": canonical, "effort": variant, "model_ref": model}


_COMPOSE_PROMPT_MODES: frozenset[str] = frozenset({"quick", "cast", "desk-run", "desk-grill"})
_DESK_PROMPT_PROFILES: dict[tuple[str, str], str] = {
    ("claude", "desk-run"): "claude_desk_run",
    ("antigravity", "desk-run"): "agy_desk_run",
    ("claude", "desk-grill"): "claude_desk_grill",
    ("antigravity", "desk-grill"): "agy_desk_grill",
}


# @beacon[
#   id=oc-seat@_compose_system_prompt,
#   slice_labels=opc-agents-prompts,opc-seat-lifecycle,
#   kind=ast,
#   comment=Selects role-matched launch doctrine for quick/cast/Desk/Grill on all three engines through prompt_composer and existing native adapters; reports live slot drift and preserves dispatch authority for cast, with no cwd-based carrier selection.,
# ]
def _compose_system_prompt(engine: str, *, mode: str, agent: str | None) -> str:
    """Compose role-matched fresh launch doctrine, independently of native Location."""
    if engine not in ("opencode", "claude", "antigravity"):
        raise oc_backend.SeatError(
            f"❌ invalid_engine: unsupported engine {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_engine",
        )
    if mode not in _COMPOSE_PROMPT_MODES:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: unsupported prompt composition mode {mode!r} "
            f"(expected one of {', '.join(sorted(_COMPOSE_PROMPT_MODES))})",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if engine == "opencode":
        import prompt_composer

        profile_id = {
            "quick": "opencode_quick_doctrine",
            "cast": "opencode_worker_doctrine",
            "desk-run": "opencode_desk_run",
            "desk-grill": "opencode_desk_grill",
        }[mode]
        composed = prompt_composer.compose(profile_id, agent=agent)
        for warning in composed.get("drift") or ():
            print(warning, file=sys.stderr)
        return composed["text"]
    if mode in ("desk-run", "desk-grill"):
        import prompt_composer

        profile_id = _DESK_PROMPT_PROFILES[(engine, mode)]
        composed = prompt_composer.compose(profile_id, agent=agent)
        for warning in composed.get("drift") or ():
            print(warning, file=sys.stderr)
        text = composed.get("text")
        if not isinstance(text, str) or not text.strip():
            raise oc_backend.SeatError(
                f"❌ empty_system_prompt: prompt profile {profile_id!r} rendered empty text",
                oc_backend.EXIT_ERROR,
                code="empty_system_prompt",
            )
        return text
    if engine == "claude":
        if agent:
            from claude_headless import seat_prompt

            if mode == "quick":
                text = seat_prompt.compose_quick_worker_prompt(agent)["text"]
            else:
                text = seat_prompt.compose_cast_worker_prompt(agent)["text"]
        else:
            import prompt_composer

            profile = "claude_quick_worker" if mode == "quick" else "claude_cast_worker"
            composed = prompt_composer.compose(profile)
            for warning in composed.get("drift") or ():
                print(warning, file=sys.stderr)
            text = composed.get("text")
        if not isinstance(text, str) or not text.strip():
            raise oc_backend.SeatError(
                f"❌ empty_system_prompt: Claude prompt for mode {mode!r} rendered empty text",
                oc_backend.EXIT_ERROR,
                code="empty_system_prompt",
            )
        return text
    if mode == "cast":
        import prompt_composer

        composed = prompt_composer.compose("agy_cast_worker", agent=agent)
        for warning in composed.get("drift") or ():
            print(warning, file=sys.stderr)
        text = composed["text"]
    else:
        from claude_headless import antigravity as agy_mod

        text = agy_mod.compose_quick_worker_prompt(agent or "quick-neon-xhigh")["text"]
    if not isinstance(text, str) or not text.strip():
        raise oc_backend.SeatError(
            f"❌ empty_system_prompt: Antigravity prompt for mode {mode!r} rendered empty text",
            oc_backend.EXIT_ERROR,
            code="empty_system_prompt",
        )
    return text


# @beacon[
#   id=oc-seat@prepare_launch_inputs,
#   slice_labels=opc-agents-prompts,opc-seat-lifecycle,
#   kind=ast,
#   comment=The shared six-field launch-input interface for fresh workers, bases, standing holders, daily and Relay stages, and Desk/view callers: validates one selected engine, prepares role doctrine, preserves explicit cwd and captured directories, and defaults OpenCode quick/cast to the one outside-home worker Location, Claude to REPO and Neon to its host workspace.,
# ]
def prepare_launch_inputs(
    engine: str,
    *,
    mode: str,
    agent: str | None = None,
    model: str | None = None,
    variant: str | None = None,
    cwd: str | None = None,
    allow_gpt62: bool = False,
) -> dict[str, Any]:
    """Resolve selected model/effort/agent, cwd and role doctrine for one fresh launch."""
    if engine not in ("opencode", "claude", "antigravity"):
        raise oc_backend.SeatError(
            f"❌ invalid_engine: unsupported engine {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_engine",
        )
    eff_model = model
    eff_variant = variant
    if engine == "opencode" and eff_model is None and agent is not None:
        try:
            spec = agent_catalog.require_agent(agent)
        except agent_catalog.UnknownAgentError as err:
            raise oc_backend.SeatError(
                f"❌ unknown_agent: {err}",
                oc_backend.EXIT_ERROR,
                code="unknown_agent",
            ) from None
        eff_model = spec.model
        eff_variant = eff_variant or spec.effort

    validated = _validate_engine_launch_choice(
        engine,
        agent=agent,
        model=eff_model,
        variant=eff_variant,
        allow_gpt62=allow_gpt62,
    )
    eff_agent = validated.get("agent") or agent
    if engine in ("claude", "antigravity"):
        out_model = validated["canonical_model"]
        out_variant = validated["effort"]
    else:
        out_model = eff_model
        out_variant = eff_variant
    if engine == "claude":
        eff_cwd: str | None = cwd or str(REPO)
    elif engine == "antigravity":
        eff_cwd = cwd
    else:
        eff_cwd = cwd or str(QUICK_DIR if mode == "quick" else CAST_CWD if mode == "cast" else REPO)
    system_prompt = _compose_system_prompt(engine, mode=mode, agent=eff_agent)
    return {
        "model": out_model,
        "requested_model": validated["canonical_model"],
        "variant": out_variant,
        "agent": eff_agent,
        "cwd": eff_cwd,
        "system_prompt": system_prompt,
    }


def _resolve_prompt_source() -> str | None:
    """Return the published companion commit for prompt_source, or None when absent/unpublished."""
    import published_source

    ident = published_source.identity_from_file(__file__)
    commit = ident.get("commit") if isinstance(ident, dict) else None
    return commit if isinstance(commit, str) and commit.strip() else None


def _resolve_fork_model_and_effort(
    engine: str,
    *,
    base_row: Mapping[str, Any],
    explicit_model: str | None,
    explicit_variant: str | None,
    label: str,
) -> tuple[str, str]:
    """Resolve canonical `<provider>/<model>` and validated effort for a Claude/Neon fork (SE-D2D3-38)."""
    if explicit_model is not None:
        raw_model, sep, inline_effort = str(explicit_model).strip().partition("#")
        canonical_in = oc_backend.canonical_model_id(engine, raw_model)
        spec = f"{canonical_in}#{inline_effort}" if sep else canonical_in
        if explicit_variant is not None or sep:
            if engine == "claude":
                validated = oc_backend.claude_launch_choice(model=spec, variant=explicit_variant)
            else:
                validated = oc_backend.agy_launch_choice(spec, explicit_variant)
            return validated["canonical_model"], validated["effort"]
        base_effort = base_row.get("effort")
        if base_effort is None:
            raise oc_backend.SeatError(
                f"❌ effort_not_recorded: {label} has null effort and --variant was not supplied",
                oc_backend.EXIT_ERROR,
                code="effort_not_recorded",
            )
        if engine == "claude":
            validated = oc_backend.claude_launch_choice(model=canonical_in, variant=base_effort)
        else:
            validated = oc_backend.agy_launch_choice(canonical_in, inherited_variant=base_effort)
        return validated["canonical_model"], validated["effort"]

    base_model = base_row.get("model")
    if not base_model:
        raise oc_backend.SeatError(
            f"❌ model_not_known: {label} has null model and --model was not supplied",
            oc_backend.EXIT_ERROR,
            code="model_not_known",
        )
    canonical_base = oc_backend.canonical_model_id(engine, base_model)
    eff_effort = explicit_variant if explicit_variant is not None else base_row.get("effort")
    if eff_effort is None:
        raise oc_backend.SeatError(
            f"❌ effort_not_recorded: {label} has null effort and --variant was not supplied",
            oc_backend.EXIT_ERROR,
            code="effort_not_recorded",
        )
    if engine == "claude":
        validated = oc_backend.claude_launch_choice(model=canonical_base, variant=eff_effort)
    else:
        validated = oc_backend.agy_launch_choice(
            canonical_base,
            variant=explicit_variant,
            inherited_variant=None if explicit_variant is not None else base_row.get("effort"),
        )
    return validated["canonical_model"], validated["effort"]


def _route_once(agent: str | None, model: str | None) -> str:
    """Single RB-3 backend_for call per fresh start."""
    target = model if model else agent
    if not target:
        raise oc_backend.SeatError("❌ give --agent or --model", oc_backend.EXIT_ERROR, code="missing_model")
    return oc_backend.backend_for(target)


# ------------------------------------------------------------------------------------ LOCKED R9 self-fork context limit

def _positive_nonbool_int(val: Any) -> int | None:
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        return None
    return val


def _read_opencode_self_fork_fill_detail(
    parent_id: str,
    *,
    before: str,
    room: Room | None = None,
) -> tuple[float | None, str | None, float | None, int | None]:
    """LOCKED R9 / F1+F3 §3.13: thin delegate to Room.opencode_live_context(parent_id, before=before).

    Uses Room's single bounded live OpenCode extractor (n=10 assistant + input + cache.read + cache.write
    against exact executed (providerID, id) limits in the native session's observed current Location);
    Room alone reads the exact session and scoped catalog. Any absence returns
    (None, reason, None, None) — never 0.
    """
    owned_store: Store | None = None
    if room is None:
        opened = Room.open()
        target_room = opened
        owned_store = opened.store
    else:
        target_room = room
    try:
        ans = target_room.opencode_live_context(parent_id, before=before)
    finally:
        if owned_store is not None:
            owned_store.close()
    if not isinstance(ans, Mapping) or not ans.get("ok"):
        code = ans.get("code") if isinstance(ans, Mapping) else "room_error"
        msg = ans.get("message") if isinstance(ans, Mapping) else "Room.opencode_live_context failed"
        return None, f"{code}: {msg}", None, None
    lc = ans.get("data")
    if not isinstance(lc, Mapping):
        return None, "Room.opencode_live_context returned malformed data", None, None
    if lc.get("state") != "measured":
        raw_reason = lc.get("reason")
        reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else "opencode live_context is not known"
        return None, reason, None, None
    tokens = lc.get("tokens")
    window = lc.get("window")
    if (
        isinstance(tokens, bool)
        or not isinstance(tokens, int)
        or tokens < 0
        or isinstance(window, bool)
        or not isinstance(window, int)
        or window <= 0
    ):
        return None, "Room.opencode_live_context returned invalid tokens or window", None, None
    return float(tokens) / float(window), None, float(tokens), window


def read_opencode_self_fork_fill(
    parent_id: str,
    *,
    before: str,
    room: Room | None = None,
) -> tuple[float | None, str | None]:
    """LOCKED R9 / F1+F3 §3.13: delegate to Room.opencode_live_context via _read_opencode_self_fork_fill_detail."""
    used, why_unknown, _tokens, _window = _read_opencode_self_fork_fill_detail(parent_id, before=before, room=room)
    return used, why_unknown


def check_fork_room(
    used: float | None,
    *,
    override_context: bool = False,
    config_path: Path | None = None,
    who: str = "Manager",
    why_unknown: str | None = None,
) -> dict[str, Any]:
    """Enforce R9 fork_context_limit from scripts/.oc_config.json; refuses >= limit AND not known unless overridden."""
    limit = read_self_fork_config_float("fork_context_limit", config_path=config_path)
    if override_context:
        return {"allowed": True, "overridden": True, "used": used, "limit": limit}
    if used is None or isinstance(used, bool) or not math.isfinite(float(used)):
        detail = f" ({why_unknown})" if why_unknown else ""
        raise oc_backend.SeatError(
            f"❌ context_not_known: {who} self-fork context fill is not known{detail}; "
            "pass --override-context to proceed anyway",
            oc_backend.EXIT_CONTEXT,
            code="context_not_known",
        )
    fill = float(used)
    if fill >= limit:
        raise oc_backend.SeatError(
            f"❌ context_limit_reached: {who} context fill {fill * 100:.1f}% is at or above "
            f"fork_context_limit {limit * 100:.1f}%; pass --override-context to override",
            oc_backend.EXIT_CONTEXT,
            code="context_limit_reached",
        )
    return {"allowed": True, "overridden": False, "used": fill, "limit": limit}


# ------------------------------------------------------------------------------------ two-transaction dispatch & starts

def _read_boot_id() -> str:
    try:
        text = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    raise oc_backend.SeatError(
        "❌ boot_id_unreadable: /proc/sys/kernel/random/boot_id could not be read",
        oc_backend.EXIT_ERROR,
        code="boot_id_unreadable",
    )


def _record_seat_refusal(
    store: Store,
    *,
    act: str,
    code: str | None,
    engine: str | None = None,
    model: str | None = None,
    pool: str | None = None,
    login: str | None = None,
    program: str | None = None,
    session: str | None = None,
    caller: str | None = None,
    detail: str | None = None,
    at: float | None = None,
) -> None:
    """Record a local refusal strictly AFTER any state transaction has exited/rolled back (§3.14.6)."""
    if not isinstance(code, str) or not code.strip():
        return
    valid_engine = engine if engine in ("claude", "opencode", "antigravity") else None
    if valid_engine in ("claude", "antigravity") and isinstance(model, str) and model.strip():
        try:  # the record names the same canonical model the sessions table does
            model = oc_backend.canonical_model_id(valid_engine, model)
        except Exception:  # noqa: BLE001 - a refusal is still recorded with the words it was given
            pass
    provider: str | None = None
    if isinstance(model, str) and "/" in model:
        head = model.split("/", 1)[0].strip()
        if head:
            provider = head
    record_refusal_after_rollback(
        store,
        act=act,
        code=code,
        engine=valid_engine,
        provider=provider,
        pool=pool,
        login=login,
        model=model,
        program=program,
        session=session,
        caller=caller,
        detail=detail,
        at=at,
    )


_WALK_ADMISSION_REFUSAL_CODES: frozenset[str] = frozenset({
    "pool_at_limit",
    "openrouter_config_missing",
    "openrouter_balance_not_known",
    "openrouter_credits_not_known",
    "openrouter_key_limit_not_known",
    "openrouter_below_minimum",
    "seat_cap",
    "claude_seat_cap_reached",
    "claude_quota",
    "quota_exhausted",
    "quota_not_known",
    "annual_login_refused",
    "login_not_admitted",
    "provider_auth_refused",
    "login_grant_expired",
    "neon_gate_closed",
    "no_neon_gate_recorded",
    "neon_gate_invalid",
    "unknown_coverage",
})


def _extract_opencode_session_id(created: Any, *, op: str) -> str:
    """Extract the minted OpenCode session id from either a real `(status, body)` tuple or a mapping."""
    if isinstance(created, tuple) and len(created) == 2:
        status, body = created
        if not (isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300):
            raise oc_backend.SeatError(
                f"❌ OpenCode {op} failed (HTTP {status}): {body}",
                oc_backend.EXIT_ERROR,
                code=f"opencode_{op}_failed",
            )
        data = body if isinstance(body, Mapping) else {}
    elif isinstance(created, Mapping):
        data = created
    else:
        data = {}
    new_id = str(data.get("id") or "")
    if not new_id:
        raise oc_backend.SeatError(
            f"❌ OpenCode {op} returned no session id",
            oc_backend.EXIT_ERROR,
            code="opencode_missing_id",
        )
    return new_id


def _slug_meter_reason(reason: Any) -> str:
    """Normalize a pool-meter failure reason into a deterministic ASCII key segment."""
    slug = re.sub(r"[^a-z0-9._-]+", "-", str(reason or "").strip().lower()).strip("-")
    return slug[:64] or "unreadable"


def _print_passed_over(
    passed_over: Sequence[Mapping[str, Any]],
    *,
    seen: set[tuple[Any, ...]] | None = None,
) -> None:
    """Print each passed-over ladder/pool entry visibly on stderr (concise, factual, one line per entry)."""
    for entry in passed_over or ():
        if not isinstance(entry, Mapping):
            continue
        rung = entry.get("rung") or entry.get("agent") or entry.get("model") or "?"
        pool = entry.get("pool")
        reason = str(entry.get("reason") or "passed_over")
        detail = str(entry.get("detail") or "").strip()
        key = (rung, pool, reason, detail)
        if seen is not None:
            if key in seen:
                continue
            seen.add(key)
        pool_part = f" (pool={pool})" if pool else ""
        detail_part = f" — {detail}" if detail and detail != reason else ""
        print(f"passed over {rung}{pool_part}: {reason}{detail_part}", file=sys.stderr, flush=True)


# @beacon[
#   id=oc-seat@_send_pool_meter_notices,
#   slice_labels=opc-allocator,opc-seat-lifecycle,
#   kind=ast,
#   comment=Send keyed pool-meter failures with the core steering default as the real session or attested job; sessionless CLI failures stay on stderr without creating a fabricated message sender.,
# ]
def _send_pool_meter_notices(
    store: Store,
    *,
    pool_read: Mapping[str, Any] | None,
    passed_over: Sequence[Mapping[str, Any]] = (),
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    sent_keys: set[str] | None = None,
    now: float | None = None,
) -> list[str]:
    """Report meter failures as the real caller, or on stderr when no session identity exists."""
    failures: list[tuple[str, str, str]] = []
    seen_local: set[str] = set()

    def _add(pool_name: Any, reason_text: Any) -> None:
        if not isinstance(pool_name, str) or not pool_name.strip():
            return
        p = pool_name.strip()
        reason_str = str(reason_text or "unreadable").strip() or "unreadable"
        key = f"pool-meter:{p}:{_slug_meter_reason(reason_str)}"
        if key in seen_local or (sent_keys is not None and key in sent_keys):
            return
        seen_local.add(key)
        failures.append((key, p, reason_str))

    if isinstance(pool_read, Mapping):
        pools_map = pool_read.get("pools")
        if isinstance(pools_map, Mapping):
            for pool_name, standing in pools_map.items():
                if isinstance(standing, Mapping) and standing.get("standing") == "not known":
                    _add(pool_name, standing.get("reason"))

    for entry in passed_over or ():
        if isinstance(entry, Mapping) and entry.get("reason") == "not_known" and entry.get("pool"):
            _add(entry.get("pool"), entry.get("detail") or entry.get("reason"))

    if not failures:
        return []

    caller_id: str | None = None
    if not attested_job_start:
        try:
            caller_id = identity.session_identity(env)
        except IdentityRefused:
            for _key, pool_name, reason_str in failures:
                print(f"Pool meter read failed for {pool_name}: {reason_str} (passed over by choose_seat)",
                      file=sys.stderr, flush=True)
            return []

    emitted: list[str] = []
    with store.write("state") as tx:
        for key, pool_name, reason_str in failures:
            body = f"Pool meter read failed for {pool_name}: {reason_str} (passed over by choose_seat)"
            if caller_id is not None:
                state_messages.send_message(
                    tx,
                    kind="notice",
                    body=body,
                    key=key,
                    to="role:primary",
                    sender=caller_id,
                    env=env,
                    now=now,
                )
            else:
                state_messages.send_message(
                    tx,
                    kind="notice",
                    body=body,
                    key=key,
                    to="role:primary",
                    attested_actor=True,
                    act="notice",
                    env=env,
                    now=now,
                )
            if sent_keys is not None:
                sent_keys.add(key)
            emitted.append(key)
    return emitted


def _merge_pool_read(
    pool_read: Mapping[str, Any] | None,
    after_refusal_meta: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Merge choose_seat's `pool_read` with `--after-refusal` metadata without dropping either."""
    if pool_read is None and after_refusal_meta is None:
        return None
    merged: dict[str, Any] = dict(pool_read) if isinstance(pool_read, Mapping) else {}
    if isinstance(after_refusal_meta, Mapping):
        merged.update(after_refusal_meta)
    return merged


def _call_provider_for_session(
    sess_data: Mapping[str, Any],
    msg_info: Mapping[str, Any],
    *,
    pool: str,
    catalog: Mapping[str, Any] | None = None,
    provider_data_path: Path | str | None = None,
) -> str | None:
    """Resolve OpenCode `call_provider` strictly from message model.providerID, requested_model, or provider table."""
    model_obj = msg_info.get("model")
    if isinstance(model_obj, Mapping):
        pid = model_obj.get("providerID")
        if isinstance(pid, str) and pid.strip():
            return pid.strip()
    req_model = sess_data.get("requested_model")
    if isinstance(req_model, str) and "/" in req_model:
        head = req_model.split("/", 1)[0].strip()
        if head:
            return head
    providers_map: Any = catalog.get("providers") if isinstance(catalog, Mapping) else None
    if not isinstance(providers_map, Mapping):
        try:
            providers_map = allocator_providers.load_provider_data(provider_data_path).get("providers")
        except allocator_providers.ProviderDataError:
            providers_map = None
    if isinstance(providers_map, Mapping):
        for row in providers_map.values():
            if isinstance(row, Mapping) and row.get("subscription_family") == pool:
                cp = row.get("call_provider")
                if isinstance(cp, str) and cp.strip():
                    return cp.strip()
    return None


def _resolve_after_refusal(
    sid: str,
    *,
    room: Room,
    catalog: Mapping[str, Any] | None = None,
    provider_data_path: Path | str | None = None,
    recent_messages_fn: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify `--after-refusal <S>` per Design §3.10.2: Room.session + 1 bounded assistant read + F3 validator."""
    ans = room.session(sid, live=False)
    if not isinstance(ans, dict) or ans.get("ok") is not True or not isinstance(ans.get("data"), dict):
        raise oc_backend.SeatError(
            f"❌ after_refusal_not_confirmed: session {sid!r} has no Room row "
            "(error_type=None status=None code=none)",
            oc_backend.EXIT_ERROR,
            code="after_refusal_not_confirmed",
        )
    data = ans["data"]
    if data.get("engine") != "opencode":
        raise oc_backend.SeatError(
            f"❌ after_refusal_not_confirmed: session {sid!r} runs on {data.get('engine')!r}, not 'opencode' "
            "(error_type=None status=None code=none)",
            oc_backend.EXIT_ERROR,
            code="after_refusal_not_confirmed",
        )
    raw_pool = data.get("pool")
    if not isinstance(raw_pool, str) or not raw_pool.strip():
        raise oc_backend.SeatError(
            f"❌ after_refusal_not_confirmed: session {sid!r} has no recorded pool "
            "(error_type=None status=None code=none)",
            oc_backend.EXIT_ERROR,
            code="after_refusal_not_confirmed",
        )
    pool = raw_pool.strip()

    fetch = oc_client.oc_recent_messages if recent_messages_fn is None else recent_messages_fn
    try:
        msgs = fetch(sid, n=1, type="assistant")
    except Exception as exc:  # noqa: BLE001 — unreadable OpenCode answer refuses after_refusal_not_confirmed
        raise oc_backend.SeatError(
            f"❌ after_refusal_not_confirmed: failed reading newest assistant message for {sid!r}: {exc} "
            "(error_type=None status=None code=none)",
            oc_backend.EXIT_ERROR,
            code="after_refusal_not_confirmed",
        ) from None
    if not isinstance(msgs, list) or not msgs or not isinstance(msgs[0], Mapping):
        raise oc_backend.SeatError(
            f"❌ after_refusal_not_confirmed: session {sid!r} has no assistant message "
            "(error_type=None status=None code=none)",
            oc_backend.EXIT_ERROR,
            code="after_refusal_not_confirmed",
        )
    msg = msgs[0]
    info = msg.get("info") if isinstance(msg.get("info"), Mapping) else msg
    err = info.get("error") if isinstance(info.get("error"), Mapping) else (
        msg.get("error") if isinstance(msg.get("error"), Mapping) else None
    )
    call_provider = _call_provider_for_session(
        data,
        info,
        pool=pool,
        catalog=catalog,
        provider_data_path=provider_data_path,
    )
    try:
        verdict = f3_fillers.validate_after_refusal_error(
            err,
            call_provider=call_provider,
            pool=pool,
            path=provider_data_path,
        )
    except StateRefused as exc:
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

    refused_entry = {
        "session": sid,
        "pool": pool,
        "reason": "after_refusal",
        "detail": (
            f"{verdict['refused_error_type']} "
            f"status={verdict['refused_status']} "
            f"code={verdict['refused_provider_code'] or 'none'}"
        ),
    }
    after_refusal_meta = {
        "after_refusal_session": sid,
        "refused_pool": verdict["refused_pool"],
        "refused_error_type": verdict["refused_error_type"],
        "refused_status": verdict["refused_status"],
        "refused_provider_code": verdict["refused_provider_code"],
    }
    return refused_entry, after_refusal_meta


def _resolve_opencode_pool_and_openrouter(
    *,
    requested_model: str | None,
    pool: str | None,
    provider_data_path: Path | str | None,
) -> tuple[str | None, bool]:
    """Resolve OpenCode pool & OpenRouter cash status via allocator_providers (fail-closed)."""
    try:
        declared = allocator_providers.pool_for_model(requested_model, path=provider_data_path)
    except allocator_providers.ProviderDataError as exc:
        raise StateRefused("provider_data_unreadable", str(exc)) from None

    if pool is not None:
        if not isinstance(pool, str) or not pool.strip() or pool != pool.strip():
            raise StateRefused("invalid_argument", f"pool must be a trimmed non-empty string, got {pool!r}")
        if declared is not None and pool != declared:
            raise StateRefused(
                "invalid_argument",
                f"supplied pool {pool!r} does not match declared pool {declared!r} for {requested_model!r}",
            )
        eff_pool: str | None = pool
    else:
        eff_pool = declared

    is_openrouter = eff_pool == "openrouter"
    if not is_openrouter and requested_model is not None:
        try:
            is_openrouter = allocator_providers.is_openrouter_cash_model(requested_model, path=provider_data_path)
        except allocator_providers.ProviderDataError as exc:
            raise StateRefused("provider_data_unreadable", str(exc)) from None
    return eff_pool, is_openrouter


def _precheck_opencode_f3(
    *,
    store: Store,
    room: Room | None,
    eff_pool: str | None,
    is_openrouter: bool,
    preflight: Mapping[str, Any],
    config_path: Path | str | None,
    provider_data_path: Path | str | None,
) -> None:
    """Pre-create F3 checks before oc_create_session so refused fresh starts create zero native sessions.

    F3 X1 inside sessions.start's BEGIN IMMEDIATE transaction remains the sole authoritative serialized gate.
    """
    if is_openrouter:
        f3_fillers.evaluate_openrouter_admission(
            preflight.get("openrouter"),
            config_path=config_path,
        )
    if eff_pool is not None:
        try:
            limit = allocator_providers.pool_start_gate(eff_pool, path=provider_data_path)
        except allocator_providers.ProviderDataError as exc:
            raise StateRefused("pool_start_gate_unreadable", str(exc)) from None
        if limit is not None:
            active_room = room if room is not None else Room.over(store)
            open_ans = active_room.running_sessions(engine="opencode", live=False)
            if not isinstance(open_ans, dict) or open_ans.get("ok") is not True:
                err = (open_ans or {}).get("error") if isinstance(open_ans, dict) else {}
                raise StateRefused(
                    (err or {}).get("code") or "unknown_coverage",
                    (err or {}).get("message") or "failed to read active OpenCode sessions for pool start gate",
                )
            ids = [
                str(item["id"])
                for item in (open_ans.get("items") or ())
                if isinstance(item, Mapping) and item.get("pool") == eff_pool
            ]
            if len(ids) >= limit:
                raise StateRefused(
                    "pool_at_limit",
                    f"pool {eff_pool!r} has reached concurrency limit {limit}: "
                    f"{len(ids)} open session(s) ({', '.join(ids)})",
                    details={
                        "pool": eff_pool,
                        "limit": limit,
                        "count": len(ids),
                        "sessions": ids,
                    },
                )


def _choose_seat_with_effects(
    *,
    store: Store,
    room: Room,
    role: str,
    program: str | None,
    agent: str | None,
    model: str | None,
    variant: str | None,
    neon_allowed: bool,
    concurrent_neon_allowed: bool = True,
    prefer_quick: bool = False,
    refused: Sequence[Any] = (),
    ladder: str | None = None,
    exclusions: Sequence[str] | None = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    seen_passed: set[tuple[Any, ...]] | None = None,
    sent_meter_keys: set[str] | None = None,
) -> oc_seat_posture.SeatChoice:
    """Run the single seat chooser and emit pool-meter notices, passed-over stderr, and SeatChoiceError refusals."""
    try:
        choice = oc_seat_posture.choose_seat(
            role,
            program,
            agent,
            model,
            variant,
            neon_allowed,
            refused=refused,
            ladder=ladder,
            exclusions=exclusions,
            room=room,
            catalog=catalog,
            concurrent_neon_allowed=concurrent_neon_allowed,
            prefer_quick=prefer_quick,
        )
    except oc_seat_posture.SeatChoiceError as exc:
        _send_pool_meter_notices(
            store,
            pool_read=None,
            passed_over=exc.passed_over,
            env=env,
            attested_job_start=attested_job_start,
            sent_keys=sent_meter_keys,
        )
        _print_passed_over(exc.passed_over, seen=seen_passed)
        _record_seat_refusal(
            store,
            act="start",
            code=exc.code,
            model=model,
            program=program,
            detail=str(exc),
        )
        raise

    _send_pool_meter_notices(
        store,
        pool_read=choice.pool_read,
        passed_over=choice.passed_over,
        env=env,
        attested_job_start=attested_job_start,
        sent_keys=sent_meter_keys,
    )
    _print_passed_over(choice.passed_over, seen=seen_passed)
    return choice


def _walk_choose_seat_and_start(
    *,
    store: Store,
    room: Room,
    role: str,
    program: str | None,
    agent: str | None,
    model: str | None,
    variant: str | None,
    neon_allowed: bool,
    concurrent_neon_allowed: bool = True,
    prefer_quick: bool = False,
    ladder: str | None = None,
    exclusions: Sequence[str] | None = None,
    catalog: Mapping[str, Any] | None = None,
    after_refusal: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    provider_data_path: Path | str | None = None,
    recent_messages_fn: Callable[..., Any] | None = None,
    initial_choice: oc_seat_posture.SeatChoice | None = None,
    seen_passed: set[tuple[Any, ...]] | None = None,
    sent_meter_keys: set[str] | None = None,
    start_fn: Callable[[oc_seat_posture.SeatChoice, dict[str, Any] | None, bool], dict[str, Any]],
) -> tuple[oc_seat_posture.SeatChoice, dict[str, Any]]:
    """Run choose_seat -> pre-native start with at-most-once-per-rung move-on on admission refusals."""
    refused: list[dict[str, Any]] = []
    after_refusal_meta: dict[str, Any] | None = None
    if after_refusal:
        ref_entry, after_refusal_meta = _resolve_after_refusal(
            after_refusal,
            room=room,
            catalog=catalog,
            provider_data_path=provider_data_path,
            recent_messages_fn=recent_messages_fn,
        )
        refused.append(ref_entry)

    active_seen_passed: set[tuple[Any, ...]] = seen_passed if seen_passed is not None else set()
    active_sent_meter_keys: set[str] = sent_meter_keys if sent_meter_keys is not None else set()
    tried_rungs: set[tuple[Any, ...]] = set()
    pending_choice: oc_seat_posture.SeatChoice | None = initial_choice

    while True:
        if pending_choice is not None:
            choice = pending_choice
            pending_choice = None
        else:
            choice = _choose_seat_with_effects(
                store=store,
                room=room,
                role=role,
                program=program,
                agent=agent,
                model=model,
                variant=variant,
                neon_allowed=neon_allowed,
                concurrent_neon_allowed=concurrent_neon_allowed,
                prefer_quick=prefer_quick,
                refused=refused,
                ladder=ladder,
                exclusions=exclusions,
                catalog=catalog,
                env=env,
                attested_job_start=attested_job_start,
                seen_passed=active_seen_passed,
                sent_meter_keys=active_sent_meter_keys,
            )

        can_walk = (model is None) and (choice.ladder is not None)
        rung_key = (choice.rung, choice.agent, choice.model, choice.pool)
        if can_walk and rung_key in tried_rungs:
            msg = f"ladder_exhausted ({choice.ladder}): rung {choice.rung or choice.agent} already tried"
            _record_seat_refusal(
                store,
                act="start",
                code="ladder_exhausted",
                model=choice.model,
                pool=choice.pool,
                program=program,
                detail=msg,
            )
            raise oc_backend.SeatError(f"❌ {msg}", oc_backend.EXIT_ERROR, code="ladder_exhausted")
        tried_rungs.add(rung_key)

        merged_pool_read = _merge_pool_read(choice.pool_read, after_refusal_meta)
        try:
            res = start_fn(choice, merged_pool_read, not can_walk)
        except oc_backend.SeatError as exc:
            if (
                can_walk
                and not getattr(exc, "_after_m1", False)
                and exc.code in _WALK_ADMISSION_REFUSAL_CODES
            ):
                ref_item = {
                    "rung": choice.rung,
                    "agent": choice.agent,
                    "model": choice.model,
                    "pool": choice.pool,
                    "reason": exc.code,
                    "detail": str(exc),
                }
                refused.append(ref_item)
                _print_passed_over([ref_item], seen=active_seen_passed)
                continue
            if can_walk and not getattr(exc, "_refusal_recorded", False):
                _record_seat_refusal(
                    store,
                    act="start",
                    code=exc.code,
                    model=choice.model,
                    pool=choice.pool,
                    program=program,
                    detail=str(exc),
                )
            raise
        return choice, res


def _ipc_caller_check(
    caller_id: str | None,
    env: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Build host IPC caller_check carrying only attested session identity and binding env keys."""
    if caller_id is None:
        return None
    identity_env = os.environ if env is None else env
    identity_keys = (
        *identity.SESSION_ENV_VARS,
        "CC_CONTEXT_GENERATION",
        "CC_CONTEXT_BINDING",
        "AGY_CONTEXT_GENERATION",
        "AGY_CONTEXT_BINDING",
    )
    return {
        "caller": caller_id,
        "env": {key: identity_env[key] for key in identity_keys if key in identity_env},
    }


# @beacon[
#   id=oc-seat@_start_engine_session,
#   slice_labels=opc-seat-lifecycle,opc-claude-seats,opc-opencode-sessions,opc-agents-prompts,
#   kind=ast,
#   comment=Create through the engine owner with explicit row/context_target, caller checks (via shared _ipc_caller_check), and optional halt_recovery flag; OpenCode unconditionally reads halt.lock outside SQLite via ops_fillers.read_halt_recovery_preflight() (never letting caller preflight win), records transmitted or inherited effort, forwards prepared directory without native parentID, and installs explicit launch-doctrine through the one native InstructionEntry adapter before Tx1/M1, preserving existing 204/failure cleanup. Claude carries attested app_act and native engines receive the prepared prompt; genuine forks stay native.,
# ]
def _start_engine_session(
    *,
    store: Store,
    engine: str,
    role: str,
    program: str | None,
    socket: str | None,
    parent: str | None,
    model: str | None,
    requested_model: str | None,
    requested_ladder: str | None,
    requested_rung: str | None,
    variant: str | None,
    base_effort: str | None = None,
    title: str | None,
    agent: str | None,
    row: str | None,
    target: float | None,
    seat: str | None,
    excluded_families: list[str] | None,
    auto_resume_on_mail: int,
    close_on_done: int,
    caller_id: str | None,
    env: Mapping[str, Any] | None,
    attested_job_start: bool,
    catalog: Mapping[str, Any] | None,
    host: Any = None,
    fork_base: str | None = None,
    before: str | None = None,
    override_context: bool = False,
    halt_recovery: bool = False,
    cwd: str | None = None,
    system_prompt: str | None = None,
    require_seat: str | None = None,
    prompt_source: str | None = None,
    pool: str | None = None,
    pool_read: Mapping[str, Any] | None = None,
    preflight: Mapping[str, Any] | None = None,
    config_path: Path | str | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
    room: Room | None = None,
    record_refusal: bool = True,
    reply_out: dict[str, Any] | None = None,
    sealed_writer: bool = False,
    output_tokens: int | None = None,
    one_shot_user: str | list[dict[str, Any]] | None = None,
    start_key: str | None = None,
    until: float | None = None,
    check_in_s: int | None = None,
    now: float | None = None,
    app_act: str | None = None,
) -> str | dict[str, Any]:
    """Execute admitted birth, carrying an explicit App act to Claude, or return the sealed writer reply."""
    if type(sealed_writer) is not bool:
        raise oc_backend.SeatError(
            "❌ invalid_argument: sealed_writer must be bool",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if output_tokens is not None and (type(output_tokens) is not int or not (0 < output_tokens < 2**63)):
        raise oc_backend.SeatError(
            "❌ invalid_argument: output_tokens must be a positive 64-bit integer",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if start_key is not None and (not isinstance(start_key, str) or not start_key.strip()):
        raise oc_backend.SeatError(
            "❌ invalid_argument: start_key must be a non-empty string",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if until is not None and (
        isinstance(until, bool)
        or not isinstance(until, (int, float))
        or not math.isfinite(float(until))
    ):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: until must be a finite number, got {until!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if check_in_s is not None and (type(check_in_s) is not int or check_in_s <= 0):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: check_in_s must be a positive integer, got {check_in_s!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if until is not None and check_in_s is not None:
        raise oc_backend.SeatError(
            "❌ invalid_argument: until and check_in_s are mutually exclusive",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if sealed_writer:
        if engine != "claude" or fork_base is not None:
            raise oc_backend.SeatError(
                "❌ invalid_argument: sealed_writer requires Claude non-fork launch",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        from claude_headless.launch import validate_one_shot_user

        try:
            one_shot_user = validate_one_shot_user(one_shot_user)
        except ValueError as err:
            raise oc_backend.SeatError(
                f"❌ invalid_argument: sealed_writer invalid one_shot_user: {err}",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            ) from None
    else:
        if one_shot_user is not None:
            raise oc_backend.SeatError(
                "❌ invalid_argument: one_shot_user requires sealed_writer=True",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        if output_tokens is not None and (engine != "claude" or fork_base is not None):
            raise oc_backend.SeatError(
                "❌ invalid_argument: output_tokens requires Claude non-fork launch",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        if start_key is not None and engine == "claude" and fork_base is not None:
            raise oc_backend.SeatError(
                "❌ invalid_argument: start_key cannot be combined with Claude fork",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )

    start_args: dict[str, Any] = {
        "role": role,
        "row": row,
        "parent": parent,
        "program": program,
        "seat": seat,
        "model": model,
        "requested_model": requested_model,
        "requested_ladder": requested_ladder,
        "requested_rung": requested_rung,
        "variant": variant,
        "title": title,
        "agent": agent,
        "follow_up": False,
        "auto_resume_on_mail": auto_resume_on_mail,
        "context_target": target,
        "override_context": override_context,
    }
    if fork_base is not None:
        start_args["fork_from"] = fork_base
    if halt_recovery:
        start_args["halt_recovery"] = True
    if pool is not None:
        start_args["pool"] = pool
    if pool_read is not None:
        start_args["pool_read"] = dict(pool_read)
    if until is not None:
        start_args["until"] = float(until)

    if engine == "opencode":
        eff_preflight: dict[str, Any] = dict(preflight) if isinstance(preflight, Mapping) else {}
        eff_preflight["halt_lock"] = ops_fillers.read_halt_recovery_preflight()
        if pool is not None and "pool" not in eff_preflight:
            eff_preflight["pool"] = pool
        if pool_read is not None and "pool_read" not in eff_preflight:
            eff_preflight["pool_read"] = dict(pool_read)
        if config_path is not None and "config_path" not in eff_preflight:
            eff_preflight["config_path"] = str(config_path)
        if provider_data_path is not None and "provider_data_path" not in eff_preflight:
            eff_preflight["provider_data_path"] = str(provider_data_path)

        eff_config_path = eff_preflight.get("config_path")
        eff_provider_path = eff_preflight.get("provider_data_path")
        try:
            eff_pool, is_openrouter = _resolve_opencode_pool_and_openrouter(
                requested_model=requested_model,
                pool=eff_preflight.get("pool"),
                provider_data_path=eff_provider_path,
            )
        except StateRefused as exc:
            if record_refusal:
                _record_seat_refusal(
                    store,
                    act="start",
                    code=exc.code,
                    engine="opencode",
                    model=requested_model or model,
                    pool=pool,
                    program=program,
                    caller=caller_id,
                    detail=exc.message,
                )
            err = oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code)
            err._refusal_recorded = record_refusal  # type: ignore[attr-defined]
            raise err from None

        if is_openrouter and "openrouter" not in eff_preflight:
            reader = f3_fillers.read_openrouter_preflight if openrouter_preflight_reader is None else openrouter_preflight_reader
            eff_preflight["openrouter"] = reader()

        eff_start_key = start_key.strip() if start_key is not None else f"start:{uuid.uuid4().hex}"
        if fork_base is not None:
            try:
                with store.write(state_pkg.start_write_modules()) as tx:
                    state_sessions.pre_effect_start(
                        tx,
                        start_key=eff_start_key,
                        engine="opencode",
                        native_source=fork_base,
                        start_args=start_args,
                        preflight=eff_preflight or None,
                    )
            except StateRefused as exc:
                if record_refusal:
                    _record_seat_refusal(
                        store,
                        act="start",
                        code=exc.code,
                        engine="opencode",
                        model=requested_model or model,
                        pool=eff_pool,
                        program=program,
                        caller=caller_id,
                        detail=exc.message,
                    )
                err = oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code)
                err._refusal_recorded = record_refusal  # type: ignore[attr-defined]
                raise err from None
            try:
                created = oc_client.oc_fork(fork_base, before=before)
            except Exception as exc:  # noqa: BLE001
                with store.write(state_pkg.start_write_modules()) as tx:
                    exts = identity.load_extension_fillers()
                    for _piece, hook in exts.hooks_for("X12"):
                        hook(
                            tx,
                            phase="outcome",
                            session=None,
                            program=program,
                            source=fork_base,
                            start_key=eff_start_key,
                            engine="opencode",
                            outcome="error",
                            now=time.time(),
                        )
                raise oc_backend.SeatError(
                    f"❌ OpenCode fork of {fork_base} failed: {exc}",
                    oc_backend.EXIT_ERROR,
                    code="opencode_fork_failed",
                ) from None
            new_id = _extract_opencode_session_id(created, op="fork")
        else:
            if cwd is not None and (not isinstance(cwd, str) or not Path(cwd).is_absolute()):
                raise oc_backend.SeatError(
                    "❌ invalid_argument: OpenCode cwd must be an absolute path string",
                    oc_backend.EXIT_ERROR, code="invalid_argument",
                )
            if system_prompt is not None and (not isinstance(system_prompt, str) or not system_prompt.strip()):
                raise oc_backend.SeatError(
                    "❌ empty_system_prompt: explicit OpenCode system_prompt must be non-empty text",
                    oc_backend.EXIT_ERROR, code="empty_system_prompt",
                )
            try:
                _precheck_opencode_f3(
                    store=store,
                    room=room,
                    eff_pool=eff_pool,
                    is_openrouter=is_openrouter,
                    preflight=eff_preflight,
                    config_path=eff_config_path,
                    provider_data_path=eff_provider_path,
                )
            except StateRefused as exc:
                if record_refusal:
                    _record_seat_refusal(
                        store,
                        act="start",
                        code=exc.code,
                        engine="opencode",
                        model=requested_model or model,
                        pool=eff_pool,
                        program=program,
                        caller=caller_id,
                        detail=exc.message,
                    )
                err = oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code)
                err._refusal_recorded = record_refusal  # type: ignore[attr-defined]
                raise err from None
            model_dict = None
            if requested_model and "/" in requested_model:
                parts = oc_backend.model_parts(requested_model)
                model_dict = {"providerID": parts["provider"], "id": parts["model"]}
                if variant:
                    model_dict["variant"] = variant
            try:
                created = oc_client.oc_create_session(
                    title=title or socket or role,
                    agent=agent,
                    model=model_dict,
                    directory=cwd,
                )
            except Exception as exc:  # noqa: BLE001
                raise oc_backend.SeatError(
                    f"❌ OpenCode create_session failed: {exc}",
                    oc_backend.EXIT_ERROR,
                    code="opencode_create_failed",
                ) from None
            new_id = _extract_opencode_session_id(created, op="create")
            if system_prompt is not None:
                try:
                    status, body = oc_client.oc_put_instruction_entry(new_id, "launch-doctrine", system_prompt)
                    failure = None if status == 204 else f"HTTP {status}: {body!r}"
                except Exception as exc:  # Transport failure before any managed birth or input.
                    failure = str(exc)
                if failure is not None:
                    try:
                        _stop_session_engine(
                            "opencode",
                            new_id,
                            None,
                            store=store,
                            entry_point="oc_seat.start_instruction_entry_failed",
                            requester={"kind": "verified_actor", "actor": caller_id} if caller_id else None,
                        )
                    except Exception:  # Best effort only; the native session has no managed row or M1.
                        pass
                    detail = (
                        f"InstructionEntry installation failed for {new_id}: {failure}; "
                        "an empty unrowed native session remains, with no managed birth or input"
                    )
                    if record_refusal:
                        _record_seat_refusal(
                            store, act="start", code="opencode_instruction_entry_failed",
                            engine="opencode", model=requested_model or model, pool=eff_pool,
                            program=program, caller=caller_id, detail=detail,
                        )
                    err = oc_backend.SeatError(
                        f"❌ {detail}", oc_backend.EXIT_ERROR, code="opencode_instruction_entry_failed",
                    )
                    err._refusal_recorded = record_refusal
                    raise err
        oc_effort = base_effort if fork_base is not None else (variant if (model_dict is not None and variant) else None)
        core_row: dict[str, Any] = {
            "id": new_id,
            "engine": "opencode",
            "program": program,
            "program_kind": "program" if program is not None else "freestanding",
            "socket": socket,
            "parent": parent,
            "role": role,
            "requested_model": requested_model,
            "requested_ladder": requested_ladder,
            "requested_rung": requested_rung,
            "effort": oc_effort,
            "seat": seat,
            "close_on_done": close_on_done,
        }
        if program is None and excluded_families is not None:
            core_row["excluded_families"] = list(excluded_families)
        birth_now: float | None = (
            float(now) if now is not None else (time.time() if check_in_s is not None else None)
        )
        if until is None and check_in_s is not None:
            assert birth_now is not None
            start_args["until"] = birth_now + check_in_s
        try:
            with store.write(state_pkg.start_write_modules()) as tx:
                res = state_sessions.start(
                    tx,
                    core_row=core_row,
                    caller_check={"caller": caller_id, "env": env} if caller_id is not None else None,
                    require_seat=require_seat,
                    preflight=eff_preflight or None,
                    start_args=start_args,
                    native_source=fork_base,
                    start_key=eff_start_key,
                    post_create_refusal_mode=True,
                    catalog=catalog,
                    env=env,
                    attested_job_start=attested_job_start,
                    now=birth_now,
                )
        except StateRefused as exc:
            if record_refusal:
                _record_seat_refusal(
                    store,
                    act="start",
                    code=exc.code,
                    engine="opencode",
                    model=requested_model or model,
                    pool=eff_pool,
                    program=program,
                    session=new_id,
                    caller=caller_id,
                    detail=exc.message,
                )
            err = oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code)
            err._refusal_recorded = record_refusal  # type: ignore[attr-defined]
            raise err from None
        if res.get("refused"):
            if record_refusal:
                _record_seat_refusal(
                    store,
                    act="start",
                    code=res["code"],
                    engine="opencode",
                    model=requested_model or model,
                    pool=eff_pool,
                    program=program,
                    session=new_id,
                    caller=caller_id,
                    detail=res.get("message"),
                )
            try:
                _stop_session_engine(
                    "opencode",
                    new_id,
                    None,
                    store=store,
                    entry_point="oc_seat.start_refused",
                    requester={"kind": "verified_actor", "actor": caller_id} if caller_id else None,
                )
            except Exception:  # noqa: BLE001 — best-effort interrupt of refused OpenCode session
                pass
            err = oc_backend.SeatError(
                f"❌ {res['code']}: {res['message']}",
                oc_backend.EXIT_ERROR,
                code=res["code"],
            )
            err._refusal_recorded = record_refusal  # type: ignore[attr-defined]
            raise err
        return new_id

    # Claude or Antigravity: call host B2 launch/fork IPC with ONE canonical model, effort, cwd, system_prompt.
    if engine not in ("claude", "antigravity"):
        raise oc_backend.SeatError(
            f"❌ invalid_engine: unsupported engine {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_engine",
        )
    raw_model = model if model is not None else requested_model
    canonical_model = oc_backend.canonical_model_id(engine, raw_model) if raw_model is not None else None
    wire_start_args: dict[str, Any] = {
        "role": role,
        "row": row,
        "title": title,
        "agent": agent,
        "follow_up": False,
        "auto_resume_on_mail": auto_resume_on_mail,
        "context_target": target,
        "override_context": override_context,
    }
    if fork_base is not None:
        wire_start_args["fork_from"] = fork_base
    if halt_recovery:
        wire_start_args["halt_recovery"] = True
    if until is not None:
        wire_start_args["until"] = float(until)
    elif check_in_s is not None:
        wire_start_args["until"] = (float(now) if now is not None else time.time()) + check_in_s

    rpc_params: dict[str, Any] = {
        "role": role,
        "parent": parent,
        "program": program,
        "program_kind": "program" if program is not None else "freestanding",
        "socket_handle": socket,
        "seat": seat,
        "model": canonical_model,
        "effort": variant,
        "requested_ladder": requested_ladder,
        "requested_rung": requested_rung,
        "close_on_done": close_on_done,
        "excluded_families": list(excluded_families) if (program is None and excluded_families is not None) else None,
        "start_args": wire_start_args,
    }
    if cwd is not None:
        rpc_params["cwd"] = cwd
    if system_prompt is not None:
        rpc_params["system_prompt"] = system_prompt
    if fork_base is not None:
        rpc_params["source_execution_id"] = fork_base
    if attested_job_start:
        if fork_base is not None:
            raise oc_backend.SeatError(
                "❌ invalid_argument: attested_job_start cannot be combined with fork_base",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        rpc_params["attested_job_start"] = True
    elif caller_id is not None:
        caller_check = _ipc_caller_check(caller_id, env)
        if caller_check is not None:
            rpc_params["caller_check"] = caller_check
        if require_seat is not None:
            rpc_params["require_seat"] = require_seat
    if fork_base is None and system_prompt is not None:
        eff_ps = prompt_source if prompt_source is not None else _resolve_prompt_source()
        if eff_ps is not None:
            rpc_params["prompt_source"] = eff_ps
    elif fork_base is not None and prompt_source is not None:
        rpc_params["prompt_source"] = prompt_source
    if engine == "claude" and fork_base is None:
        if app_act is not None:
            rpc_params["app_act"] = app_act
        if sealed_writer:
            rpc_params["sealed_writer"] = True
            rpc_params["one_shot_user"] = one_shot_user
        if output_tokens is not None:
            rpc_params["output_tokens"] = output_tokens
        if start_key is not None:
            rpc_params["start_key"] = start_key.strip()

    conn = host if host is not None else oc_backend.connect(require_seats=(engine == "claude"), wait=True)
    if engine == "claude":
        rpc_verb = "fork" if fork_base is not None else "launch"
        reply = conn.call(rpc_verb, **rpc_params)
        if fork_base is not None and isinstance(reply, Mapping):
            not_kept = reply.get("parent_login_not_kept")
            if isinstance(not_kept, str) and not_kept.strip():
                line = not_kept.strip()
                print(line, file=sys.stderr, flush=True)
                if reply_out is not None:
                    reply_out["parent_login_not_kept"] = line
    else:
        op = "fork" if fork_base is not None else "launch"
        rpc_verb = f"antigravity({op})"
        reply = conn.call("antigravity", operation=op, **rpc_params)
    new_id = str((reply or {}).get("session") or (reply or {}).get("execution_id") or (reply or {}).get("id") or "")
    if not new_id:
        raise oc_backend.SeatError(
            f"❌ host {rpc_verb} returned no session id",
            oc_backend.EXIT_ERROR,
            code="host_missing_id",
        )
    if reply_out is not None and isinstance(reply, Mapping):
        reply_out["host_reply"] = dict(reply)
    if sealed_writer:
        return dict(reply)
    return new_id


def _attest_app_dan_door(
    env: Mapping[str, Any] | None,
    *,
    required_act: str,
    door: str | None,
) -> str:
    """Attest an `app:*` unit listing `required_act` in config/field_ownership.toml under Dan door 1 or 2."""
    from engine.app.pairings import is_dan_door

    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None
    if unit_kind != "app":
        raise oc_backend.SeatError(
            f"❌ no_authority: only an attested app unit may perform {required_act!r}, got {unit_kind}:{bare_unit}",
            oc_backend.EXIT_ERROR,
            code="no_authority",
        )
    actor_row = actors.get(f"{bare_unit}.service")
    if actor_row is None or required_act not in actor_row["acts"]:
        raise oc_backend.SeatError(
            f"❌ act_not_listed: app:{bare_unit} does not list {required_act!r}",
            oc_backend.EXIT_ERROR,
            code="act_not_listed",
        )
    if not is_dan_door(door):
        raise oc_backend.SeatError(
            f"❌ dan_door_required: app:{bare_unit} {required_act!r} requires Dan door 1 or 2, got {door!r}",
            oc_backend.EXIT_ERROR,
            code="dan_door_required",
        )
    return f"app:{bare_unit}"


class EngineStopFailed(RuntimeError):
    """A native stop without a success receipt, carrying the native status, code, pids and detail.

    `code` is the native code when it names one, else `not_known` / `close_stuck` from the status, else
    `malformed_close_reply`, so every door reports the same structured refusal.
    """

    def __init__(self, message: str, *, status: Any = None, code: Any = None, pids: Any = None, detail: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.pids = pids
        self.detail = detail
        if isinstance(code, str) and code.strip():
            self.code = code.strip()
        elif status in ("not_known", "close_stuck", "scope_stop_failed"):
            self.code = str(status)
        else:
            self.code = "malformed_close_reply"


def _validate_native_stop_result(
    engine: str, sid: str, res: Any, *, stop_receipt: Mapping[str, Any] | None = None,
) -> None:
    """Accept real native success or this exact requested deferred receipt; preserve failures."""
    if not isinstance(res, Mapping):
        raise EngineStopFailed(
            f"{engine} engine stop failed for {sid} "
            f"(status=invalid, code=invalid_reply, pids=[], detail={res!r})",
            pids=[],
            detail=res,
        )
    status = res.get("status")
    if (
        status == "deferred" and stop_receipt is not None
        and stop_receipt["finish_mode"] == "after_turn"
        and res.get("stop_id") == stop_receipt["stop_id"]
    ):
        return
    if status in ("already_absent", "orphans_ended"):
        return
    code = res.get("code")
    pids = res.get("pids")
    detail = res.get("detail")
    error = EngineStopFailed(
        f"{engine} engine stop failed for {sid} "
        f"(status={status!r}, code={code!r}, pids={pids!r}, detail={detail!r})",
        status=status,
        code=code,
        pids=pids,
        detail=detail,
    )
    error.receipt = res
    raise error


# @beacon[
#   id=oc-seat@_stop_session_engine,
#   slice_labels=opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=The shared post-commit actuator carries the original Core stop receipt or records an existing native-only origin, then calls the engine owner once. Exact OpenCode self-close records no abort; native deferred replies are accepted only for the bound receipt ID. Native signal evidence remains host-owned.,
# ]
def _stop_session_engine(
    engine: str, sid: str, generation: int | None, *, host: Any = None,
    store: Store | None = None, stop_receipt: Mapping[str, Any] | None = None,
    entry_point: str = "oc_seat._stop_session_engine",
    requester: Mapping[str, Any] | None = None,
) -> Any:
    """Carry immutable provenance to the native owner; OpenCode self-close never aborts."""
    if engine not in ("opencode", "claude", "antigravity"):
        raise RuntimeError(f"cannot stop session {sid}: unsupported engine {engine!r}")
    active_store = store if (store is not None and hasattr(store, "write")) else None
    if active_store is not None and stop_receipt is None:
        answer = Room.over(active_store).session(sid, live=False)
        row = answer["data"] if answer.get("ok") else None
        witness = (
            {key: row[key] for key in ("pid", "pid_start", "boot_id", "run_scope", "spool")}
            if row is not None and engine != "opencode" and row["generation"] == generation else None
        )
        stop_receipt = state_sessions._record_native_stop(
            active_store, session=sid, engine=engine, generation=generation,
            entry_point=entry_point, target_witness=witness, requester=requester,
        )
    return _actuate_session_engine(
        engine, sid, generation, host=host, store=active_store, stop_receipt=stop_receipt,
    )


def _actuate_session_engine(
    engine: str, sid: str, generation: int | None, *, host: Any,
    store: Store | None, stop_receipt: Mapping[str, Any] | None,
) -> Any:
    """Perform the existing transport once; native signal evidence stays with the host."""
    if stop_receipt is not None:
        generation = stop_receipt["generation"]
    if engine == "opencode":
        if stop_receipt is not None and stop_receipt["finish_mode"] == "after_turn":
            result = {"status": "no_abort", "engine": engine}
            if store is not None:
                with store.write("state") as tx:
                    state_sessions.record_stop_actuation(tx, stop_receipt["stop_id"], result=result)
            return result
        if store is not None and stop_receipt is not None:
            with store.write("state") as tx:
                state_sessions.record_stop_actuation(
                    tx, stop_receipt["stop_id"],
                    event={"kind": "http", "state": "attempted", "action": "abort", "session_id": sid},
                )
        try:
            res = oc_client.oc_interrupt(sid)
        except Exception as exc:  # noqa: BLE001 — the act stays durable; surface stop failure without changing lifecycle facts
            if store is not None and stop_receipt is not None:
                with store.write("state") as tx:
                    state_sessions.record_stop_actuation(
                        tx, stop_receipt["stop_id"],
                        event={"kind": "http", "state": "observed", "outcome": "not_known",
                               "error": f"{type(exc).__name__}: {exc}"},
                    )
            raise RuntimeError(f"OpenCode engine stop failed for {sid} (HTTP error): {exc}") from exc
        if not (isinstance(res, tuple) and len(res) == 2):
            raise RuntimeError(f"OpenCode engine stop failed for {sid} (HTTP invalid): {res!r}")
        status, body = res
        if store is not None and stop_receipt is not None:
            with store.write("state") as tx:
                state_sessions.record_stop_actuation(
                    tx, stop_receipt["stop_id"], result={"http_status": status, "body": body},
                )
        if not (isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300):
            raise RuntimeError(f"OpenCode engine stop failed for {sid} (HTTP {status}): {body}")
        return res
    stop_extra = {"stop_id": stop_receipt["stop_id"]} if stop_receipt is not None else {}
    if engine == "claude":
        conn = host if host is not None else oc_backend.connect(require_seats=False, wait=True)
        res = conn.call("close_session", session_id=sid, generation=generation, **stop_extra)
        _validate_native_stop_result("claude", sid, res, stop_receipt=stop_receipt)
        return res
    if engine == "antigravity":
        conn = host if host is not None else oc_backend.connect(require_seats=False, wait=True)
        res = conn.call("antigravity", operation="close", session_id=sid, generation=generation, **stop_extra)
        _validate_native_stop_result("antigravity", sid, res, stop_receipt=stop_receipt)
        return res
    raise RuntimeError(f"cannot stop session {sid}: unsupported engine {engine!r}")


# @beacon[
#   id=oc-seat@dispatch_two_tx,
#   slice_labels=opc-seat-lifecycle,opc-pane,
#   kind=ast,
#   comment=Admitted two-transaction dispatch with I-3/X11 authority, halt_recovery forwarding and explicit successfully attested app_act; _start_engine_session installs explicit OpenCode directory and InstructionEntry before Tx1/M1. Normalizes standing_role via _normalize_standing_role_cli to exact role:<name> without double-prefixing. Core sessions.waiter_address_for owns default auto-ring destination (held seat when seated, else raw caller id), with ring_to returned on every path. Optional OpenCode fork --base --variant override executes begin/complete_opencode_model_switch and shared oc_client.oc_switch_model inside try: after Tx1 and before M1, retaining close/interrupt cleanup on failure, standing binds, refusal cleanup, and sealed Claude writer typed body (str or validated semantic text blocks) passthrough and close.,
# ]
def dispatch_two_tx(
    *,
    store: Store,
    room: Room,
    engine: str,
    role: str,
    program: str | None,
    socket: str | None,
    body: str | list[dict[str, Any]] | Callable[[str], str],
    m1_key: str,
    delivery: str = "steer",
    parent: str | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    requested_ladder: str | None = None,
    requested_rung: str | None = None,
    variant: str | None = None,
    base_effort: str | None = None,
    opencode_fork_variant: str | None = None,
    title: str | None = None,
    agent: str | None = None,
    row: str | None = None,
    target: float | None = None,
    standing_role: str | None = None,
    excluded_families: list[str] | None = None,
    no_auto_resume: bool = False,
    close_on_done: int = 0,
    no_wait: bool = False,
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    attested_app_start: bool = False,
    app_act: str | None = None,
    door: str | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    fork_base: str | None = None,
    before: str | None = None,
    override_context: bool = False,
    halt_recovery: bool = False,
    ring_to: str | None = None,
    ring_key: str | None = None,
    dispatch_args: Mapping[str, Any] | None = None,
    now: float | None = None,
    cwd: str | None = None,
    system_prompt: str | None = None,
    require_seat: str | None = None,
    prompt_source: str | None = None,
    pool: str | None = None,
    pool_read: Mapping[str, Any] | None = None,
    preflight: Mapping[str, Any] | None = None,
    config_path: Path | str | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
    record_refusal: bool = True,
    sealed_writer: bool = False,
    output_tokens: int | None = None,
    until: float | None = None,
    check_in_s: int | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
) -> dict[str, Any]:
    """Dispatch with I-8 cleanup and explicitly attested App acts, or run a sealed Claude writer."""
    from engine.state import _write_modules_for, seat_write_modules

    if delivery not in ("steer", "queue"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: delivery must be 'steer' or 'queue', got {delivery!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if type(sealed_writer) is not bool:
        raise oc_backend.SeatError(
            "❌ invalid_argument: sealed_writer must be bool",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if output_tokens is not None and (type(output_tokens) is not int or not (0 < output_tokens < 2**63)):
        raise oc_backend.SeatError(
            "❌ invalid_argument: output_tokens must be a positive 64-bit integer",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if until is not None and (
        isinstance(until, bool)
        or not isinstance(until, (int, float))
        or not math.isfinite(float(until))
    ):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: until must be a finite number, got {until!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if check_in_s is not None and (type(check_in_s) is not int or check_in_s <= 0):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: check_in_s must be a positive integer, got {check_in_s!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if until is not None and check_in_s is not None:
        raise oc_backend.SeatError(
            "❌ invalid_argument: until and check_in_s are mutually exclusive",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if attested_job_start and attested_app_start:
        raise oc_backend.SeatError(
            "❌ invalid_argument: attested_job_start and attested_app_start are mutually exclusive",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if attested_app_start and (standing_role is not None or (parent is not None and role != "manager_sub")):
        raise oc_backend.SeatError(
            "❌ invalid_argument: attested_app_start requires standing_role=None and parent=None (except role='manager_sub')",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if sealed_writer:
        if engine != "claude":
            raise oc_backend.SeatError(
                f"❌ invalid_argument: sealed_writer requires engine='claude', got {engine!r}",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        if fork_base is not None or standing_role is not None or parent is not None or program is not None:
            raise oc_backend.SeatError(
                "❌ invalid_argument: sealed_writer requires freestanding non-fork worker (program=None, parent=None, standing_role=None, fork_base=None)",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        from claude_headless.launch import validate_one_shot_user

        try:
            body = validate_one_shot_user(body)
        except ValueError as err:
            raise oc_backend.SeatError(
                f"❌ invalid_argument: sealed_writer invalid user body: {err}",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            ) from None
        if not (isinstance(m1_key, str) and m1_key.strip()):
            raise oc_backend.SeatError(
                "❌ invalid_argument: sealed_writer requires a non-empty m1_key (operationId start_key)",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )

    # Pre-Tx-1 key deduplication: an existing M1 key starts nothing and returns that M1 (skipped for sealed_writer: zero messages side channel).
    if not sealed_writer:
        existing = room.message_by_key(m1_key)
        if isinstance(existing, dict) and existing.get("ok") is True and isinstance(existing.get("data"), dict):
            row_data = existing["data"]
            return {
                "session": row_data["to"],
                "message_id": row_data["id"],
                "key": m1_key,
                "ring_id": None,
                "ring_to": None,
                "deduped": True,
            }

    # Resolve caller identity (I-3 session caller, listed-job act-5 start, or Dan-door App start).
    caller_id: str | None = None
    job_sender: str | None = None
    app_sender: str | None = None
    eff_app_act = "mail"
    eff_req_model = requested_model if requested_model is not None else model
    if attested_job_start:
        if parent is not None:
            raise oc_backend.SeatError(
                "❌ invalid_argument: listed-job start requires parent=None",
                oc_backend.EXIT_ERROR,
                code="invalid_argument",
            )
        try:
            unit_kind, bare_unit = identity.attested_unit(environ=env)
            actors = identity.load_non_session_actors()
        except IdentityRefused as err:
            _record_seat_refusal(
                store,
                act="dispatch",
                code=err.code,
                engine=engine,
                model=eff_req_model,
                program=program,
                detail=err.message,
                at=now,
            )
            raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None
        actor_row = actors.get(f"{bare_unit}.service")
        if unit_kind != "job" or actor_row is None or "scheduled_start" not in actor_row["acts"]:
            detail = f"{unit_kind}:{bare_unit} does not list 'scheduled_start'"
            _record_seat_refusal(
                store,
                act="dispatch",
                code="act_not_listed",
                engine=engine,
                model=eff_req_model,
                program=program,
                caller=f"{unit_kind}:{bare_unit}",
                detail=detail,
                at=now,
            )
            raise oc_backend.SeatError(
                f"❌ act_not_listed: {detail}",
                oc_backend.EXIT_ERROR,
                code="act_not_listed",
            )
        job_sender = f"job:{bare_unit}"
    elif attested_app_start:
        try:
            eff_app_act = app_act or "mail"
            app_sender = _attest_app_dan_door(env, required_act=eff_app_act, door=door)
        except oc_backend.SeatError as err:
            _record_seat_refusal(
                store,
                act="dispatch",
                code=err.code,
                engine=engine,
                model=eff_req_model,
                program=program,
                detail=str(err),
                at=now,
            )
            raise
    else:
        try:
            caller_id = identity.session_identity(env)
        except IdentityRefused as err:
            _record_seat_refusal(
                store,
                act="dispatch",
                code=err.code,
                engine=engine,
                model=eff_req_model,
                program=program,
                detail=err.message,
                at=now,
            )
            raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None

    eff_parent = (
        parent
        if (attested_app_start and role == "manager_sub")
        else (
            None
            if (attested_job_start or attested_app_start or sealed_writer)
            else (parent if parent is not None else caller_id)
        )
    )
    dispatch_caller = job_sender if attested_job_start else (app_sender if attested_app_start else caller_id)
    if (
        not attested_job_start
        and not attested_app_start
        and parent is not None
        and caller_id is not None
        and parent != caller_id
    ):
        detail = f"--parent-seat {parent!r} does not equal caller {caller_id!r}"
        _record_seat_refusal(
            store,
            act="dispatch",
            code="parent_not_caller",
            engine=engine,
            model=eff_req_model,
            program=program,
            caller=caller_id,
            detail=detail,
            at=now,
        )
        raise oc_backend.SeatError(
            f"❌ parent_not_caller: {detail}",
            oc_backend.EXIT_ERROR,
            code="parent_not_caller",
        )

    # Pre-effect Core X11 admission across all three engines (never blanket engine refusal).
    if program is not None:
        prog = _require_room_program(room, program)
        if prog.get("lifecycle") != "open":
            detail = f"program {program} lifecycle is {prog.get('lifecycle')!r}"
            _record_seat_refusal(
                store,
                act="dispatch",
                code="program_not_open",
                engine=engine,
                model=eff_req_model,
                program=program,
                caller=dispatch_caller,
                detail=detail,
                at=now,
            )
            raise oc_backend.SeatError(
                f"❌ program_not_open: {detail}",
                oc_backend.EXIT_ERROR,
                code="program_not_open",
            )
        prog_exclusions = prog.get("excluded_families")
        if prog_exclusions is None:
            detail = f"excluded_families for program {program} is not recorded"
            _record_seat_refusal(
                store,
                act="dispatch",
                code="not_recorded",
                engine=engine,
                model=eff_req_model,
                program=program,
                caller=dispatch_caller,
                detail=detail,
                at=now,
            )
            raise oc_backend.SeatError(
                f"❌ not_recorded: {detail}",
                oc_backend.EXIT_ERROR,
                code="not_recorded",
            )
        if prog_exclusions:
            admit = state_sessions.x11_admit_request(
                prog_exclusions,
                requested_model=requested_model,
                requested_ladder=requested_ladder,
                catalog=catalog,
            )
            if not admit["proved"]:
                _record_seat_refusal(
                    store,
                    act="dispatch",
                    code=admit["code"],
                    engine=engine,
                    model=eff_req_model,
                    program=program,
                    caller=dispatch_caller,
                    detail=admit["reason"],
                    at=now,
                )
                raise oc_backend.SeatError(
                    f"❌ {admit['code']}: {admit['reason']}",
                    oc_backend.EXIT_ERROR,
                    code=admit["code"],
                )
    elif excluded_families:
        admit = state_sessions.x11_admit_request(
            excluded_families,
            requested_model=requested_model,
            requested_ladder=requested_ladder,
            catalog=catalog,
        )
        if not admit["proved"]:
            _record_seat_refusal(
                store,
                act="dispatch",
                code=admit["code"],
                engine=engine,
                model=eff_req_model,
                program=program,
                caller=dispatch_caller,
                detail=admit["reason"],
                at=now,
            )
            raise oc_backend.SeatError(
                f"❌ {admit['code']}: {admit['reason']}",
                oc_backend.EXIT_ERROR,
                code=admit["code"],
            )

    seat_addr = _normalize_standing_role_cli(standing_role)
    loaded_exts = None
    host_reply_meta: dict[str, Any] = {}
    if sealed_writer:
        sealed_sid: str | None = None
        sealed_reply: dict[str, Any] | None = None
        sealed_writer_result: dict[str, Any] | None = None
        succeeded = False
        try:
            started = _start_engine_session(
                store=store,
                engine=engine,
                role=role,
                program=program,
                socket=socket,
                parent=eff_parent,
                model=model,
                requested_model=requested_model,
                requested_ladder=requested_ladder,
                requested_rung=requested_rung,
                variant=variant,
                title=title,
                agent=agent,
                row=row,
                target=target,
                seat=None,
                excluded_families=excluded_families,
                auto_resume_on_mail=0,
                close_on_done=close_on_done,
                caller_id=caller_id,
                env=env,
                attested_job_start=attested_job_start,
                catalog=catalog,
                host=host,
                fork_base=None,
                before=None,
                override_context=override_context,
                cwd=cwd,
                system_prompt=system_prompt,
                require_seat=require_seat,
                prompt_source=prompt_source,
                pool=pool,
                pool_read=pool_read,
                preflight=preflight,
                config_path=config_path,
                provider_data_path=provider_data_path,
                openrouter_preflight_reader=openrouter_preflight_reader,
                room=room,
                record_refusal=record_refusal,
                reply_out=host_reply_meta,
                sealed_writer=True,
                output_tokens=output_tokens,
                one_shot_user=body,
                start_key=m1_key.strip(),
                until=until,
                check_in_s=check_in_s,
                now=now,
                app_act=eff_app_act if app_sender is not None else None,
            )
            if not isinstance(started, Mapping):
                raise oc_backend.SeatError(
                    "❌ host_invalid_reply: sealed_writer launch returned a non-mapping reply",
                    oc_backend.EXIT_ERROR,
                    code="host_invalid_reply",
                )
            sealed_reply = dict(started)
            sealed_sid = str(
                sealed_reply.get("session")
                or sealed_reply.get("execution_id")
                or sealed_reply.get("id")
                or ""
            )
            raw_writer_result = sealed_reply.get("writer_result")
            if not isinstance(raw_writer_result, Mapping):
                raise oc_backend.SeatError(
                    "❌ host_missing_writer_result: host launch returned no writer_result",
                    oc_backend.EXIT_ERROR,
                    code="host_missing_writer_result",
                )
            sealed_writer_result = dict(raw_writer_result)
            succeeded = True
        except Exception as exc:
            if not sealed_sid:
                from claude_headless.errors import error_extra

                extra = error_extra(exc)
                raw_sid = extra.get("execution_id") or extra.get("session")
                if isinstance(raw_sid, str) and raw_sid.strip():
                    sealed_sid = raw_sid.strip()
            raise
        finally:
            if sealed_sid:
                try:
                    with store.write(park_write_modules()) as close_tx:
                        if attested_app_start:
                            state_sessions.mark_stopped(
                                close_tx,
                                cause="act",
                                session=sealed_sid,
                                env=env,
                                attested_actor=True,
                                door=door,
                                entry_point="oc_seat.dispatch_sealed_cleanup",
                                now=now,
                            )
                        elif attested_job_start:
                            state_sessions.mark_stopped(
                                close_tx,
                                cause="act",
                                session=sealed_sid,
                                env=env,
                                attested_actor=True,
                                entry_point="oc_seat.dispatch_sealed_cleanup",
                                now=now,
                            )
                        else:
                            state_sessions.mark_stopped(
                                close_tx,
                                cause="act",
                                session=sealed_sid,
                                by=caller_id,
                                env=env,
                                entry_point="oc_seat.dispatch_sealed_cleanup",
                                now=now,
                            )
                except StateRefused as close_exc:
                    if close_exc.code != "already_closed" and succeeded:
                        raise oc_backend.SeatError(
                            f"❌ {close_exc.code}: {close_exc.message}",
                            oc_backend.EXIT_ERROR,
                            code=close_exc.code,
                        ) from None
        return {
            "session": sealed_sid,
            "generation": sealed_reply.get("generation"),
            "key": m1_key,
            "engine": engine,
            "deduped": False,
            "message_id": None,
            "ring_id": None,
            "ring_to": None,
            "writer_result": sealed_writer_result,
        }

    try:
        if seat_addr is not None:
            tx2_modules = seat_write_modules()
        else:
            loaded_exts = identity.load_extension_fillers()
            tx2_modules = _write_modules_for(("X8",), exts=loaded_exts)
    except StateRefused as exc:
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

    auto_resume = auto_resume_default(
        role,
        engine=engine,
        standing_role=standing_role,
        attested_job=attested_job_start,
        no_auto_resume=no_auto_resume,
    )

    # Tx 1: create session row.
    sid = _start_engine_session(
        store=store,
        engine=engine,
        role=role,
        program=program,
        socket=socket,
        parent=eff_parent,
        model=model,
        requested_model=requested_model,
        requested_ladder=requested_ladder,
        requested_rung=requested_rung,
        variant=variant,
        base_effort=base_effort,
        title=title,
        agent=agent,
        row=row,
        target=target,
        seat=seat_addr,
        excluded_families=excluded_families,
        auto_resume_on_mail=auto_resume,
        close_on_done=close_on_done,
        caller_id=caller_id,
        env=env,
        attested_job_start=attested_job_start,
        app_act=eff_app_act if app_sender is not None else None,
        catalog=catalog,
        host=host,
        fork_base=fork_base,
        before=before,
        override_context=override_context,
        halt_recovery=halt_recovery,
        cwd=cwd,
        system_prompt=system_prompt,
        require_seat=require_seat,
        prompt_source=prompt_source,
        pool=pool,
        pool_read=pool_read,
        preflight=preflight,
        config_path=config_path,
        provider_data_path=provider_data_path,
        openrouter_preflight_reader=openrouter_preflight_reader,
        room=room,
        record_refusal=record_refusal,
        reply_out=host_reply_meta,
        output_tokens=output_tokens,
        until=until,
        check_in_s=check_in_s,
        now=now,
    )
    assert isinstance(sid, str)

    # Tx 2: insert M1 (or seat case 2 with M1 for standing_role) + dispatcher I-10 ring + registered X8 hooks.
    ring_id: int | None = None
    eff_ring_to: str | None = None
    sender_actor = job_sender if attested_job_start else (app_sender if attested_app_start else caller_id)
    eff_body = body(sid) if callable(body) else body
    x8_results: dict[str, Any] = {}
    try:
        if engine == "opencode" and fork_base is not None and opencode_fork_variant is not None:
            parts = oc_backend.model_parts(requested_model or "")
            with store.write("state") as sw_tx1:
                state_sessions.begin_opencode_model_switch(
                    sw_tx1,
                    session=sid,
                    requested_model=requested_model,
                    requested_ladder=requested_ladder,
                    requested_rung=requested_rung,
                    catalog=catalog,
                )
            sw_succeeded = False
            sw_err_detail = ""
            try:
                sw_status, sw_reply = oc_client.oc_switch_model(
                    sid,
                    {"providerID": parts["provider"], "id": parts["model"], "variant": opencode_fork_variant},
                )
                sw_succeeded = isinstance(sw_status, int) and 200 <= sw_status < 300
                if not sw_succeeded:
                    sw_err_detail = f"OpenCode POST /api/session/{sid}/model returned HTTP {sw_status}: {sw_reply!r}"
            except Exception as sw_exc:  # noqa: BLE001
                sw_err_detail = f"OpenCode POST /api/session/{sid}/model failed: {type(sw_exc).__name__}: {sw_exc}"
            finally:
                with store.write("state") as sw_tx2:
                    state_sessions.complete_opencode_model_switch(
                        sw_tx2,
                        session=sid,
                        succeeded=sw_succeeded,
                        requested_model=requested_model if sw_succeeded else None,
                        requested_ladder=requested_ladder if sw_succeeded else None,
                        requested_rung=requested_rung if sw_succeeded else None,
                        effort=opencode_fork_variant if sw_succeeded else None,
                    )
            if not sw_succeeded:
                raise StateRefused("opencode_variant_switch_failed", sw_err_detail)

        with store.write(tx2_modules) as tx:
            if seat_addr is not None:
                holder_ans = room.seat(seat_addr, tx=tx)
                if not holder_ans["ok"]:
                    raise StateRefused(holder_ans["code"], holder_ans["message"])
                cur_holder = holder_ans["data"]["holder"]
                history_ans = room.seat_latest_number(seat_addr, tx=tx)
                if not history_ans["ok"]:
                    raise StateRefused(history_ans["code"], history_ans["message"])
                prior_number = history_ans["data"]["seat_number"]
                seat_res = state_sessions.seat(
                    tx,
                    seat=seat_addr,
                    session=sid,
                    expect_holder=cur_holder,
                    first_input={
                        "key": m1_key,
                        "kind": "steer",
                        "sender": sender_actor,
                        "body": eff_body,
                        "delivery": delivery,
                        "record": socket,
                    },
                    caller=caller_id,
                    env=env,
                    number=1 if prior_number is None else None,
                    catalog=catalog,
                    now=now,
                )
                m1_id = int(seat_res["seat_input"])
            else:
                if attested_app_start:
                    has_dan_provenance = (
                        original_text is not None
                        or reply_segments_json is not None
                        or author_kind == "dan_app"
                    )
                    eff_author_kind = (
                        author_kind
                        if author_kind is not None
                        else ("dan_app" if has_dan_provenance else "app_notice")
                    )
                    msg_row, _created = state_messages.send_message(
                        tx,
                        kind="steer",
                        body=eff_body,
                        key=m1_key,
                        to=sid,
                        delivery=delivery,
                        record=socket,
                        door=door,
                        original_text=original_text if has_dan_provenance else None,
                        reply_segments_json=reply_segments_json if has_dan_provenance else None,
                        author_kind=eff_author_kind,
                        act=eff_app_act,
                        env=env,
                        attested_actor=True,
                        now=now,
                    )
                elif attested_job_start:
                    msg_row, _created = state_messages.send_message(
                        tx,
                        kind="steer",
                        body=eff_body,
                        key=m1_key,
                        to=sid,
                        delivery=delivery,
                        record=socket,
                        act="scheduled_start",
                        env=env,
                        attested_actor=True,
                        now=now,
                    )
                else:
                    msg_row, _created = state_messages.send_message(
                        tx,
                        kind="steer",
                        body=eff_body,
                        key=m1_key,
                        to=sid,
                        delivery=delivery,
                        sender=caller_id,
                        record=socket,
                        env=env,
                        now=now,
                    )
                m1_id = int(msg_row["id"])
                if caller_id is not None and not attested_job_start and not attested_app_start:
                    if ring_to is None:
                        caller_row = state_sessions.check_caller(tx, caller_id, env)
                        eff_ring_to = state_sessions.waiter_address_for(caller_row)
                    else:
                        eff_ring_to = ring_to
                    eff_ring_key = ring_key if ring_key is not None else f"ring:{eff_ring_to}:{m1_id}"
                    ring_row, _rc = state_messages.send_message(
                        tx,
                        kind="ring",
                        body=f"session {sid} wake on M-{m1_id}",
                        key=eff_ring_key,
                        to=eff_ring_to,
                        delivery="steer",
                        sender=caller_id,
                        record=socket,
                        wake=f"covered:{m1_id}",
                        env=env,
                        now=now,
                    )
                    ring_id = int(ring_row["id"])
                if loaded_exts is not None:
                    for piece, hook in loaded_exts.hooks_for("X8"):
                        hook_res = hook(
                            tx,
                            caller=sender_actor,
                            session_id=sid,
                            m1_message_id=m1_id,
                            role=role,
                            ring_message_id=ring_id,
                            dispatch_args=dispatch_args,
                            now=now,
                        )
                        if hook_res is not None:
                            x8_results[piece] = hook_res
    except StateRefused as exc:
        close_note = ""
        close_gen: int | None = None
        close_receipt: Mapping[str, Any] | None = None
        try:
            with store.write(park_write_modules()) as close_tx:
                if attested_app_start:
                    closed_res = state_sessions.mark_stopped(
                        close_tx,
                        cause="act",
                        session=sid,
                        env=env,
                        attested_actor=True,
                        door=door,
                        entry_point="oc_seat.dispatch_tx2_refusal",
                        now=now,
                    )
                elif attested_job_start:
                    closed_res = state_sessions.mark_stopped(
                        close_tx,
                        cause="act",
                        session=sid,
                        env=env,
                        attested_actor=True,
                        entry_point="oc_seat.dispatch_tx2_refusal",
                        now=now,
                    )
                else:
                    closed_res = state_sessions.mark_stopped(
                        close_tx,
                        cause="act",
                        session=sid,
                        by=caller_id,
                        env=env,
                        entry_point="oc_seat.dispatch_tx2_refusal",
                        now=now,
                    )
                close_receipt = closed_res.get("stop_receipt")
                closed_ans = room.session(sid, tx=close_tx, live=False)
                if not closed_ans["ok"]:
                    raise StateRefused(closed_ans["code"], closed_ans["message"])
                close_gen = closed_ans["data"]["generation"]
            state_sessions.wait_for_no_passing(store, session=sid)
            _stop_session_engine(
                engine,
                sid,
                close_gen,
                host=host,
                store=store,
                stop_receipt=close_receipt,
                entry_point="oc_seat.dispatch_tx2_refusal",
            )
        except (StateRefused, oc_backend.SeatError) as close_exc:
            if getattr(close_exc, "code", None) != "already_closed":
                msg_txt = getattr(close_exc, "message", str(close_exc))
                close_note = f" (close of {sid} refused: {getattr(close_exc, 'code', 'error')}: {msg_txt})"
        except Exception as stop_exc:  # noqa: BLE001 — preserve original Tx 2 refusal
            close_note = f" (engine stop of {sid} failed: {stop_exc})"
        _record_seat_refusal(
            store,
            act="dispatch",
            code=exc.code,
            engine=engine,
            model=eff_req_model,
            program=program,
            session=sid,
            caller=sender_actor,
            detail=f"{exc.message}{close_note}",
            at=now,
        )
        err = oc_backend.SeatError(
            f"❌ {exc.code}: {exc.message}{close_note}",
            oc_backend.EXIT_ERROR,
            code=exc.code,
        )
        err._after_m1 = True  # type: ignore[attr-defined]
        err._refusal_recorded = True  # type: ignore[attr-defined]
        raise err from None

    result: dict[str, Any] = {
        "session": sid,
        "message_id": m1_id,
        "key": m1_key,
        "ring_id": ring_id,
        "ring_to": eff_ring_to,
        "deduped": False,
        "engine": engine,
    }
    if host_reply_meta.get("parent_login_not_kept"):
        result["parent_login_not_kept"] = host_reply_meta["parent_login_not_kept"]
    if x8_results:
        result["x8"] = x8_results
    if not no_wait:
        result["delivery"] = await_first_input_delivery(room, m1_id, sid)
    return result


def _manager_launch_inputs(
    engine: str,
    *,
    model: str | None,
    requested_model: str | None,
    variant: str | None,
    cwd: str | None,
    system_prompt: str | None,
    agent: str | None,
    prompt_source: str | None,
) -> tuple[str | None, str | None, str | None, str | None, str | None, str | None, str | None]:
    """A Manager start's (model, requested_model, variant, cwd, system_prompt, agent, prompt_source),
    filled through the one builder :func:`claude_headless.manager.manager_launch_spec`."""
    from claude_headless.manager import MANAGER_CWD, manager_launch_spec

    raw_model = model if model is not None else requested_model
    try:
        spec = manager_launch_spec(engine, model=raw_model, effort=variant, cwd=cwd,
                                   system_prompt=system_prompt, agent=agent)
    except ValueError as exc:
        raise oc_backend.SeatError(f"❌ invalid_argument: {exc}", oc_backend.EXIT_ERROR,
                                   code="invalid_argument") from None
    if engine in ("claude", "antigravity"):
        eff_model = oc_backend.canonical_model_id(engine, spec["model"])
        return (eff_model, eff_model, spec["effort"], spec["cwd"], spec["system_prompt"],
                spec["agent"], prompt_source)
    return (None, raw_model, variant, spec["cwd"] or MANAGER_CWD, None, spec["agent"], prompt_source)


# @beacon[
#   id=oc-seat@launch_manager_session,
#   slice_labels=opc-seat-lifecycle,opc-pane,
#   kind=ast,
#   comment=ONE admitted Manager seating API across claude, opencode, and antigravity: dedupes M1 key, attests app:oc-manager-app act 'new_manager' under Dan door 1/2 (or CLI bootstrap sender='engine'), records Dan-door opener provenance (dan_app with original_text and optional reply_segments_json when supplied, else app_notice for template-only launches), reads Room.seat('role:primary') before any engine launch (Dan's App press names any holder in the CAS and seats by Core I-6 case 6, the hand-over, leaving the outgoing Manager open; a terminal launch refuses primary_already_seated on a live holder and seats by case 4), validates model/effort, starts role='manager' with row='MANAGER' via _start_engine_session, with clean rollback close on refusal, and optionally awaits M1 delivery.,
# ]
def launch_manager_session(
    *,
    store: Store,
    room: Room,
    engine: str,
    body: str | Callable[[str], str],
    m1_key: str,
    model: str | None = None,
    requested_model: str | None = None,
    variant: str | None = None,
    cwd: str | None = None,
    system_prompt: str | None = None,
    prompt_source: str | None = None,
    socket: str | None = None,
    title: str | None = None,
    agent: str | None = None,
    number: int | None = None,
    delivery: str = "steer",
    no_wait: bool = False,
    attested_app_start: bool = False,
    door: str | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
    env: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Start and seat `role:primary` across Claude, OpenCode, or Antigravity: Core I-6 case 6 (Dan's App press, a hand-over) or case 4 (terminal bootstrap)."""
    from engine.state import seat_write_modules

    if delivery not in ("steer", "queue"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: delivery must be 'steer' or 'queue', got {delivery!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if engine not in ("claude", "opencode", "antigravity"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: engine must be 'claude', 'opencode', or 'antigravity', got {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )

    # Pre-Tx-1 M1 key deduplication.
    existing = room.message_by_key(m1_key)
    if isinstance(existing, dict) and existing.get("ok") is True and isinstance(existing.get("data"), dict):
        row_data = existing["data"]
        return {
            "session": row_data["to"],
            "seat": "role:primary",
            "message_id": row_data["id"],
            "key": m1_key,
            "deduped": True,
        }

    # Attestation: Dan door 1/2 App press or CLI cold bootstrap.
    req_model_for_refusal = requested_model if requested_model is not None else model
    if attested_app_start:
        try:
            sender_actor = _attest_app_dan_door(env, required_act="new_manager", door=door)
        except oc_backend.SeatError as err:
            _record_seat_refusal(
                store,
                act="launch_manager",
                code=err.code,
                engine=engine,
                model=req_model_for_refusal,
                detail=str(err),
                at=now,
            )
            raise
        first_input_door: str | None = door
        has_dan_provenance = (
            original_text is not None
            or reply_segments_json is not None
            or author_kind == "dan_app"
        )
        first_input_original: str | None = original_text if has_dan_provenance else None
        first_input_segments: str | None = reply_segments_json if has_dan_provenance else None
        first_input_author_kind: str | None = (
            author_kind if author_kind is not None else ("dan_app" if has_dan_provenance else "app_notice")
        )
    else:
        sender_actor = "engine"
        first_input_door = None
        first_input_original = None
        first_input_segments = None
        first_input_author_kind = None

    # Pre-start Room.seat("role:primary") check BEFORE any engine launch.
    seat_ans = room.seat("role:primary")
    if not isinstance(seat_ans, dict) or seat_ans.get("ok") is not True:
        err = (seat_ans or {}).get("error") if isinstance(seat_ans, dict) else {}
        code = (err or {}).get("code") or "unknown_coverage"
        msg = (err or {}).get("message") or "failed to read role:primary seat"
        raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
    seat_data = seat_ans.get("data") or {}
    expect_holder: str | None = None
    expect_holder_generation: int | None = None
    if seat_data.get("status") == "held":
        holder_id = seat_data["holder"]
        holder_data = _require_room_session(room, holder_id, live=True)
        # Dan's attested press is the hand-over itself (§3.5 case 6): the holder it read is named in the CAS.
        # A terminal launch carries no identity, so it only bootstraps a seat no holder can act on (case 4).
        # A stopped holder can act when mail wakes it; only deletion or an unrequested death replaces it.
        can_replace = attested_app_start or (
            holder_data.get("purge_state") == "purged"
            or (
                holder_data.get("engine") in ("claude", "antigravity")
                and holder_data.get("process") == "gone"
                and not holder_data.get("ended_by_act")
            )
        )
        if not can_replace:
            detail = f"role:primary is held by live session {holder_id!r}"
            _record_seat_refusal(
                store,
                act="launch_manager",
                code="primary_already_seated",
                engine=engine,
                model=req_model_for_refusal,
                session=holder_id,
                caller=sender_actor,
                detail=detail,
                at=now,
            )
            raise oc_backend.SeatError(
                f"❌ primary_already_seated: {detail}",
                oc_backend.EXIT_ERROR,
                code="primary_already_seated",
            )
        expect_holder = holder_id
        expect_holder_generation = holder_data.get("generation")

    # Pre-effect model/effort/tx2 validation before spawning any process.
    if variant is not None and (not isinstance(variant, str) or variant not in VARIANTS):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: variant must be one of {VARIANTS}, got {variant!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    (eff_model, eff_requested_model, variant, eff_cwd, eff_system_prompt, agent,
     prompt_source) = _manager_launch_inputs(
        engine, model=model, requested_model=requested_model, variant=variant, cwd=cwd,
        system_prompt=system_prompt, agent=agent, prompt_source=prompt_source)

    try:
        tx2_modules = seat_write_modules()
    except StateRefused as exc:
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

    # Tx 1: start role="manager" on the target engine.
    sid = _start_engine_session(
        store=store,
        engine=engine,
        role="manager",
        program=None,
        socket=socket,
        parent=None,
        model=eff_model,
        requested_model=eff_requested_model,
        requested_ladder=None,
        requested_rung=None,
        variant=variant,
        title=title,
        agent=agent,
        row="MANAGER",
        target=None,
        seat="role:primary",
        excluded_families=None,
        auto_resume_on_mail=1 if engine in ("claude", "antigravity") else 0,
        close_on_done=0,
        caller_id=None,
        env=env,
        attested_job_start=False,
        catalog=catalog,
        host=host,
        cwd=eff_cwd,
        system_prompt=eff_system_prompt,
        prompt_source=prompt_source,
    )

    # Tx 2: Core I-6 seating with M1 first_input: case 6 for Dan's attested App press, case 4 from a terminal.
    eff_body = body(sid) if callable(body) else body
    try:
        with store.write(tx2_modules) as tx:
            seat_res = state_sessions.seat(
                tx,
                seat="role:primary",
                session=sid,
                expect_holder=expect_holder,
                expect_holder_generation=expect_holder_generation,
                first_input={
                    "key": m1_key,
                    "kind": "steer",
                    "sender": sender_actor,
                    "body": eff_body,
                    "delivery": delivery,
                    "record": socket,
                    "door": first_input_door,
                    "original_text": first_input_original,
                    "reply_segments_json": first_input_segments,
                    "author_kind": first_input_author_kind,
                },
                caller=None,
                env=env if attested_app_start else {},
                attested_actor=attested_app_start,
                number=number,
                catalog=catalog,
                now=now,
            )
    except StateRefused as exc:
        close_note = ""
        try:
            if attested_app_start:
                stop_session(
                    sid,
                    store=store,
                    room=room,
                    host=host,
                    env=env,
                    attested_actor=True,
                    door=door,
                    entry_point="oc_seat.launch_manager_tx2_refusal",
                )
            else:
                close_gen: int | None = None
                failed_rec: dict[str, Any] = {}
                with store.write(park_write_modules()) as close_tx:
                    state_sessions.close_failed_start(
                        close_tx,
                        session=sid,
                        before_process_ran=False,
                        entry_point="oc_seat.launch_manager_tx2_refusal",
                        requester={"kind": "verified_actor", "actor": sender_actor} if sender_actor else None,
                        receipt_out=failed_rec,
                        now=now,
                    )
                    closed_ans = room.session(sid, tx=close_tx, live=False)
                    if isinstance(closed_ans, dict) and closed_ans.get("ok") is True:
                        close_gen = (closed_ans.get("data") or {}).get("generation")
                _stop_session_engine(
                    engine,
                    sid,
                    close_gen,
                    host=host,
                    store=store,
                    stop_receipt=failed_rec.get("stop_receipt"),
                    entry_point="oc_seat.launch_manager_tx2_refusal",
                    requester={"kind": "verified_actor", "actor": sender_actor} if sender_actor else None,
                )
        except (StateRefused, oc_backend.SeatError) as close_exc:
            if getattr(close_exc, "code", None) != "already_closed":
                msg_txt = getattr(close_exc, "message", str(close_exc))
                close_note = f" (close of {sid} refused: {getattr(close_exc, 'code', 'error')}: {msg_txt})"
        except Exception as stop_exc:  # noqa: BLE001 — preserve original Tx 2 refusal
            close_note = f" (engine stop of {sid} failed: {stop_exc})"
        _record_seat_refusal(
            store,
            act="launch_manager",
            code=exc.code,
            engine=engine,
            model=eff_requested_model or eff_model,
            session=sid,
            caller=sender_actor,
            detail=f"{exc.message}{close_note}",
            at=now,
        )
        raise oc_backend.SeatError(
            f"❌ {exc.code}: {exc.message}{close_note}",
            oc_backend.EXIT_ERROR,
            code=exc.code,
        ) from None

    m1_id = int(seat_res["seat_input"])
    result: dict[str, Any] = {
        "session": sid,
        "seat": "role:primary",
        "seat_number": seat_res["seat_number"],
        "message_id": m1_id,
        "key": m1_key,
        "engine": engine,
        "deduped": False,
    }
    if not no_wait:
        result["delivery"] = await_first_input_delivery(room, m1_id, sid)
    return result


# @beacon[
#   id=oc-seat@launch_manager_sub_session,
#   slice_labels=opc-seat-lifecycle,opc-pane,
#   kind=ast,
#   comment=ONE admitted Manager sub-session birth act across claude, opencode, and antigravity (A1 / U2-P5): dedupes M1 by key (requiring Room.session strictly with zero fabricated defaults), attests app:oc-manager-app act 'new_manager' under Dan door 1/2, forwards optional Dan-door opener provenance (original_text, reply_segments_json, author_kind) onto M1, resolves parent P via Room.seat_by_number('role:primary', parent_number) (refusing not_found only; closed primary allowed; no role:primary check or seating), validates model/effort, and births role='manager_sub' with row='MANAGER.sub', parent=P, title, M1 body, no program/socket/seat/label, and auto_resume_on_mail=0 through dispatch_two_tx.,
# ]
def launch_manager_sub_session(
    *,
    store: Store,
    room: Room,
    engine: str,
    parent_number: int,
    body: str | Callable[[str], str],
    m1_key: str,
    model: str | None = None,
    requested_model: str | None = None,
    variant: str | None = None,
    cwd: str | None = None,
    system_prompt: str | None = None,
    prompt_source: str | None = None,
    title: str | None = None,
    agent: str | None = None,
    delivery: str = "steer",
    no_wait: bool = False,
    door: str | None = None,
    original_text: str | None = None,
    reply_segments_json: str | None = None,
    author_kind: str | None = None,
    env: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Any] | None = None,
    host: Any = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Start a `role='manager_sub'` session under primary `parent_number` via U2-P5 `dispatch_two_tx`."""
    if delivery not in ("steer", "queue"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: delivery must be 'steer' or 'queue', got {delivery!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if engine not in ("claude", "opencode", "antigravity"):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: engine must be 'claude', 'opencode', or 'antigravity', got {engine!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if type(parent_number) is not int or parent_number < 1:
        raise oc_backend.SeatError(
            f"❌ invalid_argument: parent_number must be a positive integer, got {parent_number!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )
    if variant is not None and (not isinstance(variant, str) or variant not in VARIANTS):
        raise oc_backend.SeatError(
            f"❌ invalid_argument: variant must be one of {VARIANTS}, got {variant!r}",
            oc_backend.EXIT_ERROR,
            code="invalid_argument",
        )

    # Pre-Tx-1 M1 key deduplication.
    existing = room.message_by_key(m1_key)
    if isinstance(existing, dict) and existing.get("ok") is True and isinstance(existing.get("data"), dict):
        row_data = existing["data"]
        sid = row_data["to"]
        sess_data = _require_room_session(room, sid, live=False)
        return {
            "session": sid,
            "parent": sess_data.get("parent"),
            "role": sess_data["role"],
            "message_id": row_data["id"],
            "key": m1_key,
            "engine": sess_data["engine"],
            "deduped": True,
        }

    # Attest App Dan-door act 'new_manager' before any Room read or engine launch.
    req_model_for_refusal = requested_model if requested_model is not None else model
    try:
        sender_actor = _attest_app_dan_door(env, required_act="new_manager", door=door)
    except oc_backend.SeatError as err:
        _record_seat_refusal(
            store,
            act="launch_manager_sub",
            code=err.code,
            engine=engine,
            model=req_model_for_refusal,
            detail=str(err),
            at=now,
        )
        raise

    # Resolve primary N's session id P (a closed primary is still a valid parent; only unknown N refuses not_found).
    parent_ans = room.seat_by_number("role:primary", parent_number)
    if not isinstance(parent_ans, dict) or parent_ans.get("ok") is not True:
        err_obj = (parent_ans or {}).get("error") if isinstance(parent_ans, dict) else {}
        code = (err_obj or {}).get("code") or "not_found"
        msg = (err_obj or {}).get("message") or f"no session found for seat 'role:primary' number {parent_number}"
        _record_seat_refusal(
            store,
            act="launch_manager_sub",
            code=code,
            engine=engine,
            model=req_model_for_refusal,
            caller=sender_actor,
            detail=msg,
            at=now,
        )
        raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
    parent_id = (parent_ans.get("data") or {}).get("id")
    if not isinstance(parent_id, str) or not parent_id:
        msg = f"no session found for seat 'role:primary' number {parent_number}"
        _record_seat_refusal(
            store,
            act="launch_manager_sub",
            code="not_found",
            engine=engine,
            model=req_model_for_refusal,
            caller=sender_actor,
            detail=msg,
            at=now,
        )
        raise oc_backend.SeatError(f"❌ not_found: {msg}", oc_backend.EXIT_ERROR, code="not_found")

    (eff_model, eff_requested_model, variant, eff_cwd, eff_system_prompt, agent,
     prompt_source) = _manager_launch_inputs(
        engine, model=model, requested_model=requested_model, variant=variant, cwd=cwd,
        system_prompt=system_prompt, agent=agent, prompt_source=prompt_source)

    res = dispatch_two_tx(
        store=store,
        room=room,
        engine=engine,
        role="manager_sub",
        program=None,
        socket=None,
        body=body,
        m1_key=m1_key,
        delivery=delivery,
        parent=parent_id,
        model=eff_model,
        requested_model=eff_requested_model,
        variant=variant,
        title=title,
        agent=agent,
        row="MANAGER.sub",
        close_on_done=0,
        no_wait=no_wait,
        attested_app_start=True,
        app_act="new_manager",
        door=door,
        original_text=original_text,
        reply_segments_json=reply_segments_json,
        author_kind=author_kind,
        env=env,
        catalog=catalog,
        host=host,
        cwd=eff_cwd,
        system_prompt=eff_system_prompt,
        prompt_source=prompt_source,
        now=now,
    )
    out: dict[str, Any] = {
        "session": res["session"],
        "parent": parent_id,
        "role": "manager_sub",
        "message_id": res["message_id"],
        "key": m1_key,
        "engine": engine,
        "deduped": bool(res.get("deduped", False)),
    }
    if "delivery" in res:
        out["delivery"] = res["delivery"]
    return out


# ------------------------------------------------------------------------------------ LOCKED R22 self-forks

def _active_manager_forks(store: Store, tx: Any, caller_id: str) -> list[dict[str, Any]]:
    """Read the caller's running manager_fork rows through Room, inside the admission transaction."""
    ans = Room.over(store).running_sessions(parent=caller_id, role="manager_fork", tx=tx, live=False)
    if not isinstance(ans, dict) or ans.get("ok") is not True:
        err = (ans or {}).get("error") if isinstance(ans, dict) else {}
        raise StateRefused(
            (err or {}).get("code") or "unknown_coverage",
            (err or {}).get("message") or "failed to read active manager forks",
        )
    return list(ans.get("items") or [])


# @beacon[
#   id=oc-seat@_run_opencode_self_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=LOCKED R22 / F1+F3+F8 §3.13 four-step OpenCode self-fork: enforces --before <messageID> and R9 fill check, reads halt.lock outside SQLite via ops_fillers.read_halt_recovery_preflight() into preflight_info['halt_lock'] and threads halt_recovery into start_args, commits pre_effect_start, forks natively, inherits caller_row.get('effort') strictly (never an untransmitted --variant), forwards explicit row (or None when omitted) in start_args, and inserts the child via sessions.start.,
# ]
def _run_opencode_self_fork(
    *,
    store: Store,
    room: Room,
    caller_row: dict[str, Any],
    fork_role: str,
    before: str | None,
    body: str,
    m1_key: str,
    override_context: bool,
    no_wait: bool,
    env: Mapping[str, Any] | None,
    config_path: Path | None,
    catalog: Mapping[str, Any] | None,
    row: str | None = None,
    ring_to: str | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
    halt_recovery: bool = False,
) -> dict[str, Any]:
    """LOCKED R22 / F1+F3 §3.13 four-step OpenCode self-fork; bare shell without --before refuses by name."""
    caller_id = caller_row["id"]
    if not before or not str(before).strip():
        raise oc_backend.SeatError(
            "❌ before_message_required: OpenCode self-fork requires --before <messageID> supplied by "
            "the oc_self_fork plugin tool (bare shell self-fork is refused)",
            oc_backend.EXIT_ERROR,
            code="before_message_required",
        )
    before_id = str(before).strip()

    # Step 1: Preflight (I-3 already attested, R9 bounded fill via Room.opencode_live_context, max_live_manager_forks).
    used, why_unknown, used_tokens, fill_window = _read_opencode_self_fork_fill_detail(caller_id, before=before_id, room=room)
    check_fork_room(
        used,
        override_context=override_context,
        config_path=config_path,
        who="Manager" if fork_role == "manager_fork" else "Conductor",
        why_unknown=why_unknown,
    )
    max_forks: int | None = None
    if fork_role == "manager_fork":
        max_forks = read_self_fork_config_int("max_live_manager_forks", config_path=config_path)

    program = caller_row.get("program")
    req_model = caller_row.get("requested_model")
    req_ladder = caller_row.get("requested_ladder")
    req_rung = caller_row.get("requested_rung")
    caller_pool = caller_row.get("pool")
    start_key = f"self-fork:{caller_id}:{before_id}:{uuid.uuid4().hex[:8]}"
    start_args: dict[str, Any] = {
        "role": fork_role,
        "row": row,
        "parent": caller_id,
        "program": program,
        "caller": caller_id,
        "requested_model": req_model,
        "requested_ladder": req_ladder,
        "requested_rung": req_rung,
        "before": before_id,
        "override_context": override_context,
        "max_live_manager_forks": max_forks,
        "auto_resume_on_mail": 0,
    }
    if caller_pool is not None:
        start_args["pool"] = caller_pool
    if halt_recovery:
        start_args["halt_recovery"] = True
    preflight_info: dict[str, Any] = {
        "used_fraction": used,
        "override_context": override_context,
        "before": before_id,
        "halt_lock": ops_fillers.read_halt_recovery_preflight(),
    }
    if used_tokens is not None and fill_window is not None:
        preflight_info["fork_context"] = {"tokens": used_tokens, "window": fill_window}
    if config_path is not None:
        preflight_info["config_path"] = str(config_path)
    if provider_data_path is not None:
        preflight_info["provider_data_path"] = str(provider_data_path)
    if caller_pool is not None:
        preflight_info["pool"] = caller_pool

    try:
        _eff_pool, is_openrouter = _resolve_opencode_pool_and_openrouter(
            requested_model=req_model,
            pool=caller_pool,
            provider_data_path=provider_data_path,
        )
    except StateRefused as exc:
        _record_seat_refusal(
            store,
            act="self_fork",
            code=exc.code,
            engine="opencode",
            model=req_model,
            pool=caller_pool,
            program=program,
            caller=caller_id,
            detail=exc.message,
        )
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
    if is_openrouter:
        reader = f3_fillers.read_openrouter_preflight if openrouter_preflight_reader is None else openrouter_preflight_reader
        preflight_info["openrouter"] = reader()

    # Step 2: Pre-effect transaction (BEGIN IMMEDIATE via Store.write, X12 + X1 pre-effect gates + caller/count check).
    try:
        with store.write(state_pkg.start_write_modules()) as tx:
            live_caller = state_sessions.check_caller(tx, caller_id, env)
            expected_parent_roles = ("manager", "manager_sub") if fork_role == "manager_fork" else ("conductor",)
            if live_caller["role"] not in expected_parent_roles:
                want_txt = " or ".join(repr(r) for r in expected_parent_roles)
                raise StateRefused(
                    "not_a_forking_role",
                    f"{fork_role} requires caller role {want_txt}, got {live_caller['role']!r}",
                )
            if program is not None:
                prog_row = tx.execute(
                    "SELECT lifecycle, excluded_families FROM programs WHERE id = ?",
                    (program,),
                ).fetchone()
                if prog_row is None:
                    raise StateRefused("no_program", f"program {program} has no row")
                if prog_row["lifecycle"] != "open":
                    raise StateRefused("program_not_open", f"program {program} is {prog_row['lifecycle']!r}")
                if prog_row["excluded_families"] is None:
                    raise StateRefused("not_recorded", f"exclusions for {program} are not recorded")
                ex_list = json.loads(prog_row["excluded_families"])
                if ex_list:
                    admit = state_sessions.x11_admit_request(
                        ex_list,
                        requested_model=req_model,
                        requested_ladder=req_ladder,
                        catalog=catalog,
                    )
                    if not admit["proved"]:
                        raise StateRefused(admit["code"], admit["reason"])
            if fork_role == "manager_fork" and max_forks is not None:
                # Held fork slots are the active read (stopped forks hold none; spec [ap:8A9S5O] rev 14).
                open_rows = _active_manager_forks(store, tx, caller_id)
                if len(open_rows) >= max_forks:
                    open_ids = ", ".join(r["id"] for r in open_rows)
                    raise StateRefused(
                        "fork_limit",
                        f"Manager open forks ({len(open_rows)}) at or above max_live_manager_forks ({max_forks}): {open_ids}",
                    )
            state_sessions.pre_effect_start(
                tx,
                start_key=start_key,
                engine="opencode",
                native_source=caller_id,
                start_args=start_args,
                preflight=preflight_info,
            )
    except StateRefused as exc:
        _record_seat_refusal(
            store,
            act="self_fork",
            code=exc.code,
            engine="opencode",
            model=req_model,
            program=program,
            caller=caller_id,
            detail=exc.message,
        )
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

    # Step 3: Native OpenCode fork call with explicit {before}.
    try:
        forked = oc_client.oc_fork(caller_id, before=before_id)
    except Exception as exc:  # noqa: BLE001
        # Commit X12 error release with zero sessions row written.
        with store.write(state_pkg.start_write_modules()) as tx:
            exts = identity.load_extension_fillers()
            for _piece, hook in exts.hooks_for("X12"):
                hook(
                    tx,
                    phase="outcome",
                    session=None,
                    program=program,
                    source=caller_id,
                    start_key=start_key,
                    engine="opencode",
                    outcome="error",
                    now=time.time(),
                )
        raise oc_backend.SeatError(
            f"❌ opencode_fork_failed: POST /api/session/{caller_id}/fork failed: {exc}",
            oc_backend.EXIT_ERROR,
            code="opencode_fork_failed",
        ) from None

    new_id = _extract_opencode_session_id(forked, op="fork")

    # Step 4: Row-insert transaction (post_create_refusal_mode=True -> stopped failed-start row + interrupt on race).
    core_row: dict[str, Any] = {
        "id": new_id,
        "engine": "opencode",
        "program": program,
        "program_kind": "program" if program is not None else "freestanding",
        "socket": None,
        "parent": caller_id,
        "role": fork_role,
        "requested_model": req_model,
        "requested_ladder": req_ladder,
        "requested_rung": req_rung,
        "effort": caller_row.get("effort"),
        "seat": None,
        "close_on_done": 0,
    }
    write_mod = state_pkg.start_write_modules()
    race_refused: dict[str, Any] | None = None
    fork_stop_receipt: Mapping[str, Any] | None = None
    open_fork_ids: list[str] = []
    with store.write(write_mod) as tx:
        # Check Manager count race inside step 4 transaction as well as inside X1 fillers.
        count_exceeded = False
        if fork_role == "manager_fork" and max_forks is not None:
            open_rows = _active_manager_forks(store, tx, caller_id)
            open_fork_ids = [r["id"] for r in open_rows]
            count_exceeded = len(open_rows) >= max_forks

        try:
            res = state_sessions.start(
                tx,
                core_row=core_row,
                caller_check={"caller": caller_id, "env": env},
                preflight=preflight_info,
                start_args=start_args,
                native_source=caller_id,
                start_key=start_key,
                post_create_refusal_mode=True,
                catalog=catalog,
                env=env,
            )
        except StateRefused as exc:
            # Caller lost authority during Step 3 HTTP: still record stopped failed-start row + X12 outcome.
            res_closed = state_sessions.start(
                tx,
                core_row=core_row,
                caller_check=None,
                preflight=preflight_info,
                start_args=start_args,
                native_source=caller_id,
                start_key=start_key,
                post_create_refusal_mode=True,
                catalog=catalog,
                env=env,
            )
            if not res_closed.get("refused"):
                failed_fork: dict[str, Any] = {}
                state_sessions.close_failed_start(
                    tx,
                    session=new_id,
                    entry_point="oc_seat.self_fork_authority_lost",
                    requester={"kind": "verified_actor", "actor": caller_id},
                    receipt_out=failed_fork,
                )
                fork_stop_receipt = failed_fork.get("stop_receipt")
            race_refused = {"refused": True, "code": exc.code, "message": exc.message}
        else:
            if res.get("refused"):
                race_refused = res
            elif count_exceeded:
                # Close the newly inserted row in the same transaction so two concurrent Manager forks cannot both stay open.
                limit_res = state_sessions.mark_stopped(
                    tx,
                    session=new_id,
                    cause="act",
                    by=caller_id,
                    env=env,
                    entry_point="oc_seat.self_fork_limit",
                )
                fork_stop_receipt = limit_res.get("stop_receipt")
                race_refused = {
                    "refused": True,
                    "code": "fork_limit",
                    "message": (
                        f"Manager open forks ({len(open_fork_ids)}) reached max_live_manager_forks ({max_forks}) "
                        f"during fork: {', '.join(open_fork_ids)}"
                    ),
                }

    if race_refused is not None:
        _record_seat_refusal(
            store,
            act="self_fork",
            code=race_refused["code"],
            engine="opencode",
            model=req_model,
            program=program,
            session=new_id,
            caller=caller_id,
            detail=race_refused.get("message"),
        )
        try:
            _stop_session_engine(
                "opencode",
                new_id,
                None,
                store=store,
                stop_receipt=fork_stop_receipt,
                entry_point="oc_seat.self_fork_refused",
                requester={"kind": "verified_actor", "actor": caller_id},
            )
        except Exception:  # noqa: BLE001 — best-effort interrupt of refused native fork
            pass
        raise oc_backend.SeatError(
            f"❌ {race_refused['code']}: {race_refused['message']}",
            oc_backend.EXIT_ERROR,
            code=race_refused["code"],
        )

    # Insert M1 + caller ring in Tx 2.
    with store.write("state") as tx:
        m1_row, _c1 = state_messages.send_message(
            tx,
            kind="steer",
            body=body,
            key=m1_key,
            to=new_id,
            delivery="steer",
            sender=caller_id,
            env=env,
        )
        m1_id = int(m1_row["id"])
        if ring_to is None:
            attested_row = state_sessions.check_caller(tx, caller_id, env)
            eff_ring_to = state_sessions.waiter_address_for(attested_row)
        else:
            eff_ring_to = ring_to
        ring_row, _c2 = state_messages.send_message(
            tx,
            kind="ring",
            body=f"self-fork {new_id} wake on M-{m1_id}",
            key=f"ring:{eff_ring_to}:{m1_id}",
            to=eff_ring_to,
            delivery="steer",
            sender=caller_id,
            wake=f"covered:{m1_id}",
            env=env,
        )
    out: dict[str, Any] = {
        "session": new_id,
        "message_id": m1_id,
        "ring_id": int(ring_row["id"]),
        "ring_to": eff_ring_to,
        "engine": "opencode",
        "role": fork_role,
    }
    if not no_wait:
        out["delivery"] = await_first_input_delivery(room, m1_id, new_id)
    return out


def _covering_stop_instruction(close_on_done: int) -> str:
    """M1 reminder only; explicit coverage and closure remain owned by sessions.stop."""
    command = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
    if close_on_done:
        return (
            f"End your handled [M-<id>] input with: {command} card --done --covers M-<id> --close "
            "(use --partial or --failed with --close if unfinished). Replace <id> with the delivered input number. "
            "Rerun a refused or timed-out stop; on not known, preserve your Result and end your turn."
        )
    return (
        f"End your handled [M-<id>] input with: {command} card --done --covers M-<id> "
        "(without --close while kept open; use --partial, --failed, or --waiting as appropriate). "
        "Replace <id> with the delivered input number. Rerun a refused or timed-out stop; "
        "on not known, preserve your Result and end your turn."
    )


# @beacon[
#   id=oc-seat@_start_self_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Unified native Manager/Conductor self-fork with explicit row, halt_recovery forwarding and warm close_on_done=0: M1 requires Manager seat report before the explicit covering stop, or the Conductor covering stop, without closing warm forks. Default completion-ring addressing delegates to core sessions.waiter_address_for through ring_to=None on both native routes.,
# ]
def _start_self_fork(
    *,
    fork_role: str,
    title: str | None = None,
    returns: Sequence[str] = (),
    note: str | None = None,
    before: str | None = None,
    override_context: bool = False,
    halt_recovery: bool = False,
    variant: str | None = None,
    model: str | None = None,
    cwd: str | None = None,
    row: str | None = None,
    no_wait: bool = False,
    no_auto_resume: bool = False,
    env: Mapping[str, Any] | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    config_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Unified self-fork across Claude, Neon, and OpenCode (LOCKED R9 + LOCKED R22)."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        try:
            caller_id = identity.session_identity(env)
        except IdentityRefused as err:
            raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None
        caller_row = _require_room_session(target_room, caller_id, live=False)
        if caller_row.get("purge_state") == "purged":
            raise oc_backend.SeatError(
                f"❌ session_deleted: session {caller_id!r} is deleted",
                oc_backend.EXIT_ERROR,
                code="session_deleted",
            )
        expected_roles = ("manager", "manager_sub") if fork_role == "manager_fork" else ("conductor",)
        if caller_row.get("role") not in expected_roles:
            want_txt = " or ".join(repr(r) for r in expected_roles)
            detail = f"{fork_role} requires caller role {want_txt}, got {caller_row.get('role')!r}"
            _record_seat_refusal(
                target_store,
                act="self_fork",
                code="not_a_forking_role",
                engine=caller_row.get("engine"),
                model=caller_row.get("requested_model") or caller_row.get("model"),
                program=caller_row.get("program"),
                session=caller_id,
                caller=caller_id,
                detail=detail,
            )
            raise oc_backend.SeatError(
                f"❌ not_a_forking_role: {detail}",
                oc_backend.EXIT_ERROR,
                code="not_a_forking_role",
            )
        engine = caller_row["engine"]
        eff_catalog = load_provider_catalog() if catalog is None else catalog

        if fork_role == "manager_fork":
            if not title or not title.strip():
                raise oc_backend.SeatError("❌ --title is required for --fork-self", oc_backend.EXIT_ERROR)
            body = (
                f"Manager self-fork: {title.strip()}\n"
                "Your delivered input opens with [M-<id>]. When writing a structured fork report, run "
                "oc.sh seat report first so receipt_ap and human_page_ap commit before the wake fires.\n"
                + _covering_stop_instruction(0)
            )
            m1_key = f"self-fork:{caller_id}:{uuid.uuid4().hex}"
        else:
            open_beside = []
            if caller_row.get("program"):
                b_ans = target_room.running_sessions(parent=caller_id, role="conductor_fork", live=False)
                if b_ans.get("ok"):
                    open_beside = [item["id"] for item in b_ans.get("items") or ()]
            parts = [f"Conductor self-fork for {caller_row.get('program') or '(no program)'}"]
            if returns:
                parts.append("Returns: " + ", ".join(returns))
            if note:
                parts.append(note)
            if open_beside:
                parts.append("Open sibling conductor_forks: " + ", ".join(open_beside))
            body = "\n".join(parts)
            body += "\n" + _covering_stop_instruction(0)
            m1_key = f"self-fork:{caller_id}:{uuid.uuid4().hex}"

        if engine == "opencode":
            out = _run_opencode_self_fork(
                store=target_store,
                room=target_room,
                caller_row=caller_row,
                fork_role=fork_role,
                before=before,
                body=body,
                m1_key=m1_key,
                override_context=override_context,
                no_wait=no_wait,
                env=env,
                config_path=config_path,
                catalog=eff_catalog,
                row=row,
                ring_to=None,
                provider_data_path=provider_data_path,
                openrouter_preflight_reader=openrouter_preflight_reader,
                halt_recovery=halt_recovery,
            )
            out.setdefault("program", caller_row.get("program"))
            return out

        # Claude & Neon: read host-written context_tokens/context_window from Room.session(parent), enforce R9.
        c_toks = caller_row.get("context_tokens")
        c_win = caller_row.get("context_window")
        used: float | None = None
        why_unknown: str | None = None
        if (
            not isinstance(c_toks, bool)
            and isinstance(c_toks, (int, float))
            and not isinstance(c_win, bool)
            and isinstance(c_win, (int, float))
            and c_win > 0
        ):
            used = float(c_toks) / float(c_win)
        else:
            why_unknown = "Room.session(parent) context_tokens/context_window is not recorded"
        check_fork_room(
            used,
            override_context=override_context,
            config_path=config_path,
            who="Manager" if fork_role == "manager_fork" else "Conductor",
            why_unknown=why_unknown,
        )

        # Forward to host B2 whole-conversation native fork (canonical model + inherited/validated effort, zero default).
        eff_model, eff_effort = _resolve_fork_model_and_effort(
            engine,
            base_row=caller_row,
            explicit_model=model,
            explicit_variant=variant,
            label=f"parent {caller_id}",
        )
        out = dispatch_two_tx(
            store=target_store,
            room=target_room,
            engine=engine,
            role=fork_role,
            program=caller_row.get("program"),
            socket=None,
            body=body,
            m1_key=m1_key,
            delivery="steer",
            parent=caller_id,
            model=eff_model,
            requested_model=eff_model,
            variant=eff_effort,
            title=title,
            row=row,
            no_auto_resume=no_auto_resume,
            close_on_done=0,
            no_wait=no_wait,
            env=env,
            attested_job_start=False,
            catalog=eff_catalog,
            host=host,
            fork_base=caller_id,
            override_context=override_context,
            halt_recovery=halt_recovery,
            ring_to=None,
            cwd=cwd,
        )
        out.setdefault("program", caller_row.get("program"))
        return out
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@start_manager_fork,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Manager self-fork (role=manager_fork) across Claude, Neon, and OpenCode: attests caller via I-3, routes primary Manager covered: wake rings to role:primary so hand-overs never strand wakes, enforces LOCKED R9 fork_context_limit + --override-context, threads halt_recovery for F8 X1 admission, forwards caller.pool and OpenRouter preflight on OpenCode with zero dead alloc widening, and surfaces Claude host parent_login_not_kept.,
# ]
def start_manager_fork(
    *,
    title: str,
    before: str | None = None,
    override_context: bool = False,
    halt_recovery: bool = False,
    variant: str | None = None,
    model: str | None = None,
    cwd: str | None = None,
    row: str | None = None,
    no_wait: bool = False,
    no_auto_resume: bool = False,
    environ: Mapping[str, Any] | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    config_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Start a Manager self-fork (role='manager_fork') under R9 and R22."""
    return _start_self_fork(
        fork_role="manager_fork",
        title=title,
        before=before,
        override_context=override_context,
        halt_recovery=halt_recovery,
        variant=variant,
        model=model,
        cwd=cwd,
        row=row,
        no_wait=no_wait,
        no_auto_resume=no_auto_resume,
        env=environ,
        store=store,
        room=room,
        host=host,
        config_path=config_path,
        catalog=catalog,
        provider_data_path=provider_data_path,
        openrouter_preflight_reader=openrouter_preflight_reader,
    )


# @beacon[
#   id=oc-seat@start_conductor_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Conductor self-fork (role=conductor_fork) across Claude, Neon, and OpenCode: attests caller via I-3, enforces LOCKED R9 fork_context_limit + --override-context, defaults row to 'CONDUCTOR.fork' when omitted, forwards caller.pool and OpenRouter preflight on OpenCode with zero dead alloc widening, and surfaces Claude host parent_login_not_kept.,
# ]
def start_conductor_self_fork(
    *,
    returns: Sequence[str] = (),
    note: str | None = None,
    before: str | None = None,
    override_context: bool = False,
    variant: str | None = None,
    cwd: str | None = None,
    row: str | None = None,
    no_wait: bool = False,
    no_auto_resume: bool = False,
    environ: Mapping[str, Any] | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    config_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Start a Conductor self-fork (role='conductor_fork') under R9 and R22."""
    return _start_self_fork(
        fork_role="conductor_fork",
        returns=returns,
        note=note,
        before=before,
        override_context=override_context,
        variant=variant,
        cwd=cwd,
        row=row or "CONDUCTOR.fork",
        no_wait=no_wait,
        no_auto_resume=no_auto_resume,
        env=environ,
        store=store,
        room=room,
        host=host,
        config_path=config_path,
        catalog=catalog,
        provider_data_path=provider_data_path,
        openrouter_preflight_reader=openrouter_preflight_reader,
    )


start_conductor_fork = start_conductor_self_fork


# ------------------------------------------------------------------------------------ CLI command implementations

def _read_manifest_block(handle: str) -> str:
    """Read a seat-base manifest's `## Manifest` block from Workflowy; failed read refuses by name."""
    async def _fetch() -> tuple[str, str]:
        async with _workflowy_http_cls()() as wf:
            return await wf.read_note(handle)

    try:
        _name, note = asyncio.run(_fetch())
    except Exception as exc:  # noqa: BLE001
        raise oc_backend.SeatError(
            f"❌ manifest_unreadable: could not read {handle}: {exc}",
            oc_backend.EXIT_ERROR,
            code="manifest_unreadable",
        ) from None
    m = re.search(r"(?m)^##\s+Manifest\b.*", note or "")
    if not m:
        raise oc_backend.SeatError(
            f"❌ manifest_missing: {handle} contains no `## Manifest` section",
            oc_backend.EXIT_ERROR,
            code="manifest_missing",
        )
    return note[m.start():].strip()


# @beacon[
#   id=oc-seat@cmd_create,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Create a seat base through the existing chooser and admitted two-transaction owner, using prepare_launch_inputs for cast model/effort/agent/cwd/doctrine while preserving manifest M1, row, pool observations, rung progress and warm-base lifetime.,
# ]
def cmd_create(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    manifest_text: str | None = None,
    receipt: dict[str, Any] | None = None,
    config_path: Path | str | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
    recent_messages_fn: Callable[..., Any] | None = None,
) -> int:
    """Start a seat base (`role='base'`) and print its session id."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        eff_catalog = load_provider_catalog() if catalog is None else catalog
        create_row = getattr(a, "row", None) or "PREPASS.base"
        neon_allowed = _check_neon_allowed(
            own=background_seat_policy.Classification(row=create_row, launcher="oc_seat.create"),
        )
        manifest = manifest_text if manifest_text is not None else _read_manifest_block(a.manifest_ap)
        body = f"Seat base ({a.role}) for {a.program}\n\n{manifest}"
        m1_key = f"create:{a.program}:{a.manifest_ap}:{uuid.uuid4().hex[:8]}"

        def _attempt_create(
            choice: oc_seat_posture.SeatChoice,
            merged_pool_read: dict[str, Any] | None,
            record_refusal: bool,
        ) -> dict[str, Any]:
            engine = _route_once(choice.agent, choice.model)
            launch_inputs = prepare_launch_inputs(
                engine,
                mode="cast",
                agent=choice.agent,
                model=choice.model,
                variant=choice.variant,
                cwd=getattr(a, "cwd", None),
                allow_gpt62=bool(getattr(a, "allow_gpt62", False)),
            )
            return dispatch_two_tx(
                store=target_store,
                room=target_room,
                engine=engine,
                role="base",
                program=a.program,
                socket=a.manifest_ap,
                body=body,
                m1_key=m1_key,
                delivery="steer",
                requested_ladder=choice.ladder,
                requested_rung=choice.rung,
                title=f"base ({a.role}) · {a.program}",
                row=create_row,
                no_auto_resume=True,
                close_on_done=0,
                no_wait=True,
                env=env,
                catalog=eff_catalog,
                host=host,
                **launch_inputs,
                pool=choice.pool,
                pool_read=merged_pool_read,
                config_path=config_path,
                provider_data_path=provider_data_path,
                openrouter_preflight_reader=openrouter_preflight_reader,
                record_refusal=record_refusal,
            )

        choice, res = _walk_choose_seat_and_start(
            store=target_store,
            room=target_room,
            role="base",
            program=a.program,
            agent=a.agent,
            model=a.model,
            variant=a.variant,
            neon_allowed=neon_allowed,
            catalog=eff_catalog,
            after_refusal=getattr(a, "after_refusal", None),
            env=env,
            provider_data_path=provider_data_path,
            recent_messages_fn=recent_messages_fn,
            start_fn=_attempt_create,
        )
        if receipt is not None:
            receipt.update({
                "session": res["session"],
                "socket": a.manifest_ap,
                "agent": choice.agent,
                "root": a.program,
                "allocation": "adopted" if res.get("deduped") else "created",
                "ignited": True,
                "message_id": res.get("message_id"),
                "ring_id": res.get("ring_id"),
                "ring_to": res.get("ring_to"),
            })
        print(res["session"])
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_fork_self,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=CLI entry for Conductor fork --self: delegates to start_conductor_self_fork under LOCKED R9 (--override-context) and R22 (--before <messageID> on OpenCode), defaulting row to 'CONDUCTOR.fork' when --row is omitted.,
# ]
def cmd_fork_self(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    config_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
) -> int:
    """Run Conductor self-fork (`fork --self`)."""
    res = start_conductor_self_fork(
        returns=list(getattr(a, "returns", None) or ()),
        note=getattr(a, "note", None),
        before=getattr(a, "before", None),
        override_context=bool(getattr(a, "override_context", False)),
        variant=getattr(a, "variant", None),
        cwd=getattr(a, "cwd", None),
        row=getattr(a, "row", None),
        no_wait=bool(getattr(a, "no_wait", False)),
        no_auto_resume=bool(getattr(a, "no_auto_resume", False)),
        environ=env,
        store=store,
        room=room,
        host=host,
        config_path=config_path,
        catalog=catalog,
    )
    if receipt is not None:
        receipt.update({
            "session": res["session"],
            "socket": None,
            "agent": None,
            "root": res.get("program"),
            "allocation": "adopted" if res.get("deduped") else "created",
            "ignited": True,
            "message_id": res.get("message_id"),
            "ring_id": res.get("ring_id"),
            "ring_to": res.get("ring_to"),
        })
    print(f"{res['session']} M-{res['message_id']}")
    return 0


# @beacon[
#   id=oc-seat@cmd_fork,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Fork an existing base session (--base S) using Room.session(S)['engine'] with zero backend_for call and one source per field, refusing purged bases with session_deleted, or delegate --self to cmd_fork_self; on OpenCode inherits base_row.get('effort') strictly and when explicit --variant differs requires recorded base requested_model pre-effect (model_not_known otherwise) and executes the two-tx oc_switch_model act before M1; sets close_on_done=0 when --keep-open else 1 on --base forks and fills Contract C 18-field receipt (including message_id, ring_id, ring_to) directly.,
# ]
def cmd_fork(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    config_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
) -> int:
    """Fork a base session (`--base S`) or self-fork a Conductor (`--self`)."""
    if getattr(a, "fork_self", False):
        return cmd_fork_self(
            a,
            store=store,
            room=room,
            host=host,
            config_path=config_path,
            catalog=catalog,
            env=env,
            receipt=receipt,
        )

    base_id = getattr(a, "base", None)
    if not base_id:
        raise oc_backend.SeatError("❌ give --base <session-id> or --self", oc_backend.EXIT_ERROR)
    socket = getattr(a, "socket", None)
    if not socket:
        raise oc_backend.SeatError("❌ --socket is required with --base", oc_backend.EXIT_ERROR)

    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        base_row = _require_room_session(target_room, base_id, live=False)
        if base_row.get("purge_state") == "purged":
            raise oc_backend.SeatError(
                f"❌ session_deleted: session {base_id!r} is deleted",
                oc_backend.EXIT_ERROR,
                code="session_deleted",
            )
        engine = base_row["engine"]  # ZERO backend_for call; read strictly from base row
        if oc_backend.same_socket(socket, base_row.get("socket")):
            raise oc_backend.SeatError(
                f"❌ same_socket: fork --socket {socket!r} equals base {base_id!r} socket",
                oc_backend.EXIT_ERROR,
                code="same_socket",
            )
        parent_seat = getattr(a, "parent_seat", None)
        role = "helper" if parent_seat else "worker"
        program = base_row.get("program")
        explicit_model = getattr(a, "model", None)
        eff_catalog = load_provider_catalog() if catalog is None else catalog

        base_effort: str | None = None
        opencode_fork_variant: str | None = None
        if engine == "opencode":
            if explicit_model is not None:
                raise oc_backend.SeatError(
                    "❌ model_not_applicable: an OpenCode fork does not accept --model",
                    oc_backend.EXIT_ERROR,
                    code="model_not_applicable",
                )
            eff_model = None
            eff_effort = None
            base_effort = base_row.get("effort")
            req_model = base_row.get("requested_model")
            req_ladder = base_row.get("requested_ladder")
            explicit_variant = getattr(a, "variant", None)
            if explicit_variant is not None:
                canonical_effs = model_catalog.canonical_efforts()
                if not isinstance(explicit_variant, str) or explicit_variant not in canonical_effs:
                    raise oc_backend.SeatError(
                        f"❌ invalid_argument: variant must be one of {canonical_effs}, got {explicit_variant!r}",
                        oc_backend.EXIT_ERROR,
                        code="invalid_argument",
                    )
                if explicit_variant != base_effort:
                    if not isinstance(req_model, str) or "/" not in req_model:
                        raise oc_backend.SeatError(
                            "❌ model_not_known: cannot apply --variant on OpenCode fork when base requested_model is not recorded",
                            oc_backend.EXIT_ERROR,
                            code="model_not_known",
                        )
                    try:
                        oc_backend.model_parts(req_model)
                    except Exception:  # noqa: BLE001
                        raise oc_backend.SeatError(
                            "❌ model_not_known: cannot apply --variant on OpenCode fork when base requested_model is not recorded",
                            oc_backend.EXIT_ERROR,
                            code="model_not_known",
                        ) from None
                    opencode_fork_variant = explicit_variant
        else:
            eff_model, eff_effort = _resolve_fork_model_and_effort(
                engine,
                base_row=base_row,
                explicit_model=explicit_model,
                explicit_variant=getattr(a, "variant", None),
                label=f"base {base_id!r}",
            )
            req_model = eff_model
            req_ladder = None

        body = f"Fork of {base_id} ({role}) for socket {socket}"
        if program:
            body += f" in program {program}"
        m1_key = getattr(a, "key", None) or f"fork:{base_id}:{socket}"
        res = dispatch_two_tx(
            store=target_store,
            room=target_room,
            engine=engine,
            role=role,
            program=program,
            socket=socket,
            body=body,
            m1_key=m1_key,
            delivery="queue" if getattr(a, "queue", False) else "steer",
            parent=parent_seat,
            model=eff_model,
            requested_model=req_model,
            requested_ladder=req_ladder,
            variant=eff_effort,
            base_effort=base_effort,
            opencode_fork_variant=opencode_fork_variant,
            title=getattr(a, "title", None),
            row=getattr(a, "row", None),
            target=getattr(a, "target", None),
            no_auto_resume=bool(getattr(a, "no_auto_resume", False)),
            close_on_done=0 if getattr(a, "keep_open", False) else 1,
            no_wait=bool(getattr(a, "no_wait", False)),
            env=env,
            catalog=eff_catalog,
            host=host,
            fork_base=base_id,
            cwd=getattr(a, "cwd", None),
            pool=base_row.get("pool") if engine == "opencode" else None,
            config_path=config_path,
        )
        if receipt is not None:
            receipt.update({
                "session": res["session"],
                "socket": socket,
                "agent": None,
                "root": program,
                "allocation": "adopted" if res.get("deduped") else "created",
                "ignited": True,
                "message_id": res.get("message_id"),
                "ring_id": res.get("ring_id"),
                "ring_to": res.get("ring_to"),
            })
        print(f"{res['session']} M-{res['message_id']}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_dispatch,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Dispatch a fresh worker or lead through the existing chooser, F3/X11 and two-transaction owner with the shared prepared cast fields; preserve caller cwd, role-matched doctrine, pool/ladder facts, lead/keep-open lifetime, typed receipts and delivery watch.,
# ]
def cmd_dispatch(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    receipt: dict[str, Any] | None = None,
    config_path: Path | str | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
    recent_messages_fn: Callable[..., Any] | None = None,
) -> int:
    """Dispatch a fresh program worker or lead seat in two transactions."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        eff_catalog = load_provider_catalog() if catalog is None else catalog
        role = "seat" if getattr(a, "lead", False) else "worker"
        neon_allowed = _check_neon_allowed(
            own=background_seat_policy.Classification(
                row=getattr(a, "row", None),
                launcher="oc_seat.dispatch",
            ),
        )
        body = f"Dispatch ({role}) for program {a.program} · socket {a.socket}"
        m1_key = getattr(a, "key", None) or f"dispatch:{a.program}:{a.socket}"

        def _attempt_dispatch(
            choice: oc_seat_posture.SeatChoice,
            merged_pool_read: dict[str, Any] | None,
            record_refusal: bool,
        ) -> dict[str, Any]:
            engine = _route_once(choice.agent, choice.model)
            launch_inputs = prepare_launch_inputs(
                engine,
                mode="cast",
                agent=choice.agent,
                model=choice.model,
                variant=choice.variant,
                cwd=getattr(a, "cwd", None),
                allow_gpt62=bool(getattr(a, "allow_gpt62", False)),
            )
            return dispatch_two_tx(
                store=target_store,
                room=target_room,
                engine=engine,
                role=role,
                program=a.program,
                socket=a.socket,
                body=body,
                m1_key=m1_key,
                delivery="queue" if getattr(a, "queue", False) else "steer",
                requested_ladder=choice.ladder,
                requested_rung=choice.rung,
                title=getattr(a, "title", None),
                row=getattr(a, "row", None),
                target=getattr(a, "target", None),
                no_auto_resume=bool(getattr(a, "no_auto_resume", False)),
                close_on_done=0 if (getattr(a, "lead", False) or getattr(a, "keep_open", False)) else 1,
                no_wait=bool(getattr(a, "no_wait", False)),
                env=env,
                attested_job_start=attested_job_start,
                catalog=eff_catalog,
                host=host,
                **launch_inputs,
                pool=choice.pool,
                pool_read=merged_pool_read,
                config_path=config_path,
                provider_data_path=provider_data_path,
                openrouter_preflight_reader=openrouter_preflight_reader,
                record_refusal=record_refusal,
            )

        choice, res = _walk_choose_seat_and_start(
            store=target_store,
            room=target_room,
            role=role,
            program=a.program,
            agent=a.agent,
            model=getattr(a, "model", None),
            variant=getattr(a, "variant", None),
            neon_allowed=neon_allowed,
            ladder=getattr(a, "ladder", None),
            catalog=eff_catalog,
            after_refusal=getattr(a, "after_refusal", None),
            env=env,
            attested_job_start=attested_job_start,
            provider_data_path=provider_data_path,
            recent_messages_fn=recent_messages_fn,
            start_fn=_attempt_dispatch,
        )
        if receipt is not None:
            receipt.update({
                "session": res["session"],
                "socket": a.socket,
                "agent": choice.agent,
                "root": a.program,
                "allocation": "adopted" if res.get("deduped") else "created",
                "ignited": True,
                "message_id": res.get("message_id"),
                "ring_id": res.get("ring_id"),
                "ring_to": res.get("ring_to"),
            })
        print(f"{res['session']} M-{res['message_id']}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_quick,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Start quick workers/helpers, standing holders and Manager --fork-self (threading --halt-recovery into start_manager_fork for F8 X1 admission) through the existing chooser and shared prepared quick fields; preserve parent/row/pool facts, native fork paths, canonical standing role/seat and typed receipts, with M1 covering-stop guidance matching close_on_done.,
# ]
def cmd_quick(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    config_path: Path | None = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    attested_job_start: bool = False,
    receipt: dict[str, Any] | None = None,
    provider_data_path: Path | str | None = None,
    openrouter_preflight_reader: Callable[..., dict[str, Any]] | None = None,
    recent_messages_fn: Callable[..., Any] | None = None,
) -> int:
    """Start a quick worker/helper, standing role, or Manager self-fork."""
    if getattr(a, "fork_self", False):
        if getattr(a, "standing_role", None):
            raise oc_backend.SeatError("❌ --standing-role cannot be combined with --fork-self", oc_backend.EXIT_ERROR)
        res = start_manager_fork(
            title=getattr(a, "title", None) or "",
            before=getattr(a, "before", None),
            override_context=bool(getattr(a, "override_context", False)),
            halt_recovery=bool(getattr(a, "halt_recovery", False)),
            variant=getattr(a, "variant", None),
            model=getattr(a, "model", None),
            cwd=getattr(a, "cwd", None),
            row=getattr(a, "row", None),
            no_wait=bool(getattr(a, "no_wait", False)),
            no_auto_resume=bool(getattr(a, "no_auto_resume", False)),
            environ=env,
            store=store,
            room=room,
            host=host,
            config_path=config_path,
            catalog=catalog,
            provider_data_path=provider_data_path,
            openrouter_preflight_reader=openrouter_preflight_reader,
        )
        if receipt is not None:
            receipt.update({
                "session": res["session"],
                "socket": None,
                "agent": None,
                "root": res.get("program"),
                "allocation": "adopted" if res.get("deduped") else "created",
                "ignited": True,
                "message_id": res.get("message_id"),
                "ring_id": res.get("ring_id"),
                "ring_to": res.get("ring_to"),
            })
        print(f"{res['session']} M-{res['message_id']}")
        return 0

    if not getattr(a, "socket", None):
        raise oc_backend.SeatError("❌ --socket is required unless --fork-self is set", oc_backend.EXIT_ERROR)

    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        eff_catalog = load_provider_catalog() if catalog is None else catalog
        parent_seat = getattr(a, "parent_seat", None)
        is_helper = bool(getattr(a, "helper", False)) or bool(parent_seat)
        standing_role = getattr(a, "standing_role", None)
        norm_standing = _normalize_standing_role_cli(standing_role)
        chooser_role = (
            norm_standing[len("role:") :]
            if norm_standing is not None
            else ("helper" if is_helper else "worker")
        )
        role = "standing" if norm_standing is not None else ("helper" if is_helper else "worker")
        eff_close_on_done = 0 if (norm_standing is not None or getattr(a, "keep_open", False)) else 1

        program = getattr(a, "program", None)
        parent_row = _require_room_session(target_room, parent_seat, live=False) if parent_seat else None
        if program is None and parent_row is not None:
            program = parent_row.get("program")

        freestanding_exclusions = ["rule:no_chinese"] if (program is None and getattr(a, "no_chinese", False)) else None

        # Explicit OpenCode --fork-from + --before route
        fork_from = getattr(a, "fork_from", None)
        if fork_from:
            before = getattr(a, "before", None)
            if not before:
                raise oc_backend.SeatError(
                    "❌ before_message_required: --fork-from requires --before <messageID>",
                    oc_backend.EXIT_ERROR,
                    code="before_message_required",
                )
            src_row = _require_room_session(target_room, fork_from, live=False)
            engine = src_row["engine"]
            if engine != "opencode":
                raise oc_backend.SeatError(
                    f"❌ --fork-from/--before applies to OpenCode sessions only (got engine={engine!r})",
                    oc_backend.EXIT_ERROR,
                )
            body = f"Quick fork from {fork_from} for socket {a.socket}\n{_covering_stop_instruction(eff_close_on_done)}"
            m1_key = getattr(a, "key", None) or f"quick-fork:{fork_from}:{a.socket}"
            res = dispatch_two_tx(
                store=target_store,
                room=target_room,
                engine="opencode",
                role=role,
                program=program,
                socket=a.socket,
                body=body,
                m1_key=m1_key,
                delivery="queue" if getattr(a, "queue", False) else "steer",
                parent=parent_seat,
                model=None,
                requested_model=src_row.get("requested_model"),
                requested_ladder=src_row.get("requested_ladder"),
                base_effort=src_row.get("effort"),
                title=getattr(a, "title", None),
                row=getattr(a, "row", None),
                target=getattr(a, "target", None),
                excluded_families=freestanding_exclusions,
                no_auto_resume=bool(getattr(a, "no_auto_resume", False)),
                close_on_done=eff_close_on_done,
                no_wait=bool(getattr(a, "no_wait", False)),
                env=env,
                attested_job_start=attested_job_start,
                catalog=eff_catalog,
                host=host,
                fork_base=fork_from,
                before=before,
                pool=src_row.get("pool"),
                config_path=config_path,
                provider_data_path=provider_data_path,
                openrouter_preflight_reader=openrouter_preflight_reader,
            )
            if receipt is not None:
                receipt.update({
                    "session": res["session"],
                    "socket": a.socket,
                    "agent": None,
                    "root": program,
                    "allocation": "adopted" if res.get("deduped") else "created",
                    "ignited": True,
                    "message_id": res.get("message_id"),
                    "ring_id": res.get("ring_id"),
                    "ring_to": res.get("ring_to"),
                })
            print(f"{res['session']} M-{res['message_id']}")
            return 0

        neon_allowed = _check_neon_allowed(
            own=background_seat_policy.Classification(
                standing_role=norm_standing,
                row=getattr(a, "row", None),
                launcher="oc_seat.quick",
            ),
            parent_seat=parent_row.get("seat") if parent_row else None,
            parent_row=parent_row.get("row") if parent_row else None,
        )
        maps_note = ""
        if getattr(a, "map", None) and not getattr(a, "no_map", False):
            maps_note = " · maps: " + ", ".join(a.map)
        body = f"Quick {role} for socket {a.socket}{maps_note}"
        if program:
            body += f" · program {program}"
        body += "\n" + _covering_stop_instruction(eff_close_on_done)
        m1_key = getattr(a, "key", None) or f"quick:{program or 'freestanding'}:{a.socket}"

        def _attempt_quick(
            choice: oc_seat_posture.SeatChoice,
            merged_pool_read: dict[str, Any] | None,
            record_refusal: bool,
        ) -> dict[str, Any]:
            engine = _route_once(choice.agent, choice.model)
            launch_inputs = prepare_launch_inputs(
                engine,
                mode="quick",
                agent=choice.agent,
                model=choice.model,
                variant=choice.variant,
                cwd=getattr(a, "cwd", None),
                allow_gpt62=bool(getattr(a, "allow_gpt62", False)),
            )
            return dispatch_two_tx(
                store=target_store,
                room=target_room,
                engine=engine,
                role=role,
                program=program,
                socket=a.socket,
                body=body,
                m1_key=m1_key,
                delivery="queue" if getattr(a, "queue", False) else "steer",
                parent=parent_seat,
                requested_ladder=choice.ladder,
                requested_rung=choice.rung,
                title=getattr(a, "title", None),
                row=getattr(a, "row", None),
                target=getattr(a, "target", None),
                standing_role=norm_standing,
                excluded_families=freestanding_exclusions,
                no_auto_resume=bool(getattr(a, "no_auto_resume", False)),
                close_on_done=eff_close_on_done,
                no_wait=bool(getattr(a, "no_wait", False)),
                env=env,
                attested_job_start=attested_job_start,
                catalog=eff_catalog,
                host=host,
                **launch_inputs,
                pool=choice.pool,
                pool_read=merged_pool_read,
                config_path=config_path,
                provider_data_path=provider_data_path,
                openrouter_preflight_reader=openrouter_preflight_reader,
                record_refusal=record_refusal,
            )

        choice, res = _walk_choose_seat_and_start(
            store=target_store,
            room=target_room,
            role=chooser_role,
            program=program,
            agent=getattr(a, "agent", None),
            model=getattr(a, "model", None),
            variant=getattr(a, "variant", None),
            neon_allowed=neon_allowed,
            prefer_quick=True,
            ladder=getattr(a, "ladder", None),
            exclusions=freestanding_exclusions,
            catalog=eff_catalog,
            after_refusal=getattr(a, "after_refusal", None),
            env=env,
            attested_job_start=attested_job_start,
            provider_data_path=provider_data_path,
            recent_messages_fn=recent_messages_fn,
            start_fn=_attempt_quick,
        )
        if receipt is not None:
            receipt.update({
                "session": res["session"],
                "socket": a.socket,
                "agent": choice.agent,
                "root": program,
                "allocation": "adopted" if res.get("deduped") else "created",
                "ignited": True,
                "message_id": res.get("message_id"),
                "ring_id": res.get("ring_id"),
                "ring_to": res.get("ring_to"),
            })
        print(f"{res['session']} M-{res['message_id']}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@_stopped_stop_guard,
#   slice_labels=opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=Retry an alive stopped native generation once before resume with its own native_act receipt (oc_seat.resume_stop_guard origin and verified resume requester, never joining an arbitrary latest receipt). Preserve immediate drain enforcement and refusal semantics.,
# ]
def _stopped_stop_guard(
    sid: str,
    sess: Mapping[str, Any],
    conn: Any,
    *,
    store: Store | None = None,
    requester: Mapping[str, Any] | None = None,
) -> None:
    """Preserve the native drain invariant: retry an alive stopped generation once before resume."""
    engine = sess["engine"]
    process = sess.get("process")
    if process == "gone":
        return
    if process != "alive":
        raise StateRefused(
            "process_not_known",
            f"stopped session {sid!r} process is {process!r}; nothing retried or resumed",
        )
    try:
        _stop_session_engine(
            engine,
            sid,
            sess.get("generation"),
            host=conn,
            store=store,
            entry_point="oc_seat.resume_stop_guard",
            requester=requester,
        )
    except RuntimeError as exc:
        raise StateRefused(
            "session_stopped",
            f"session {sid!r} is still stopping ({exc}); its generation cannot yet resume",
        ) from None


def _resume_opencode(
    sid: str,
    sess: Mapping[str, Any],
    *,
    store: Store,
    room: Room,
    host: Any,
    caller: str | None,
) -> dict[str, Any]:
    """Admit a stopped or reconciled-running act-stopped OpenCode session through Core mark_running and its bound X1 resume gate."""
    program = sess.get("program")
    if program is not None:
        prog = _require_room_program(room, program)
        if prog.get("lifecycle") != "open":
            raise StateRefused("program_not_open", f"program {program} lifecycle is {prog.get('lifecycle')!r}")
    with store.write(resume_write_modules()) as tx:
        res = state_sessions.mark_running(tx, session=sid, caller=caller, actor="engine")
    return {
        "session": sid,
        "engine": "opencode",
        "program": program,
        "generation": None,
        "changed": res["changed"],
        "live_state": "running",
        "reply": {},
    }


# @beacon[
#   id=oc-seat@resume_session,
#   slice_labels=opc-basic,opc-claude-seats,opc-seat-lifecycle,
#   kind=ast,
#   comment=Preserve the three-caller resume authority, Dan door, model admission and native drain proof. Refuse purged deletion and login failover of a stopped row; Claude/Neon resume through next_generation, and explicit OpenCode resume admits both live_state == 'stopped' and reconciled-running ended_by_act == True rows into _resume_opencode -> mark_running(reconcile=False) clearing stop_act_generation = NULL, while ordinary running OpenCode rows still refuse not_offered.,
# ]
def resume_session(
    sid: str,
    *,
    model: str | None = None,
    variant: str | None = None,
    expect_generation: int | None = None,
    live_replacement: bool = False,
    follow_up: bool = False,
    expect_login: str | None = None,
    attested_actor: bool = False,
    door: str | None = None,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resume through the host; login-watch authority excludes every registered Manager conversation role."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    eff_engine: str | None = None
    eff_program: str | None = None
    eff_pool: str | None = None
    eff_login: str | None = None
    eff_model: str | None = model
    caller_actor: str | None = None
    try:
        sess = _require_room_session(target_room, sid, live=False)
        engine = sess["engine"]
        eff_engine = engine
        eff_pool = sess.get("pool")
        eff_login = sess.get("login")
        eff_model = model if model is not None else sess.get("model")
        stopped = sess.get("live_state") == "stopped"
        if engine not in ("claude", "antigravity", "opencode"):
            raise oc_backend.SeatError(
                f"❌ invalid_engine: unsupported engine {engine!r}",
                oc_backend.EXIT_ERROR,
                code="invalid_engine",
            )
        program = sess.get("program")
        eff_program = program

        # 3-caller authority (SE-D2D3-10 / SE-D2D3-16).
        if attested_actor:
            try:
                unit_kind, bare_unit = identity.attested_unit(environ=env)
                actors = identity.load_non_session_actors()
            except IdentityRefused as err:
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code=err.code,
                    engine=engine,
                    model=eff_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    detail=err.message,
                )
                raise oc_backend.SeatError(
                    f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code
                ) from None
            caller_actor = f"{unit_kind}:{bare_unit}"
            actor_row = actors.get(f"{bare_unit}.service")
            if unit_kind == "app" and bare_unit == "oc-manager-app":
                try:
                    _attest_app_dan_door(env, required_act="resume", door=door)
                except oc_backend.SeatError as err:
                    _record_seat_refusal(
                        target_store,
                        act="resume",
                        code=err.code,
                        engine=engine,
                        model=eff_model,
                        pool=eff_pool,
                        login=eff_login,
                        program=program,
                        session=sid,
                        caller=caller_actor,
                        detail=str(err),
                    )
                    raise
            elif unit_kind == "job" and bare_unit == "oc-login-watch":
                if actor_row is None or "login_resume" not in actor_row["acts"]:
                    detail = "job:oc-login-watch does not list 'login_resume'"
                    _record_seat_refusal(
                        target_store,
                        act="resume",
                        code="act_not_listed",
                        engine=engine,
                        model=eff_model,
                        pool=eff_pool,
                        login=eff_login,
                        program=program,
                        session=sid,
                        caller=caller_actor,
                        detail=detail,
                    )
                    raise oc_backend.SeatError(
                        f"❌ act_not_listed: {detail}",
                        oc_backend.EXIT_ERROR,
                        code="act_not_listed",
                    )
                if engine != "claude" or sess.get("role") in seat_roles.manager_conversation_roles():
                    detail = (
                        f"job:oc-login-watch may resume Claude non-Manager sessions only "
                        f"(got {engine}/{sess.get('role')!r})"
                    )
                    _record_seat_refusal(
                        target_store,
                        act="resume",
                        code="no_authority",
                        engine=engine,
                        model=eff_model,
                        pool=eff_pool,
                        login=eff_login,
                        program=program,
                        session=sid,
                        caller=caller_actor,
                        detail=detail,
                    )
                    raise oc_backend.SeatError(
                        f"❌ no_authority: {detail}",
                        oc_backend.EXIT_ERROR,
                        code="no_authority",
                    )
                if stopped:
                    # Login failover moves running work only; mail selects the next login on wake.
                    detail = f"job:oc-login-watch never resumes stopped session {sid!r}"
                    _record_seat_refusal(
                        target_store,
                        act="resume",
                        code="session_stopped",
                        engine=engine,
                        model=eff_model,
                        pool=eff_pool,
                        login=eff_login,
                        program=program,
                        session=sid,
                        caller=caller_actor,
                        detail=detail,
                    )
                    raise oc_backend.SeatError(
                        f"❌ session_stopped: {detail}",
                        oc_backend.EXIT_ERROR,
                        code="session_stopped",
                    )
            else:
                detail = f"attested actor {unit_kind}:{bare_unit} may not resume sessions"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="no_authority",
                    engine=engine,
                    model=eff_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ no_authority: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="no_authority",
                )
        else:
            try:
                caller_id = identity.session_identity(env)
            except IdentityRefused as err:
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code=err.code,
                    engine=engine,
                    model=eff_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    detail=err.message,
                )
                raise oc_backend.SeatError(
                    f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code
                ) from None
            caller_actor = caller_id
            with target_store.write("state") as tx:
                state_sessions.check_caller(tx, caller_id, env)
                holds_primary = state_sessions.holds(tx, caller_id, "role:primary")
                holds_program = bool(program) and state_sessions.holds(tx, caller_id, f"program:{program}")
                has_authority = holds_primary or holds_program
            if not has_authority:
                detail = f"caller {caller_id!r} holds neither role:primary nor program:{program}"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="no_authority",
                    engine=engine,
                    model=eff_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ no_authority: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="no_authority",
                )

        if sess.get("purge_state") == "purged":
            raise StateRefused("session_deleted", f"session {sid!r} is deleted")
        # Only after authority: OpenCode resumes its roster state, not a native generation.
        if engine == "opencode":
            if not stopped and not sess.get("ended_by_act"):
                detail = f"session {sid!r} runs on opencode which has no generation resume"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="not_offered",
                    engine=engine,
                    model=eff_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ not_offered: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="not_offered",
                )
            return _resume_opencode(sid, sess, store=target_store, room=target_room, host=host, caller=caller_actor)

        # Normalize model & optional explicit effort without forcing --variant.
        explicit_model_arg = model
        explicit_effort: str | None = None
        if explicit_model_arg is not None:
            raw_m, has_hash, inline_eff = str(explicit_model_arg).strip().partition("#")
            canonical_in = oc_backend.canonical_model_id(engine, raw_m)
            if variant is not None or has_hash:
                spec = f"{canonical_in}#{inline_eff}" if has_hash else canonical_in
                if engine == "claude":
                    validated = oc_backend.claude_launch_choice(model=spec, variant=variant)
                else:
                    validated = oc_backend.agy_launch_choice(spec, variant)
                canonical_model = validated["canonical_model"]
                explicit_effort = validated["effort"]
            else:
                canonical_model = canonical_in
        else:
            recorded_model = sess.get("model")
            if not recorded_model:
                detail = f"session {sid!r} has null model and --model was not supplied"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="model_not_known",
                    engine=engine,
                    model=None,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ model_not_known: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="model_not_known",
                )
            canonical_model = oc_backend.canonical_model_id(engine, recorded_model)
            if variant is not None:
                if engine == "claude":
                    validated = oc_backend.claude_launch_choice(model=canonical_model, variant=variant)
                else:
                    validated = oc_backend.agy_launch_choice(canonical_model, variant)
                canonical_model = validated["canonical_model"]
                explicit_effort = validated["effort"]
        eff_model = canonical_model

        # D-2 requested_model-only admission (programless checks exact allocator_providers.model_entry).
        if program is not None:
            prog = _require_room_program(target_room, program)
            if prog.get("lifecycle") != "open":
                detail = f"program {program} lifecycle is {prog.get('lifecycle')!r}"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="program_not_open",
                    engine=engine,
                    model=canonical_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ program_not_open: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="program_not_open",
                )
            prog_ex = prog.get("excluded_families")
            if prog_ex is None:
                detail = f"excluded_families for program {program} is not recorded"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="not_recorded",
                    engine=engine,
                    model=canonical_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ not_recorded: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="not_recorded",
                )
            if prog_ex:
                eff_catalog = load_provider_catalog() if catalog is None else catalog
                admit = state_sessions.x11_admit_request(prog_ex, requested_model=canonical_model, catalog=eff_catalog)
                if not admit["proved"]:
                    _record_seat_refusal(
                        target_store,
                        act="resume",
                        code=admit["code"],
                        engine=engine,
                        model=canonical_model,
                        pool=eff_pool,
                        login=eff_login,
                        program=program,
                        session=sid,
                        caller=caller_actor,
                        detail=admit["reason"],
                    )
                    raise oc_backend.SeatError(
                        f"❌ {admit['code']}: {admit['reason']}",
                        oc_backend.EXIT_ERROR,
                        code=admit["code"],
                    )
        else:
            if catalog is None:
                entry = allocator_providers.model_entry(canonical_model)
            else:
                models_map = catalog.get("models") if isinstance(catalog, Mapping) else None
                entry = models_map.get(canonical_model) if isinstance(models_map, Mapping) else None
            if not isinstance(entry, Mapping) or not isinstance(entry.get("family"), str) or not entry["family"].strip():
                detail = f"model {canonical_model!r} is not declared in catalog models"
                _record_seat_refusal(
                    target_store,
                    act="resume",
                    code="not_proved",
                    engine=engine,
                    model=canonical_model,
                    pool=eff_pool,
                    login=eff_login,
                    program=program,
                    session=sid,
                    caller=caller_actor,
                    detail=detail,
                )
                raise oc_backend.SeatError(
                    f"❌ not_proved: {detail}",
                    oc_backend.EXIT_ERROR,
                    code="not_proved",
                )

        exp_gen = sess.get("generation") if expect_generation is None else expect_generation
        conn = host if host is not None else oc_backend.connect(require_seats=(engine == "claude"), wait=True)
        if stopped:
            _stopped_stop_guard(
                sid,
                sess,
                conn,
                store=target_store,
                requester={"kind": "verified_actor", "actor": caller_actor} if caller_actor else None,
            )
        if engine == "claude":
            rpc_params: dict[str, Any] = {
                "execution_id": sid,
                "expect_generation": exp_gen,
            }
            if explicit_model_arg is not None:
                rpc_params["model"] = canonical_model
            if explicit_effort is not None:
                rpc_params["effort"] = explicit_effort
            if live_replacement:
                rpc_params["live_replacement"] = True
            if follow_up:
                rpc_params["follow_up"] = True
            if expect_login is not None:
                rpc_params["expect_login"] = expect_login
            reply = conn.call("resume", **rpc_params)
        else:
            rpc_params = {
                "operation": "resume",
                "execution_id": sid,
                "expect_generation": exp_gen,
            }
            if explicit_model_arg is not None:
                rpc_params["model"] = canonical_model
            if explicit_effort is not None:
                rpc_params["effort"] = explicit_effort
            if live_replacement:
                rpc_params["live_replacement"] = True
            reply = conn.call("antigravity", **rpc_params)

        return {
            "session": sid,
            "engine": engine,
            "program": program,
            "generation": (reply or {}).get("generation"),
            "reply": dict(reply) if isinstance(reply, Mapping) else {},
        }
    except StateRefused as exc:
        _record_seat_refusal(
            target_store,
            act="resume",
            code=exc.code,
            engine=eff_engine,
            model=eff_model,
            pool=eff_pool,
            login=eff_login,
            program=eff_program,
            session=sid,
            caller=caller_actor,
            detail=exc.message,
        )
        raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_resume,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI entry for resume_session: exposes --replace-live forwarding live_replacement=True to resume_session; Claude/Neon start the admitted next generation while stopped OpenCode sessions mark running without a generation; no --socket or input send, and Contract C receipt fields come directly from the result.,
# ]
def cmd_resume(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    catalog: Mapping[str, Any] | None = None,
    env: Mapping[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
) -> int:
    """Resume Claude/Neon or mark stopped OpenCode session S running with NO input."""
    res = resume_session(
        a.sid,
        model=getattr(a, "model", None),
        variant=getattr(a, "variant", None),
        live_replacement=bool(getattr(a, "replace_live", False)),
        follow_up=bool(getattr(a, "follow_up", False)),
        store=store,
        room=room,
        host=host,
        catalog=catalog,
        env=env,
    )
    if receipt is not None:
        receipt.update({
            "session": a.sid,
            "socket": None,
            "agent": None,
            "root": res.get("program"),
        })
    if res.get("engine") == "opencode":
        print(f"{a.sid} running")
    else:
        print(f"{a.sid} generation={res['generation']}")
    return 0


# @beacon[
#   id=oc-seat@escalate_unsettled,
#   slice_labels=opc-seat-lifecycle,opc-session-lifecycle,
#   kind=ast,
#   comment=Send one keyed lifecycle-unsettled item through the acting caller's existing Mail attestation: notice for attested non-session actors, answerable ask for I-3 session callers. Appends a validated canonical fault_code suffix when distinct from reason (and reason without stop_) so distinct stop failures never collide while identical ongoing failures still deduplicate. Record the exact subject, witness, failure and available handler actions (naming oc.sh seat close first, then oc.sh lifecycle handle --settle or --keep) without waiting, retrying or creating a second sending path.,
# ]
def escalate_unsettled(
    sid: str,
    reason: str,
    *,
    store: Store,
    row: Mapping[str, Any],
    detail: Any = None,
    fault_code: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    door: str | None = None,
) -> str:
    """Use existing sender authority for a durable Desk notice from an actor or an ask from a session."""
    from engine.msg.store import Mail

    key = f"lifecycle-unsettled:{sid}:{row.get('generation')}:{reason}"
    if isinstance(fault_code, str):
        token = fault_code.strip()
        if (
            token
            and re.fullmatch(r"[A-Za-z0-9._-]+", token)
            and token not in (reason, reason.removeprefix("stop_"))
        ):
            key = f"{key}:{token}"
    facts = {name: row.get(name) for name in (
        "engine", "role", "program", "seat", "pid", "pid_start", "boot_id", "run_scope",
    )}
    Mail(store).send(
        kind="notice" if attested_actor else "ask", to="role:desk", key=key,
        body=(
            f"Session {sid}, generation {row.get('generation')}: {reason}.\n"
            f"Recorded facts: {json.dumps(facts, sort_keys=True)}\n"
            f"Exact failure: {detail!r}\n"
            "Available actions: inspect physically; stop any live stray first "
            "(oc.sh seat close <S>), then settle if stopped and gone "
            "(oc.sh lifecycle handle <S> --settle --reason-file F) or keep if unsafe to close "
            "(oc.sh lifecycle handle <S> --keep --reason-file F); or resume by hand, purge, or replace the holder."
        ),
        attested_actor=attested_actor, act="desk_escalate" if attested_actor else None,
        env=env, door=door,
    )
    return key


# @beacon[
#   id=oc-seat@stop_session,
#   slice_labels=opc-seat-lifecycle,opc-session-lifecycle,opc-pane,
#   kind=ast,
#   comment=The one admitted stop door preserves authority, App Dan door and independent administrative intent, returning the Core receipt ID and original target. Immediate effects settle passing Mail; exact self-close registers deferred native completion or OpenCode no abort without blocking its own final turn. Preserve real unsettled Desk results and covering meanings.,
# ]
def stop_session(
    sid: str,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    door: str | None = None,
    by: str | None = None,
    explicit_close: bool = False,
    entry_point: str = "oc_seat.stop_session",
) -> dict[str, Any]:
    """Commit one admitted receipt; register self-close without waiting for its native end."""
    from engine.app.pairings import is_dan_door

    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        if attested_actor:
            try:
                unit_kind, bare_unit = identity.attested_unit(environ=env)
            except IdentityRefused as err:
                raise oc_backend.SeatError(f"❌ {err.code}: {err.message}", oc_backend.EXIT_ERROR, code=err.code) from None
            if unit_kind == "app" and not is_dan_door(door):
                raise oc_backend.SeatError(
                    f"❌ dan_door_required: app:{bare_unit} close requires Dan door 1 or 2, got {door!r}",
                    oc_backend.EXIT_ERROR,
                    code="dan_door_required",
                )
        try:
            with target_store.write(park_write_modules()) as tx:
                stopped = state_sessions.mark_stopped(
                    tx, session=sid, cause="act", by=by, env=env,
                    attested_actor=attested_actor, door=door,
                    explicit_close=explicit_close,
                    entry_point=entry_point,
                )
                stopped_ans = target_room.session(sid, tx=tx, live=False)
                if (
                    not isinstance(stopped_ans, dict)
                    or stopped_ans.get("ok") is not True
                    or not isinstance(stopped_ans.get("data"), dict)
                ):
                    err = (
                        stopped_ans.get("error")
                        if isinstance(stopped_ans, dict) and isinstance(stopped_ans.get("error"), dict)
                        else {}
                    )
                    code = (
                        (stopped_ans.get("code") if isinstance(stopped_ans, dict) else None)
                        or err.get("code")
                        or (
                            "room_unreadable"
                            if isinstance(stopped_ans, dict) and stopped_ans.get("ok") is True
                            else "no_session_row"
                        )
                    )
                    if code == "not_found":
                        code = "no_session_row"
                    msg = (
                        (stopped_ans.get("message") if isinstance(stopped_ans, dict) else None)
                        or err.get("message")
                        or (
                            f"Room.session({sid!r}) returned malformed data"
                            if isinstance(stopped_ans, dict) and stopped_ans.get("ok") is True
                            else f"session {sid!r} has no row"
                        )
                    )
                    raise oc_backend.SeatError(f"❌ {code}: {msg}", oc_backend.EXIT_ERROR, code=code)
                sess = dict(stopped_ans["data"])
        except StateRefused as exc:
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None
        engine = sess["engine"]
        stop_receipt = stopped.get("stop_receipt")
        if stop_receipt is None:
            stop_receipt = state_sessions._record_native_stop(
                target_store, session=sid, engine=engine, generation=sess.get("generation"),
                entry_point=entry_point,
                target_witness={key: sess[key] for key in ("pid", "pid_start", "boot_id", "run_scope", "spool")}
                if engine != "opencode" else None,
            )
        if stop_receipt["finish_mode"] == "immediate":
            state_sessions.wait_for_no_passing(target_store, session=sid)
        generation = stop_receipt["generation"]
        status = (
            "already_stopped" if not stopped["changed"] and (
                engine == "opencode" or sess.get("process") == "gone" or sess.get("purge_state") == "purged"
            ) else "stopped"
        )
        desk_item = None
        try:
            stop_result = _stop_session_engine(
                engine, sid, generation, host=host, store=target_store,
                stop_receipt=stop_receipt, entry_point=entry_point,
            )
        except EngineStopFailed as exc:
            if exc.status not in ("close_stuck", "scope_stop_failed", "not_known"):
                raise
            stop_result = exc.receipt
            desk_item = escalate_unsettled(
                sid, f"stop_{exc.status}", store=target_store, row=sess,
                detail={"status": exc.status, "code": exc.code, "pids": exc.pids, "detail": exc.detail},
                fault_code=exc.code,
                env=env, attested_actor=attested_actor, door=door,
            )
        return {
            "session": sid,
            "engine": engine,
            "generation": generation,
            "changed": stopped["changed"],
            "explicit_closed": sess["explicit_closed"],
            "explicit_close_recorded": stopped["explicit_close_recorded"],
            "status": status,
            "stop_result": stop_result,
            "stop_id": stop_receipt["stop_id"],
            "finish_mode": stop_receipt["finish_mode"],
            **({"desk_item": desk_item} if desk_item is not None else {}),
        }
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_close,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=CLI close declares explicit administrative intent and its code origin at the shared stop door. Exact self-close can return a bound deferred receipt without terminating its final tool; idempotent, unsettled Desk and authority outcomes retain their meanings and coverage stays independent.,
# ]
def cmd_close(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    door: str | None = None,
) -> int:
    """Explicitly close session S through the one stop door without authoring coverage."""
    try:
        res = stop_session(
            a.sid,
            store=store,
            room=room,
            host=host,
            env=env,
            attested_actor=attested_actor,
            door=door,
            explicit_close=True,
            entry_point="oc_seat.cmd_close",
        )
    except RuntimeError as exc:
        print(f"❌ engine_stop_failed: {exc}", file=sys.stderr)
        return oc_backend.EXIT_ERROR
    stop_res = res.get("stop_result") if isinstance(res.get("stop_result"), Mapping) else {}
    stop_status = stop_res.get("status")
    desk_item = res.get("desk_item")
    if desk_item is not None or stop_status in ("close_stuck", "scope_stop_failed", "not_known"):
        desk_suffix = f" · desk {desk_item}" if desk_item is not None else ""
        print(
            f"{res['status']} {a.sid} ({res['engine']}) · unsettled {stop_status} "
            f"(code={stop_res.get('code')}, pids={stop_res.get('pids')}, detail={stop_res.get('detail')})"
            f"{desk_suffix}"
        )
    else:
        print(f"{res['status']} {a.sid} ({res['engine']})")
    return 0


# @beacon[
#   id=oc-seat@cmd_cancel,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Interrupt an active session turn on the engine recorded in Room.session(S)['engine'] (oc_client.oc_interrupt, or the Claude host's interrupt control with execution_id and the recorded generation; Neon has no interrupt operation and refuses not_offered); prints --note and records nothing.,
# ]
def cmd_cancel(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
) -> int:
    """Interrupt session S on its recorded engine; prints --note and writes no state."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        sess = _require_room_session(target_room, a.sid, live=False)
        engine = sess["engine"]
        if engine == "opencode":
            oc_client.oc_interrupt(a.sid)
        elif engine == "claude":
            conn = host if host is not None else oc_backend.connect(require_seats=False, wait=True)
            conn.call("interrupt", execution_id=a.sid, generation=sess["generation"])
        else:  # the Neon host has no interrupt operation
            raise oc_backend.SeatError(
                f"❌ not_offered: interrupt not offered for engine {engine!r}",
                oc_backend.EXIT_ERROR,
                code="not_offered",
            )
        print(f"cancelled {a.sid} ({engine}): {a.note}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_state,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read the exact Room.session primary key and project engine, role, program, live_state, process, turn and shows without prefix guessing.,
# ]
def cmd_state(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    live: bool = True,
) -> int:
    """Project exact PK Room.session(S) state."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        sess = _require_room_session(target_room, a.sid, live=live)
        view = {
            "id": sess["id"],
            "engine": sess["engine"],
            "role": sess["role"],
            "program": sess.get("program"),
            "shows": sess.get("shows"),
            "process": sess.get("process"),
            "turn": sess.get("turn"),
            "live_state": sess.get("live_state"),
        }
        if getattr(a, "json", False):
            print(json.dumps(view, ensure_ascii=False))
        else:
            print(
                f"{view['id']} · engine={view['engine']} · role={view['role']} · "
                f"shows={view['shows']} · process={view['process']} · turn={view['turn']}"
            )
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_info,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Project declared Room.session fields including independent explicit_closed, unchanged covering kind/time/note, row, live_context and last_turn_outcome for exact PK S. Refuse missing rows without prefix resolution; optional tail is live display only.,
# ]
def cmd_info(
    a: argparse.Namespace,
    *,
    store: Store | None = None,
    room: Room | None = None,
    host: Any = None,
    live: bool = True,
) -> int:
    """Display independent close and covering facts from Room.session(S), plus optional live tail."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        sess = _require_room_session(target_room, a.sid, live=live)
        view = {
            "id": sess["id"],
            "engine": sess["engine"],
            "role": sess["role"],
            "row": sess.get("row"),
            "program": sess.get("program"),
            "socket": sess.get("socket"),
            "parent": sess.get("parent"),
            "model": sess.get("model"),
            "requested_model": sess.get("requested_model"),
            "generation": sess.get("generation"),
            "process": sess.get("process"),
            "turn": sess.get("turn"),
            "context_tokens": sess.get("context_tokens"),
            "context_window": sess.get("context_window"),
            "context_at": sess.get("context_at"),
            "live_context": sess.get("live_context"),
            "last_turn_outcome": sess.get("last_turn_outcome"),
            "shows": sess.get("shows"),
            "live_state": sess.get("live_state"),
            "stop_kind": sess.get("stop_kind"),
            "stopped_at": sess.get("stopped_at"),
            "stop_note": sess.get("stop_note"),
            "covered_seq": sess.get("covered_seq"),
            "explicit_closed": sess.get("explicit_closed"),
        }
        tail_n = int(getattr(a, "tail", 0) or 0)
        tail_text = None
        if tail_n > 0:
            engine = sess["engine"]
            if engine == "opencode":
                msgs = oc_client.oc_recent_messages(a.sid, n=1, type="assistant")
                if msgs:
                    tail_text = oc_client.msg_text(msgs[0])[-tail_n:]
            else:
                # The host has no output method: read the conversation the way oc.sh peek does.
                from oc_claude_view import conversation
                read = conversation(a.sid, room=target_room)
                for m in reversed(read.get("messages") or []):
                    if oc_client.msg_type(m) == "assistant":
                        text = oc_client.msg_text(m)
                        if text:
                            tail_text = text[-tail_n:]
                            break
        if getattr(a, "json", False):
            payload = dict(view)
            if tail_text is not None:
                payload["tail_display"] = tail_text
            print(json.dumps(payload, ensure_ascii=False))
        else:
            for k, v in view.items():
                print(f"{k}: {v}")
            if tail_text is not None:
                print(f"tail_display: {tail_text}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


def cmd_list(a: argparse.Namespace, *, store: Store | None = None, room: Room | None = None, live: bool = False) -> int:
    """List running sessions through the Core Room read."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        ans = target_room.running_sessions(
            program=getattr(a, "program", None),
            role=getattr(a, "role", None),
            live=live,
        )
        if not ans.get("ok"):
            err = ans.get("error") or {}
            raise oc_backend.SeatError(f"❌ {err.get('code')}: {err.get('message')}", oc_backend.EXIT_ERROR)
        items = ans.get("items") or []
        if getattr(a, "json", False):
            print(json.dumps(items, ensure_ascii=False))
        else:
            for item in items:
                print(f"{item['id']} · engine={item['engine']} · role={item['role']} · program={item.get('program')}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_socket,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=List running sessions on one socket through Room.running_sessions without a host or registry scan.,
# ]
def cmd_socket(a: argparse.Namespace, *, store: Store | None = None, room: Room | None = None, live: bool = False) -> int:
    """List running sessions on one socket through Room."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        ans = target_room.running_sessions(socket=a.socket, live=live)
        if not ans.get("ok"):
            err = ans.get("error") or {}
            raise oc_backend.SeatError(f"❌ {err.get('code')}: {err.get('message')}", oc_backend.EXIT_ERROR)
        items = ans.get("items") or []
        if getattr(a, "json", False):
            print(json.dumps(items, ensure_ascii=False))
        else:
            for item in items:
                print(f"{item['id']} · engine={item['engine']} · role={item['role']} · shows={item.get('shows')}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_forks,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=List running Conductor forks of a program through Room.running_sessions.,
# ]
def cmd_forks(a: argparse.Namespace, *, store: Store | None = None, room: Room | None = None, live: bool = False) -> int:
    """List running Conductor forks of a program through Room."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        ans = target_room.running_sessions(program=a.root, role="conductor_fork", live=live)
        if not ans.get("ok"):
            err = ans.get("error") or {}
            raise oc_backend.SeatError(f"❌ {err.get('code')}: {err.get('message')}", oc_backend.EXIT_ERROR)
        items = ans.get("items") or []
        if getattr(a, "json", False):
            print(json.dumps(items, ensure_ascii=False))
        else:
            for item in items:
                print(f"{item['id']} · engine={item['engine']} · parent={item.get('parent')} · shows={item.get('shows')}")
        return 0
    finally:
        _close_if_owned(target_store, owned)


# @beacon[
#   id=oc-seat@cmd_resolve,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Resolve a unique session prefix strictly via locked core Room.session_by_prefix with zero prefix-guessing or legacy incident/host-scan modes.,
# ]
def cmd_resolve(a: argparse.Namespace, *, store: Store | None = None, room: Room | None = None) -> int:
    """Resolve a unique session prefix strictly via locked core Room.session_by_prefix."""
    target_store, target_room, owned = _open_store_and_room(store=store, room=room)
    try:
        ans = target_room.session_by_prefix(a.prefix)
        if not ans.get("ok"):
            err = ans.get("error") or {}
            raise oc_backend.SeatError(
                f"❌ {err.get('code')}: {err.get('message')}",
                oc_backend.EXIT_ERROR,
                code=err.get("code"),
            )
        data = ans["data"]
        if getattr(a, "json", False):
            print(json.dumps(data, ensure_ascii=False))
        else:
            print(data["id"])
        return 0
    finally:
        _close_if_owned(target_store, owned)


# ------------------------------------------------------------------------------------ fork report (ForkReports.record)

def _wf_ack(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        ack = raw
    else:
        try:
            ack = json.loads(str(raw))
        except ValueError:
            raise RuntimeError(f"unexpected Workflowy reply: {str(raw)[:160]}") from None
    if not isinstance(ack, dict) or ack.get("success") is False:
        raise RuntimeError(f"Workflowy write failed: {ack}")
    return ack


def _report_json_value(value: str) -> Any:
    text = str(value)
    if not text.lstrip().startswith(("{", "[")):
        text = read_text_source(value, strip=False, allow_empty=True)
    return json.loads(text)


def _report_payload(a: argparse.Namespace, *, env: Mapping[str, Any] | None = None) -> dict[str, Any]:
    from engine.seats import forks

    try:
        caller_id = identity.session_identity(env)
    except IdentityRefused as err:
        raise ValueError(f"{err.code}: {err.message}") from None

    payload = _report_json_value(a.report_json) if getattr(a, "report_json", None) else {}
    if not isinstance(payload, dict):
        raise ValueError("--report-json must contain one JSON object")
    payload = dict(payload)
    for name in (
        "fork_session",
        "manager_session_num",
        "manager_session_sub",
        "manager_session_id",
        "fork_kind",
        "route_kind",
        "route_summary",
        "ring_mode",
        "ring_reason",
        "pending_program_ap",
        "pending_reason",
    ):
        value = getattr(a, name, None)
        if value is not None:
            payload[name] = value
    if getattr(a, "receipt", None) is not None:
        payload["receipt_ap"] = a.receipt
    explicit_fork = payload.get("fork_session")
    if explicit_fork and explicit_fork != caller_id:
        raise ValueError(f"--fork-session {explicit_fork!r} does not equal caller {caller_id!r}")
    payload["fork_session"] = caller_id
    if getattr(a, "report_file", None):
        narrative = read_text_source(a.report_file, strip=False, allow_empty=True).strip("\n")
        if payload.get("route_summary") is None:
            payload["route_summary"] = narrative
    if getattr(a, "program_json", None) is not None:
        rows = _report_json_value(a.program_json)
        payload["programs"] = [rows] if isinstance(rows, dict) else rows
    programs = payload.get("programs", ())
    if not isinstance(programs, (list, tuple)):
        raise ValueError("programs must be a JSON array of structured program rows")
    programs = list(programs)
    for spec in getattr(a, "program_item", None) or ():
        if spec.lstrip().startswith("{"):
            item = json.loads(spec)
        else:
            disposition, sep, tail = spec.partition("=")
            if not sep:
                raise ValueError("--program-item is a JSON object or DISPOSITION=AP[=NOTE]")
            program, note_sep, note = tail.partition("=")
            item = {"disposition": disposition, "program_ap": program or None}
            if note_sep:
                item["note"] = note
        programs.append(item)
    payload["programs"] = programs
    bound = inspect.signature(forks.ForkReports.record).bind(None, **payload)
    bound.apply_defaults()
    payload = dict(bound.arguments)
    payload.pop("self")
    payload["fork_session"] = forks._session(payload["fork_session"], "fork_session")
    payload["manager_session_id"] = forks._session(payload["manager_session_id"], "manager_session_id")
    payload["manager_session_num"] = forks._manager_num(payload["manager_session_num"])
    payload["manager_session_sub"] = forks._manager_sub(payload["manager_session_sub"])
    forks._enum(payload["fork_kind"], seat_roles.fork_kinds(), "fork_kind")
    forks._enum(payload["route_kind"], seat_roles.route_kinds(), "route_kind")
    if payload["ring_mode"] is not None:
        forks._enum(payload["ring_mode"], ("now", "at_end"), "ring_mode")
    for name in ("receipt_ap", "human_page_ap", "pending_program_ap"):
        payload[name] = forks._ap(payload[name], name)
    if payload["receipt_ap"] is None:
        raise ValueError("Give --receipt or receipt_ap inside --report-json")
    forks._program_rows(programs)
    if payload["reported_at"] is not None and not math.isfinite(float(payload["reported_at"])):
        raise ValueError("reported_at must be a finite epoch timestamp")
    if payload["expected_version"] is not None:
        payload["expected_version"] = int(payload["expected_version"])
    return payload


# @beacon[
#   id=oc-seat@cmd_report,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Commit a Manager fork report via ForkReports.record for the I-3 attested caller (refusing mismatched --fork-session) and mirror its human child and Markdown summary to Workflowy with zero Conductor scan.,
# ]
def cmd_report(a: argparse.Namespace, *, store: Store | None = None, env: Mapping[str, Any] | None = None) -> int:
    """Commit the fork report via ForkReports.record for I-3 caller and write its Workflowy mirror."""
    from engine.seats.forks import ForkReports, render_report_markdown

    no_human = getattr(a, "no_human", False)
    if not no_human and not getattr(a, "human_file", None):
        raise SystemExit("Give --human-file <plain human account>, or --no-human for a boom-only result.")
    sources = [getattr(a, name, None) for name in ("report_json", "program_json", "report_file")]
    if not no_human:
        sources.append(a.human_file)
    if sum(str(value) == "-" for value in sources) > 1:
        raise SystemExit("Use stdin for only one report input; put the other inputs in files.")
    try:
        human = "" if no_human else read_text_source(a.human_file, strip=False, allow_empty=True).strip("\n")
        if not no_human and not human.strip():
            raise ValueError("Give a non-empty human account, or --no-human")
        payload = _report_payload(a, env=env)
    except (OSError, UnicodeError, ValueError, TypeError, OverflowError) as e:
        raise SystemExit(f"Invalid fork report: {e}. Nothing was written.") from None
    receipt = payload["receipt_ap"]
    title = getattr(a, "title", None) or payload.get("route_summary") or payload["fork_session"] or "Fork report"
    child = payload.get("human_page_ap")

    target_store, _room, owned = _open_store_and_room(store=store)
    try:
        committed = ForkReports(target_store).record(**payload)
    except Exception as e:  # noqa: BLE001
        print(f"Fork report could not be committed for {receipt}: {e}", file=sys.stderr)
        _close_if_owned(target_store, owned)
        return 1

    async def save() -> str:
        nonlocal child, committed
        async with _workflowy_http_cls()() as wf:
            if not no_human and not child:
                ack = _wf_ack(await wf.call("anchor", "point.capture", {
                    "parent_handle": receipt,
                    "name": f"🗣️ For the human · {title}",
                    "tags": ["prog-human"],
                    "ap_id": "auto",
                    "content": f"{human}\n\nFull record → {receipt}",
                }))
                ap = (ack.get("detail") or {}).get("ap_id") or ack.get("ap_id")
                from engine.seats.forks import _ap
                child = _ap(ap, "human_page_ap")
                if child is None:
                    raise RuntimeError("child capture returned no AP-ID")
                payload.update(
                    human_page_ap=child,
                    expected_version=committed["version"],
                    reported_at=committed["reported_at"],
                )
                committed = ForkReports(target_store).record(**payload)
            body = render_report_markdown(committed)
            _wf_ack(await wf.call("node", "append_note", {
                "node_handle": receipt,
                "text": body,
                "separator": "\n\n",
            }))
            return body

    try:
        body = asyncio.run(save())
    except Exception as e:  # noqa: BLE001
        print(f"Report committed, but Workflowy mirror not confirmed for {receipt}: {e}", file=sys.stderr)
        return 1
    finally:
        _close_if_owned(target_store, owned)

    parts = [
        f"✅ report appended → {receipt}",
        "no human child" if no_human else f"human → {child}",
        f"{len(body.encode('utf-8'))} B",
    ]
    print(" · ".join(parts))
    return 0


# @beacon[
#   id=oc-seat@cmd_rows,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only codebook row listing (oc.sh seat rows [--json]): prints sorted declared codes and foreground/background flags strictly from config/allocator-providers.json background_work.rows via allocator_providers.declared_rows().,
# ]
def cmd_rows(a: argparse.Namespace) -> int:
    """List every declared codebook row from `config/allocator-providers.json` `background_work.rows`."""
    rows = allocator_providers.declared_rows()
    ordered = {code: bool(rows[code]) for code in sorted(rows)}
    if getattr(a, "json", False):
        print(json.dumps({"ok": True, "rows": ordered}, ensure_ascii=False))
        return 0
    for code, is_bg in ordered.items():
        kind = "background" if is_bg else "foreground"
        print(f"{code}\t{kind}")
    return 0


# ------------------------------------------------------------------------------------ parser & main

# @beacon[
#   id=oc-seat@parser,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Build the Destination 2 oc_seat CLI parser for create/dispatch/quick (with --halt-recovery on --fork-self, --after-refusal, zero --login per R15/CQ-1), fork (--base/--self with --before and --override-context), engine-specific resume (--follow-up, no --socket or input), stop-door close, state, info, cancel, list, socket, forks, resolve, rows, and report.,
# ]
def build_parser() -> argparse.ArgumentParser:
    """Construct the seat CLI parser with distinct stop-door close and engine-specific resume teaching."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("create", help="start a seat base (role=base) and print its session id")
    c.add_argument("--program", required=True, help="program root handle")
    c.add_argument("--agent", required=True, help="registered agent name")
    c.add_argument("--model", help="override agent provider/model")
    c.add_argument("--after-refusal", metavar="SID", help="pass over confirmed refused OpenCode session SID's pool")
    c.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    c.add_argument("--role", required=True, choices=("lead", "helper"), help="base opening wording")
    c.add_argument("--manifest-ap", required=True, help="seat-base node holding ## Manifest block")
    c.add_argument("--variant", choices=VARIANTS, help="thinking level")
    c.add_argument("--cwd", help="explicit working directory (Claude/Neon)")
    c.add_argument("--row", help="cast/codebook row (defaults to PREPASS.base)")
    c.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    c.set_defaults(fn=cmd_create)

    f = sub.add_parser("fork", help="fork a base session (--base S) or self-fork a Conductor (--self)")
    which = f.add_mutually_exclusive_group(required=True)
    which.add_argument("--base", help="base session id (engine read from Room.session)")
    which.add_argument("--self", dest="fork_self", action="store_true", help="Conductor self-fork")
    f.add_argument("--socket", help="job socket (required with --base)")
    f.add_argument("--return", dest="returns", action="append", metavar="[ap:OUTPUT]", help="with --self: returned handle")
    f.add_argument("--note", help="with --self: inline words")
    f.add_argument("--before", help="with --self on OpenCode: calling messageID from oc_self_fork plugin tool")
    f.add_argument("--override-context", action="store_true", help="with --self: override fork_context_limit / not known")
    f.add_argument("--parent-seat", help="lead session id when forking a helper (must equal I-3 caller)")
    prose_flag(f, "--title", help="fork title")
    f.add_argument("--no-wait", action="store_true", help="return after committing M1 without waiting for delivery")
    f.add_argument("--no-auto-resume", action="store_true", help="set auto_resume_on_mail=0")
    f.add_argument("--keep-open", action="store_true", help="keep session open after --done stop (close_on_done=0)")
    f.add_argument("--queue", action="store_true", help="deliver M1 with delivery='queue' instead of 'steer'")
    f.add_argument("--variant", choices=VARIANTS, help="thinking level")
    f.add_argument("--target", type=float, help="context target fraction")
    f.add_argument("--model", help="override model (Claude/Neon base only; refused on OpenCode)")
    f.add_argument("--cwd", help="override working directory (Claude/Neon)")
    f.add_argument("--row", help="cast/codebook row")
    f.add_argument("--key", help="explicit idempotent M1 message key")
    f.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    f.set_defaults(fn=cmd_fork)

    q = sub.add_parser("quick", help="start a quick worker/helper, standing role, or Manager --fork-self")
    q.add_argument("--agent", help="registered quick-* agent")
    q.add_argument("--socket", help="prompt socket (required unless --fork-self)")
    q.add_argument("--fork-self", action="store_true", help="Manager self-fork")
    q.add_argument("--override-context", action="store_true", help="with --fork-self: override fork_context_limit / not known")
    q.add_argument(
        "--halt-recovery",
        action="store_true",
        help="with --fork-self by role:primary during an active tripwire halt: admit halt-recovery session via F8 X1",
    )
    q.add_argument("--fork-from", help="OpenCode session id to fork")
    q.add_argument("--before", help="message id to cut before (required for --fork-from and OpenCode --fork-self)")
    maps = q.add_mutually_exclusive_group()
    maps.add_argument("--map", action="extend", nargs="+", metavar="HANDLE", help="Project Map handles")
    maps.add_argument("--no-map", action="store_true", help="omit Project Maps")
    q.add_argument("--map-levels", type=int, choices=range(1, 5), metavar="N", help="map reading levels 1..N")
    q.add_argument("--program", help="program root handle (helpers inherit parent program)")
    q.add_argument("--parent-seat", help="parent session id for helper (must equal I-3 caller)")
    q.add_argument("--helper", action="store_true", help="quick helper")
    q.add_argument("--no-chinese", action="store_true", help="freestanding start: store excluded_families=['rule:no_chinese']")
    q.add_argument("--model", help="override provider/model")
    q.add_argument("--ladder", help="allocator ladder name for seat choice")
    q.add_argument("--after-refusal", metavar="SID", help="pass over confirmed refused OpenCode session SID's pool")
    q.add_argument("--variant", choices=VARIANTS, help="thinking level")
    q.add_argument("--cwd", help="explicit working directory (Claude/Neon)")
    q.add_argument("--target", type=float, help="context target fraction")
    prose_flag(q, "--title", help="session title")
    q.add_argument("--no-wait", action="store_true", help="return after committing M1 without waiting for delivery")
    q.add_argument("--no-auto-resume", action="store_true", help="set auto_resume_on_mail=0")
    q.add_argument("--keep-open", action="store_true", help="keep session open after --done stop (close_on_done=0)")
    q.add_argument("--queue", action="store_true", help="deliver M1 with delivery='queue' instead of 'steer'")
    q.add_argument("--row", help="cast/codebook row")
    q.add_argument("--standing-role", help="seat new session into role:<R> (caller must hold role:primary)")
    q.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    q.add_argument("--key", help="explicit idempotent M1 message key")
    q.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    q.set_defaults(fn=cmd_quick)

    d = sub.add_parser("dispatch", help="dispatch a fresh program worker or --lead seat in two transactions")
    d.add_argument("--agent", required=True, help="CAST agent")
    d.add_argument("--socket", required=True, help="socket holding this worker's dispatch")
    d.add_argument("--program", required=True, help="program root handle")
    d.add_argument("--lead", action="store_true", help="start as a lead seat")
    d.add_argument("--model", help="override agent provider/model")
    d.add_argument("--ladder", help="allocator ladder name for seat choice")
    d.add_argument("--after-refusal", metavar="SID", help="pass over confirmed refused OpenCode session SID's pool")
    d.add_argument("--variant", choices=VARIANTS, help="thinking level")
    d.add_argument("--cwd", help="explicit working directory (Claude/Neon)")
    d.add_argument("--target", type=float, help="context target fraction")
    prose_flag(d, "--title", help="session title")
    d.add_argument("--no-wait", action="store_true", help="return after committing M1 without waiting for delivery")
    d.add_argument("--no-auto-resume", action="store_true", help="set auto_resume_on_mail=0")
    d.add_argument("--keep-open", action="store_true", help="keep session open after --done stop (close_on_done=0)")
    d.add_argument("--queue", action="store_true", help="deliver M1 with delivery='queue' instead of 'steer'")
    d.add_argument("--row", help="cast/codebook row")
    d.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    d.add_argument("--key", help="explicit idempotent M1 message key")
    d.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    d.set_defaults(fn=cmd_dispatch)

    r = sub.add_parser("resume", help="resume Claude/Neon or mark stopped OpenCode running (NO input sent)")
    r.add_argument("sid", help="exact session id")
    r.add_argument("--model", help="provider/model (defaults to current generation model; refuses if null)")
    r.add_argument("--variant", choices=VARIANTS, help="thinking level")
    r.add_argument(
        "--replace-live",
        action="store_true",
        help="atomically stop and drain a live generation (e.g., deaf or hung) before starting the next generation",
    )
    r.add_argument("--follow-up", action="store_true", help="declare follow-up admission mode")
    r.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    r.set_defaults(fn=cmd_resume)

    st = sub.add_parser("state", help="non-blocking lifecycle state for exact session id")
    st.add_argument("sid", help="exact session id")
    st.add_argument("--json", action="store_true", help="emit JSON")
    st.set_defaults(fn=cmd_state)

    i = sub.add_parser("info", help="declared Room.session fields for exact session id")
    i.add_argument("sid", help="exact session id")
    i.add_argument("--tail", type=int, default=0, help="include last N chars of newest live final reply (display only)")
    i.add_argument("--json", action="store_true", help="emit JSON")
    i.set_defaults(fn=cmd_info)

    ca = sub.add_parser("cancel", help="interrupt active turn on session's recorded engine")
    ca.add_argument("sid", help="exact session id")
    prose_flag(ca, "--note", required=True, help="reason for cancel (printed only)")
    ca.set_defaults(fn=cmd_cancel)

    cl = sub.add_parser("close", help="stop a session through the stop door")
    cl.add_argument("sid", help="exact session id")
    cl.set_defaults(fn=cmd_close)

    ls = sub.add_parser("list", help="list running sessions through Room")
    ls.add_argument("--program", help="filter by program root handle")
    ls.add_argument("--role", help="filter by role")
    ls.add_argument("--json", action="store_true", help="emit JSON")
    ls.set_defaults(fn=cmd_list)

    so = sub.add_parser("socket", help="list running sessions on a socket through Room")
    so.add_argument("socket", help="socket handle ([ap:S])")
    so.add_argument("--json", action="store_true", help="emit JSON")
    so.set_defaults(fn=cmd_socket)

    fo = sub.add_parser("forks", help="list running Conductor forks of a program through Room")
    fo.add_argument("root", help="program root handle ([ap:ROOT])")
    fo.add_argument("--json", action="store_true", help="emit JSON")
    fo.set_defaults(fn=cmd_forks)

    rs = sub.add_parser("resolve", help="resolve a unique session prefix via Room.session_by_prefix")
    rs.add_argument("prefix", help="session id prefix")
    rs.add_argument("--json", action="store_true", help="emit JSON")
    rs.set_defaults(fn=cmd_resolve)

    rw = sub.add_parser("rows", help="list declared codebook rows from config/allocator-providers.json")
    rw.add_argument("--json", action="store_true", help="emit JSON")
    rw.set_defaults(fn=cmd_rows)

    rep = sub.add_parser("report", help="commit Manager fork report via ForkReports.record")
    rep.add_argument("--receipt", metavar="AP", help="receipt AP-ID")
    prose_flag(rep, "--title", required=False, help="fork title")
    rep.add_argument("--human-file", help="human account file ('-' stdin)")
    rep.add_argument("--no-human", action="store_true", help="omit human child")
    rep.add_argument("--report-json", metavar="F", help="ForkReports.record fields in a JSON file")
    rep.add_argument("--fork-session", metavar="SID", help="fork session id (must equal I-3 caller)")
    rep.add_argument("--manager-session-num", type=int, metavar="N")
    rep.add_argument("--manager-session-sub", metavar="LETTER")
    rep.add_argument("--manager-session-id", metavar="SID")
    rep.add_argument("--fork-kind", choices=seat_roles.fork_kinds())
    rep.add_argument("--route-kind", choices=seat_roles.route_kinds())
    prose_flag(rep, "--route-summary")
    rep.add_argument("--ring-mode", choices=("now", "at_end"))
    prose_flag(rep, "--ring-reason")
    rep.add_argument("--pending-program-ap", metavar="AP")
    prose_flag(rep, "--pending-reason")
    rep.add_argument("--program-json", metavar="JSON")
    rep.add_argument("--program-item", action="append", metavar="ITEM")
    rep.add_argument("--report-file", help="optional route-summary narrative file")
    rep.set_defaults(fn=cmd_report)

    return ap


parser = build_parser


# @beacon[
#   id=oc-seat@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI entry point for Destination 2 oc_seat: parses commands, dispatches to Core/Room-backed verbs with explicit receipt out-dict (leaving row=None), emits optional Contract C JSON receipts from start/resume results directly, and reports StaleBuildError as exit 75.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Run one oc_seat command."""
    ap = build_parser()
    a = ap.parse_args(argv)
    want_receipt = (
        bool(getattr(a, "json", False)) or oc_receipt._env_receipt_file() is not None
    ) and a.cmd in ("quick", "dispatch", "fork", "create", "resume")
    rec: dict[str, Any] = {}
    try:
        if a.cmd in ("quick", "dispatch", "fork", "create", "resume"):
            rc = a.fn(a, receipt=rec)
        else:
            rc = a.fn(a)
        if want_receipt:
            outcome = "ok" if rc == 0 else ("unknown" if rc == oc_backend.EXIT_UNKNOWN else "failed")
            err = None if rc == 0 else oc_receipt.make_error("operation_failed", f"exit {rc}")
            oc_receipt.emit_receipt(outcome, error=err, **rec)
        return rc
    except StaleBuildError as error:
        if bool(getattr(a, "json", False)):
            print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        else:
            print(str(error), file=sys.stderr)
        return 75
    except oc_backend.SeatError as e:
        rc = oc_backend.report(e)
        if want_receipt:
            outcome = "unknown" if (e.lost or rc == oc_backend.EXIT_UNKNOWN) else "failed"
            oc_receipt.emit_receipt(outcome, error=oc_receipt.make_error(e), **rec)
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
