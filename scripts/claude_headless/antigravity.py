"""Antigravity (Neon) ACP host core on the one store (Destination 2, Unit 3 U3-P1, U3-P4, U3-P7, U3-P11).

Single OS-process owner per Neon generation:
- Writes session lifecycle, process witness, output read_offset/context, immutable setup model,
  engine_session_id, run_scope, and drained_generation strictly into ``engine.sqlite3`` via
  ``engine.state.sessions.*`` (zero shadow session/receipt/card/observer tables).
- Launches each Neon generation inside a dedicated transient system scope directly under static
  ``engine-room.slice`` via ``sudo -n /usr/bin/busctl --system`` ``StartTransientUnit``
  (``CollectMode=inactive-or-failed``), with zero ``--timeout`` flag, zero polling, and zero
  unscoped fallback, pre-subscribing to unprivileged system D-Bus ``JobRemoved`` before the call
  and attesting ``/proc/<pid>/cgroup`` before releasing the exec gate.
- Uses native overlapping ``session/prompt`` for ``I-12`` steers and holds explicit queue rows
  on recorded outstanding replies, committing ``messages.replied_at`` / ``reply_error`` / ``neon-reply-error:`` in
  the exact ``sessions.record_output`` transaction under R32-1's two-case generation fence.
- Stops generations strictly via ``close_task.stop_generation`` (``reason='close'`` for I-8 or
  internal ``reason='replace'`` during admitted live-generation replacement), clearing ``run_scope``
  post-drain under Core's current-generation and stopped-act checks.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import concurrent.futures
import errno
import hashlib
import hmac
import inspect
import json
import logging
import os
from pathlib import Path
import re
import secrets
import select
import shlex
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.operations import fillers as ops_fillers
from engine.operations.fillers import DEFAULT_HALT_LOCK
from engine.state import StateRefused, sessions as session_writers
from engine.state.process import BOOT_ID_PATH, PROC, _read_boot_id, capture_witness, read_process

import native_surface
import prompt_composer
import session_ids

from . import agy_delivery, agy_hooks, census, channels, close_task
from .delete_guard import Decision, check as check_delete
from .errors import (
    EXECUTION_NOT_FOUND,
    NATIVE_NOT_READY,
    QUOTA_UNREAD,
    UNKNOWN_METHOD,
    VALIDATION_REQUIRED,
    coded,
)
from .seat_prompt import QUICK_SOURCE, compose_agy_conductor_prompt
from .store import private_dir

logger = logging.getLogger(__name__)

CLI = "/home/daniel347x/.local/bin/agy"
SCRIPTS = Path(__file__).resolve().parents[1]
NEON_PARENT_SLICE = "engine-room.slice"
QUOTA_READ_TIMEOUT_S = 30.0
ANTIGRAVITY_OPERATIONS: tuple[str, ...] = (
    "launch",
    "fork",
    "resume",
    "load",
    "send",
    "close",
    "drain",
    "quota_read",
    "neon_gate",
)
HOOK_EVENTS = tuple(sorted(native_surface.names("antigravity", "hook_event")))
KNOWN_ACP_METHODS = native_surface.names("antigravity", "acp_method")

_QUOTA_STRIP_ENV = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_ACCESS_TOKEN",
        "GEMINI_BASE_URL",
        "GOOGLE_GEMINI_BASE_URL",
    }
)
_VALIDATION_NEXT_STEP = (
    "Google requires account verification (403 VALIDATION_REQUIRED). Open validation_url and complete "
    "Google's verification before retrying."
)
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_JOB_PATH_RE = re.compile(r'o\s+"(/org/freedesktop/systemd1/job/\d+)"')
SYSTEM_BUS_SOCKET = "/run/dbus/system_bus_socket"
_DBUS_JOB_REMOVED_MATCH = (
    "type='signal',sender='org.freedesktop.systemd1',path='/org/freedesktop/systemd1',"
    "interface='org.freedesktop.systemd1.Manager',member='JobRemoved'"
)
_DBUS_SYSTEMD_OWNER_MATCH = (
    "type='signal',sender='org.freedesktop.DBus',path='/org/freedesktop/DBus',"
    "interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.freedesktop.systemd1'"
)

IMPLEMENTED_OPERATIONS: tuple[str, ...] = (
    "close",
    "drain",
    "fork",
    "launch",
    "load",
    "quota_read",
    "resume",
    "send",
)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# @beacon[
#   id=opc-neon-host@_materialize_workspace_hooks,
#   slice_labels=opc-neon-host,opc-delete-guard,
#   kind=ast,
#   comment=Always materialize .agents/hooks.json strictly inside session_dir/workspace registering PreInvocation (flat command handler) beside PreToolUse(run_command) with the bound immutable agy_hooks.py command; never writes into external eff_cwd or embeds any binding secret.,
# ]
def _materialize_workspace_hooks(session_dir: Path) -> Path:
    """Always write ``.agents/hooks.json`` strictly inside ``session_dir/workspace``.

    Registers ``PreInvocation`` (flat handler list) beside ``PreToolUse(run_command)``.
    External working directories and inherited fork workspaces are never modified; callers
    pass ``--add-dir <private_ws>`` whenever resolved ``eff_cwd`` differs from ``private_ws``.
    Never embeds any binding secret.
    """
    private_ws = private_dir(session_dir / "workspace").resolve(strict=False)
    agents_dir = private_dir(private_ws / ".agents")
    hook_script = SCRIPTS / "claude_headless" / "agy_hooks.py"
    command = shlex.join([sys.executable, "-B", str(hook_script)])
    payload = {
        "engine-room": {
            "PreInvocation": [
                {
                    "type": "command",
                    "command": command,
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "run_command",
                    "hooks": [
                        {
                            "type": "command",
                            "command": command,
                        }
                    ],
                }
            ],
        }
    }
    hooks_path = agents_dir / "hooks.json"
    tmp_path = agents_dir / f".hooks.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
            raise
        os.replace(tmp_path, hooks_path)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    return hooks_path


def _call_builder(
    builder: Callable[..., dict[str, Any]],
    *,
    execution_id: str,
    generation: int,
    run_dir: str | os.PathLike[str],
    host_socket: str | os.PathLike[str],
    binding: str,
    add_dirs: Sequence[str] = (),
) -> dict[str, Any]:
    """Call an injected launch builder, passing add_dirs only when accepted explicitly or via **kwargs."""
    kwargs: dict[str, Any] = {
        "execution_id": execution_id,
        "generation": generation,
        "run_dir": run_dir,
        "host_socket": host_socket,
        "binding": binding,
    }
    params = inspect.signature(builder).parameters
    if "add_dirs" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        kwargs["add_dirs"] = add_dirs
    return builder(**kwargs)


def _validate_hook_transcript_path(
    payload: Mapping[str, Any],
    *,
    engine_session_id: str,
) -> tuple[str | None, str | None]:
    """Validate Neon hook transcriptPath and artifactDirectoryPath for a matching conversationId.

    Returns (canonical_path, error_reason). Never fabricates paths; rejects non-strings,
    relative paths, parent traversals, mismatched artifact directory names, wrong basenames,
    symlinks on artifactDirectoryPath/transcriptPath/intermediate components, and escapes.
    """
    raw_tpath = payload.get("transcriptPath")
    raw_adir = payload.get("artifactDirectoryPath")
    if not isinstance(raw_tpath, str) or not raw_tpath.strip() or raw_tpath != raw_tpath.strip():
        return (None, "missing or invalid transcriptPath")
    if not isinstance(raw_adir, str) or not raw_adir.strip() or raw_adir != raw_adir.strip():
        return (None, "missing or invalid artifactDirectoryPath")
    t_path = Path(raw_tpath)
    a_path = Path(raw_adir)
    if not t_path.is_absolute() or not a_path.is_absolute():
        return (None, "transcriptPath and artifactDirectoryPath must be absolute")
    if ".." in t_path.parts or ".." in a_path.parts:
        return (None, "prohibited parent traversal in hook transcript path")
    if a_path.name != engine_session_id:
        return (None, f"artifactDirectoryPath basename {a_path.name!r} != {engine_session_id!r}")
    if t_path.name != "transcript_full.jsonl":
        return (None, f"transcriptPath basename {t_path.name!r} != 'transcript_full.jsonl'")
    if a_path.is_symlink() or t_path.is_symlink():
        return (None, "prohibited symlink on artifactDirectoryPath or transcriptPath")
    resolved_adir = a_path.resolve(strict=False)
    resolved_tpath = t_path.resolve(strict=False)
    if resolved_adir.name != engine_session_id:
        return (None, f"resolved artifactDirectoryPath basename {resolved_adir.name!r} != {engine_session_id!r}")
    if resolved_tpath.name != "transcript_full.jsonl":
        return (None, f"resolved transcriptPath basename {resolved_tpath.name!r} != 'transcript_full.jsonl'")
    if resolved_tpath == resolved_adir or not resolved_tpath.is_relative_to(resolved_adir):
        return (None, "resolved transcriptPath escapes artifactDirectoryPath")
    for parent in t_path.parents:
        if parent == a_path or parent == resolved_adir:
            break
        if parent.is_symlink():
            return (None, f"prohibited symlink component {str(parent)!r} inside artifactDirectoryPath")
    return (str(resolved_tpath), None)


def _account_identity(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]


def _valid_email(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or any(ch.isspace() for ch in stripped) or stripped.count("@") != 1:
        return None
    local, domain = stripped.split("@", 1)
    if not local or not domain or "." not in domain:
        return None
    return stripped.lower()


def _read_login_json_once(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read the Neon login JSON once with zero sleep retry; never retain token bytes."""
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except FileNotFoundError:
        return (None, "login_file_missing")
    except ValueError:
        return (None, "login_json_invalid")
    except OSError as exc:
        return (None, f"login_unreadable:{type(exc).__name__}")
    if not isinstance(data, dict):
        return (None, "login_not_json_object")
    return (data, None)


