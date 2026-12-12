"""Runtime session and execution identity: one parser/formatter for the three runtimes.

Pure standard library on purpose: the Claude host, system python and every engine module import
this file, so it may not touch the engine, Workflowy, the filesystem or a third-party package.
A bare UUID is never a session id; only the Claude host ingress prefixes its own UUID.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Any

BACKENDS: tuple[str, ...] = ("claude", "antigravity", "opencode")
PREFIXES = MappingProxyType({"claude": "cc-", "antigravity": "agy-", "opencode": "ses_"})
PREFIX_TO_BACKEND = MappingProxyType({prefix: backend for backend, prefix in PREFIXES.items()})

_UUID_EXACT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII)
_AGENT = re.compile(r"[A-Za-z0-9_-]{1,256}", re.ASCII)
_OPENCODE = re.compile(r"ses_[A-Za-z0-9_-]+", re.ASCII)
_MESSAGE = re.compile(r"msg_[A-Za-z0-9_-]{1,256}", re.ASCII)


@dataclass(frozen=True)
class SessionRef:
    """One parsed runtime session or execution id."""

    backend: str
    native_id: str
    canonical_id: str
    agent_id: str | None = None


def _lower_uuid(value: str) -> str:
    """Validate one lowercase canonical 36-char UUID (the runtime's own spelling)."""
    if _UUID_EXACT.fullmatch(value):
        return value
    raise ValueError(f"not a lowercase canonical UUID: {value!r}")


def _opencode_token(value: str, min_opencode_len: int) -> str:
    """Validate one canonical ``ses_<token>`` id with at least ``min_opencode_len`` token chars."""
    if _OPENCODE.fullmatch(value) is None or len(value) - len("ses_") < min_opencode_len:
        raise ValueError(
            f"not an OpenCode session id with at least {min_opencode_len} characters after 'ses_': {value!r}")
    return value


# @beacon[
#   id=session-ids@parse_session_id,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Sole parser for cc-, agy- and ses_ runtime ids: returns the backend, its native id, the canonical spelling and an optional Claude subagent id, and refuses a bare UUID so no engine path can admit one.,
# ]
def parse_session_id(value: Any, *, allow_subagent: bool = True, min_opencode_len: int = 4) -> SessionRef:
    """Parse one canonical runtime session/execution id; a bare UUID always raises ``ValueError``."""
    text = "" if value is None else str(value)
    if text.startswith("cc-"):
        body = text[len("cc-"):]
        agent_id = None
        if "/agent-" in body:
            body, _, agent_id = body.partition("/agent-")
            if not allow_subagent:
                raise ValueError(f"a Claude subagent id is not admitted here: {value!r}")
            if _AGENT.fullmatch(agent_id) is None:
                raise ValueError(f"not a Claude subagent id: {agent_id!r}")
        elif "/" in body:
            raise ValueError(f"not a Claude session id: {value!r}")
        _lower_uuid(body)
        canonical = f"cc-{body}" + (f"/agent-{agent_id}" if agent_id is not None else "")
        return SessionRef("claude", body, canonical, agent_id)
    if text.startswith("agy-"):
        body = text[len("agy-"):]
        _lower_uuid(body)
        return SessionRef("antigravity", body, text, None)
    if text.startswith("ses_"):
        _opencode_token(text, min_opencode_len)
        return SessionRef("opencode", text, text, None)
    raise ValueError(f"not a runtime session id: {value!r}")


def format_session_id(backend: str, native_id: str, *, agent_id: str | None = None) -> str:
    """Format and validate one canonical session id; raises ``ValueError`` on any invalid part."""
    if backend not in BACKENDS:
        raise ValueError(f"unknown backend: {backend!r}")
    text = "" if native_id is None else str(native_id)
    if backend == "claude":
        _lower_uuid(text)
        if agent_id is not None:
            if _AGENT.fullmatch(str(agent_id)) is None:
                raise ValueError(f"not a Claude subagent id: {agent_id!r}")
            return f"cc-{text}/agent-{agent_id}"
        return f"cc-{text}"
    if backend == "antigravity":
        if agent_id is not None:
            raise ValueError("an antigravity id carries no subagent")
        _lower_uuid(text)
        return f"agy-{text}"
    if agent_id is not None:
        raise ValueError("an OpenCode id carries no subagent")
    _opencode_token(text, 4)
    return text


def backend_of(session_id: Any) -> str:
    """The closed backend name; raises ``ValueError`` for a bare UUID or any non-session."""
    return parse_session_id(session_id).backend


def backend_of_or_none(session_id: Any) -> str | None:
    """Non-raising display/diagnostic boundary: the backend, or None."""
    try:
        return parse_session_id(session_id).backend
    except (TypeError, ValueError):
        return None


def prefix_claude_host_uuid(bare_uuid: str) -> str:
    """Host-ingress-only: turn the Claude host's bare lowercase UUID into ``cc-<uuid>``."""
    text = "" if bare_uuid is None else str(bare_uuid)
    _lower_uuid(text)
    return f"cc-{text}"


# @beacon[
#   id=session-ids@parse_agy_id,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Validates one exact lowercase agy-<uuid> execution id and returns its bare host UUID; the wrong prefix, an uppercase UUID or a bare UUID is refused.,
# ]
def parse_agy_id(value: Any) -> str:
    """Validate one exact lowercase ``agy-<uuid>`` execution id and return the bare host UUID."""
    text = "" if value is None else str(value)
    if not text.startswith("agy-"):
        raise ValueError(f"not an agy- execution id: {value!r}")
    body = text[len("agy-"):]
    _lower_uuid(body)
    return body


def parse_agy_prefix(value: Any) -> str:
    """Validate an 8-32 hex Antigravity prefix (optional 'agy-', dashes stripped); return flat lowercase hex."""
    text = "" if value is None else str(value)
    if text.startswith("agy-"):
        text = text[len("agy-"):]
    flat = text.replace("-", "").lower()
    if re.fullmatch(r"[0-9a-f]{8,32}", flat) is None:
        raise ValueError(f"not an Antigravity prefix: {value!r}")
    return flat


def parse_input_id(value: Any, *, allow_opencode_msg: bool = True) -> str:
    """A canonical lowercase 36-char input UUID, or an OpenCode ``msg_`` id when allowed."""
    text = "" if value is None else str(value)
    if _UUID_EXACT.fullmatch(text):
        return text
    if allow_opencode_msg and _MESSAGE.fullmatch(text):
        return text
    raise ValueError(f"not an input id: {value!r}")


def grammar_descriptor() -> dict[str, Any]:
    """The machine-readable runtime-id grammar, JSON-serializable for the App's metadata route."""
    return {
        "schema_version": 1,
        "backends": list(BACKENDS),
        "prefixes": dict(PREFIXES),
        "prefix_to_backend": dict(PREFIX_TO_BACKEND),
        "agent_pattern": r"[A-Za-z0-9_-]{1,256}",
        "claude_subagent_separator": "/agent-",
        "opencode_min_token_len": 4,
        "input_uuid_pattern": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        "input_message_pattern": r"msg_[A-Za-z0-9_-]{1,256}",
    }
