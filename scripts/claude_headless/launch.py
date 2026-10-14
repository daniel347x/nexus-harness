"""Launch policy for the persistent headless Claude Code host.

One place decides exactly what a native ``claude`` child is spawned with — argv, environment and
the per-run configuration snapshots — so the pane and the seats own a Claude conversation on Dan's
Max subscription with no terminal, no hidden prompt and no API fallback:

- the binary is the pinned Linux install (:data:`CLI`), never a PATH lookup;
- ``argv`` is a fixed list (never a shell string, no caller-supplied extras); the system prompt
  body and every configuration live in private per-run files, never on the command line;
- the permission mode is explicit host/manual with no allow-list: every ``can_use_tool`` request
  reaches the host; intrinsically allowed tools or managed policy may resolve natively;
- the environment is sanitized (:func:`sanitize_environment`): inherited API keys, auth tokens,
  provider switches, base URLs, minimal/bare mode, helper credentials and any inherited
  capacity/turn/budget cap are dropped, so the child can only take the verified Max login;
- the maintained settings profile (:data:`PROFILE_PATH`) carries the one-hour deadline profile and
  is validated on every launch — it must keep ``autoCompactEnabled``, ``idleCompaction``,
  ``autoMemoryEnabled`` and ``fastMode`` false, must not carry the positive capacity-wait cap, and
  must never re-introduce a sanitized variable or an allow-list;
- MCP is explicit and strict: Workflowy HTTP and the local launch-bound context stdio adapter,
  with one-hour per-server timeouts. Credentials/callback capabilities live only in child env.

This module sets no timeouts of its own (the CLI's deadlines come from the maintained profile) and
it never logs: the bearer token is never an argv, file or launch-record value.

:func:`build_launch` returns the four pieces the host needs, ``argv``, ``env``, the
JSON-serializable ``safe`` launch record and the applied ``profile``.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import uuid as uuid_module
from urllib.parse import urlsplit


CLI = "/home/daniel347x/.local/bin/claude"
"""The Linux install that holds Dan's Max login; never a Windows shim on PATH."""

BROKER_TOKEN_PATH = Path("/mnt/c/Users/userx/AppData/Local/workflowy-mcp/broker_token")
"""The Workflowy daemon's broker token file, as used by the interim Claude Manager script."""

PROFILE_PATH = Path(__file__).resolve().parents[2] / "config" / "claude-headless-settings.json"
"""The maintained launch profile: the one-hour deadline profile materialized from the limits run."""

ROLE_POLICY_PATH = PROFILE_PATH.with_name("claude-headless-roles.json")


