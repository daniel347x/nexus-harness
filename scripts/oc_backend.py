#!/usr/bin/env python3
r"""oc_backend.py — RB-3/RB-4 single-source routing, launch-choice validation, and plain host RPC transport.

ROUTING (RB-3). `backend_for(agent_or_model)` is the one source of which engine ('antigravity', 'claude', or
'opencode') runs a fresh start, called once per start. `load_settings()` reads only the declared `claude_backend`
routing switch from `scripts/.oc_config.json` with zero environment overrides and zero quota/cap/fork thresholds
(admission keys belong strictly to each act that uses them).

LAUNCH CHOICES. `claude_launch_choice` and `agy_launch_choice` validate model and thinking level strictly over
`model_catalog`, `agent_catalog`, and their own arguments, with zero silent default or fallback (`agy_launch_choice`
refuses omitted or unsupported `variant`/`inherited_variant` loudly by name).

HOST TRANSPORT. `host_socket`, `HostConnection`, and `connect` speak plain RPC over
`claude_headless.host.SOCKET_PATH` with zero environment socket override, zero keeper-pass deadline hooks,
zero client-side quota/seat-cap/account state, and zero ID-prefix engine guessing.
"""
from __future__ import annotations

import errno
import json
import os
import re
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from seat_roles import LAUNCH_ROLES, SEAT_ROLES  # noqa: E402

import agent_catalog  # noqa: E402
import model_catalog  # noqa: E402

REPO = HERE.parent
CONFIG_PATH = HERE / ".oc_config.json"
DEFAULT_SOCKET = Path(f"/tmp/opencode/cc-{os.getuid()}/host.sock")
SEAT_INTERFACE = 1
HOST_START = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start"

EXIT_DONE, EXIT_ERROR, EXIT_RUNNING, EXIT_CONTEXT = 0, 1, 2, 3
EXIT_ATTENTION, EXIT_UNKNOWN, EXIT_QUOTA, EXIT_CAP, EXIT_NO_HOST = 4, 5, 6, 7, 8
EXIT_HANDED_OVER = 9

_AP = re.compile(r"\[ap:([A-Za-z0-9]+)\]")


class SeatError(Exception):
    """A loud refusal or failure with its exit code. `lost` marks an IPC call whose outcome is unknown."""

    def __init__(
        self,
        message: str,
        exit_code: int = EXIT_ERROR,
        *,
        lost: bool = False,
        code: str | None = None,
        error: dict | None = None,
        backend: str | None = None,
    ):
        super().__init__(message)
        self.exit_code = exit_code
        self.lost = lost
        self.backend = backend
        from claude_headless.errors import OPERATION_FAILED, error_object

        if isinstance(error, dict):
            self.error = error_object(
                error.get("code") or code or OPERATION_FAILED,
                error.get("message") if isinstance(error.get("message"), str) else str(message),
                error.get("extra"),
            )
            self.code = self.error["code"]
            self.extra = self.error["extra"]
        elif isinstance(code, str) and code:
            self.code = code
            self.extra = {}
            self.error = error_object(code, str(message))
        else:
            self.code = None
            self.extra = {}
            self.error = None


class ClaudeOnlyBackendError(SeatError):
    """An agent pinned to `backend: claude-code` refused when `claude_backend` routes anthropic/* to OpenCode."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message, exit_code, code="claude_only_backend", backend="claude")


class _ReaderGap(Exception):
    """The host's Reader did not run this read (``ReaderUnavailable``): never a SeatError, never a possible write."""


def report(error: SeatError, stream=None) -> int:
    """Print a SeatError and return its exit code."""
    print(str(error), file=stream or sys.stderr, flush=True)
    return error.exit_code


def composition_warnings(composed: dict) -> None:
    """Print a composed prompt's warnings from its own argument dict."""
    drift = set(composed.get("drift") or [])
    for warning in composed.get("warnings") or []:
        print(f"⚠️  {warning}", file=sys.stderr if warning in drift else sys.stdout, flush=True)


def ap_core(handle: str | None) -> str | None:
    """Extract the bare AP-ID core from `[ap:CORE]` in its own argument."""
    m = _AP.search(handle or "")
    return m.group(1) if m else None