# @beacon[
#   id=opc-neon-host@login_account,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Read Antigravity's fixed NEON_LOGIN_PATH once at the act with zero sleep retry, zero env override, and zero subscriptions registry read; returns SHA-256 identity hash of id_token_email or not known.,
# ]
def login_account(*, login_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Read active Neon login identity directly from fixed NEON_LOGIN_PATH once (no sleep, no env override)."""
    path = census.neon_login_path(login_path)
    data, err = _read_login_json_once(path)
    if err is not None or data is None:
        return {"identity": None, "status": "not known", "reason": err}
    email = _valid_email(data.get("id_token_email"))
    if email is None:
        return {"identity": None, "status": "not known", "reason": "missing_or_invalid_id_token_email"}
    return {"identity": _account_identity(email), "status": "known", "reason": None}


def check_binary_program_name(binary_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Verify the configured agy binary exists, is an executable ELF binary, and has basename ``agy``."""
    path = Path(binary_path if binary_path is not None else CLI)
    name = path.name
    if not path.exists():
        return {
            "ok": False,
            "path": str(path),
            "program_name": name,
            "expected": "agy",
            "is_elf": None,
            "reason": "binary_missing",
        }
    if not path.is_file() or not os.access(path, os.X_OK):
        return {
            "ok": False,
            "path": str(path),
            "program_name": name,
            "expected": "agy",
            "is_elf": None,
            "reason": "binary_not_executable",
        }
    try:
        with path.open("rb") as handle:
            magic = handle.read(4)
    except OSError as exc:
        return {
            "ok": False,
            "path": str(path),
            "program_name": name,
            "expected": "agy",
            "is_elf": None,
            "reason": f"binary_unreadable:{type(exc).__name__}",
        }
    is_elf = magic == b"\x7fELF"
    try:
        resolved_name = path.resolve().name
    except OSError:
        resolved_name = name
    if name != "agy":
        return {
            "ok": False,
            "path": str(path),
            "program_name": name,
            "resolved_name": resolved_name,
            "expected": "agy",
            "is_elf": is_elf,
            "reason": f"binary_program_name_changed:{name}",
        }
    if not is_elf:
        return {
            "ok": False,
            "path": str(path),
            "program_name": name,
            "resolved_name": resolved_name,
            "expected": "agy",
            "is_elf": False,
            "reason": "binary_not_elf_wrapper",
        }
    return {
        "ok": True,
        "path": str(path),
        "program_name": name,
        "resolved_name": resolved_name,
        "expected": "agy",
        "is_elf": True,
        "reason": None,
    }


def check_login_structure(
    *,
    login_path: str | os.PathLike[str] | None = None,
    agy_version: str | None = None,
    binary_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Inspect Neon login JSON structure once (zero sleep retry, zero env override) and verify binary name."""
    path = census.neon_login_path(login_path)
    binary = check_binary_program_name(binary_path)
    data, err = _read_login_json_once(path)
    checked_at = time.time()
    if err is not None or data is None:
        return {
            "ok": False,
            "agy_version": agy_version,
            "checked_at": checked_at,
            "structure": {},
            "expected_key": "id_token_email",
            "has_expected_key": False,
            "binary": binary,
            "account": {"identity": None, "status": "not known"},
            "reason": f"{err} (expected JSON key id_token_email)",
        }
    structure = {str(key): type(val).__name__ for key, val in data.items()}
    email = _valid_email(data.get("id_token_email"))
    has_key = "id_token_email" in data and email is not None
    if not has_key:
        return {
            "ok": False,
            "agy_version": agy_version,
            "checked_at": checked_at,
            "structure": structure,
            "expected_key": "id_token_email",
            "has_expected_key": False,
            "binary": binary,
            "account": {"identity": None, "status": "not known"},
            "reason": "expected key id_token_email is missing or not an email string in the login JSON",
        }
    assert email is not None
    acct = {"identity": _account_identity(email), "status": "known"}
    if not binary["ok"]:
        return {
            "ok": False,
            "agy_version": agy_version,
            "checked_at": checked_at,
            "structure": structure,
            "expected_key": "id_token_email",
            "has_expected_key": True,
            "binary": binary,
            "account": acct,
            "reason": binary["reason"],
        }
    return {
        "ok": True,
        "agy_version": agy_version,
        "checked_at": checked_at,
        "structure": structure,
        "expected_key": "id_token_email",
        "has_expected_key": True,
        "binary": binary,
        "account": acct,
        "reason": None,
    }


# @beacon[
#   id=opc@compose_agy_quick_worker_prompt,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Composes the native Antigravity quick-worker overlay through the declarative agy_quick_worker profile with optional doctrine override and stderr drift warnings.,
# ]
def compose_quick_worker_prompt(
    agent: str = "quick-neon-xhigh",
    *,
    strict: bool = False,
    source: Path | None = None,
) -> dict[str, Any]:
    """Compose the native Antigravity quick-worker prompt overlay."""
    path = Path(source) if source is not None else QUICK_SOURCE
    if not path.read_bytes().decode("utf-8").strip():
        raise ValueError(f"Antigravity quick-worker doctrine {path} is empty; refusing to compose a seat prompt")
    composed = prompt_composer.compose(
        "agy_quick_worker",
        agent=agent,
        strict=strict,
        source_overrides={"quick_worker_doctrine": path},
    )
    for warning in composed["drift"]:
        print(warning, file=sys.stderr)
    return composed


# @beacon[
#   id=opc@compose_agy_conductor_prompt,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Composes the native Antigravity Conductor systemPrompt.append overlay by delegating to seat_prompt.compose_agy_conductor_prompt.,
# ]
def compose_conductor_prompt(
    *,
    strict: bool = False,
    source: Path | None = None,
    agent_source: Path | None = None,
) -> dict[str, Any]:
    """Compose the native Antigravity Conductor overlay by delegating to seat_prompt."""
    return compose_agy_conductor_prompt(strict=strict, source=source, agent_source=agent_source)


def host_id(value: str) -> str:
    """Parse one canonical ``agy-<host UUID>`` execution id via session_ids."""
    try:
        return session_ids.parse_agy_id(value)
    except ValueError as error:
        raise ValueError("use an exact canonical agy-<host UUID> execution id") from error


def _session_key(execution_id: str) -> str:
    if not isinstance(execution_id, str) or not execution_id.strip():
        raise ValueError("execution_id must be a non-empty string")
    return execution_id[4:] if execution_id.startswith("agy-") else execution_id


def _execution_id_for(sid: str) -> str:
    return sid if sid.startswith("agy-") else f"agy-{sid}"


def neon_scope_unit_name(sid: str, generation: int) -> str:
    """Deterministic per-generation transient systemd scope unit name under static engine-room.slice."""
    safe_sid = re.sub(r"[^A-Za-z0-9_.-]+", "-", sid).strip("-") or "session"
    return f"oc-neon-{safe_sid}-g{int(generation)}.scope"


def build_start_transient_unit_argv(
    scope_unit: str,
    pid: int,
    *,
    parent_slice: str = NEON_PARENT_SLICE,
) -> list[str]:
    """Build ``sudo -n /usr/bin/busctl --system`` ``StartTransientUnit`` argv with ZERO ``--timeout`` flag.

    Places ``pid`` into a dedicated transient scope directly under static ``engine-room.slice``
    with ``CollectMode=inactive-or-failed`` (Desk D-576 Note 1; veto [ap:NPY1A1] Note 1).
    """
    if not isinstance(scope_unit, str) or not scope_unit.endswith(".scope"):
        raise ValueError(f"scope_unit must end with .scope, got {scope_unit!r}")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError(f"pid must be a positive integer, got {pid!r}")
    if not isinstance(parent_slice, str) or not parent_slice.endswith(".slice"):
        raise ValueError(f"parent_slice must end with .slice, got {parent_slice!r}")
    return [
        "sudo",
        "-n",
        "/usr/bin/busctl",
        "--system",
        "call",
        "org.freedesktop.systemd1",
        "/org/freedesktop/systemd1",
        "org.freedesktop.systemd1.Manager",
        "StartTransientUnit",
        "ssa(sv)a(sa(sv))",
        scope_unit,
        "fail",
        "3",
        "Slice",
        "s",
        parent_slice,
        "CollectMode",
        "s",
        "inactive-or-failed",
        "PIDs",
        "au",
        "1",
        str(pid),
        "0",
    ]


def parse_start_transient_job_path(stdout: str) -> str | None:
    """Extract the D-Bus job object path from ``busctl call ... StartTransientUnit`` output."""
    if not isinstance(stdout, str):
        return None
    match = _JOB_PATH_RE.search(stdout)
    return match.group(1) if match is not None else None


def read_attested_run_scope(
    pid: int,
    *,
    scope_unit: str,
    parent_slice: str = NEON_PARENT_SLICE,
    proc: Path = PROC,
) -> str | None:
    """Attest ``0::<path>`` directly from ``/proc/<pid>/cgroup`` under ``parent_slice/scope_unit``."""
    try:
        text = (Path(proc) / str(pid) / "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    suffix = f"/{parent_slice}/{scope_unit}"
    for line in text.splitlines():
        if line.startswith("0::"):
            path = line[3:].strip()
            if (
                path.startswith("/")
                and ".." not in path.split("/")
                and path.endswith(suffix)
            ):
                return path
    return None


def _dbus_pad(pos: int, align: int) -> int:
    rem = pos % align
    return 0 if rem == 0 else align - rem


def _dbus_enc_str(buf: bytearray, text: str) -> None:
    raw = text.encode("utf-8")
    buf.extend(b"\x00" * _dbus_pad(len(buf), 4))
    buf.extend(struct.pack("<I", len(raw)))
    buf.extend(raw)
    buf.append(0)


def _dbus_enc_sig(buf: bytearray, sig: str) -> None:
    raw = sig.encode("ascii")
    buf.append(len(raw))
    buf.extend(raw)
    buf.append(0)


def _dbus_enc_field(buf: bytearray, code: int, sig: str, value: Any) -> None:
    buf.extend(b"\x00" * _dbus_pad(len(buf), 8))
    buf.append(code)
    _dbus_enc_sig(buf, sig)
    if sig in ("s", "o"):
        _dbus_enc_str(buf, str(value))
    elif sig == "g":
        _dbus_enc_sig(buf, str(value))
    elif sig == "u":
        buf.extend(b"\x00" * _dbus_pad(len(buf), 4))
        buf.extend(struct.pack("<I", int(value)))
    else:
        raise ValueError(f"unsupported D-Bus header field signature: {sig!r}")


def _dbus_pack_call(
    serial: int,
    dest: str,
    path: str,
    iface: str,
    member: str,
    sig: str = "",
    body: bytes = b"",
) -> bytes:
    fields = bytearray()
    _dbus_enc_field(fields, 1, "o", path)
    _dbus_enc_field(fields, 2, "s", iface)
    _dbus_enc_field(fields, 3, "s", member)
    _dbus_enc_field(fields, 6, "s", dest)
    if sig:
        _dbus_enc_field(fields, 8, "g", sig)
    hdr = bytearray(struct.pack("<BBBBII", ord("l"), 1, 0, 1, len(body), serial))
    hdr.extend(struct.pack("<I", len(fields)))
    hdr.extend(fields)
    hdr.extend(b"\x00" * _dbus_pad(len(hdr), 8))
    return bytes(hdr) + body


def _dbus_recv_exact(sock: socket.socket, count: int) -> bytes:
    if count == 0:
        return b""
    chunks: list[bytes] = []
    got = 0
    while got < count:
        chunk = sock.recv(count - got)
        if not chunk:
            raise EOFError("system D-Bus socket reached EOF")
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def _dbus_read_u32(data: bytes, pos: int, endian: str) -> tuple[int, int]:
    pos += _dbus_pad(pos, 4)
    return struct.unpack_from(endian + "I", data, pos)[0], pos + 4


def _dbus_read_str(data: bytes, pos: int, endian: str) -> tuple[str, int]:
    length, pos = _dbus_read_u32(data, pos, endian)
    text = data[pos : pos + length].decode("utf-8", errors="replace")
    return text, pos + length + 1


def _dbus_read_sig(data: bytes, pos: int) -> tuple[str, int]:
    length = data[pos]
    pos += 1
    sig = data[pos : pos + length].decode("ascii")
    return sig, pos + length + 1


def _dbus_read_msg(sock: socket.socket) -> tuple[str, int, int, dict[int, Any], bytes]:
    fixed = _dbus_recv_exact(sock, 16)
    endian_byte = fixed[0]
    if endian_byte == ord("l"):
        endian = "<"
    elif endian_byte == ord("B"):
        endian = ">"
    else:
        raise RuntimeError(f"invalid D-Bus endian byte: {endian_byte!r}")
    msg_type, _flags, version, body_len, serial, fields_len = struct.unpack(endian + "BBBIII", fixed[1:])
    if version != 1:
        raise RuntimeError(f"unsupported D-Bus protocol version: {version!r}")
    pad_len = _dbus_pad(16 + fields_len, 8)
    fields_raw = _dbus_recv_exact(sock, fields_len + pad_len)[:fields_len]
    body = _dbus_recv_exact(sock, body_len) if body_len else b""
    fields: dict[int, Any] = {}
    pos = 0
    while pos < len(fields_raw):
        pos += _dbus_pad(pos, 8)
        code = fields_raw[pos]
        pos += 1
        sig, pos = _dbus_read_sig(fields_raw, pos)
        if sig in ("s", "o"):
            val, pos = _dbus_read_str(fields_raw, pos, endian)
        elif sig == "g":
            val, pos = _dbus_read_sig(fields_raw, pos)
        elif sig == "u":
            val, pos = _dbus_read_u32(fields_raw, pos, endian)
        else:
            raise RuntimeError(f"unexpected D-Bus header field signature: {sig!r}")
        fields[code] = val
    return endian, msg_type, serial, fields, body


def _dbus_decode_job_removed(endian: str, body: bytes) -> tuple[int, str, str, str]:
    job_id, pos = _dbus_read_u32(body, 0, endian)
    job_path, pos = _dbus_read_str(body, pos, endian)
    unit, pos = _dbus_read_str(body, pos, endian)
    result, _ = _dbus_read_str(body, pos, endian)
    return job_id, job_path, unit, result


def _dbus_decode_name_owner_changed(endian: str, body: bytes) -> tuple[str, str, str]:
    name, pos = _dbus_read_str(body, 0, endian)
    old_owner, pos = _dbus_read_str(body, pos, endian)
    new_owner, _ = _dbus_read_str(body, pos, endian)
    return name, old_owner, new_owner


class SystemdJobSubscriber:
    """Unprivileged stdlib AF_UNIX D-Bus subscriber for systemd ``JobRemoved`` with zero polling or deadlines."""

    def __init__(
        self,
        *,
        socket_path: str | os.PathLike[str] = SYSTEM_BUS_SOCKET,
        sock: socket.socket | None = None,
    ) -> None:
        self._socket_path = os.fspath(socket_path)
        self._sock: socket.socket | None = sock
        self._serial = 0
        self._subscribed = False
        self.kept_results: dict[str, str] = {}
        self.disconnected: str | None = None

    def _dispatch_message(self, endian: str, msg_type: int, fields: dict[int, Any], body: bytes) -> None:
        if msg_type != 4:
            return
        iface = fields.get(2)
        member = fields.get(3)
        path = fields.get(1)
        sig = fields.get(8)
        if (
            iface == "org.freedesktop.systemd1.Manager"
            and member == "JobRemoved"
            and path == "/org/freedesktop/systemd1"
            and sig == "uoss"
        ):
            _job_id, job_path, _unit, result = _dbus_decode_job_removed(endian, body)
            self.kept_results[job_path] = result
        elif (
            iface == "org.freedesktop.DBus"
            and member == "NameOwnerChanged"
            and path == "/org/freedesktop/DBus"
            and sig == "sss"
        ):
            name, _old_owner, new_owner = _dbus_decode_name_owner_changed(endian, body)
            if name == "org.freedesktop.systemd1" and not new_owner:
                self.disconnected = self.disconnected or "systemd manager disconnected"

    def _read_one(self) -> tuple[str, int, dict[int, Any], bytes]:
        sock = self._sock
        if sock is None:
            raise RuntimeError("system D-Bus subscriber is closed")
        try:
            endian, msg_type, _serial, fields, body = _dbus_read_msg(sock)
        except (EOFError, OSError) as exc:
            self.disconnected = self.disconnected or f"system D-Bus connection closed ({exc})"
            raise RuntimeError(self.disconnected) from exc
        self._dispatch_message(endian, msg_type, fields, body)
        return endian, msg_type, fields, body

    def _call(
        self,
        dest: str,
        path: str,
        iface: str,
        member: str,
        sig: str = "",
        body: bytes = b"",
    ) -> tuple[str, int, dict[int, Any], bytes]:
        sock = self._sock
        if sock is None:
            raise RuntimeError("system D-Bus subscriber is closed")
        self._serial += 1
        serial = self._serial
        try:
            sock.sendall(_dbus_pack_call(serial, dest, path, iface, member, sig, body))
        except OSError as exc:
            self.disconnected = self.disconnected or f"system D-Bus send failed ({exc})"
            raise RuntimeError(self.disconnected) from exc
        while True:
            endian, msg_type, fields, rbody = self._read_one()
            if msg_type in (2, 3) and fields.get(5) == serial:
                return endian, msg_type, fields, rbody
            if self.disconnected is not None:
                raise RuntimeError(f"system D-Bus disconnected during {iface}.{member}: {self.disconnected}")

    def subscribe(self) -> None:
        """Authenticate on the system bus, install JobRemoved/disconnect matches, and call Manager.Subscribe()."""
        if self._sock is None:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.connect(self._socket_path)
            except BaseException:
                sock.close()
                raise
            self._sock = sock
        sock = self._sock
        uid_hex = str(os.geteuid()).encode("ascii").hex().encode("ascii")
        sock.sendall(b"\x00AUTH EXTERNAL " + uid_hex + b"\r\n")
        auth_line = bytearray()
        while not auth_line.endswith(b"\r\n"):
            chunk = sock.recv(1)
            if not chunk:
                raise RuntimeError("system D-Bus closed during SASL EXTERNAL auth")
            if len(auth_line) >= 4096:
                raise RuntimeError("system D-Bus SASL EXTERNAL reply exceeded 4096 bytes")
            auth_line.extend(chunk)
        if not auth_line.startswith(b"OK "):
            detail = bytes(auth_line).decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"system D-Bus SASL EXTERNAL auth refused: {detail!r}")
        sock.sendall(b"BEGIN\r\n")

        _e, mtype, fields, _b = self._call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "Hello",
        )
        if mtype != 2:
            raise RuntimeError(f"system D-Bus Hello failed: {fields.get(4)!r}")

        for rule in (_DBUS_JOB_REMOVED_MATCH, _DBUS_SYSTEMD_OWNER_MATCH):
            body = bytearray()
            _dbus_enc_str(body, rule)
            _e, mtype, fields, _b = self._call(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "AddMatch",
                "s",
                bytes(body),
            )
            if mtype != 2:
                raise RuntimeError(f"system D-Bus AddMatch failed: {fields.get(4)!r}")

        _e, mtype, fields, _b = self._call(
            "org.freedesktop.systemd1",
            "/org/freedesktop/systemd1",
            "org.freedesktop.systemd1.Manager",
            "Subscribe",
        )
        if mtype != 2:
            raise RuntimeError(f"systemd Manager.Subscribe failed: {fields.get(4)!r}")
        self._subscribed = True
        if self.disconnected is not None:
            raise RuntimeError(f"system D-Bus disconnected during subscribe: {self.disconnected}")

    def _drain_buffered(self, job_path: str) -> None:
        sock = self._sock
        if sock is None:
            return
        while (
            job_path not in self.kept_results
            and self.disconnected is None
            and select.select([sock], [], [], 0.0)[0]
        ):
            self._read_one()

    def _get_job_live(self, job_path: str) -> bool:
        body = bytearray()
        _dbus_enc_str(body, "org.freedesktop.systemd1.Job")
        _dbus_enc_str(body, "State")
        _e, mtype, fields, _b = self._call(
            "org.freedesktop.systemd1",
            job_path,
            "org.freedesktop.DBus.Properties",
            "Get",
            "ss",
            bytes(body),
        )
        if mtype == 2:
            return True
        err_name = str(fields.get(4) or "")
        if err_name == "org.freedesktop.DBus.Error.UnknownObject":
            return False
        raise RuntimeError(f"systemd Properties.Get(State) failed for {job_path}: {err_name}")

    def wait_for_job(self, job_path: str) -> str:
        """Wait for ``JobRemoved`` on this pre-subscribed connection; fail closed on non-done, unseen-gone, or disconnect."""
        if job_path not in self.kept_results:
            self._drain_buffered(job_path)
        if job_path in self.kept_results:
            result = self.kept_results[job_path]
            if result != "done":
                raise RuntimeError(f"StartTransientUnit job {job_path} finished with {result!r}")
            return result
        if self.disconnected is not None:
            raise RuntimeError(f"systemd D-Bus disconnected before JobRemoved for {job_path}: {self.disconnected}")

        # Ordered FIFO barrier on the same subscribed D-Bus connection: any JobRemoved emitted
        # before systemd processes Properties.Get arrives strictly ahead of its reply.
        is_live = self._get_job_live(job_path)
        if job_path in self.kept_results:
            result = self.kept_results[job_path]
            if result != "done":
                raise RuntimeError(f"StartTransientUnit job {job_path} finished with {result!r}")
            return result
        if self.disconnected is not None:
            raise RuntimeError(f"systemd D-Bus disconnected before JobRemoved for {job_path}: {self.disconnected}")
        if not is_live:
            raise RuntimeError(f"StartTransientUnit job {job_path} ended without JobRemoved signal")

        while job_path not in self.kept_results and self.disconnected is None:
            self._read_one()
        if job_path in self.kept_results:
            result = self.kept_results[job_path]
            if result != "done":
                raise RuntimeError(f"StartTransientUnit job {job_path} finished with {result!r}")
            return result
        raise RuntimeError(f"systemd D-Bus disconnected before JobRemoved for {job_path}: {self.disconnected}")

    def close(self) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            if self._subscribed and self.disconnected is None:
                try:
                    self._call(
                        "org.freedesktop.systemd1",
                        "/org/freedesktop/systemd1",
                        "org.freedesktop.systemd1.Manager",
                        "Unsubscribe",
                    )
                except (OSError, RuntimeError):
                    pass
        finally:
            self._subscribed = False
            self._sock = None
            sock.close()


def wait_job_removed(
    job_path: str,
    *,
    subscriber: Any = None,
    subscriber_factory: Callable[[], Any] | None = None,
) -> str:
    """Wait on ``JobRemoved`` over an unprivileged subscribed D-Bus connection with zero polling or deadlines."""
    owned = subscriber is None
    active = (subscriber_factory or SystemdJobSubscriber)() if owned else subscriber
    try:
        if owned:
            active.subscribe()
        result = active.wait_for_job(job_path)
        if result != "done":
            raise RuntimeError(f"StartTransientUnit job {job_path} finished with {result!r}")
        return result
    finally:
        if owned:
            active.close()


# @beacon[
#   id=opc-neon-host@spawn_in_transient_scope,
#   slice_labels=opc-neon-host,opc-session-lifecycle,
#   kind=ast,
#   comment=Gate one Neon child before native exec, subscribe to system D-Bus JobRemoved before privileged StartTransientUnit under engine-room.slice, require the returned job to finish done and attest /proc/<pid>/cgroup before releasing the gate. Return child and attested run_scope for record_process; no polling or busctl timeout. Failed starts kill and reap any child; before_process_ran distinguishes failures proved before native exec.,
# ]
def spawn_in_transient_scope(
    argv: list[str],
    *,
    scope_unit: str,
    cwd: str | os.PathLike[str],
    env: dict[str, str],
    stdin: int,
    stdout: int,
    stderr: int,
    pass_fds: Sequence[int] = (),
    parent_slice: str = NEON_PARENT_SLICE,
    proc: Path = PROC,
    busctl_runner: Callable[..., Any] | None = None,
    job_waiter: Callable[[str], str] | None = None,
    job_subscriber_factory: Callable[[], Any] | None = None,
    popen_factory: Callable[..., Any] | None = None,
    use_exec_gate: bool = True,
) -> tuple[subprocess.Popen[Any], str]:
    """Place Neon child in its static-parent scope before exec; kill and reap failed starts without a deadline."""
    gate_r: int | None = None
    gate_w: int | None = None
    child: subprocess.Popen[Any] | None = None
    gate_released = False
    try:
        popen = popen_factory or subprocess.Popen
        if use_exec_gate:
            gate_r, gate_w = os.pipe()
            os.set_inheritable(gate_r, True)
            gate_script = (
                "import os, sys; fd = int(sys.argv[1]); "
                "b = os.read(fd, 1); os.close(fd); "
                "sys.exit(1) if not b else os.execvpe(sys.argv[2], sys.argv[2:], os.environ)"
            )
            spawn_argv = [sys.executable, "-B", "-c", gate_script, str(gate_r), *argv]
            child_pass_fds = (*pass_fds, gate_r)
        else:
            spawn_argv = list(argv)
            child_pass_fds = tuple(pass_fds)

        child = popen(
            spawn_argv,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
            close_fds=True,
            pass_fds=child_pass_fds,
        )
        if gate_r is not None:
            os.close(gate_r)
            gate_r = None

        busctl_argv = build_start_transient_unit_argv(scope_unit, child.pid, parent_slice=parent_slice)
        runner = busctl_runner or subprocess.run
        subscriber = None if job_waiter is not None else (job_subscriber_factory or SystemdJobSubscriber)()
        try:
            if subscriber is not None:
                # Subscribe BEFORE StartTransientUnit so fast local scope completion cannot outrun JobRemoved.
                subscriber.subscribe()
            res = runner(busctl_argv, capture_output=True, text=True, check=False)
            if getattr(res, "returncode", 1) != 0:
                err_msg = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
                raise RuntimeError(f"StartTransientUnit failed (rc={getattr(res, 'returncode', None)}): {err_msg}")

            raw_stdout = getattr(res, "stdout", "") or ""
            job_path = parse_start_transient_job_path(raw_stdout)
            if job_path is None:
                raise RuntimeError(f"StartTransientUnit returned no job path: {raw_stdout.strip()!r}")

            if subscriber is not None:
                wait_res = wait_job_removed(job_path, subscriber=subscriber)
            else:
                assert job_waiter is not None
                wait_res = job_waiter(job_path)
            if wait_res != "done":
                raise RuntimeError(f"StartTransientUnit JobRemoved returned {wait_res!r} for {job_path}")
        finally:
            if subscriber is not None:
                subscriber.close()

        attested_scope = read_attested_run_scope(
            child.pid,
            scope_unit=scope_unit,
            parent_slice=parent_slice,
            proc=proc,
        )
        if attested_scope is None:
            raise RuntimeError(
                f"StartTransientUnit scope {parent_slice}/{scope_unit} not attested in "
                f"{Path(proc) / str(child.pid) / 'cgroup'}"
            )
        if gate_w is not None:
            gate_released = True
            os.write(gate_w, b"\x01")
            os.close(gate_w)
            gate_w = None
        return (child, attested_scope)
    except BaseException as exc:
        if gate_r is not None:
            try:
                os.close(gate_r)
            except OSError:
                pass
        if gate_w is not None:
            try:
                os.close(gate_w)
            except OSError:
                pass
        reaped_before_exec = False
        if child is not None:
            if child.poll() is None:
                try:
                    child.kill()
                except OSError:
                    pass
                child.wait()
            reaped_before_exec = use_exec_gate and not gate_released
        else:
            reaped_before_exec = (popen_factory is None) or (use_exec_gate and not gate_released)
        if reaped_before_exec:
            setattr(exc, "before_process_ran", True)
        raise


# @beacon[
#   id=opc-neon-host@build_launch,
#   slice_labels=opc-neon-host,opc-runtime-compat,
#   kind=ast,
#   comment=Build the official ACP frontend in a cleaned private generation environment with optional repeatable --add-dir flags, Workflowy HTTP MCP, and the existing tracked agy_context_mcp.py entry point; pass its exact I-3 execution, generation and binding explicitly to the context server, with no generated script or host context RPC.,
# ]
def build_launch(
    *,
    execution_id: str,
    generation: int,
    run_dir: str | os.PathLike[str],
    host_socket: str | os.PathLike[str],
    binding: str,
    add_dirs: Sequence[str] = (),
) -> dict[str, Any]:
    """Build the ACP command (with repeatable --add-dir flags) and explicit I-3 environment for the tracked Room-backed context adapter."""
    from .launch import _resolve_bearer, resolve_workflowy_endpoint
    import service_env

    env, dropped = service_env.child_environment(os.environ)
    removed = list(dropped)
    for name in _QUOTA_STRIP_ENV:
        if name in env:
            env.pop(name)
            removed.append(name)
    env["AGY_CLI_AUTO_COMPACT_OVERRIDE"] = "100%"
    env["AGY_CONTEXT_EXECUTION_ID"] = execution_id
    env["AGY_CONTEXT_GENERATION"] = str(generation)
    env["AGY_CONTEXT_BINDING"] = binding
    env["AGY_CONTEXT_HOST_SOCKET"] = str(host_socket)
    env["AGY_SCRIPTS"] = str(SCRIPTS)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    endpoint = resolve_workflowy_endpoint()
    url = endpoint["url"]
    bearer = _resolve_bearer(env)
    run_path = Path(run_dir)
    context_script = Path(__file__).resolve().parent.parent / "agy_context_mcp.py"
    if not context_script.is_file():
        raise FileNotFoundError(context_script)
    servers = [
        {
            "type": "http",
            "name": "workflowy",
            "url": url,
            "headers": [{"name": "Authorization", "value": "Bearer " + bearer}],
        },
        {
            "name": "context",
            "command": sys.executable,
            "args": ["-B", str(context_script)],
            "env": [
                {"name": name, "value": env[name]}
                for name in ("AGY_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_GENERATION", "AGY_CONTEXT_BINDING")
            ],
        },
    ]
    native_log = str(run_path / "native-acp.log")
    argv = [
        CLI,
        "acp",
        "--process-per-session",
        "--dangerously-skip-permissions",
        "--log-file",
        native_log,
    ]
    for extra_dir in add_dirs:
        argv.extend(["--add-dir", str(extra_dir)])
    return {
        "argv": argv,
        "env": env,
        "mcp_servers": servers,
        "workflowy_url": url,
        "workflowy_bearer": bearer,
        "native_log_path": native_log,
        "removed_env_names": sorted(removed),
    }


def _quota_projection(value: Any) -> Any:
    """Keep public quota containers and scalar fields only; never credentials, tokens, or email addresses."""
    scalar_fields = {
        "status",
        "name",
        "label",
        "title",
        "id",
        "type",
        "window",
        "plan_tier",
        "remaining_fraction",
        "remaining_amount",
        "reset_time",
        "reset_in_seconds",
        "disabled",
    }
    if isinstance(value, list):
        return [_quota_projection(row) for row in value if isinstance(row, (dict, list))]
    if not isinstance(value, dict):
        return None
    return {
        key: _quota_projection(item) if isinstance(item, (dict, list)) else item
        for key, item in value.items()
        if key.lower()
        not in {
            "token",
            "access_token",
            "refresh_token",
            "credentials",
            "authorization",
            "password",
            "secret",
            "path",
            "content",
            "email",
            "id_token_email",
        }
        and (isinstance(item, (dict, list)) or key in scalar_fields)
    }


def _find_error_info(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        at_type = obj.get("@type")
        if (
            isinstance(at_type, str)
            and "google.rpc.ErrorInfo" in at_type
            and obj.get("reason") == "VALIDATION_REQUIRED"
        ):
            meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
            url = meta.get("validation_url") or obj.get("validation_url")
            url = url if isinstance(url, str) and url.startswith(("https://", "http://")) else None
            domain = obj.get("domain") if isinstance(obj.get("domain"), str) else None
            return {"reason": "VALIDATION_REQUIRED", "domain": domain, "validation_url": url}
        for val in obj.values():
            found = _find_error_info(val)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_error_info(item)
            if found is not None:
                return found
    return None


def _extract_validation_required(*texts: Any) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    for text in texts:
        if not isinstance(text, str) or "ErrorInfo" not in text:
            continue
        pos = 0
        while True:
            idx = text.find("{", pos)
            if idx < 0:
                break
            try:
                parsed, end = decoder.raw_decode(text, idx)
            except ValueError:
                pos = idx + 1
                continue
            found = _find_error_info(parsed)
            if found is not None:
                return found
            pos = max(end, idx + 1)
    return None


def _wait_quota_process(proc: Any, log_path: Path, timeout: float) -> tuple[int, str, str, str, bool]:
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            proc.kill()
        except OSError:
            pass
        stdout, stderr = proc.communicate()
    log_text = ""
    try:
        if log_path.is_file():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        log_text = ""
    return (int(proc.returncode), stdout or "", stderr or "", log_text, timed_out)


def _pgrp_empty(pid: int | None) -> bool:
    """True iff process group ``pid`` has no remaining members (ESRCH)."""
    if pid is None or pid <= 0:
        return True
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError as exc:
        return exc.errno == errno.ESRCH
    return False


def _prove_neon_drain(
    pid: int | None,
    run_scope: str | None,
    boot_id: str | None,
    *,
    boot_id_path: Path,
    cgroup_root: Path,
) -> tuple[bool, str | None]:
    """Own the shared process-group and recorded-scope proof for Neon drain."""
    if not _pgrp_empty(pid):
        return False, "pgrp_not_empty"
    if run_scope is not None:
        scope_state = census.scope_emptied(
            run_scope, recorded_boot_id=boot_id,
            boot_id_path=boot_id_path, cgroup_root=cgroup_root,
        )
        if scope_state != "emptied":
            return False, f"scope_{scope_state}"
    return True, None


# @beacon[
#   id=opc-neon-host@agy_attach_blockers,
#   slice_labels=opc-neon-host,opc-session-lifecycle,
#   kind=ast,
#   comment=Expected-generation Neon attach precheck using strictly I-9 read_process and kernel boot_id proof (zero owner.lock flock probe): never judges a newly written pid-less generation row and distinguishes admitted live_replacement from non-replacement or stale generation.,
# ]
def agy_attach_blockers(
    row: Mapping[str, Any],
    *,
    expect_generation: int,
    live_replacement: bool = False,
    current_boot_id: str | None = None,
    cutover_boot_id: str | None = None,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> dict[str, Any]:
    """Judge explicit ``expect_generation = g`` strictly via I-9 ``read_process`` and boot_id proof.

    Returns ``{"ok": bool, "code": str | None, "detail": str | None, "g_state": str,
    "ended_on_later_boot": bool, "witness": dict | None}``.
    Never probes ``owner.lock`` and never reads a newly written pid-less ``g + 1`` row as ``g``.
    """
    if isinstance(expect_generation, bool) or not isinstance(expect_generation, int) or expect_generation < 1:
        return {
            "ok": False,
            "code": "invalid_generation",
            "detail": "expect_generation must be a positive integer",
            "g_state": "not known",
            "ended_on_later_boot": False,
            "witness": None,
        }
    if row.get("purge_state") == "purged":
        return {
            "ok": False,
            "code": "session_deleted",
            "detail": f"session {row.get('id')!r} is deleted",
            "g_state": "not known",
            "ended_on_later_boot": False,
            "witness": None,
        }
    if row.get("generation") != expect_generation:
        return {
            "ok": False,
            "code": "stale_generation",
            "detail": f"expected generation {expect_generation}, stored generation is {row.get('generation')!r}",
            "g_state": "not known",
            "ended_on_later_boot": False,
            "witness": None,
        }

    eff_boot = current_boot_id if current_boot_id is not None else _read_boot_id(Path(boot_id_path))
    if eff_boot is None:
        return {
            "ok": False,
            "code": "boot_id_unreadable",
            "detail": "kernel boot_id is unreadable",
            "g_state": "not known",
            "ended_on_later_boot": False,
            "witness": None,
        }

    g = expect_generation
    g_boot_id = row.get("boot_id")
    g_drained = row.get("drained_generation")
    g_witness: dict[str, Any] | None = (
        {"pid": int(row["pid"]), "pid_start": int(row["pid_start"]), "boot_id": str(g_boot_id)}
        if row.get("pid") is not None and row.get("pid_start") is not None and isinstance(g_boot_id, str)
        else None
    )

    ended_on_later_boot = False
    if isinstance(g_boot_id, str) and g_boot_id.strip():
        ended_on_later_boot = eff_boot != g_boot_id.strip()
    elif g_drained is None and isinstance(cutover_boot_id, str) and cutover_boot_id.strip():
        ended_on_later_boot = eff_boot != cutover_boot_id.strip()

    if g_witness is not None:
        if ended_on_later_boot:
            g_state = "gone"
        else:
            g_state = read_process(
                g_witness["pid"],
                g_witness["pid_start"],
                g_witness["boot_id"],
                proc=proc,
                boot_id_path=boot_id_path,
            )
    elif g_drained == g or ended_on_later_boot:
        g_state = "gone"
    else:
        g_state = "not known"

    if g_state == "not known" and not ended_on_later_boot:
        return {
            "ok": False,
            "code": "frontend_not_known",
            "detail": f"generation {g} frontend process state is not known on same boot",
            "g_state": g_state,
            "ended_on_later_boot": False,
            "witness": g_witness,
        }
    if g_state == "alive" and not live_replacement:
        return {
            "ok": False,
            "code": "frontend_alive",
            "detail": f"generation {g} frontend is alive; live_replacement=True required",
            "g_state": g_state,
            "ended_on_later_boot": False,
            "witness": g_witness,
        }
    if g_state == "gone" and g_drained != g and not ended_on_later_boot:
        return {
            "ok": False,
            "code": "generation_end_not_known",
            "detail": f"generation {g} is not drained on same boot",
            "g_state": g_state,
            "ended_on_later_boot": False,
            "witness": g_witness,
        }

    return {
        "ok": True,
        "code": None,
        "detail": None,
        "g_state": g_state,
        "ended_on_later_boot": ended_on_later_boot,
        "witness": g_witness,
    }


# @beacon[
#   id=opc-neon-host@_drain_spool_file_to_eof,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Replay unread Neon spool frames with Native process=None for existing non-resident live replacement. Require a present non-short spool, project exact prompt replies and context facts without activity or permission acts, and commit an uncommitted final end after trailing-line projection.,
# ]
def _drain_spool_file_to_eof(
    runtime: "Runtime",
    execution_id: str,
    generation: int,
    spool_path: str,
    start_offset: int,
) -> int:
    """Replay every unread line through Native's shared projector before proving drain."""
    path = Path(spool_path)
    if not path.is_file():
        raise FileNotFoundError(spool_path)
    session = Native(
        runtime, sid=_session_key(execution_id), execution_id=execution_id,
        generation=generation, process=None, spool_path=spool_path,
        run_dir=str(path.parent), input_stream_known=False,
    )
    offset = start_offset
    uncommitted = False
    with path.open("rb") as source:
        if source.seek(0, os.SEEK_END) < start_offset:
            raise channels.ShortFile("native spool is shorter than its committed read_offset")
        source.seek(start_offset)
        for raw in source:
            end_offset = offset + len(raw)
            try:
                frame = json.loads(raw.decode("utf-8"))
            except (UnicodeError, ValueError):
                frame = None
            if isinstance(frame, dict):
                uncommitted = not session._project_frame(frame, end_offset)
            else:
                uncommitted = True
            offset = end_offset
    if uncommitted:
        session._record_output_commit(offset)
    return offset


# @beacon[
#   id=opc@AntigravityNative,
#   slice_labels=opc-claude-seats,opc-neon-host,
#   kind=ast,
#   comment=Own one Neon ACP generation over zero-buffered FIFO channels backed strictly by engine.sqlite3: setup confirms immutable sessions.model once, I-12 steers use native overlapping prompts while explicit queues wait for recorded replies, and stdout/exited commit read_offset, exact request-id replies, and scope-verified drained_generation under R32-1 without a resident prompt shadow.,
# ]
class Native:
    """In-memory OS-process owner for one live Neon generation backed strictly by engine.sqlite3."""

    def __init__(
        self,
        runtime: "Runtime",
        *,
        sid: str,
        execution_id: str,
        generation: int,
        process: channels.Process | None,
        spool_path: str,
        run_dir: str,
        run_scope: str | None = None,
        engine_session_id: str | None = None,
        boot_id: str | None = None,
        requested_model: str | None = None,
        requested_effort: str | None = None,
        system_prompt: str = "",
        cwd: str | None = None,
        binding: str | None = None,
        input_stream_known: bool = True,
        adopted: bool = False,
        proc: Path = PROC,
        boot_id_path: Path = BOOT_ID_PATH,
        cgroup_root: Path = _CGROUP_ROOT,
    ) -> None:
        self.runtime = runtime
        self.host = runtime.host
        self.sid = sid
        self.execution_id = execution_id
        self.generation = int(generation)
        self.process = process
        self.spool_path = str(spool_path)
        self.run_dir = str(run_dir)
        self.run_scope = run_scope
        self.engine_session_id = engine_session_id
        self.boot_id = boot_id
        self.requested_model = requested_model
        self.requested_effort = requested_effort
        self.system_prompt = system_prompt
        self.cwd = cwd
        self.binding = binding
        self.input_stream_known = bool(input_stream_known)
        self.adopted = bool(adopted)
        self.proc = Path(proc)
        self.boot_id_path = Path(boot_id_path)
        self.cgroup_root = Path(cgroup_root)

        self.setup_complete = False
        self.closing = False
        self.ready = asyncio.Event()
        self.drained_event = asyncio.Event()
        self.command_lock = asyncio.Lock()
        self.hook_lock = threading.Lock()

        self.writes: asyncio.Queue[Any] = asyncio.Queue()
        self.writer_busy = False
        self.writer_idle = asyncio.Event()
        self.writer_idle.set()
        self.current_write: dict[str, Any] | None = None

        self.tasks: list[asyncio.Task[Any]] = []
        self.pending: dict[str, asyncio.Future[Any]] = {}
        self.control_rpcs: set[str] = set()
        self._replaying_load = False
        self._recorded_transcript_path: str | None = None
        self.reader_error: str | None = None

    async def start_io(self) -> None:
        """Activate verified pidfd observation and launch writer, stdout, stderr, and exit tasks."""
        self.process.start()
        if self.input_stream_known:
            try:
                await self.process.connect()
            except OSError:
                self.process.stdin.close()
        self.tasks = [
            asyncio.create_task(self.writer()),
            asyncio.create_task(self.stdout()),
            asyncio.create_task(self.stderr()),
            asyncio.create_task(self.exited()),
        ]

    def drain_queued_as_not_written(self) -> None:
        """Resolve every queued, not-yet-started prompt write as ``not_written`` on host shutdown."""
        kept: list[Any] = []
        while not self.writes.empty():
            try:
                item = self.writes.get_nowait()
            except asyncio.QueueEmpty:
                break
            if isinstance(item, dict) and item.get("kind") == "prompt":
                fut = item.get("future")
                if fut is not None and not fut.done():
                    fut.set_result(
                        {
                            "status": "not_written",
                            "code": "host_exiting",
                            "detail": "host began shutdown before queued prompt started writing",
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

    async def rpc(self, method: str, params: dict[str, Any], *, rpc_id: str | None = None) -> Any:
        """Send one ACP setup/control JSON-RPC frame and await its correlated response directly."""
        from .host import SendBusy

        if self.reader_error is not None:
            raise SendBusy("reader_failed", self.reader_error)
        if self.process is None or self.process.returncode is not None:
            raise SendBusy("process_gone", "native process has exited")
        identity = rpc_id or str(uuid.uuid4())
        frame = {"jsonrpc": "2.0", "id": identity, "method": method, "params": params}
        raw = (_canonical(frame) + "\n").encode("utf-8")
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[identity] = fut
        self.control_rpcs.add(identity)
        self.writes.put_nowait({"kind": "rpc", "rpc_id": identity, "data": raw})
        try:
            return await fut
        finally:
            self.pending.pop(identity, None)

    async def ensure_choices(self, opened: Mapping[str, Any]) -> str | None:
        """Verify ``session/set_config_option`` readback and commit immutable ``sessions.model`` once (U3-P1)."""
        advertised = {
            opt.get("id"): opt
            for opt in (opened.get("configOptions") or [])
            if isinstance(opt, Mapping) and isinstance(opt.get("id"), str)
        }
        wanted_pairs: list[tuple[str, str]] = []
        if isinstance(self.requested_model, str) and self.requested_model.strip():
            wanted_pairs.append(("model", self.requested_model.strip()))
        if isinstance(self.requested_effort, str) and self.requested_effort.strip():
            wanted_pairs.append(("thought_level", self.requested_effort.strip()))

        for key, wanted in wanted_pairs:
            option = advertised.get(key)
            if not option or wanted not in [item.get("value") for item in (option.get("options") or [])]:
                raise RuntimeError(f"native config does not advertise requested {key}: {wanted}")
            result = await self.rpc(
                "session/set_config_option",
                {"sessionId": self.engine_session_id, "configId": key, "value": wanted},
            )
            actual = {
                item.get("id"): item
                for item in ((result or {}).get("configOptions") or [])
                if isinstance(item, Mapping) and isinstance(item.get("id"), str)
            }
            if actual.get(key, {}).get("currentValue") != wanted:
                raise RuntimeError(f"native {key} setter lacks matching applied config readback")
            advertised = actual

        applied_model = advertised.get("model", {}).get("currentValue")
        if isinstance(applied_model, str) and applied_model.strip():
            import oc_backend

            canonical_applied = oc_backend.canonical_model_id("antigravity", applied_model.strip())
            engine_store = self.host.engine_store
            if engine_store is not None:
                with engine_store.write("state") as tx:
                    session_writers.confirm_model(
                        tx,
                        session=self.execution_id,
                        generation=self.generation,
                        model=canonical_applied,
                    )
            self.confirmed_canonical_model = canonical_applied
            return canonical_applied
        return None

    async def setup_acp(
        self,
        *,
        origin_op: str = "launch",
        cwd: str,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        source_engine_session_id: str | None = None,
    ) -> str:
        """Run ACP ``initialize``, session open/fork/resume/load, and immutable ``ensure_choices``."""
        initialized = await self.rpc(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                "clientInfo": {"name": "Engine Room native host", "version": "1"},
            },
        )
        meta_payload = {
            "antigravity": {
                "eagerMcpServers": [s["name"] for s in mcp_servers if isinstance(s, Mapping) and "name" in s],
                "systemPrompt": {"append": self.system_prompt},
            }
        }
        if origin_op == "fork":
            if not source_engine_session_id:
                raise RuntimeError("fork requires source_engine_session_id")
            opened = await self.rpc(
                "session/fork",
                {
                    "sessionId": source_engine_session_id,
                    "cwd": cwd,
                    "mcpServers": list(mcp_servers),
                    "_meta": meta_payload,
                },
            )
            native_sid = (opened or {}).get("sessionId")
            if not isinstance(native_sid, str) or not native_sid or native_sid == source_engine_session_id:
                raise RuntimeError("native session/fork did not return a distinct child conversation identity")
            self.engine_session_id = native_sid
        elif origin_op in ("resume", "load"):
            expected_sid = self.engine_session_id
            if not isinstance(expected_sid, str) or not expected_sid:
                raise RuntimeError(f"{origin_op} requires engine_session_id")
            if origin_op == "load":
                self._replaying_load = True
            try:
                opened = await self.rpc(
                    f"session/{origin_op}",
                    {
                        "sessionId": expected_sid,
                        "cwd": cwd,
                        "mcpServers": list(mcp_servers),
                        "_meta": meta_payload,
                    },
                )
            finally:
                self._replaying_load = False
            returned = (opened or {}).get("sessionId")
            if returned is not None and returned != expected_sid:
                raise RuntimeError(f"native session/{origin_op} returned a different conversation identity")
            native_sid = expected_sid
        else:
            opened = await self.rpc(
                "session/new",
                {"cwd": cwd, "mcpServers": list(mcp_servers), "_meta": meta_payload},
            )
            native_sid = (opened or {}).get("sessionId")
            if not isinstance(native_sid, str) or not native_sid:
                raise RuntimeError("native session/new response has no sessionId")
            self.engine_session_id = native_sid

        if self.host.engine_store is not None and self.engine_session_id:
            with self.host.engine_store.write("state") as tx:
                tx.execute(
                    """UPDATE sessions
                       SET engine_session_id = CASE WHEN engine_session_id IS NULL THEN ? ELSE engine_session_id END
                       WHERE id = ? AND generation = ?""",
                    (self.engine_session_id, self.execution_id, self.generation),
                )

        if isinstance(opened, Mapping):
            await self.ensure_choices(opened)
        self.setup_complete = True
        self.ready.set()
        return self.engine_session_id or ""

    def _check_store_send_row(
        self,
        *,
        message_id: int,
        native_id_val: str,
        witness: Mapping[str, Any],
    ) -> tuple[str, str] | None:
        """Validate the claimed I-12 row; only its explicit queue delivery waits for prior prompt replies."""
        engine_store = self.host.engine_store
        if engine_store is None:
            return ("engine_store_unavailable", "engine.sqlite3 store is not configured")
        with engine_store.read_snapshot() as snap:
            srows = snap.read(
                "SELECT generation, pid, engine, live_state, stop_act_generation FROM sessions WHERE id = ?",
                (self.execution_id,),
            )
            if not srows:
                return ("no_session_row", f"session {self.execution_id!r} has no row in engine.sqlite3")
            srow = srows[0]
            from .host import _session_deleted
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

            mrows = snap.read(
                """SELECT state, passed_to, native_id, generation, marked_at,
                          claim_pid, claim_start, claim_boot, delivery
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
            if mrow["delivery"] == "queue":
                unreplied = snap.read(
                    """SELECT id, native_id FROM messages
                       WHERE passed_to = ? AND generation = ? AND state = 'passed' AND replied_at IS NULL
                       LIMIT 1""",
                    (self.execution_id, self.generation),
                )
                if unreplied:
                    return (
                        "prompt_open",
                        f"prior message M-{unreplied[0]['id']} on generation {self.generation} has no replied_at yet",
                    )
        return None

    # @beacon[
    #   id=opc-manager@Native.send,
    #   slice_labels=opc-manager,opc-claude-seats,opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=I-12 Neon write-and-answer: refuses reader_failed immediately and at the synchronous pre-write guard. Preserve delivery and passing-row witness validation, overlapping steering, the explicit queue's outstanding-reply hold and written only after zero-buffered FIFO drain; no prompt shadow or host receipts.,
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
    ) -> dict[str, Any]:
        """Write one I-12 ACP prompt; native steering may overlap a prior prompt RPC."""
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
        if not self.setup_complete or not self.ready.is_set():
            return {"status": "refused", "code": NATIVE_NOT_READY, "detail": "Neon session setup is not ready"}
        store_err = self._check_store_send_row(
            message_id=message_id,
            native_id_val=native_id,
            witness=witness,
        )
        if store_err is not None:
            return {"status": "refused", "code": store_err[0], "detail": store_err[1]}

        # A second session/prompt natively steers the running turn; explicit queue is held by the Store check.
        frame = {
            "jsonrpc": "2.0",
            "id": native_id,
            "method": "session/prompt",
            "params": {
                "sessionId": self.engine_session_id,
                "prompt": [{"type": "text", "text": text}],
            },
        }
        frame_bytes = (_canonical(frame) + "\n").encode("utf-8")

        def pre_write_guard() -> tuple[str, str] | None:
            if self.reader_error is not None:
                return ("reader_failed", self.reader_error)
            if self.host.stopping:
                return ("host_exiting", "host began shutdown before write")
            if not self.input_stream_known:
                return ("input_stream_not_known", "input stream framing is not known")
            if self.closing or self.process is None or self.process.returncode is not None:
                return ("session_closing", "session closed or exited before write")
            if not self.setup_complete or not self.ready.is_set():
                return (NATIVE_NOT_READY, "Neon session not ready at write guard")
            return self._check_store_send_row(
                message_id=message_id,
                native_id_val=native_id,
                witness=witness,
            )

        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.writes.put_nowait(
            {
                "kind": "prompt",
                "data": frame_bytes,
                "guard": pre_write_guard,
                "future": fut,
                "message_id": message_id,
                "native_id": native_id,
                "delivery": delivery,
            }
        )
        return await fut

    # @beacon[
    #   id=opc-neon-host@Native.writer,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Sole zero-buffered FIFO stdin writer for a Neon generation: runs synchronous pre_write_guard with zero awaits before stdin.write, answers written only once drain() finishes, stdin_ended_mid_frame on broken pipe, and not_written on host shutdown.,
    # ]
    async def writer(self) -> None:
        """Drain Neon stdin frames sequentially over the zero-buffered FIFO."""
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
                if self.host.stopping and kind == "prompt":
                    if fut is not None and not fut.done():
                        fut.set_result(
                            {
                                "status": "not_written",
                                "code": "host_exiting",
                                "detail": "host is exiting; queued prompt not started",
                                "message_id": item.get("message_id"),
                                "native_id": item.get("native_id"),
                            }
                        )
                    self.writes.task_done()
                    continue

                guard = item.get("guard")
                if guard is not None:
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
                                "detail": "Neon stdin writer stopped before frame write",
                            }
                        )
                self.writes.task_done()

    def _record_output_commit(
        self,
        new_offset: int,
        *,
        context_tokens: int | None = None,
        context_window: int | None = None,
        context_at: float | None = None,
        neon_replies: Sequence[tuple[str, float | None, str | None]] = (),
        activity_at: float | None = None,
    ) -> dict[str, Any]:
        engine_store = self.host.engine_store
        if engine_store is None:
            return {"updated": False, "neon_replies_updated": 0}
        with engine_store.write("state") as tx:
            return session_writers.record_output(
                tx,
                session=self.execution_id,
                spool_generation=self.generation,
                spool_path=self.spool_path,
                read_offset=new_offset,
                context_tokens=context_tokens,
                context_window=context_window,
                context_at=context_at,
                neon_replies=neon_replies,
                activity_at=activity_at,
                # Native completion remains a separate fact from input coverage.
                turn_ended=bool(neon_replies),
            )

    # @beacon[
    #   id=opc-neon-host@Native._project_frame,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Share ACP fact classification between live two-phase _project_frame_async and synchronous process=None replay. Permission acts occur once before host-db commit-coupled fsync and record_output with typed lock retry; raw neon_replies count before semantic suppression and ready_stops directly schedule the independent original-generation actuator. Live tool and prompt facts carry observation-time activity; replay and chunks fabricate no activity.,
    # ]
    def _project_frame(self, frame: Mapping[str, Any], end_offset: int) -> bool:
        """Project through the shared classifier; process=None replay performs no permission act."""
        output_args, permission_write, control_rpc_reply = self._frame_facts(frame)
        if permission_write is not None:
            self.writes.put_nowait({"kind": "permission", "data": permission_write})
        committed = bool(output_args) or permission_write is not None
        if committed:
            self._record_output_commit(end_offset, **output_args)
        self._resolve_rpc_reply(control_rpc_reply)
        return committed

    async def _project_frame_async(self, frame: Mapping[str, Any], end_offset: int) -> bool | None:
        """Perform the permission act once, retrying only the idempotent durable commit and scheduling ready stops."""
        from .host import _run_db_step_with_lock_retry

        output_args, permission_write, control_rpc_reply = self._frame_facts(frame)
        if permission_write is not None:
            self.writes.put_nowait({"kind": "permission", "data": permission_write})
        committed = bool(output_args) or permission_write is not None
        if committed:
            completed, committed_value = await _run_db_step_with_lock_retry(
                self.host,
                lambda: (self.process.stdout.retained(), self._record_output_commit(end_offset, **output_args)),
                label=f"Neon output {self.execution_id} generation {self.generation}",
            )
            if not completed:
                return None
            _, commit_res = committed_value
            for ready_receipt in (commit_res or {}).get("ready_stops", ()):
                self.host._schedule_ready_stop(ready_receipt)
        self._resolve_rpc_reply(control_rpc_reply)
        return committed

    def _frame_facts(
        self, frame: Mapping[str, Any],
    ) -> tuple[dict[str, Any], bytes | None, tuple[str, bool, Any] | None]:
        """Classify writer arguments, a permission act and a control result without DB work."""
        context_tokens: int | None = None
        context_window: int | None = None
        context_at: float | None = None
        neon_replies: list[tuple[str, float | None, str | None]] = []
        control_rpc_reply: tuple[str, bool, Any] | None = None
        permission_write: bytes | None = None
        activity_at: float | None = None
        live = self.process is not None and not self._replaying_load

        identity = frame.get("id")
        is_response = isinstance(identity, (str, int)) and not isinstance(identity, bool) and (
            "result" in frame or "error" in frame
        )
        if is_response:
            id_str = str(identity)
            if id_str in self.control_rpcs:
                if "error" in frame:
                    control_rpc_reply = (id_str, True, RuntimeError(_canonical(frame["error"])))
                else:
                    control_rpc_reply = (id_str, False, frame.get("result"))
            else:
                # Correlated ACP session/prompt reply (works live and after warm adoption without shadow tables).
                result_obj = frame.get("result")
                has_prompt_reply = (
                    "error" in frame
                    or (isinstance(result_obj, Mapping) and "stopReason" in result_obj)
                )
                if has_prompt_reply:
                    reply_error: str | None = None
                    if "error" in frame:
                        err_val = frame["error"]
                        reply_error = err_val if isinstance(err_val, str) else _canonical(err_val)
                    neon_replies.append((id_str, time.time(), reply_error))
                    if live:
                        activity_at = neon_replies[-1][1]
        elif frame.get("method") == "session/request_permission":
            if live:
                activity_at = time.time()
            params = frame.get("params") if isinstance(frame.get("params"), Mapping) else {}
            options = params.get("options") if isinstance(params.get("options"), list) else []
            allow = next((item for item in options if isinstance(item, Mapping) and item.get("kind") == "allow_once"), None)
            if allow is not None and self.process is not None and self.input_stream_known and not self.host.stopping:
                response = {
                    "jsonrpc": "2.0",
                    "id": identity,
                    "result": {"outcome": {"outcome": "selected", "optionId": allow["optionId"]}},
                }
                permission_write = (_canonical(response) + "\n").encode("utf-8")
        elif frame.get("method") == "session/update" and not self._replaying_load:
            params = frame.get("params") if isinstance(frame.get("params"), Mapping) else {}
            update = params.get("update") if isinstance(params.get("update"), Mapping) else {}
            kind = update.get("sessionUpdate")
            if live and kind in ("tool_call", "tool_call_update"):
                activity_at = time.time()
            if kind == "usage_update":
                size = update.get("size")
                used = update.get("used")
                if type(size) is int and size > 0:
                    context_window = size
                if type(used) is int and used >= 0:
                    context_tokens = used
                if context_window is not None or context_tokens is not None:
                    context_at = time.time()
            elif kind == "config_option_update":
                # Dan [ap:JN7YK8] (2026-12-14 16:07:02 EST) & packet-d33 §3.1:10:
                # Neon sessions.model is the generation's immutable setup receipt written once
                # by ensure_choices before readiness; a later config_option_update writes nothing
                # to sessions.model and holds nothing.
                pass

        output_args = {key: value for key, value in {
            "context_tokens": context_tokens, "context_window": context_window, "context_at": context_at,
            "neon_replies": neon_replies if neon_replies else None, "activity_at": activity_at,
        }.items() if value is not None}
        return output_args, permission_write, control_rpc_reply

    def _resolve_rpc_reply(self, control_rpc_reply: tuple[str, bool, Any] | None) -> None:
        if control_rpc_reply is not None:
            id_str, is_err, payload = control_rpc_reply
            self.control_rpcs.discard(id_str)
            fut = self.pending.pop(id_str, None)
            if fut is not None and not fut.done():
                if is_err:
                    fut.set_exception(payload)
                else:
                    fut.set_result(payload)

    # @beacon[
    #   id=opc-neon-host@Native.stdout,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Tail Neon frames in order with once-only permission acts and commit-coupled fsync plus record_output on host-db. Memory chunks do no fsync or DB work; typed SQLite locks retry until clear or host stopping. Fatal reader errors surface immediately, fail pending RPCs and withhold drain; successful EOF flushes only an uncommitted tail.,
    # ]
    async def stdout(self) -> None:
        """Project ordered lines with off-loop durable commits and visible fatal reader errors."""
        from .host import SendBusy, _run_db_step_with_lock_retry

        buffer = bytearray()
        offset = self.process.stdout.offset
        uncommitted = False
        try:
            while True:
                raw = await self.process.stdout.read(65536)
                if not raw:
                    break
                buffer.extend(raw)
                while b"\n" in buffer:
                    line, _, remainder = buffer.partition(b"\n")
                    buffer[:] = remainder
                    length = len(line) + 1
                    end_offset = offset + length
                    try:
                        frame = json.loads(line.decode("utf-8"))
                    except (UnicodeError, ValueError):
                        frame = None
                    if isinstance(frame, dict):
                        committed = await self._project_frame_async(frame, end_offset)
                        if committed is None:
                            return
                        uncommitted = not committed
                    else:
                        uncommitted = True
                    offset = end_offset
                    self.process.stdout.checkpoint = offset
            if buffer:
                end_offset = offset + len(buffer)
                try:
                    frame = json.loads(bytes(buffer).decode("utf-8"))
                except (UnicodeError, ValueError):
                    frame = None
                if isinstance(frame, dict):
                    committed = await self._project_frame_async(frame, end_offset)
                    if committed is None:
                        return
                    uncommitted = not committed
                else:
                    uncommitted = True
                offset = end_offset
                self.process.stdout.checkpoint = offset
            if uncommitted:
                await _run_db_step_with_lock_retry(
                    self.host,
                    lambda: (self.process.stdout.retained(), self._record_output_commit(offset)),
                    label=f"Neon EOF {self.execution_id} generation {self.generation}",
                )
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            self.reader_error = f"{type(exc).__name__}: {exc}"
            logger.error(
                "Neon stdout reader failed for %s generation %s at offset %s: %s",
                self.execution_id, self.generation, offset, self.reader_error,
            )
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(SendBusy("reader_failed", self.reader_error))
            raise

    async def stderr(self) -> None:
        """Drain stderr.bin to EOF without blocking stdout or exit."""
        while await self.process.stderr.read(65536):
            pass

    # @beacon[
    #   id=opc-neon-host@Native.exited,
    #   slice_labels=opc-neon-host,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Await verified exit and successful readers, then use the sole _prove_neon_drain pgrp and scope proof before record_drained on host-db. Retry typed SQLite locks until clear or host stopping with no cap or mark_stopped write; when completed is True, delegate outside that tx via host.run_db to Host.truncate_superseded_stdout. Retain resident and drain event while retrying, and always release the matching generation in cleanup.,
    # ]
    async def exited(self) -> None:
        """Retain exit ownership through the shared Neon proof and off-loop drain retry."""
        from engine import state as engine_state
        from .host import _run_db_step_with_lock_retry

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
                        "Neon %s reader failed for %s generation %s; drain not recorded: %s: %s",
                        name,
                        self.execution_id,
                        self.generation,
                        type(result).__name__,
                        result,
                    )
        else:
            logger.error(
                "Neon output readers missing for %s generation %s; drain not recorded",
                self.execution_id,
                self.generation,
            )

        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(RuntimeError("Neon process exited before RPC response"))
        self.pending.clear()
        self.control_rpcs.clear()

        try:
            can_mark_drained = readers_ok
            if readers_ok:
                can_mark_drained, _ = _prove_neon_drain(
                    self.process.pid, self.run_scope, self.boot_id,
                    boot_id_path=self.boot_id_path, cgroup_root=self.cgroup_root,
                )

            if can_mark_drained and self.host.engine_store is not None:
                def record_drain() -> bool:
                    with self.host.engine_store.write(engine_state.drain_write_modules()) as tx:
                        return session_writers.record_drained(
                            tx, session=self.execution_id, generation=self.generation,
                        )

                completed, _ = await _run_db_step_with_lock_retry(
                    self.host, record_drain,
                    label=f"Neon drain {self.execution_id} generation {self.generation}",
                )
                if completed:
                    await self.host.run_db(
                        lambda: self.host.truncate_superseded_stdout(self.execution_id)
                    )
        except Exception:
            logger.exception("Neon drain failed for %s generation %s", self.execution_id, self.generation)
            raise
        finally:
            self.writes.put_nowait(None)
            self.drained_event.set()
            if self.runtime.sessions.get(self.sid) is self:
                self.runtime.sessions.pop(self.sid, None)


class Runtime:
    """Neon (Antigravity) runtime attached to Host, operating strictly on engine.sqlite3."""

    def __init__(
        self,
        host: Any,
        *,
        builder: Callable[..., dict[str, Any]] | None = None,
        scope_spawner: Callable[..., Any] | None = None,
        quota_popen: Callable[..., Any] | None = None,
        proc: Path = PROC,
        boot_id_path: Path = BOOT_ID_PATH,
        cgroup_root: Path = _CGROUP_ROOT,
        halt_lock_path: Path | str = DEFAULT_HALT_LOCK,
    ) -> None:
        self.host = host
        self.builder = builder
        self.scope_spawner = scope_spawner
        self.quota_popen = quota_popen
        self.proc = Path(proc)
        self.boot_id_path = Path(boot_id_path)
        self.cgroup_root = Path(cgroup_root)
        self.halt_lock_path = Path(halt_lock_path)
        self.sessions: dict[str, Native] = {}
        self.spawn_lock = asyncio.Lock()
        self._hook_locks: dict[str, threading.Lock] = {}
        self._hook_tasks: set[asyncio.Future[Any]] = set()
        self._hook_thread_futures: set[concurrent.futures.Future[Any]] = set()
        self._active_hook_events: set[asyncio.Event] = set()
        self._conflict_stop_tasks: dict[tuple[str, int], asyncio.Task[Any]] = {}
        self._hook_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="neon-hook",
        )
        if hasattr(host, "health_parts"):
            host.health_parts.append(self.health)

    # @beacon[
    #   id=opc-neon-host@Runtime.health,
    #   slice_labels=opc-neon-host,opc-host-core,
    #   kind=ast,
    #   comment=Advertise Antigravity runtime interface version and supported operations (including neon_gate) into Host.health() via host.health_parts and metrics.py.,
    # ]
    def health(self) -> dict[str, Any]:
        """Return Antigravity runtime capabilities for `Host.health()` and `metrics.py`."""
        return {
            "antigravity_interface": 1,
            "antigravity_operations": list(ANTIGRAVITY_OPERATIONS),
        }

    def _hook_lock_for(self, sid: str) -> threading.Lock:
        lock = self._hook_locks.get(sid)
        if lock is None:
            lock = threading.Lock()
            self._hook_locks[sid] = lock
        return lock

    async def run_hook_thread(self, sid: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run one Neon hook's full disk operation off-loop holding the generation's lock; tracked for drain_and_exit."""
        lock = self._hook_lock_for(sid)

        def _locked() -> Any:
            with lock:
                return fn(*args, **kwargs)

        loop = asyncio.get_running_loop()
        cfut = self._hook_executor.submit(_locked)
        self._hook_thread_futures.add(cfut)
        cfut.add_done_callback(self._hook_thread_futures.discard)
        afut = asyncio.wrap_future(cfut, loop=loop)
        self._hook_tasks.add(afut)
        afut.add_done_callback(self._hook_tasks.discard)
        return await afut

    async def await_hook_threads(self) -> None:
        """Wait without time bound for Neon hook worker threads, active hook handoffs, and keyed conflict stops (U3-P11, R2)."""
        while True:
            loop = asyncio.get_running_loop()
            pending_cfuts = [f for f in list(self._hook_thread_futures) if not f.done()]
            pending_htasks = [t for t in list(self._hook_tasks) if not t.done()]
            pending_events = [e for e in list(self._active_hook_events) if not e.is_set()]
            pending_stops = [t for t in list(self._conflict_stop_tasks.values()) if not t.done()]
            waitables: list[Any] = [
                *(asyncio.wrap_future(f, loop=loop) for f in pending_cfuts),
                *pending_htasks,
                *(e.wait() for e in pending_events),
                *pending_stops,
            ]
            if not waitables:
                break
            await asyncio.gather(*waitables, return_exceptions=True)

    def _schedule_conflict_stop(self, info: Mapping[str, Any]) -> None:
        """Mark the matching live generation closing synchronously and schedule one deduplicated stop_generation task."""
        exec_id = str(info["execution_id"])
        gen = int(info["generation"])
        live = self.sessions.get(_session_key(exec_id))
        if live is not None and live.generation == gen:
            live.closing = True
        key = (exec_id, gen)
        existing = self._conflict_stop_tasks.get(key)
        if existing is not None and not existing.done():
            return

        async def _stop() -> None:
            # Best-effort scheduling courtesy only; NOT a writer.drain() or peer-receipt barrier (Tolerated, Rule 1).
            await asyncio.sleep(0)
            try:
                await close_task.stop_generation(
                    self,
                    exec_id,
                    gen,
                    witness=info["witness"],
                    run_scope=info["run_scope"],
                    recorded_boot_id=info["recorded_boot_id"],
                    reason="close",
                    entry_point="antigravity.hook_conflict",
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                    cgroup_root=self.cgroup_root,
                )
            except Exception:  # noqa: BLE001 — log loudly; never leave unhandled task exception
                logger.exception("conflict stop_generation failed for %s generation %s", exec_id, gen)

        task = asyncio.create_task(_stop())
        self._conflict_stop_tasks[key] = task

        def _discard(done_task: asyncio.Task[Any]) -> None:
            if self._conflict_stop_tasks.get(key) is done_task:
                self._conflict_stop_tasks.pop(key, None)

        task.add_done_callback(_discard)

    def _require_session(self, execution_id: str, generation: int) -> Native:
        from .host import SendBusy

        key = _session_key(execution_id)
        sess = self.sessions.get(key)
        if sess is None:
            raise coded(ValueError(f"no live Neon session for {execution_id!r}"), EXECUTION_NOT_FOUND)
        if isinstance(generation, bool) or not isinstance(generation, int) or sess.generation != generation:
            raise SendBusy(
                "generation_mismatch",
                f"requested generation {generation!r} != current {sess.generation}",
            )
        return sess

    def _make_spawner(self, scope_unit: str) -> Callable[..., Any]:
        if self.scope_spawner is not None:
            return lambda argv, **kw: self.scope_spawner(argv, scope_unit=scope_unit, **kw)
        return lambda argv, **kw: spawn_in_transient_scope(
            argv,
            scope_unit=scope_unit,
            proc=self.proc,
            **kw,
        )

    # @beacon[
    #   id=opc-neon-host@Runtime.launch,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Launch Neon generation 1 with canonical model/effort, private root prompt, always-materialized private workspace hooks (PreInvocation + PreToolUse), and resolved-path --add-dir gating for external/fork cwds (with legacy 5-arg builder compatibility); read host-owned halt.lock preflight outside spawn_lock and SQLite, check neon_gate and forward caller_check, require_seat, eff_preflight and start_args (incl. row and halt_recovery) into sessions.start in one transaction, preserving exclusive kernel-attested job starts, transient-scope spawn, pre-exec versus post-spawn failed-start handling, synchronous ACP setup and cleanup.,
    # ]
    async def launch(
        self,
        *,
        model: str,
        effort: str,
        system_prompt: str = "",
        cwd: str | None = None,
        execution_id: str | None = None,
        native_uuid: str | None = None,
        role: str = "worker",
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
        caller_check: Mapping[str, Any] | None = None,
        require_seat: str | None = None,
        preflight: Mapping[str, Any] | None = None,
        start_args: Mapping[str, Any] | None = None,
        catalog: Mapping[str, Any] | None = None,
        auto_setup: bool = True,
        attested_job_start: bool = False,
        attested_peer: str | None = None,
        _origin_op: str = "launch",
        _source_engine_session_id: str | None = None,
        _native_source: str | None = None,
    ) -> dict[str, Any]:
        """Start Neon generation 1 with atomic caller/required-seat checks and a transient engine-room.slice scope."""
        import model_catalog
        import oc_backend
        from engine import state as engine_state
        from engine.neon_gate import store as neon_gate_store
        from .host import SendBusy

        if self.host.stopping:
            raise SendBusy("host_exiting", "host is exiting; Neon launch refused")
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
        raw_id = execution_id or native_uuid or str(uuid.uuid4())
        sid = _session_key(raw_id)
        exec_id = _execution_id_for(sid)
        if not isinstance(system_prompt, str):
            raise ValueError("system_prompt must be a string")
        bare_model = oc_backend.native_model_arg("antigravity", model)
        canonical_model = oc_backend.canonical_model_id("antigravity", model)
        efforts = model_catalog.canonical_efforts()
        if not isinstance(effort, str) or effort not in efforts:
            raise ValueError(f"effort must be one of {', '.join(efforts)}: {effort!r}")
        if cwd is not None and (not isinstance(cwd, str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir()):
            raise ValueError(f"cwd must be an existing absolute directory: {cwd}")

        eff_preflight: dict[str, Any] = dict(preflight) if isinstance(preflight, Mapping) else {}
        eff_preflight["halt_lock"] = await asyncio.to_thread(
            ops_fillers.read_halt_recovery_preflight,
            self.halt_lock_path,
        )

        async with self.spawn_lock:
            current_boot = _read_boot_id(self.boot_id_path)
            if current_boot is None:
                raise SendBusy("boot_id_unreadable", "kernel boot_id is unreadable; cannot start Neon generation")

            session_dir = private_dir(self.host.root / "antigravity" / sid)
            ws_dir = private_dir(session_dir / "workspace")
            eff_cwd = str(ws_dir) if cwd is None else str(cwd)
            private_ws = ws_dir.resolve(strict=False)
            resolved_cwd = Path(eff_cwd).resolve(strict=False)
            add_dirs: tuple[str, ...] = (str(private_ws),) if resolved_cwd != private_ws else ()
            _materialize_workspace_hooks(session_dir)
            gen_dir = private_dir(session_dir / "g000001")
            spool_path = str(gen_dir / "stdout.bin")
            # D-3: immutable birth system-prompt.txt directly under session_dir (sessions.run_dir), never g000001/.
            prompt_path = session_dir / "system-prompt.txt"
            prompt_path.write_text(system_prompt, encoding="utf-8")
            os.chmod(prompt_path, 0o600)

            binding = secrets.token_urlsafe(32)
            binding_sha256 = _sha(binding.encode("utf-8"))
            eff_program_kind = program_kind or ("program" if program is not None else "freestanding")

            core_row: dict[str, Any] = {
                "id": exec_id,
                "engine": "antigravity",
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
                "cwd": eff_cwd,
                "effort": effort,
                "close_on_done": close_on_done,
                "excluded_families": excluded_families if program is None else None,
                "prompt_source": prompt_source,
            }
            if label is not None:
                core_row["label"] = label
            eff_catalog = catalog if catalog is not None else self.host.model_catalog
            with self.host.engine_store.write(engine_state.start_write_modules()) as tx:
                neon_gate_store.require_open(self.host.engine_store, tx=tx)
                session_writers.start(
                    tx,
                    core_row=core_row,
                    caller_check=caller_check,
                    require_seat=require_seat,
                    preflight=eff_preflight,
                    start_args=start_args,
                    native_source=_native_source,
                    catalog=eff_catalog,
                    attested_peer=attested_peer if attested_job_start else None,
                )

            scope_unit = neon_scope_unit_name(sid, 1)
            spawn_attempted = False
            try:
                if self.builder is not None:
                    spec = _call_builder(
                        self.builder,
                        execution_id=exec_id,
                        generation=1,
                        run_dir=gen_dir,
                        host_socket=self.host.socket_path,
                        binding=binding,
                        add_dirs=add_dirs,
                    )
                else:
                    spec = build_launch(
                        execution_id=exec_id,
                        generation=1,
                        run_dir=gen_dir,
                        host_socket=self.host.socket_path,
                        binding=binding,
                        add_dirs=add_dirs,
                    )
                child_env = dict(spec["env"])
                child_env.update(
                    AGY_CONTEXT_EXECUTION_ID=exec_id,
                    AGY_CONTEXT_GENERATION="1",
                    AGY_CONTEXT_BINDING=binding,
                    AGY_CONTEXT_HOST_SOCKET=str(self.host.socket_path),
                )
                spawn_attempted = True
                process = channels.spawn(
                    spec["argv"],
                    run_dir=gen_dir,
                    cwd=eff_cwd,
                    env=child_env,
                    spawner=self._make_spawner(scope_unit),
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                )
            except BaseException as exc:
                pre_exec = (not spawn_attempted) or bool(getattr(exc, "before_process_ran", False))
                mods = engine_state.failed_start_write_modules() if pre_exec else engine_state.park_write_modules()
                with self.host.engine_store.write(mods) as tx:
                    session_writers.close_failed_start(
                        tx, session=exec_id, before_process_ran=pre_exec,
                        entry_point="antigravity.launch.pre_exec_failed" if pre_exec else "antigravity.launch.spawn_failed",
                        requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                    )
                raise

            witness_dict = process.proof
            attested_scope = process.run_scope
            stop_requested = False
            try:
                if witness_dict is not None:
                    with self.host.engine_store.write("state") as tx:
                        rp = session_writers.record_process(
                            tx,
                            session=exec_id,
                            generation=1,
                            pid=int(witness_dict["pid"]),
                            pid_start=int(witness_dict["pid_start"]),
                            spool=spool_path,
                            run_scope=attested_scope,
                        )
                        stop_requested = bool(rp["stop_requested"])

                if stop_requested:
                    await close_task.stop_generation(
                        self,
                        exec_id,
                        1,
                        witness=witness_dict,
                        run_scope=attested_scope,
                        recorded_boot_id=current_boot,
                        reason="close",
                        entry_point="antigravity.launch.stop_requested",
                        requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                        proc=self.proc,
                        boot_id_path=self.boot_id_path,
                        cgroup_root=self.cgroup_root,
                    )
                    process.close_readers()
                    return {
                        "execution_id": exec_id,
                        "generation": 1,
                        "pid": witness_dict["pid"] if witness_dict else None,
                        "run_scope": attested_scope,
                        "run_dir": str(session_dir),
                        "stop_requested": True,
                    }

                session = Native(
                    self,
                    sid=sid,
                    execution_id=exec_id,
                    generation=1,
                    process=process,
                    spool_path=spool_path,
                    run_dir=str(gen_dir),
                    run_scope=attested_scope,
                    boot_id=current_boot,
                    requested_model=bare_model,
                    requested_effort=effort,
                    system_prompt=system_prompt,
                    cwd=eff_cwd,
                    binding=binding,
                    input_stream_known=True,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                    cgroup_root=self.cgroup_root,
                )
                session.confirmed_canonical_model = None
                self.sessions[sid] = session
                await session.start_io()
            except BaseException:
                failed_rec: dict[str, Any] = {}
                try:
                    with self.host.engine_store.write(engine_state.park_write_modules()) as tx:
                        session_writers.close_failed_start(
                            tx, session=exec_id, before_process_ran=False,
                            entry_point="antigravity.launch.failed_cleanup",
                            requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                            target_witness=(
                                {**witness_dict, "run_scope": attested_scope, "spool": spool_path}
                                if witness_dict else None
                            ),
                            receipt_out=failed_rec,
                        )
                finally:
                    if witness_dict is not None:
                        await close_task.stop_generation(
                            self,
                            exec_id,
                            1,
                            witness=witness_dict,
                            run_scope=attested_scope,
                            recorded_boot_id=current_boot,
                            reason="close",
                            stop_receipt=failed_rec.get("stop_receipt"),
                            entry_point="antigravity.launch.failed_cleanup",
                            requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                            proc=self.proc,
                            boot_id_path=self.boot_id_path,
                            cgroup_root=self.cgroup_root,
                        )
                raise

            if auto_setup and witness_dict is not None:
                try:
                    await session.setup_acp(
                        origin_op=_origin_op,
                        cwd=eff_cwd,
                        mcp_servers=spec.get("mcp_servers", ()),
                        source_engine_session_id=_source_engine_session_id,
                    )
                except BaseException:
                    session.closing = True
                    session.setup_complete = False
                    setup_rec: dict[str, Any] = {}
                    try:
                        with self.host.engine_store.write(engine_state.park_write_modules()) as tx:
                            session_writers.close_failed_start(
                                tx, session=exec_id, before_process_ran=False,
                                entry_point="antigravity.launch.setup_failed",
                                requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                                target_witness={**witness_dict, "run_scope": attested_scope, "spool": spool_path},
                                receipt_out=setup_rec,
                            )
                    finally:
                        await close_task.stop_generation(
                            self,
                            exec_id,
                            1,
                            witness=witness_dict,
                            run_scope=attested_scope,
                            recorded_boot_id=current_boot,
                            reason="close",
                            stop_receipt=setup_rec.get("stop_receipt"),
                            entry_point="antigravity.launch.setup_failed",
                            requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                            proc=self.proc,
                            boot_id_path=self.boot_id_path,
                            cgroup_root=self.cgroup_root,
                        )
                    raise
            return {
                "execution_id": exec_id,
                "generation": 1,
                "pid": witness_dict["pid"] if witness_dict else None,
                "process_witness": witness_dict,
                "spool": spool_path if witness_dict else None,
                "run_scope": attested_scope,
                "run_dir": str(session_dir),
                "engine_session_id": session.engine_session_id,
                "model": getattr(session, "confirmed_canonical_model", None),
            }

    # @beacon[
    #   id=opc-neon-host@Runtime.fork,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=D-3/B2/U1 Neon fork: reads base via Room.session(live=False), refuses purged bases with session_deleted, verifies root system-prompt.txt (snapshot_missing), inherits canonical model/effort/cwd/system-prompt (and base prompt_source only when keeping base prompt bytes; zero xhigh default), forwards launch_kwargs incl. start_args (incl. row) and native_source=base['engine_session_id'] through launch() into sessions.start under start_write_modules(), copies system-prompt.txt under child session_dir, and runs synchronous setup_acp(origin_op='fork') requiring a distinct child sessionId.,
    # ]
    async def fork(
        self,
        *,
        source_execution_id: str,
        model: str | None = None,
        effort: str | None = None,
        cwd: str | None = None,
        system_prompt: str | None = None,
        prompt_source: str | None = None,
        execution_id: str | None = None,
        native_uuid: str | None = None,
        auto_setup: bool = True,
        **launch_kwargs: Any,
    ) -> dict[str, Any]:
        """Fork a Neon session into a new child execution row backed by engine.sqlite3."""
        from engine.room import Room
        from .host import SendBusy

        base_ans = Room(self.host.engine_store).session(source_execution_id, live=False)
        if not base_ans.get("ok"):
            raise coded(ValueError(f"source session {source_execution_id!r} not found"), EXECUTION_NOT_FOUND)
        base = base_ans["data"]
        if base.get("engine") != "antigravity":
            raise ValueError(f"source session {source_execution_id!r} is not antigravity")
        if base.get("purge_state") == "purged":
            raise SendBusy("session_deleted", f"session {source_execution_id!r} is deleted")

        base_run_dir = base.get("run_dir")
        prompt_file = Path(base_run_dir) / "system-prompt.txt" if isinstance(base_run_dir, str) and base_run_dir.strip() else None
        if prompt_file is None or not prompt_file.is_file():
            raise SendBusy(
                "snapshot_missing",
                f"fork base {source_execution_id!r} missing system-prompt.txt under {base_run_dir!r}",
            )

        eff_model = base.get("model") if model is None else model
        if not isinstance(eff_model, str) or not eff_model.strip():
            raise SendBusy(
                "model_not_known",
                f"fork base {source_execution_id!r} has null confirmed model; pass explicit model",
            )
        eff_effort = base.get("effort") if effort is None else effort
        if not isinstance(eff_effort, str) or not eff_effort.strip():
            raise SendBusy("effort_not_recorded", f"fork base {source_execution_id!r} has null effort")
        eff_cwd = base.get("cwd") if cwd is None else cwd
        if not isinstance(eff_cwd, str) or not eff_cwd.strip():
            raise SendBusy("cwd_not_recorded", f"fork base {source_execution_id!r} has null cwd")
        eff_prompt = prompt_file.read_text(encoding="utf-8") if system_prompt is None else system_prompt
        eff_prompt_source = (
            base.get("prompt_source") if (system_prompt is None and prompt_source is None) else prompt_source
        )
        source_native_sid = base.get("engine_session_id")

        return await self.launch(
            execution_id=execution_id,
            native_uuid=native_uuid,
            cwd=eff_cwd,
            model=eff_model,
            effort=eff_effort,
            system_prompt=eff_prompt,
            prompt_source=eff_prompt_source,
            parent=launch_kwargs.pop("parent", source_execution_id),
            auto_setup=auto_setup,
            _origin_op="fork",
            _source_engine_session_id=source_native_sid,
            _native_source=source_native_sid,
            **launch_kwargs,
        )

    # @beacon[
    #   id=opc-neon-host@Runtime._attach,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Resume or load Neon through recorded generation, birth snapshot and native drain proof. Host-verified replace_deaf requires recovery and a live resident with unknown input, forwarding deaf_replacement to Core. Existing non-resident live replacement replays all frames with process=None and shares _prove_neon_drain before record_drained. Delegate off-loop via host.run_db to Host.truncate_superseded_stdout after nonresident drain commit and after successful successor record_process (published and not stop_requested) plus start_io (before optional setup_acp waits). Preserve Room deletion, CH-R and F3 admission, post-drain scope-clear CAS, private hooks and ACP setup.,
    # ]
    async def _attach(
        self,
        *,
        mode: str,
        execution_id: str,
        expect_generation: int,
        model: str | None = None,
        effort: str | None = None,
        live_replacement: bool = False,
        recovery: bool = False,
        replace_deaf: bool = False,
        attested_peer: str | None = None,
        auto_setup: bool = True,
        stop_grace_s: float = close_task.STOP_GRACE_S,
        kill_grace_s: float = close_task.KILL_GRACE_S,
    ) -> dict[str, Any]:
        """Resume or load under D-3, B2 and CH-R, preserving drain proof and reporting a stale scope-clear CAS."""
        import model_catalog
        import oc_backend
        from engine import state as engine_state
        from engine.neon_gate import store as neon_gate_store
        from .host import SendBusy

        if mode not in ("resume", "load"):
            raise ValueError(f"unsupported Neon attach mode: {mode!r}")
        if self.host.stopping:
            raise SendBusy("host_exiting", f"host is exiting; Neon {mode} refused")
        if recovery:
            if mode != "resume":
                raise SendBusy("invalid_argument", "recovery=True is admitted only on mode='resume'")
            if attested_peer != "job:oc-session-recover":
                raise SendBusy("not_attested", "recovery=True requires kernel-attested job:oc-session-recover")
            if model is not None or effort is not None:
                raise SendBusy("invalid_argument", "recovery resume forbids model and effort overrides")
            live_replacement = False
        if replace_deaf and not recovery:
            raise SendBusy("invalid_argument", "replace_deaf=True requires recovery=True")

        canonical_model: str | None = None
        if model is not None:
            oc_backend.native_model_arg("antigravity", model)
            canonical_model = oc_backend.canonical_model_id("antigravity", model)
        if effort is not None:
            efforts = model_catalog.canonical_efforts()
            if not isinstance(effort, str) or effort not in efforts:
                raise SendBusy("invalid_argument", f"effort must be one of {', '.join(efforts)}: {effort!r}")

        sid = _session_key(execution_id)
        exec_id = _execution_id_for(sid)

        from .host import _session_deleted
        if _session_deleted(self.host.engine_store, exec_id):
            raise SendBusy("session_deleted", f"session {exec_id!r} is deleted")

        async with self.spawn_lock:
            current_boot = _read_boot_id(self.boot_id_path)
            if current_boot is None:
                raise SendBusy("boot_id_unreadable", "kernel boot_id is unreadable")

            with self.host.engine_store.read_snapshot() as snap:
                rows = snap.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))
                if not rows:
                    raise coded(ValueError(f"session {exec_id!r} not found"), EXECUTION_NOT_FOUND)
                row = dict(rows[0])
                cut_rows = snap.read("SELECT boot_id FROM cutover WHERE id = 1")
                cutover_boot = cut_rows[0]["boot_id"] if cut_rows else None

            if row["engine"] != "antigravity":
                raise ValueError(f"Runtime._attach handles antigravity sessions only, got {row['engine']!r}")

            old_session = self.sessions.get(sid)
            if old_session is not None and old_session.generation != expect_generation:
                old_session = None

            # Judge explicit expect_generation = g BEFORE advancing (never judge newly written pid-less g+1).
            check = agy_attach_blockers(
                row,
                expect_generation=expect_generation,
                live_replacement=live_replacement,
                current_boot_id=current_boot,
                cutover_boot_id=cutover_boot,
                proc=self.proc,
                boot_id_path=self.boot_id_path,
            )
            if not check["ok"]:
                # If generation g is gone and owned locally while finishing its drain, wait once then recheck.
                if check["code"] == "generation_end_not_known" and old_session is not None:
                    await old_session.drained_event.wait()
                    with self.host.engine_store.read_snapshot() as snap:
                        refreshed = snap.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))
                        row = dict(refreshed[0])
                    check = agy_attach_blockers(
                        row,
                        expect_generation=expect_generation,
                        live_replacement=live_replacement,
                        current_boot_id=current_boot,
                        cutover_boot_id=cutover_boot,
                        proc=self.proc,
                        boot_id_path=self.boot_id_path,
                    )
                if not check["ok"] and not replace_deaf:
                    raise SendBusy(check["code"] or "attach_blocked", check["detail"] or "Neon attach refused")

            deaf_proved = False
            if replace_deaf:
                if not check["ok"] and check["code"] not in (
                    "frontend_alive",
                    "frontend_not_known",
                    "generation_end_not_known",
                ):
                    raise SendBusy(check["code"] or "attach_blocked", check["detail"] or "Neon attach refused")
                if not (
                    old_session is not None
                    and old_session.generation == expect_generation
                    and not old_session.input_stream_known
                    and check["g_state"] == "alive"
                ):
                    if (
                        check["g_state"] == "alive"
                        and old_session is not None
                        and old_session.generation == expect_generation
                        and old_session.input_stream_known
                    ):
                        raise SendBusy(
                            "frontend_alive",
                            f"generation {expect_generation} is live and writable; replace_deaf admits only a live deaf resident",
                        )
                    raise SendBusy(
                        "deaf_generation_not_live",
                        f"generation {expect_generation} is not a live deaf resident",
                    )
                live_replacement = True
                deaf_proved = True

            # D-3: verify root birth snapshot directly under sessions.run_dir BEFORE advancing generation.
            raw_run_dir = row.get("run_dir")
            prompt_file = Path(raw_run_dir) / "system-prompt.txt" if isinstance(raw_run_dir, str) and raw_run_dir.strip() else None
            if prompt_file is None or not prompt_file.is_file():
                raise SendBusy(
                    "snapshot_missing",
                    f"birth system-prompt.txt missing under {raw_run_dir!r} for session {exec_id!r}",
                )

            g = expect_generation
            g_state = check["g_state"]
            g_witness = check["witness"]
            g_boot_id = row["boot_id"]
            g_scope = row["run_scope"]
            g_spool = row["spool"]
            g_offset = int(row["read_offset"] or 0)

            new_gen = g + 1
            binding = secrets.token_urlsafe(32)
            binding_sha256 = _sha(binding.encode("utf-8"))

            # Step 3 (U3-P11 / R32-1 / D-3 / CH-R / F3): require open neon_gate atomically, then commit g+1 with pid=NULL leaving g's spool, read_offset, and live run_scope intact.
            with self.host.engine_store.write(engine_state.resume_write_modules()) as tx:
                neon_gate_store.require_open(self.host.engine_store, tx=tx)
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
                    catalog=self.host.model_catalog,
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
                    run_scope=g_scope,
                    recorded_boot_id=g_boot_id,
                    reason="replace",
                    stop_grace_s=stop_grace_s,
                    kill_grace_s=kill_grace_s,
                    entry_point=f"antigravity.{mode}.live_replace",
                    requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                    cgroup_root=self.cgroup_root,
                )
                if stop_res["status"] == "close_stuck":
                    raise SendBusy(
                        "old_generation_stop_stuck",
                        f"Neon generation {g} stop stuck on pids {stop_res['pids']}",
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
                else:
                    if isinstance(g_spool, str) and g_spool:
                        _drain_spool_file_to_eof(self, exec_id, g, g_spool, g_offset)
                    proved, reason = _prove_neon_drain(
                        g_witness["pid"] if g_witness is not None else None, g_scope, g_boot_id,
                        boot_id_path=self.boot_id_path, cgroup_root=self.cgroup_root,
                    )
                    if not proved:
                        raise SendBusy(
                            "generation_end_not_known" if reason == "pgrp_not_empty" else "scope_not_emptied",
                            f"Neon generation {g} drain not proved: {reason}",
                        )
                    with self.host.engine_store.write(engine_state.drain_write_modules()) as tx:
                        session_writers.record_drained(tx, session=exec_id, generation=g)
                    await self.host.run_db(lambda: self.host.truncate_superseded_stdout(exec_id))

                # Step 5: Core clears the old scope only after the admitted generation's drain.
                with self.host.engine_store.write("state") as tx:
                    cleared = session_writers.clear_run_scope_after_drain(tx, session=exec_id, generation=new_gen)
                if not cleared:
                    raise SendBusy(
                        "stale_generation",
                        f"Neon session {exec_id!r} no longer matches the post-drain scope-clear CAS for generation {new_gen}",
                    )

            # Step 6: read {requested_model, cwd, effort, run_dir} strictly from next_res & root birth snapshot.
            session_dir = Path(next_res["run_dir"])
            gen_dir = private_dir(session_dir / f"g{new_gen:06d}")
            new_spool = str(gen_dir / "stdout.bin")
            scope_unit = neon_scope_unit_name(sid, new_gen)
            eff_canonical_model = next_res["requested_model"]
            bare_model = oc_backend.native_model_arg("antigravity", eff_canonical_model)
            eff_cwd = next_res["cwd"]
            eff_effort = next_res["effort"]
            saved_prompt = (session_dir / "system-prompt.txt").read_text(encoding="utf-8")
            ws_dir = private_dir(session_dir / "workspace")
            private_ws = ws_dir.resolve(strict=False)
            resolved_cwd = Path(eff_cwd).resolve(strict=False)
            add_dirs: tuple[str, ...] = (str(private_ws),) if resolved_cwd != private_ws else ()
            _materialize_workspace_hooks(session_dir)

            if self.builder is not None:
                spec = _call_builder(
                    self.builder,
                    execution_id=exec_id,
                    generation=new_gen,
                    run_dir=gen_dir,
                    host_socket=self.host.socket_path,
                    binding=binding,
                    add_dirs=add_dirs,
                )
            else:
                spec = build_launch(
                    execution_id=exec_id,
                    generation=new_gen,
                    run_dir=gen_dir,
                    host_socket=self.host.socket_path,
                    binding=binding,
                    add_dirs=add_dirs,
                )
            child_env = dict(spec["env"])
            child_env.update(
                AGY_CONTEXT_EXECUTION_ID=exec_id,
                AGY_CONTEXT_GENERATION=str(new_gen),
                AGY_CONTEXT_BINDING=binding,
                AGY_CONTEXT_HOST_SOCKET=str(self.host.socket_path),
            )
            process = channels.spawn(
                spec["argv"],
                run_dir=gen_dir,
                cwd=eff_cwd,
                env=child_env,
                spawner=self._make_spawner(scope_unit),
                proc=self.proc,
                boot_id_path=self.boot_id_path,
            )

            witness_dict = process.proof
            attested_scope = process.run_scope
            stop_requested = False
            published = False
            if witness_dict is not None:
                with self.host.engine_store.write("state") as tx:
                    rp = session_writers.record_process(
                        tx,
                        session=exec_id,
                        generation=new_gen,
                        pid=int(witness_dict["pid"]),
                        pid_start=int(witness_dict["pid_start"]),
                        spool=new_spool,
                        run_scope=attested_scope,
                    )
                    published = bool(rp["updated"])
                    stop_requested = bool(rp["stop_requested"])

            if stop_requested:
                await close_task.stop_generation(
                    self,
                    exec_id,
                    new_gen,
                    witness=witness_dict,
                    run_scope=attested_scope,
                    recorded_boot_id=current_boot,
                    reason="close",
                    entry_point=f"antigravity.{mode}.stop_requested",
                    requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                    proc=self.proc,
                    boot_id_path=self.boot_id_path,
                    cgroup_root=self.cgroup_root,
                )
                process.close_readers()
                return {
                    "execution_id": exec_id,
                    "generation": new_gen,
                    "pid": witness_dict["pid"] if witness_dict else None,
                    "run_scope": attested_scope,
                    "run_dir": str(session_dir),
                    "stop_requested": True,
                }

            session = Native(
                self,
                sid=sid,
                execution_id=exec_id,
                generation=new_gen,
                process=process,
                spool_path=new_spool,
                run_dir=str(gen_dir),
                run_scope=attested_scope,
                engine_session_id=row.get("engine_session_id"),
                boot_id=current_boot,
                requested_model=bare_model,
                requested_effort=eff_effort,
                system_prompt=saved_prompt,
                cwd=eff_cwd,
                binding=binding,
                input_stream_known=True,
                proc=self.proc,
                boot_id_path=self.boot_id_path,
                cgroup_root=self.cgroup_root,
            )
            session.confirmed_canonical_model = None
            self.sessions[sid] = session
            await session.start_io()
            if published and not stop_requested:
                await self.host.run_db(lambda: self.host.truncate_superseded_stdout(exec_id))
            if auto_setup and witness_dict is not None:
                try:
                    await session.setup_acp(
                        origin_op=mode,
                        cwd=eff_cwd,
                        mcp_servers=spec.get("mcp_servers", ()),
                    )
                except BaseException:
                    session.closing = True
                    session.setup_complete = False
                    await close_task.stop_generation(
                        self,
                        exec_id,
                        new_gen,
                        witness=witness_dict,
                        run_scope=attested_scope,
                        recorded_boot_id=current_boot,
                        reason="close",
                        entry_point=f"antigravity.{mode}.setup_failed",
                        requester={"kind": "attested_peer", "actor": attested_peer} if attested_peer else None,
                        proc=self.proc,
                        boot_id_path=self.boot_id_path,
                        cgroup_root=self.cgroup_root,
                    )
                    raise
            return {
                "execution_id": exec_id,
                "generation": new_gen,
                "pid": witness_dict["pid"] if witness_dict else None,
                "process_witness": witness_dict,
                "spool": new_spool if witness_dict else None,
                "run_scope": attested_scope,
                "run_dir": str(session_dir),
                "engine_session_id": session.engine_session_id,
                "model": getattr(session, "confirmed_canonical_model", None),
                "carries": next_res["carries"],
            }

    async def resume(self, **kwargs: Any) -> dict[str, Any]:
        return await self._attach(mode="resume", **kwargs)

    async def load(self, **kwargs: Any) -> dict[str, Any]:
        return await self._attach(mode="load", **kwargs)

    # @beacon[
    #   id=opc-neon-host@Runtime.close,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Bind an existing Core stop receipt through Room or use a generation-qualified fallback (never reading generation g+1's witness/scope for an older generation g). For admitted after_turn self-close acknowledge only the arm already committed in the Core stop transaction without setting resident closing or taking a new snapshot (unproved arm returns not_known); immediate effects mark the matching resident generation closing and delegate to close_task.stop_generation(reason='close'). No close-intent, park or drained_generation write.,
    # ]
    async def close(
        self,
        *,
        execution_id: str | None = None,
        session_id: str | None = None,
        generation: int | None = None,
        witness: dict[str, Any] | None = None,
        run_scope: str | None = None,
        recorded_boot_id: str | None = None,
        stop_id: str | None = None,
        stop_receipt: Mapping[str, Any] | None = None,
        entry_point: str = "antigravity.close",
        requester: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Stop one Neon generation via close_task.stop_generation(..., reason='close'), or acknowledge Core's deferred arm."""
        from engine.room import Room
        from .host import SendBusy

        target = execution_id or session_id
        if not isinstance(target, str) or not target.strip():
            raise ValueError("execution_id or session_id is required")
        exec_id = _execution_id_for(_session_key(target))
        store = self.host.engine_store if getattr(self, "host", None) is not None else None

        if store is not None:
            if stop_receipt is None and stop_id is not None:
                answer = await self.host.run_db(lambda: Room.over(store).stop_receipt(stop_id))
                if not answer["ok"]:
                    raise SendBusy("stop_receipt_not_found", f"stop receipt not found: {stop_id}")
                stop_receipt = answer["data"]
            if stop_receipt is not None:
                if generation is None:
                    generation = stop_receipt["generation"]
                if (stop_receipt["session_id"], stop_receipt["engine"], stop_receipt["generation"]) != (
                    exec_id, "antigravity", generation,
                ):
                    raise SendBusy(
                        "stop_receipt_mismatch",
                        f"stop receipt {stop_receipt['stop_id']!r} does not match ({exec_id!r}, 'antigravity', {generation})",
                    )
                stop_id = stop_receipt["stop_id"]
                if stop_receipt.get("target_witness") is not None:
                    witness, run_scope, recorded_boot_id = close_task._witness_from_receipt(stop_receipt)

        if stop_receipt is not None and stop_receipt["finish_mode"] == "after_turn":
            # Do not set sess.closing or take a second snapshot; acknowledge only the Core-committed arm.
            boundary = stop_receipt.get("boundary")
            if isinstance(boundary, Mapping) and boundary.get("kind") == "neon" and boundary.get("state") == "armed":
                return {
                    "status": "deferred",
                    "code": None,
                    "reason": "close",
                    "pids": [],
                    "scope": run_scope if run_scope is not None else "identity_carrying_only",
                    "detail": f"Neon generation {generation} self-close arm acknowledged.",
                    "unknown_proc_entries": [],
                    "stop_id": stop_receipt["stop_id"],
                    "boundary": dict(boundary),
                }
            return {
                "status": "not_known",
                "code": "arm_boundary_not_known",
                "reason": "close",
                "pids": [],
                "scope": run_scope if run_scope is not None else "identity_carrying_only",
                "detail": f"Neon generation {generation} self-close has no proved Core arm.",
                "unknown_proc_entries": [],
                "stop_id": stop_receipt["stop_id"],
            }

        if stop_receipt is None and (generation is None or witness is None) and store is not None:
            with store.read_snapshot() as snap:
                if generation is None:
                    rows = snap.read(
                        "SELECT generation, pid, pid_start, boot_id, run_scope FROM sessions WHERE id = ?",
                        (exec_id,),
                    )
                else:
                    rows = snap.read(
                        "SELECT generation, pid, pid_start, boot_id, run_scope FROM sessions WHERE id = ? AND generation = ?",
                        (exec_id, int(generation)),
                    )
                if rows:
                    r = rows[0]
                    if generation is None:
                        generation = r["generation"]
                    if witness is None and r["pid"] is not None and r["pid_start"] is not None and r["boot_id"] is not None:
                        witness = {
                            "pid": int(r["pid"]),
                            "pid_start": int(r["pid_start"]),
                            "boot_id": str(r["boot_id"]),
                        }
                    if recorded_boot_id is None:
                        recorded_boot_id = r["boot_id"]
                    if run_scope is None:
                        run_scope = r["run_scope"]
        if generation is None:
            raise coded(ValueError(f"no generation known for {exec_id!r}"), EXECUTION_NOT_FOUND)
        sess = self.sessions.get(_session_key(exec_id))
        if sess is not None and sess.generation == generation:
            sess.closing = True
        return await close_task.stop_generation(
            self,
            exec_id,
            int(generation),
            witness=witness,
            run_scope=run_scope,
            recorded_boot_id=recorded_boot_id,
            reason="close",
            stop_id=stop_id,
            stop_receipt=stop_receipt,
            entry_point=entry_point,
            requester=requester,
            proc=kwargs.pop("proc", self.proc),
            boot_id_path=kwargs.pop("boot_id_path", self.boot_id_path),
            cgroup_root=kwargs.pop("cgroup_root", self.cgroup_root),
            **kwargs,
        )

    # @beacon[
    #   id=opc-neon-host@Runtime.drain,
    #   slice_labels=opc-neon-host,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Close strictly caller-named Neon sessions via I-8 close, recording a host-native native_act stop receipt with actual kernel peer evidence per target and threading its stop_id through Runtime.close. Diagnostic caller/binding params are never promoted to verified Core actors or authority.,
    # ]
    async def drain(
        self,
        *,
        sessions: Sequence[str] = (),
        runtime: str | None = None,
        caller: str | None = None,
        binding: str | None = None,
        entry_point: str = "antigravity.drain",
        requester: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Close strictly caller-named Neon sessions via I-8 close (zero in-memory scan, zero quota sidecar)."""
        from .host import SendBusy

        if runtime is not None and runtime != "neon":
            raise SendBusy("invalid_argument", f"drain runtime must be 'neon', got {runtime!r}")
        # Diagnostic caller/binding are accepted on the named drain route but never promoted to Core actors.
        del caller, binding
        closed: list[dict[str, Any]] = []
        store = self.host.engine_store if getattr(self, "host", None) is not None else None
        for sid in sessions:
            sid_str = str(sid)
            exec_id = _execution_id_for(_session_key(sid_str))
            generation: int | None = None
            stop_receipt: Mapping[str, Any] | None = None
            if store is not None:
                def _prepare(target_id: str = exec_id) -> tuple[int | None, Mapping[str, Any] | None]:
                    with store.read_snapshot() as snap:
                        rows = snap.read(
                            "SELECT generation, pid, pid_start, boot_id, run_scope, spool "
                            "FROM sessions WHERE id = ?",
                            (target_id,),
                        )
                    if not rows or rows[0]["generation"] is None:
                        return None, None
                    r = rows[0]
                    gen = int(r["generation"])
                    target_witness = {
                        key: r[key] for key in ("pid", "pid_start", "boot_id", "run_scope", "spool")
                    }
                    rec = session_writers._record_native_stop(
                        store,
                        session=target_id,
                        engine="antigravity",
                        generation=gen,
                        entry_point=entry_point,
                        target_witness=target_witness,
                        requester=requester,
                    )
                    return gen, rec

                generation, stop_receipt = await self.host.run_db(_prepare)
            res = await self.close(
                session_id=exec_id,
                generation=generation,
                stop_id=stop_receipt["stop_id"] if stop_receipt is not None else None,
                stop_receipt=stop_receipt,
                entry_point=entry_point,
                requester=requester,
            )
            closed.append({"session_id": sid_str, **res})
        return {"closed": closed}

    # @beacon[
    #   id=opc-neon-host@Runtime.quota_read,
    #   slice_labels=opc-neon-host,opc-runtime-compat,
    #   kind=ast,
    #   comment=Stateless display quota read running agy --log-file usage --json off-loop in cleaned service_env.child_environment minus Google key vars, with zero gate token or validation cache.,
    # ]
    async def quota_read(self) -> dict[str, Any]:
        """Run ``agy --log-file <tmp> usage --json`` off-loop in cleaned env as a pure display read."""
        import service_env

        tmpdir = tempfile.TemporaryDirectory(prefix="agy-quota-")
        log_path = Path(tmpdir.name) / "usage.log"
        try:
            env = service_env.child_environment(os.environ)[0]
            for name in _QUOTA_STRIP_ENV:
                env.pop(name, None)
            argv = [CLI, "--log-file", str(log_path), "usage", "--json"]
            popen = self.quota_popen or subprocess.Popen
            proc = popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            returncode, stdout, stderr, log_text, timed_out = await asyncio.to_thread(
                _wait_quota_process, proc, log_path, QUOTA_READ_TIMEOUT_S
            )
        finally:
            tmpdir.cleanup()

        if timed_out:
            raise coded(
                RuntimeError(f"native quota command timed out after {QUOTA_READ_TIMEOUT_S}s"),
                QUOTA_UNREAD,
                {"reason": "timeout"},
            )
        if returncode != 0:
            validation = _extract_validation_required(log_text, stderr, stdout)
            if validation is not None:
                vurl = validation.get("validation_url")
                error_info = {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": validation["reason"],
                    "domain": validation.get("domain"),
                    "metadata": {"validation_url": vurl} if vurl else {},
                    "validation_url": vurl,
                }
                raise coded(
                    RuntimeError(_VALIDATION_NEXT_STEP),
                    VALIDATION_REQUIRED,
                    {
                        "error_info": error_info,
                        "validation_url": vurl,
                        "next_step": _VALIDATION_NEXT_STEP,
                    },
                )
            raise coded(
                RuntimeError(f"native quota command exited {returncode}; no diagnostic body retained"),
                QUOTA_UNREAD,
                {"returncode": returncode},
            )
        try:
            parsed = json.loads(stdout)
        except ValueError as exc:
            raise coded(
                RuntimeError(f"native quota command returned invalid JSON ({type(exc).__name__})"),
                QUOTA_UNREAD,
                {"reason": "invalid_json"},
            )
        projected = _quota_projection(parsed)
        if not isinstance(projected, dict):
            raise coded(
                RuntimeError("native quota command returned non-object payload"),
                QUOTA_UNREAD,
                {"reason": "invalid_payload"},
            )
        return projected

    # @beacon[
    #   id=opc-neon-host@Runtime.neon_gate,
    #   slice_labels=opc-neon-host,opc-host-core,
    #   kind=ast,
    #   comment=F3 §3.11 Neon start gate handler: read-only status strictly via Room.neon_gate (never auto-creating a row), and open/close via engine.neon_gate.store.set_gate with strict CAS expected_version and in-tx §3.1 role:primary|role:allocator attestation; rejects cut legacy account/reason/decider parameters.,
    # ]
    def neon_gate(
        self,
        *,
        action: str,
        expected_version: int | None = None,
        caller: str | None = None,
        env: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Inspect or update the singleton `neon_gate` row in `engine.sqlite3` (§3.11)."""
        from engine.neon_gate import schema as neon_gate_schema, store as neon_gate_store
        from engine.room import Room
        from .host import SendBusy

        if action not in ("status", "open", "close"):
            raise SendBusy("invalid_argument", f"unsupported neon_gate action: {action!r}")

        if action == "status":
            ans = Room(self.host.engine_store).neon_gate()
            if not ans.get("ok"):
                raise SendBusy(
                    str(ans.get("code") or "unknown_coverage"),
                    str(ans.get("message") or "Room.neon_gate failed"),
                )
            gate = ans.get("data")
            return {
                "ok": True,
                "action": "status",
                "recorded": gate is not None,
                "gate": gate,
            }

        if expected_version is not None:
            if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
                raise SendBusy(
                    "invalid_argument",
                    f"expected_version must be a non-negative integer, got {expected_version!r}",
                )

        neon_gate_schema.ensure(self.host.engine_store)
        if expected_version is None:
            cur_ans = Room(self.host.engine_store).neon_gate()
            if not cur_ans.get("ok"):
                raise SendBusy(
                    str(cur_ans.get("code") or "unknown_coverage"),
                    str(cur_ans.get("message") or "Room.neon_gate failed"),
                )
            cur = cur_ans.get("data")
            eff_expected = 0 if cur is None else int(cur["version"])
        else:
            eff_expected = expected_version

        target_state = "open" if action == "open" else "closed"
        saved = neon_gate_store.set_gate(
            self.host.engine_store,
            state=target_state,
            expected_version=eff_expected,
            caller=caller,
            env=env,
        )
        return {
            "ok": True,
            "action": action,
            "recorded": True,
            "gate": saved,
        }

    def _send_delete_denial_notice(
        self,
        *,
        execution_id: str,
        generation: int,
        binding: str,
        call_id: str | None,
        command: str,
        cwd: str,
        decision: Decision,
    ) -> dict[str, Any]:
        """Send one Neon I-3 attested delete-guard denial notice to role:desk; never overturns the denial."""
        if not isinstance(decision, Decision):
            raise TypeError(
                f"delete_guard.check passed unexpected type {type(decision).__name__}; expected Decision"
            )
        if not isinstance(call_id, str) or not call_id.strip():
            logger.warning(
                "delete_guard denial notice skipped for %s: native toolCall.id missing",
                execution_id,
            )
            return {
                "sent": False,
                "code": "missing_call_id",
                "message": "native toolCall.id not supplied; denial notice not sent",
            }
        if self.host.engine_store is None:
            logger.error(
                "delete_guard denial notice skipped for %s (%s): host engine_store unavailable",
                execution_id,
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
        refusal = rec.get("refusal") or {
            "outcome": rec.get("outcome"),
            "message": decision.message,
        }
        # Full Neon I-3 session attestation checked by engine.state.sessions.check_caller:
        # AGY_CONTEXT_EXECUTION_ID + AGY_CONTEXT_GENERATION + AGY_CONTEXT_BINDING.
        caller_env: dict[str, str] = {
            "AGY_CONTEXT_EXECUTION_ID": execution_id,
            "AGY_CONTEXT_GENERATION": str(generation),
            "AGY_CONTEXT_BINDING": binding,
        }
        try:
            return oc_delete_guard.send_denial_notice(
                self.host.engine_store,
                session=execution_id,
                call_id=call_id,
                command_summary=command,
                refusal=refusal,
                cwd=cwd,
                env=caller_env,
            )
        except (StateRefused, IdentityRefused) as err:
            logger.warning(
                "delete_guard denial notice refused for %s (%s): %s: %s",
                execution_id,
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
                execution_id,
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
    #   id=opc-neon-host@Runtime._handle_hook,
    #   slice_labels=opc-neon-host,opc-delete-guard,opc-host-core,
    #   kind=ast,
    #   comment=Validate Neon hook identity and track the whole coroutine for warm drain. Serialize committed transcript-path memo and CAS on host-db so concurrent duplicates do zero extra writes; an aborted path step still reaches the PreToolUse delete-guard. Reserve neon-hook for local DeliveryQueue work; preserve typed lock retry, conflict-stop actuation and replies.,
    # ]
    async def _handle_hook(
        self,
        *,
        execution_id: str,
        generation: int,
        binding: str,
        raw: str,
    ) -> dict[str, Any]:
        """Serialize DB and path memo on host-db; stopping skips the memo, not delete checks."""
        from .host import SendBusy, _run_db_step_with_lock_retry

        if not isinstance(execution_id, str) or not execution_id.strip():
            raise SendBusy("invalid_argument", "execution_id must be a non-empty string")
        if isinstance(generation, bool) or not isinstance(generation, int) or generation <= 0:
            raise SendBusy("invalid_argument", "generation must be a positive integer")
        if not isinstance(binding, str) or not binding:
            raise SendBusy("binding_mismatch", "binding must be a non-empty string")
        if not isinstance(raw, str):
            raise SendBusy("invalid_argument", "raw hook payload must be a JSON string")

        sess = self._require_session(execution_id, generation)
        if isinstance(sess.binding, str) and sess.binding:
            if not hmac.compare_digest(sess.binding, binding):
                raise SendBusy(
                    "binding_mismatch",
                    f"Neon hook binding mismatch for {sess.execution_id!r} generation {generation}",
                )
        else:
            if self.host.engine_store is None:
                raise SendBusy(
                    "binding_mismatch",
                    f"Neon hook binding unverifiable for {sess.execution_id!r} generation {generation}",
                )
            rows = self.host.engine_store.read(
                "SELECT binding_sha256 FROM sessions WHERE id = ? AND generation = ?",
                (sess.execution_id, generation),
            )
            stored_hash = rows[0]["binding_sha256"] if rows else None
            if (
                not isinstance(stored_hash, str)
                or not stored_hash
                or not hmac.compare_digest(_sha(binding.encode("utf-8")), stored_hash)
            ):
                raise SendBusy(
                    "binding_mismatch",
                    f"Neon hook binding mismatch for {sess.execution_id!r} generation {generation}",
                )

        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise SendBusy("invalid_argument", f"Neon hook payload must be JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise SendBusy("invalid_argument", "Neon hook payload must be a JSON object")

        async def _run_hook() -> tuple[dict[str, Any], dict[str, Any] | None]:
            event_name = payload.get("hookEventName")
            if (
                event_name in ("PreInvocation", "PreToolUse")
                and isinstance(sess.engine_session_id, str)
                and sess.engine_session_id
                and payload.get("conversationId") == sess.engine_session_id
            ):
                validated_tpath, path_err = _validate_hook_transcript_path(
                    payload,
                    engine_session_id=sess.engine_session_id,
                )
                if validated_tpath is None:
                    logger.warning(
                        "Neon hook %s ignored invalid transcriptPath for %s generation %s: %s",
                        event_name,
                        sess.execution_id,
                        sess.generation,
                        path_err,
                    )
                elif sess._recorded_transcript_path != validated_tpath and self.host.engine_store is not None:
                    def record_path() -> tuple[bool, str | None, dict[str, Any] | None]:
                        # The serialized worker owns the check-and-memo step too:
                        # a duplicate queued before the first commit still does zero writes.
                        if sess._recorded_transcript_path == validated_tpath:
                            return True, None, None
                        conflict_msg: str | None = None
                        conflict_info: dict[str, Any] | None = None
                        with self.host.engine_store.write("state") as tx:
                            ok = session_writers.record_transcript_path(
                                tx, session=sess.execution_id, generation=sess.generation,
                                transcript_path=validated_tpath,
                            )
                            if not ok:
                                row = tx.execute(
                                    "SELECT generation, transcript_path, pid, pid_start, boot_id, run_scope "
                                    "FROM sessions WHERE id = ?",
                                    (sess.execution_id,),
                                ).fetchone()
                                if (
                                    row is not None
                                    and row["generation"] == sess.generation
                                    and row["transcript_path"] is not None
                                    and row["transcript_path"] != validated_tpath
                                ):
                                    conflict_msg = (
                                        f"conflicting transcript_path {validated_tpath!r} "
                                        f"(recorded {row['transcript_path']!r}) for {sess.execution_id} "
                                        f"generation {sess.generation}"
                                    )
                                    witness = (
                                        sess.process.proof
                                        if sess.process is not None and sess.process.proof is not None
                                        else (
                                            {"pid": int(row["pid"]), "pid_start": int(row["pid_start"]),
                                             "boot_id": str(row["boot_id"])}
                                            if row["pid"] is not None and row["pid_start"] is not None
                                            and row["boot_id"] is not None else None
                                        )
                                    )
                                    conflict_info = {
                                        "execution_id": sess.execution_id,
                                        "generation": sess.generation,
                                        "witness": witness,
                                        "run_scope": sess.run_scope if sess.run_scope is not None else row["run_scope"],
                                        "recorded_boot_id": sess.boot_id if sess.boot_id is not None else row["boot_id"],
                                    }
                        if ok:
                            sess._recorded_transcript_path = validated_tpath
                        return ok, conflict_msg, conflict_info

                    completed, recorded = await _run_db_step_with_lock_retry(
                        self.host, record_path,
                        label=f"Neon transcript path {sess.execution_id} generation {sess.generation}",
                    )
                    ok, conflict_msg, conflict_info = recorded if completed else (False, None, None)
                    if conflict_info is not None and conflict_msg is not None:
                        if event_name == "PreInvocation":
                            reply_obj: dict[str, Any] = {
                                "injectSteps": [{"errorMessage": {"userMessage": conflict_msg}}],
                                "terminationBehavior": "terminate",
                            }
                        else:
                            reply_obj = {
                                "decision": "deny",
                                "reason": conflict_msg,
                            }
                        return ({"response_text": json.dumps(reply_obj, ensure_ascii=False)}, conflict_info)

            if event_name == "PreToolUse":
                tool_call = payload.get("toolCall")
                if not isinstance(tool_call, Mapping) or tool_call.get("name") != "run_command":
                    return ({"response_text": json.dumps({"decision": "allow"})}, None)
                args = tool_call.get("args")
                if not isinstance(args, Mapping):
                    return (
                        {
                            "response_text": json.dumps(
                                {
                                    "decision": "deny",
                                    "reason": (
                                        "Refused by the delete guard: malformed run_command toolCall.args "
                                        "in PreToolUse hook. Nothing in this command ran."
                                    ),
                                },
                                ensure_ascii=False,
                            )
                        },
                        None,
                    )
                command = args.get("CommandLine")
                if not isinstance(command, str) or not command.strip():
                    return (
                        {
                            "response_text": json.dumps(
                                {
                                    "decision": "deny",
                                    "reason": (
                                        "Refused by the delete guard: missing or non-string "
                                        "toolCall.args.CommandLine in PreToolUse hook. Nothing in this command ran."
                                    ),
                                },
                                ensure_ascii=False,
                            )
                        },
                        None,
                    )
                raw_cwd = payload.get("cwd")
                if not isinstance(raw_cwd, str) or not raw_cwd.strip():
                    return (
                        {
                            "response_text": json.dumps(
                                {
                                    "decision": "deny",
                                    "reason": (
                                        "Refused by the delete guard (cwd_not_in_hook_payload): "
                                        "missing or blank cwd in PreToolUse hook payload. "
                                        "Nothing in this command ran."
                                    ),
                                },
                                ensure_ascii=False,
                            )
                        },
                        None,
                    )
                cwd = raw_cwd
                raw_call_id = tool_call.get("id")
                call_id = raw_call_id.strip() if isinstance(raw_call_id, str) and raw_call_id.strip() else None

                def _notice_sender(
                    *,
                    session: str | None,
                    call_id: str | None,
                    command: str,
                    cwd: str,
                    decision: Decision,
                ) -> dict[str, Any]:
                    del session
                    return self._send_delete_denial_notice(
                        execution_id=sess.execution_id,
                        generation=generation,
                        binding=binding,
                        call_id=call_id,
                        command=command,
                        cwd=cwd,
                        decision=decision,
                    )

                decision = await self.host.run_db(lambda: check_delete(
                    command,
                    cwd=cwd,
                    session=sess.execution_id,
                    store=self.host.engine_store,
                    backend="antigravity",
                    call_id=call_id,
                    notice_sender=_notice_sender,
                ))
                if decision is not None:
                    if not isinstance(decision, Decision):
                        raise TypeError(
                            f"delete_guard.check returned unexpected type {type(decision).__name__}; expected Decision"
                        )
                    if decision.deny:
                        if not isinstance(decision.message, str) or not decision.message:
                            raise ValueError("delete_guard.Decision(deny=True) missing message")
                        return (
                            {
                                "response_text": json.dumps(
                                    {"decision": "deny", "reason": decision.message},
                                    ensure_ascii=False,
                                )
                            },
                            None,
                        )
                return ({"response_text": json.dumps({"decision": "allow"})}, None)

            if event_name in ("PostToolUse", "PreInvocation"):
                if isinstance(sess.engine_session_id, str) and sess.engine_session_id:
                    if event_name == "PostToolUse" and not agy_delivery.workflowy_call(payload.get("toolCall")):
                        return ({"response_text": "{}"}, None)
                    def deliver() -> dict[str, Any]:
                        queue = agy_delivery.DeliveryQueue(
                            sess.run_dir, sess.engine_session_id, lock=sess.hook_lock,
                        )
                        return agy_hooks.handle_hook(event_name, payload, queue=queue)

                    resp = await self.run_hook_thread(sess.execution_id, deliver)
                    return ({"response_text": json.dumps(resp, ensure_ascii=False)}, None)
                return ({"response_text": "{}"}, None)

            return ({"response_text": "{}"}, None)

        hook_done = asyncio.Event()
        self._active_hook_events.add(hook_done)
        try:
            reply, conflict_info = await _run_hook()
            if conflict_info is not None:
                self._schedule_conflict_stop(conflict_info)
        finally:
            hook_done.set()
            self._active_hook_events.discard(hook_done)
        return reply

    # @beacon[
    #   id=opc-neon-host@Runtime.dispatch,
    #   slice_labels=opc-neon-host,opc-host-core,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Dispatch strictly surviving Neon operations (launch, fork, resume, load, send, close, drain, quota_read, neon_gate) plus internal generation-bound operation='_hook' (not in external ANTIGRAVITY_OPERATIONS): forbids IPC auto_setup/attested_peer/preflight/private keys, stop/drain internal provenance keys and resume/load caller cwd/system_prompt, constructs close/drain origin and kernel peer evidence internally, forwards socket-attested attested_peer strictly on operation='launch' and operation='resume', and answers every cut operation unknown_method.,
    # ]
    async def dispatch(
        self,
        *,
        operation: str,
        attested_peer: str | None = None,
        peer_sock: Any = None,
        **params: Any,
    ) -> Any:
        """Route Neon IPC operations strictly to surviving handlers; cut operations answer unknown_method."""
        from .host import SendBusy, _forbid_ipc_stop_keys, _peer_requester, ipc_params_fit, ipc_session_target

        verb = f"antigravity({operation})"
        if operation == "_hook":
            return await self._handle_hook(**params)
        if operation in ("launch", "fork", "resume", "load"):
            bad = [k for k in params if k in ("auto_setup", "attested_peer", "preflight") or k.startswith("_")]
            if bad:
                raise SendBusy(
                    "invalid_argument",
                    f"IPC antigravity({operation}) forbids parameters: {', '.join(sorted(bad))}",
                )
        if operation in ("resume", "load"):
            bad_attach = sorted({"cwd", "system_prompt"} & set(params.keys()))
            if bad_attach:
                raise SendBusy(
                    "invalid_argument",
                    f"IPC antigravity({operation}) forbids parameters: {', '.join(bad_attach)}",
                )
        if operation == "launch":
            ipc_params_fit(type(self).launch, verb, params, attested_peer=attested_peer)
            return await self.launch(**params, attested_peer=attested_peer)
        if operation == "fork":
            ipc_params_fit(type(self).fork, verb, params)
            return await self.fork(**params)
        if operation == "resume":
            return await self.resume(**params, attested_peer=attested_peer)
        if operation == "load":
            if params.get("recovery"):
                raise SendBusy("invalid_argument", "recovery=True is admitted only on operation='resume'")
            return await self.load(**params)
        if operation == "send":
            exec_id, gen, values = ipc_session_target(verb, params)
            sess = self._require_session(exec_id, gen)
            return await sess.send(generation=gen, **values)
        if operation == "close":
            _forbid_ipc_stop_keys(verb, params)
            ipc_params_fit(type(self).close, verb, params)
            return await self.close(
                **params,
                entry_point="antigravity.close",
                requester=_peer_requester(getattr(self, "host", None), peer_sock, attested_peer=attested_peer),
            )
        if operation == "drain":
            _forbid_ipc_stop_keys(verb, params)
            ipc_params_fit(type(self).drain, verb, params)
            return await self.drain(
                **params,
                entry_point="antigravity.drain",
                requester=_peer_requester(getattr(self, "host", None), peer_sock, attested_peer=attested_peer),
            )
        if operation == "quota_read":
            return await self.quota_read()
        if operation == "neon_gate":
            return self.neon_gate(**params)
        raise coded(ValueError(f"unknown antigravity operation: {operation}"), UNKNOWN_METHOD)