# @beacon[
#   id=claude-headless@role_policy,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Validates repository persona and built-in tool choices per role; stored generations retain their original policy on resume.,
# ]
def role_policy(role: str, source: Path | None = None) -> dict:
    """Repository-owned tool/persona policy; resumes retain their original launch choices."""
    if source:
        saved = json.loads((source / 'launch.json').read_text(encoding='utf-8'))
        # Pre-policy generations used append mode and the default native tool set.
        policy = saved.get('role_policy', {
            'system_prompt_mode': 'append', 'tools': 'default', 'disable_skills': False})
    else:
        policies = json.loads(ROLE_POLICY_PATH.read_text(encoding='utf-8'))
        policy = policies.get(role, policies['default'])
    if (not isinstance(policy, dict) or set(policy) !=
            {'system_prompt_mode', 'tools', 'disable_skills'}):
        raise ValueError('invalid native role policy fields')
    tools = policy['tools']
    if (policy['system_prompt_mode'] not in ('append', 'replace') or
            type(policy['disable_skills']) is not bool or
            not (tools == 'default' or isinstance(tools, list) and tools and
                 all(isinstance(t, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9]*', t) for t in tools) and
                 len(set(tools)) == len(tools))):
        raise ValueError('invalid native role persona/tools policy')
    return policy

WORKFLOWY_URL_ENV = "WORKFLOWY_MCP_URL"
"""Environment variable that overrides the derived Workflowy MCP endpoint."""

BEARER_ENV = "WORKFLOWY_MCP_BEARER"
"""Environment variable the MCP config names and the host fills; the token never appears elsewhere."""

WORKFLOWY_PORT = 8766
WORKFLOWY_PATH = "/mcp"
"""The Workflowy MCP HTTP daemon on the Windows host (as seen from WSL through the gateway)."""

MCP_SERVER_TIMEOUT_MS = 3600000
"""One-hour per-server MCP timeout, for the ``timeout`` key of the per-run MCP config."""

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max", "ultracode")
"""The effort levels the installed CLI documents; anything else is refused, not silently altered."""


# ---------------------------------------------------------------------------------------------
# Environment sanitization
# ---------------------------------------------------------------------------------------------

_REMOVED_ENV_NAMES = (
    'CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_BINDING', 'CC_CONTEXT_HOST_SOCKET',
    # auth: each of these outranks (or replaces) the verified subscription login
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_API_KEY_HELPER",
    "CLAUDE_CODE_BARE",
    "CLAUDE_CODE_FAST_MODE",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS",  # Manager waits rely on background completion notices
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL_FORCE",  # may silently override inherit/per-call model choices
    "CLAUDE_CODE_MAX_BUDGET_USD",
    # base URL and custom routing headers: a wrong route is no longer the Max route
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    # minimal/bare mode: skips the OAuth/keychain lookup, equivalent to passing --bare
    "CLAUDE_CODE_SIMPLE",
    # apiKeyHelper credentials (and their refresh interval): API-key auth by another name
    "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
    # the positive capacity-wait cap the maintained profile deliberately omits; an inherited value
    # must not re-bound per-request 429/529 waits
    "CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS",
    # turn / structured-try / budget caps: a session ends when its owner ends it
    "CLAUDE_CODE_MAX_TURNS",
    "MAX_STRUCTURED_OUTPUT_RETRIES",
)

_REMOVED_ENV_PREFIXES = (
    # provider selection: Bedrock / Vertex / Foundry / Claude Platform on AWS / Mantle …
    "CLAUDE_CODE_USE_",
    "ANTHROPIC_",  # auth/provider/model remaps must not defeat the explicit native choices
)

_REMOVED_ENV_SUFFIXES = (
    # every provider base-URL override (ANTHROPIC_BASE_URL above; VERTEX/BEDROCK/FOUNDRY here)
    ("ANTHROPIC_", "_BASE_URL"),
)


def _is_removed_env(name: str) -> bool:
    """True when ``name`` is one of the inherited variables a Max-only child must not carry."""
    if name in _REMOVED_ENV_NAMES:
        return True
    if name.startswith(_REMOVED_ENV_PREFIXES):
        return True
    return any(name.startswith(prefix) and name.endswith(suffix)
               for prefix, suffix in _REMOVED_ENV_SUFFIXES)


def sanitize_environment(environ: dict | None = None) -> tuple[dict[str, str], list[str]]:
    """Copy an environment for a subscription-only child, dropping every route away from Max.

    Returns ``(sanitized, removed_names)``: the copy to build the child environment from, and the
    sorted names that were dropped — names only, never values, so the pair is safe to record and
    report. Unknown variables are kept; only the named auth/provider/baseURL/minimal-mode/helper
    and inherited capacity/turn/budget variables are removed. ``environ`` defaults to
    ``os.environ``; the input mapping is never mutated.
    """
    source = os.environ if environ is None else environ
    sanitized: dict[str, str] = {}
    removed: list[str] = []
    for name, value in source.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ValueError("environment must map string names to string values")
        if _is_removed_env(name):
            removed.append(name)
        else:
            sanitized[name] = value
    return sanitized, sorted(removed)


# ---------------------------------------------------------------------------------------------
# The maintained profile
# ---------------------------------------------------------------------------------------------

_REQUIRED_FALSE_PROFILE_KEYS = ("autoCompactEnabled", "idleCompaction", "autoMemoryEnabled", "fastMode")
_FORBIDDEN_PROFILE_KEYS = ("permissions", "apiKeyHelper", "hooks")


def _profile_bytes() -> bytes:
    try:
        return PROFILE_PATH.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"maintained launch profile is unreadable: {PROFILE_PATH}") from exc