def same_socket(a: str | None, b: str | None) -> bool:
    """True when two socket handles carry the same AP core or equal stripped text."""
    if not a or not b:
        return False
    return (ap_core(a) or a.strip()) == (ap_core(b) or b.strip())


def cursor_seq(cursor: Any) -> int:
    """Parse an integer cursor sequence from its own argument."""
    try:
        return int(cursor or 0)
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------------------------------ settings (RB-3)

# @beacon[
#   id=oc-backend@load_settings,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read only the declared claude_backend routing switch from scripts/.oc_config.json (or injected config dict) with zero environment overrides and zero quota, seat-cap, or fork thresholds.,
# ]
def load_settings(config: dict | None = None) -> dict:
    """Read the declared routing switch from `scripts/.oc_config.json`; zero env overrides, zero thresholds."""
    if config is None:
        config = {}
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as e:
                raise SeatError(f"❌ {CONFIG_PATH} is unreadable ({e}); fix it before routing a Claude seat") from None
            if raw is None:
                config = {}
            elif isinstance(raw, dict):
                config = raw
            else:
                raise SeatError(f"❌ {CONFIG_PATH} must hold a JSON object")
    switch = config.get("claude_backend")
    source = f"{CONFIG_PATH.name} claude_backend" if switch not in (None, "") else None
    if switch in (None, ""):
        normalized = "claude"
    else:
        normalized = str(switch).strip().lower()
        if normalized in ("claude", "claude-code", "claude_code"):
            normalized = "claude"
        elif normalized != "opencode":
            raise SeatError(
                f"❌ {source} = {switch!r}: use 'opencode' (send anthropic/* to OpenCode) or 'claude-code'"
            )
    return {
        "claude_backend": normalized,
        "claude_backend_source": source,
    }


# ------------------------------------------------------------------------------------ routing (RB-3)