def _load_profile(raw: bytes) -> dict:
    """Validate the maintained profile's bytes; a drifted profile fails the launch loudly."""
    try:
        profile = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"maintained launch profile is not valid JSON: {PROFILE_PATH}") from exc
    if not isinstance(profile, dict):
        raise ValueError(f"maintained launch profile must be a JSON object: {PROFILE_PATH}")
    env = profile.get("env")
    if not isinstance(env, dict) or not env:
        raise ValueError(f"maintained launch profile has no env block: {PROFILE_PATH}")
    for name, value in env.items():
        if not isinstance(name, str) or not isinstance(value, str) or not value:
            raise ValueError(f"profile env must map names to non-empty strings: {PROFILE_PATH}")
        if _is_removed_env(name):
            raise ValueError(f"profile env must not carry the sanitized variable {name}: {PROFILE_PATH}")
    if "CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS" in env:
        raise ValueError(
            "the positive capacity-wait cap must stay out of the maintained profile: "
            f"{PROFILE_PATH}")
    if env.get("CLAUDE_CODE_RETRY_WATCHDOG") != "1":
        raise ValueError(f"the retry watchdog must stay on in the maintained profile: {PROFILE_PATH}")
    for key in _REQUIRED_FALSE_PROFILE_KEYS:
        if profile.get(key) is not False:
            raise ValueError(f"the maintained profile must set {key} to false: {PROFILE_PATH}")
    for key in _FORBIDDEN_PROFILE_KEYS:
        if key in profile:
            raise ValueError(f"the maintained profile must not carry {key}: {PROFILE_PATH}")
    return profile


# ---------------------------------------------------------------------------------------------
# Endpoint, token and input validation
# ---------------------------------------------------------------------------------------------

def default_gateway_ip() -> str:
    """The WSL default-route gateway: the Windows host that serves the Workflowy MCP daemon.

    Read from ``/proc/net/route`` — the same default route the interim Claude Manager script takes
    from ``ip route`` — with no subprocess and no timeout. Fails loudly when there is no default
    route, so the caller can pass an explicit ``workflowy_url`` or ``WORKFLOWY_MCP_URL`` instead.
    """
    if os.name != "posix":
        raise RuntimeError(
            "cannot derive the Workflowy endpoint: default-gateway discovery needs /proc/net/route; "
            f"pass workflowy_url or set {WORKFLOWY_URL_ENV}")
    try:
        lines = Path("/proc/net/route").read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError(
            "cannot derive the Workflowy endpoint: /proc/net/route is unreadable; "
            f"pass workflowy_url or set {WORKFLOWY_URL_ENV}") from exc
    for line in lines[1:]:
        fields = line.split()
        if len(fields) >= 3 and fields[1] == "00000000":
            try:
                return socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
            except (ValueError, OSError, struct.error) as exc:
                raise RuntimeError(
                    "cannot derive the Workflowy endpoint: bad default route in /proc/net/route") from exc
    raise RuntimeError(
        "cannot derive the Workflowy endpoint: no default route; "
        f"pass workflowy_url or set {WORKFLOWY_URL_ENV}")


def _validate_endpoint(url: str) -> str:
    """Refuse anything but a plain http(s) endpoint without userinfo."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("the Workflowy endpoint must be a non-empty string")
    if url != url.strip() or any(character in url for character in "\r\n\t "):
        raise ValueError("refusing a Workflowy endpoint with whitespace")
    try:
        parts = urlsplit(url)
        scheme, host, username, password = parts.scheme, parts.hostname, parts.username, parts.password
    except ValueError as exc:
        raise ValueError("refusing an unparseable Workflowy endpoint") from exc
    if scheme not in ("http", "https"):
        raise ValueError("refusing a non-http(s) Workflowy endpoint")
    if username is not None or password is not None:
        raise ValueError("refusing a Workflowy endpoint with userinfo")
    if not host:
        raise ValueError("refusing a Workflowy endpoint without a host")
    if parts.query or parts.fragment:
        raise ValueError("refusing endpoint query/fragment credentials; use the bearer environment")
    return url


def _resolve_endpoint(workflowy_url: str | None, environ: dict) -> str:
    """Explicit argument, then ``WORKFLOWY_MCP_URL``, then the gateway-derived daemon URL."""
    if workflowy_url is not None:
        return _validate_endpoint(workflowy_url)
    inherited = environ.get(WORKFLOWY_URL_ENV)
    if inherited:
        return _validate_endpoint(inherited)
    return _validate_endpoint(f"http://{default_gateway_ip()}:{WORKFLOWY_PORT}{WORKFLOWY_PATH}")


def _resolve_bearer(environ: dict) -> str:
    """The Workflowy bearer: an inherited ``WORKFLOWY_MCP_BEARER``, else the broker token file.

    Raises when neither source yields a token. The value is never logged, recorded or written.
    """
    token = environ.get(BEARER_ENV, "").strip()
    if token:
        return token
    try:
        token = BROKER_TOKEN_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"no Workflowy MCP bearer: set {BEARER_ENV} or provide {BROKER_TOKEN_PATH}") from exc
    if not token:
        raise RuntimeError(
            f"no Workflowy MCP bearer: {BROKER_TOKEN_PATH} is empty")
    return token


def _validated_session_id(native_uuid: str) -> str:
    if not isinstance(native_uuid, str):
        raise ValueError("native_uuid must be a string session UUID")
    try:
        return str(uuid_module.UUID(native_uuid))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"native_uuid must be a valid UUID: {native_uuid!r}") from exc


def _validated_directory(value: str, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty path string")
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{what} must be an absolute path: {value!r}")
    if not path.is_dir():
        raise ValueError(f"{what} must be an existing directory: {value!r}")
    return str(path)


_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+\-\[\]]{0,127}")


def _validated_model(model: str) -> str:
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
        raise ValueError(f"model must be a plain model name or alias: {model!r}")
    if model not in ('haiku', 'sonnet', 'opus') and not re.fullmatch(r'claude-(?:haiku|sonnet|opus)-[0-9][0-9.-]*', model):
        raise ValueError('native Max host requires haiku/sonnet/opus or an explicit matching Claude model; provider/paid-context routes are unqualified')
    return model


def _validated_effort(effort: str) -> str:
    if effort not in EFFORT_LEVELS:
        raise ValueError(f"effort must be one of {', '.join(EFFORT_LEVELS)}: {effort!r}")
    return effort


# ---------------------------------------------------------------------------------------------
# Private per-run snapshots
# ---------------------------------------------------------------------------------------------

def _write_private(path: Path, data: bytes) -> None:
    """Write one snapshot with owner-only permissions, never following a symlink."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if os.name == "posix":
        os.chmod(path, 0o600)  # O_CREAT's mode is ignored when the file already existed
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------------------------
# The launch
# ---------------------------------------------------------------------------------------------

# @beacon[
#   id=claude-headless@build_launch,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Builds repository role tools and launch-local Manager quick agent with Max-only environment; resumes preserve primary prompt and policy.,
# ]
def build_launch(
    run_dir: Path,
    *,
    native_uuid: str,
    cwd: str,
    model: str,
    effort: str,
    system_prompt: str,
    resume: bool = False,
    environ: dict | None = None,
    workflowy_url: str | None = None,
    snapshot_source: str | None = None,
    role: str = 'worker',
) -> dict:
    """Build the fixed launch of one persistent headless Claude Code session.

    ``run_dir`` must be an absolute, existing directory the caller owns privately; the
    ``prompt.md``, ``settings.json`` and ``mcp.json`` snapshots are written into it with
    owner-only permissions and are the only configuration the child reads. ``native_uuid`` is the
    preallocated session UUID (``--session-id``, or ``--resume`` when ``resume`` is true).
    ``environ`` defaults to ``os.environ`` and is the *only* source of the child environment.

    Returns ``{"argv", "env", "safe", "profile"}``:

    - ``argv``: the fixed argument list, in order, for ``subprocess.Popen(..., shell=False)``. No
      caller-supplied flags, no prompt body and no secret ever enter it.
    - ``env``: the complete child environment — the sanitized inherited environment, the profile's
      ``env`` block, and the Workflowy bearer injected as ``WORKFLOWY_MCP_BEARER``. It contains
      the secret; never log it.
    - ``safe``: the JSON-serializable launch record — argv, requested choices, paths, the prompt
      and configuration SHA-256 digests, and the removed environment variable *names*. It carries
      no prompt text, no environment values and no secret.
    - ``profile``: the applied maintained profile (the exact object written to ``settings.json``).

    Raises ``ValueError`` for a policy or input violation (bad UUID, missing directory, refused
    endpoint, unknown effort) and ``RuntimeError`` when the profile, the bearer token or the
    gateway cannot be resolved.
    """
    run_dir = Path(run_dir)
    if not run_dir.is_absolute() or not run_dir.is_dir():
        raise ValueError(f"run_dir must be an existing absolute directory: {run_dir}")

    session_id = _validated_session_id(native_uuid)
    cwd_path = _validated_directory(cwd, "cwd")
    model = _validated_model(model)
    effort = _validated_effort(effort)
    if not isinstance(system_prompt, str):
        raise ValueError("system_prompt must be a string")
    if not isinstance(resume, bool):
        raise ValueError("resume must be a boolean")

    base_environ = dict(os.environ) if environ is None else dict(environ)
    child_env, removed_env_names = sanitize_environment(base_environ)

    source = Path(snapshot_source) if snapshot_source is not None else None
    if source is not None and not resume:
        raise ValueError('snapshot_source is resume-only')
    policy = role_policy(role, source)
    raw_profile = (source / 'settings.json').read_bytes() if source else _profile_bytes()
    profile = _load_profile(raw_profile)
    for name, value in profile["env"].items():
        child_env[name] = value

    saved_mcp = (source / 'mcp.json').read_bytes() if source else None
    endpoint = (_validate_endpoint(json.loads(saved_mcp)['mcpServers']['workflowy']['url'])
                if source else _resolve_endpoint(workflowy_url, base_environ))
    child_env[BEARER_ENV] = _resolve_bearer(base_environ)

    prompt_path = run_dir / "prompt.md"
    settings_path = run_dir / "settings.json"
    mcp_path = run_dir / "mcp.json"
    prompt_bytes = system_prompt.encode("utf-8")
    if source and prompt_bytes != (source / 'prompt.md').read_bytes():
        raise ValueError('resume prompt differs from snapshot')
    settings_bytes = raw_profile if source else (json.dumps(profile, indent=2, sort_keys=True) + "\n").encode("utf-8")
    mcp_config = {
        "mcpServers": {
            "context": {
                "type": "stdio",
                "command": sys.executable,
                "args": [str(Path(__file__).resolve().parents[1] / 'claude_context_mcp.py')],
                "env": {name: '${' + name + '}' for name in
                        ('CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_BINDING', 'CC_CONTEXT_HOST_SOCKET')},
                "timeout": MCP_SERVER_TIMEOUT_MS,
            },
            "workflowy": {
                "type": "http",
                "url": endpoint,
                "headers": {"Authorization": f"Bearer ${{{BEARER_ENV}}}"},
                "timeout": MCP_SERVER_TIMEOUT_MS,
            },
        },
    }
    mcp_bytes = saved_mcp if source else (json.dumps(mcp_config, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _write_private(prompt_path, prompt_bytes)
    _write_private(settings_path, settings_bytes)
    _write_private(mcp_path, mcp_bytes)

    agents_bytes = None
    if role == 'Manager':
        from .quick_agent import manager_quick_definition
        agents, agents_provenance = manager_quick_definition()
        agents_bytes = (json.dumps(agents, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        _write_private(run_dir / 'agents.json', agents_bytes)

    argv = [
        CLI,
        "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--replay-user-messages",
        "--include-partial-messages",
        "--thinking-display", "summarized",
        *(['--forward-subagent-text'] if role == 'Manager' else []),
        "--permission-prompt-tool", "stdio",
        "--permission-prompts", "host",
        "--permission-mode", "manual",
        "--setting-sources", "",
        "--settings", str(settings_path),
        "--strict-mcp-config",
        "--mcp-config", str(mcp_path),
        "--model", model,
        "--effort", effort,
        "--system-prompt-file" if policy['system_prompt_mode'] == 'replace' else
        "--append-system-prompt-file", str(prompt_path),
        "--tools", ','.join(policy['tools']) if isinstance(policy['tools'], list) else policy['tools'],
        *(['--disable-slash-commands'] if policy['disable_skills'] else []),
        *(['--agents', str(run_dir / 'agents.json')] if agents_bytes is not None else []),
        "--resume" if resume else "--session-id", session_id,
    ]

    safe = {
        "cli": CLI,
        "argv": list(argv),
        "session_id": session_id,
        "resume": resume,
        "cwd": cwd_path,
        "model": model,
        "effort": effort,
        "thinking_display_requested": "summarized",
        "role_policy": policy,
        "workflowy_url": endpoint,
        "run_dir": str(run_dir),
        "paths": {
            "prompt": str(prompt_path),
            "settings": str(settings_path),
            "mcp": str(mcp_path),
        },
        "prompt_sha256": _sha256(prompt_bytes),
        "settings_sha256": _sha256(settings_bytes),
        "mcp_sha256": _sha256(mcp_bytes),
        "profile_sha256": _sha256(raw_profile),
        "removed_env_names": removed_env_names,
    }
    if agents_bytes is not None:
        safe['paths']['agents'] = str(run_dir / 'agents.json')
        safe['agents_sha256'] = _sha256(agents_bytes)
        safe['agents_provenance'] = agents_provenance
    return {"argv": argv, "env": child_env, "safe": safe, "profile": profile}