# @beacon[
#   id=oc-backend@agent_front_matter,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Projects exactly model and backend from agent_catalog.get_agent, preserving model effort and backend pins; raises SeatError on invalid or unknown agent names without reading Markdown frontmatter.,
# ]
def agent_front_matter(agent: str) -> dict:
    """Project the catalog's routing fields as {"model": "p/m#v" | None, "backend": …}."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", agent or ""):
        raise SeatError(f"❌ {agent!r} is not an agent name")
    spec = agent_catalog.get_agent(agent)
    if spec is None:
        raise SeatError(
            f"❌ no registered agent {agent!r} — give --model, or use a registered agent name (CAST [ap:DDXU5A])"
        )
    return {"model": spec.model_ref, "backend": spec.backend}


def model_parts(spec: str | dict) -> dict:
    """'provider/model[#variant]' or {providerID, id[, variant]} → {"provider", "model", "variant"}."""
    if isinstance(spec, dict):
        provider, model, variant = spec.get("providerID"), spec.get("id"), spec.get("variant")
    else:
        base, _, variant = str(spec).strip().partition("#")
        provider, sep, model = base.partition("/")
        if not sep:
            provider, model = None, None
    if not provider or not model:
        raise SeatError(f"❌ model must be provider/model[#variant], got {spec!r}")
    return {"provider": provider, "model": model, "variant": variant or None}


_announced: set = set()


# @beacon[
#   id=oc-backend@native_quick_workers,
#   slice_labels=opc-basic,opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Project host-only Antigravity aliases through agent_catalog.native_quick_workers_projection with bare model ids and catalog context references; these entries are not installed OpenCode provider routes.,
# ]
def native_quick_workers() -> dict:
    """The shared native quick alias registry from agent_catalog."""
    return agent_catalog.native_quick_workers_projection()


def native_quick_worker(agent: str | None) -> dict | None:
    """A host-only quick alias, not an installed agent or provider route."""
    if not agent or "/" in agent:
        return None
    definitions = native_quick_workers()
    choice = definitions.get(agent)
    return dict(choice) if choice is not None else None


def _antigravity_entries() -> list[tuple[str, dict]]:
    """Project native pairs with the catalog launch default first, independent of agent ordering."""
    entries = [
        (alias, entry)
        for alias, entry in native_quick_workers().items()
        if isinstance(entry, dict) and entry.get("backend") == "antigravity" and entry.get("model")
    ]
    default = model_catalog.antigravity_launch_descriptor()["launch_default"]
    return sorted(
        entries,
        key=lambda pair: not (
            pair[1]["model"] == default["model"] and pair[1].get("effort") == default["effort"]
        ),
    )


# @beacon[
#   id=oc-backend@backend_for,
#   slice_labels=opc-basic,opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=RB-3 single-source router (called once per fresh start; no settings parameter): routes catalog native quick aliases and antigravity models to antigravity, preserves agent_catalog backend pins, routes anthropic models via load_settings().claude_backend to claude or opencode, and all other providers to opencode.,
# ]
def backend_for(agent_or_model: str | dict, *, announce: bool = True, stream=None) -> str:
    """'antigravity', 'claude' or 'opencode' for a host alias, agent, or provider/model reference."""
    if isinstance(agent_or_model, str) and (native := native_quick_worker(agent_or_model)):
        return native["backend"]
    pinned = None
    if isinstance(agent_or_model, dict) or "/" in str(agent_or_model):
        parts = model_parts(agent_or_model)
        provider, model = parts["provider"], parts["model"]
        label = agent_or_model if isinstance(agent_or_model, str) else f"{provider}/{agent_or_model.get('id')}"
    else:
        fields = agent_front_matter(str(agent_or_model))
        if not fields["model"]:
            raise SeatError(
                f"❌ agent {agent_or_model} has no `model:` line: route it by the model you pass (--model)",
                code="missing_model",
            )
        parts = model_parts(fields["model"])
        provider, model = parts["provider"], parts["model"]
        pinned = (fields["backend"] or "").lower() or None
        label = f"{agent_or_model} ({fields['model']})"
    if pinned == "opencode":
        return "opencode"
    if provider == "antigravity":
        if pinned in ("claude-code", "claude"):
            raise SeatError(f"❌ {label}: `backend: claude-code` but its model is not anthropic/*; fix the agent file")
        known = {entry["model"] for _, entry in _antigravity_entries()}
        if model in known:
            return "antigravity"
        raise SeatError(
            f"❌ {label}: unsupported antigravity model {model!r} "
            f"(supported: {', '.join(sorted(known)) or 'none'})"
        )
    if provider != "anthropic":
        if pinned in ("claude-code", "claude"):
            raise SeatError(
                f"❌ {label}: `backend: claude-code` but its model is not anthropic/*; fix the agent file",
                code="backend_mismatch",
                backend="claude",
            )
        return "opencode"
    settings = load_settings()
    if settings["claude_backend"] == "opencode":
        if pinned in ("claude-code", "claude"):
            raise ClaudeOnlyBackendError(
                f"❌ {label} exists only in Claude Code (`backend: claude-code`), but "
                f"{settings['claude_backend_source']} sends anthropic/* to OpenCode. Use the cast row's "
                "fallback or an -or twin, or clear the switch.",
                EXIT_ERROR,
            )
        key = (label, settings["claude_backend_source"])
        if announce and key not in _announced:
            _announced.add(key)
            print(
                f"⚠️  CLAUDE BACKEND SWITCH: {settings['claude_backend_source']}=opencode sends {label} to OPENCODE "
                "(Anthropic API billing), not to Claude Code on Max",
                file=stream or sys.stderr,
                flush=True,
            )
        return "opencode"
    return "claude"


# @beacon[
#   id=oc-backend@canonical_model_id,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=ONE canonical model normalizer (B2(a)): maps Claude models to anthropic/<native> via model_catalog.is_valid_claude_max_model, Neon models to antigravity/<native> via model_catalog.antigravity_models, and OpenCode models to <provider>/<model> via model_parts; refuses wrong provider, #variant, [1m], or unknown strings loudly.,
# ]
def canonical_model_id(engine: str, model: Any) -> str:
    """Return exact canonical `<provider>/<model>` (zero `#variant`, zero `[1m]`) for `engine`."""
    if not isinstance(model, str) or not model.strip() or model != model.strip():
        raise SeatError(f"❌ invalid_model: model must be a non-empty string, got {model!r}", code="invalid_model")
    if "#" in model:
        raise SeatError(
            f"❌ invalid_model: {model!r} carries #variant; pass canonical <provider>/<model> only",
            code="invalid_model",
        )
    if "[1m]" in model.lower():
        raise SeatError(
            f"❌ invalid_model: {model!r} carries paid [1m] suffix; pass canonical <provider>/<model> only",
            code="invalid_model",
        )
    if engine == "claude":
        if "/" in model:
            provider, _, native = model.partition("/")
            if provider != "anthropic" or not native or "/" in native:
                raise SeatError(
                    f"❌ invalid_model: {model!r} is not a Claude anthropic/<native> model",
                    code="invalid_model",
                )
        else:
            native = model
        if not model_catalog.is_valid_claude_max_model(native, allow_family_alias=True):
            raise SeatError(
                f"❌ invalid_model: {model!r} is not a catalog Claude Max model or family alias",
                code="invalid_model",
            )
        return f"anthropic/{native}"
    if engine == "antigravity":
        if "/" in model:
            provider, _, native = model.partition("/")
            if provider != "antigravity" or not native or "/" in native:
                raise SeatError(
                    f"❌ invalid_model: {model!r} is not an antigravity/<native> model",
                    code="invalid_model",
                )
        else:
            native = model
        known = model_catalog.antigravity_models()
        if native not in known:
            raise SeatError(
                f"❌ invalid_model: {model!r} is not a catalog Antigravity model",
                code="invalid_model",
            )
        return f"antigravity/{native}"
    if engine == "opencode":
        if "/" not in model:
            raise SeatError(
                f"❌ invalid_model: OpenCode model must be '<provider>/<model>', got {model!r}",
                code="invalid_model",
            )
        parts = model_parts(model)
        return f"{parts['provider']}/{parts['model']}"
    raise SeatError(f"❌ invalid_engine: unsupported engine {engine!r}", code="invalid_engine")


# @beacon[
#   id=oc-backend@native_model_arg,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=ONE canonical-to-native engine model translator (B2(a)): strictly requires canonical anthropic/<native> (claude) or antigravity/<native> (antigravity), refusing bare, wrong-provider, #variant, [1m], or unknown strings loudly, and returns bare <native>.,
# ]
def native_model_arg(engine: str, canonical_model: str) -> str:
    """Translate canonical `anthropic/<native>` or `antigravity/<native>` strictly to bare `<native>`."""
    if engine not in ("claude", "antigravity"):
        raise SeatError(
            f"❌ invalid_engine: native_model_arg supports only claude/antigravity, got {engine!r}",
            code="invalid_engine",
        )
    if not isinstance(canonical_model, str) or not canonical_model or canonical_model != canonical_model.strip():
        raise SeatError(
            f"❌ invalid_model: canonical_model must be a non-empty string, got {canonical_model!r}",
            code="invalid_model",
        )
    prefix = "anthropic/" if engine == "claude" else "antigravity/"
    if not canonical_model.startswith(prefix):
        raise SeatError(
            f"❌ invalid_model: native_model_arg({engine!r}) requires canonical '{prefix}<native>', got {canonical_model!r}",
            code="invalid_model",
        )
    verified = canonical_model_id(engine, canonical_model)
    return verified[len(prefix) :]


# @beacon[
#   id=oc-backend@claude_launch_choice,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Validate Claude launch model and effort strictly over model_catalog, agent_catalog, and own arguments with zero host-state or display-pricing reads; returns bare model, canonical_model (anthropic/<native>), effort, and model_ref.,
# ]
def claude_launch_choice(agent: str | None = None, model: str | None = None, variant: str | None = None) -> dict:
    """{"model": bare name, "canonical_model": "anthropic/…", "effort": level, "model_ref": "anthropic/…#level"}."""
    efforts = model_catalog.canonical_efforts()
    fields = agent_front_matter(agent) if agent else {"model": None, "backend": None}
    spec = model or fields["model"]
    if not spec:
        raise SeatError("❌ no model: give --model anthropic/… or an agent whose file has a `model:` line")
    parts = model_parts(spec)
    if parts["provider"] != "anthropic":
        raise SeatError(f"❌ {spec} is not an anthropic/* model: it runs on OpenCode, not Claude Code")
    if variant and model and parts["variant"] and parts["variant"] != variant:
        raise SeatError("❌ --model #thinking conflicts with --variant; choose one thinking level")
    file_variant = model_parts(fields["model"])["variant"] if fields["model"] else None
    effort = variant or parts["variant"] or file_variant
    if not effort:
        raise SeatError(f"❌ no thinking level for {spec}: give --variant ({'|'.join(efforts)})")
    if effort not in efforts:
        raise SeatError(f"❌ thinking level {effort!r} is not a Claude Code effort ({'|'.join(efforts)})")
    canonical = canonical_model_id("claude", f"anthropic/{parts['model']}")
    return {
        "model": parts["model"],
        "canonical_model": canonical,
        "effort": effort,
        "model_ref": f"{canonical}#{effort}",
    }


# @beacon[
#   id=oc-backend@agy_launch_choice,
#   slice_labels=opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Resolve Antigravity model and thinking level strictly against registered pairs: refuses omitted variant and unsupported variant or inherited_variant loudly by name with zero default or matched[0] fallback; returns bare model, canonical_model (antigravity/<native>), effort, variant, agent, and model_ref.,
# ]
def agy_launch_choice(model: str, variant: str | None = None, *, inherited_variant: str | None = None) -> dict:
    """Resolve Antigravity model/variant strictly; omitted or unsupported variant/inherited_variant refuses by name."""
    entries = _antigravity_entries()
    supported = ", ".join(f"antigravity/{e['model']} with variant {e.get('effort')}" for _, e in entries) or "none"
    if not model or (isinstance(model, str) and not model.strip()):
        raise SeatError(f"❌ no Antigravity model: supported pair is {supported}", code="missing_model")
    if isinstance(model, dict) or "/" in str(model):
        parts = model_parts(model)
        if parts["provider"] != "antigravity":
            raise SeatError(f"❌ {model} is not an antigravity/* model: supported pair is {supported}")
        model_id, spec_variant = parts["model"], parts["variant"]
    else:
        model_id, _, raw_variant = str(model).strip().partition("#")
        spec_variant = raw_variant or None
    if variant is not None and not str(variant).strip():
        raise SeatError(
            f"❌ empty thinking level for antigravity/{model_id}: supported pair is {supported}",
            code="missing_variant",
        )
    if variant and spec_variant and spec_variant != variant:
        raise SeatError("❌ --model #thinking conflicts with --variant; choose one thinking level")
    matched = [(alias, entry) for alias, entry in entries if entry["model"] == model_id]
    if not matched:
        raise SeatError(f"❌ {model_id!r} is not a supported Antigravity model: supported pair is {supported}")
    effort = variant or spec_variant or inherited_variant
    if not effort or not str(effort).strip():
        raise SeatError(
            f"❌ missing thinking level for antigravity/{model_id}: pass --variant (supported pair is {supported})",
            code="missing_variant",
        )
    effort = str(effort).strip()
    chosen = next(((alias, entry) for alias, entry in matched if entry.get("effort") == effort), None)
    if chosen is None:
        source_label = "inherited thinking level" if (variant is None and spec_variant is None) else "thinking level"
        raise SeatError(
            f"❌ {source_label} {effort!r} is not supported for antigravity/{model_id}: supported pair is {supported}",
            code="unsupported_variant",
        )
    alias, entry = chosen
    canonical = canonical_model_id("antigravity", f"antigravity/{entry['model']}")
    return {
        "model": entry["model"],
        "canonical_model": canonical,
        "effort": effort,
        "variant": effort,
        "agent": alias,
        "model_ref": f"{canonical}#{effort}",
    }


# ------------------------------------------------------------------------------------ plain host RPC transport

def host_socket() -> Path:
    """The one Claude host socket path (`claude_headless.host.SOCKET_PATH` when loaded, else `DEFAULT_SOCKET`), zero env override."""
    host_mod = sys.modules.get("claude_headless.host")
    if host_mod is not None and hasattr(host_mod, "SOCKET_PATH"):
        return Path(host_mod.SOCKET_PATH)
    return DEFAULT_SOCKET


class _HostNotSent(OSError):
    def __init__(self, cause: BaseException):
        super().__init__(getattr(cause, "errno", None), str(cause))
        self.cause = cause


class _HostReplyLost(RuntimeError):
    pass


class _HostRpcError(RuntimeError):
    def __init__(self, message: str, *, error: dict | None = None):
        super().__init__(message)
        self.error = error


class _UnixSocketClient:
    """Plain AF_UNIX length-prefixed JSON RPC client sharing claude_headless.wire framing and errors."""

    def __init__(self, socket_path: Path):
        self.socket_path = str(socket_path)

    def _caller_label(self) -> str | None:
        return os.environ.get("OC_HOST_CALLER") or (Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else None) or None

    def _connect(self, *, wait: bool) -> tuple[socket.socket, bool]:
        gap = False
        while True:
            conn = socket.socket(socket.AF_UNIX)
            try:
                conn.connect(self.socket_path)
                return conn, gap
            except OSError as error:
                conn.close()
                if not wait or error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                    raise _HostNotSent(error) from error
                gap = True
                time.sleep(0.25)
            except BaseException:
                conn.close()
                raise

    def request(self, method: str, *, connect_wait: bool = False, on_reconnect=None, **params):
        from claude_headless.errors import READER_UNAVAILABLE, decode_error
        from claude_headless.wire import IPC_LIMIT

        caller = self._caller_label()
        packet = {"method": method, "params": params, **({"caller": caller} if caller else {})}
        data = json.dumps(packet, ensure_ascii=False).encode("utf-8")
        if len(data) > IPC_LIMIT:
            raise ValueError("IPC request exceeds 64 MiB")
        conn, gap = self._connect(wait=connect_wait)
        with conn:
            if gap and on_reconnect is not None:
                on_reconnect()

            def exact(length: int) -> bytearray:
                result = bytearray()
                while len(result) < length:
                    chunk = conn.recv(min(65536, length - len(result)))
                    if not chunk:
                        raise _HostReplyLost("IPC response lost: query exact receipt; NEVER repeat uncertain Send")
                    result.extend(chunk)
                return result

            try:
                conn.sendall(struct.pack("!Q", len(data)) + data)
                length = struct.unpack("!Q", exact(8))[0]
                if length > IPC_LIMIT:
                    raise _HostReplyLost("IPC response lost: oversize response; never resend")
                response = json.loads(exact(length))
                if not isinstance(response, dict) or type(response.get("ok")) is not bool:
                    raise _HostReplyLost("IPC response lost: invalid host envelope")
            except _HostReplyLost:
                raise
            except (OSError, ValueError) as error:
                raise _HostReplyLost(
                    "IPC response lost after a possible write: query exact receipt; NEVER repeat uncertain Send"
                ) from error

            if response["ok"]:
                if "result" not in response:
                    raise _HostReplyLost("IPC response lost: missing result in host envelope")
                return response["result"]
            decoded = decode_error(response)
            if decoded is None:
                raise _HostReplyLost("IPC response lost: undecodable host error envelope")
            err_obj, legacy_type = decoded
            if err_obj["code"] == READER_UNAVAILABLE:
                raise _ReaderGap(err_obj["message"] or "the read process is not running")
            display = (
                f"{legacy_type}: {response.get('message')}"
                if legacy_type is not None
                else f"{err_obj['code']}: {err_obj['message']}"
            )
            raise _HostRpcError(display, error=err_obj)


# @beacon[
#   id=oc-backend@HostConnection,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Plain Claude host RPC transport over host_socket() with required versus observer connect policy, post-gap health refresh, and explicit not-sent/possible-write outcomes; zero keeper deadline hooks and zero send-busy retry class.,
# ]
class HostConnection:
    """Plain RPC transport over the Claude host socket, never retrying a possible write."""

    def __init__(self, socket_path: Path, client: Any = None, *, wait: bool = False):
        self.socket_path = Path(socket_path)
        self.client = _UnixSocketClient(self.socket_path) if client is None else client
        self.health: dict = {}
        self.health_at = 0.0
        self.wait = wait
        self.require_seats = False
        self._health_stale = False

    def _request(self, method: str, *, wait: bool, on_reconnect=None, **params):
        from claude_headless.errors import READER_UNAVAILABLE, error_code

        try:
            if isinstance(self.client, _UnixSocketClient) or hasattr(self.client, "request"):
                return self.client.request(method, connect_wait=wait, on_reconnect=on_reconnect, **params)
            return self.client.call(method, **params)
        except _ReaderGap:
            raise
        except Exception as error:  # noqa: BLE001
            if error_code(error) == READER_UNAVAILABLE:
                raise _ReaderGap(str(error) or "ReaderUnavailable") from None
            raise

    def _accept_health(self, health: Any) -> None:
        if not isinstance(health, dict) or health.get("protocol_version") != 1:
            raise SeatError(f"❌ {self.socket_path} answered health with an unknown protocol; nothing done")
        self.health = health
        self.health_at = time.monotonic()
        self._health_stale = False
        if self.require_seats and (health.get("seat_interface") or 0) < SEAT_INTERFACE:
            raise SeatError(
                "❌ the running Claude host predates the seat interface: Claude seats need a host restart "
                "(scripts/claude_restart.sh).",
                EXIT_NO_HOST,
            )

    def _refresh_health(self, wait: bool) -> None:
        try:
            self._accept_health(self._request("health", wait=wait))
        except _HostReplyLost as error:
            raise _HostNotSent(error) from error

    def call(self, method: str, *, wait: bool | None = None, **params):
        """Make one host RPC call under required (`wait=True`) or observer (`wait=False`) policy."""
        policy = self.wait if wait is None else wait
        try:
            return self._call_once(method, policy, params)
        except _ReaderGap as gap:
            raise SeatError(
                f"❌ Claude host {method}: its Reader is unavailable ({gap}); nothing was read",
                EXIT_UNKNOWN,
                lost=False,
            ) from None

    def _call_once(self, method: str, policy: bool, params: dict):
        from claude_headless.errors import error_dict

        try:
            if method != "health" and self._health_stale:
                self._refresh_health(policy)
            value = self._request(
                method,
                wait=policy,
                on_reconnect=((lambda: self._refresh_health(policy)) if method != "health" else None),
                **params,
            )
            if method == "health":
                self._accept_health(value)
            return value
        except (_HostNotSent, FileNotFoundError, ConnectionRefusedError) as e:
            self._health_stale = True
            cause = e.cause if isinstance(e, _HostNotSent) else e
            raise SeatError(
                f"❌ no Claude host at {self.socket_path} ({type(cause).__name__}). Start it with `{HOST_START}`.",
                EXIT_NO_HOST,
            ) from None
        except _HostReplyLost as e:
            self._health_stale = True
            raise SeatError(f"❌ Claude host {method}: {e}", EXIT_UNKNOWN, lost=True) from None
        except _HostRpcError as e:
            raise SeatError(
                f"❌ Claude host {method}: {e}",
                EXIT_ERROR,
                lost=False,
                error=e.error if isinstance(e.error, dict) else error_dict(e),
            ) from None
        except OSError as e:
            raise SeatError(
                f"❌ Claude host {method}: connection failed mid-call ({type(e).__name__}); "
                "the outcome is unknown — inspect, never repeat blindly",
                EXIT_UNKNOWN,
                lost=True,
            ) from None


# @beacon[
#   id=oc-backend@connect,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Plain Claude host connection over host_socket() with health/seat capability check; zero environment socket override, never auto-starts, never retries a possible write.,
# ]
def connect(
    socket_path: Path | str | None = None,
    *,
    client: Any = None,
    require_seats: bool = True,
    wait: bool = True,
) -> HostConnection:
    """Connect to the Claude host socket and check health/seat capability."""
    host = HostConnection(Path(socket_path) if socket_path else host_socket(), client, wait=wait)
    host.require_seats = require_seats
    host.call("health")
    return host
