#!/usr/bin/env python3
"""Single declared Workflowy endpoint reader (Destination 2, Unit 9 U9-P1 / U9-P8).

Reads OpenCode's declared ``mcp.servers.workflowy`` entry (URL taken whole; bearer token from the
``{file:...}`` path in ``headers.Authorization``) and the declared ``[nexus]`` pointers from
``config/workflowy_pointers.toml`` (``broker_url`` and ``state_dir``) taken whole.

Fails closed by named ``WorkflowyEndpointError`` code when absent or unreadable; performs zero
environment-variable lookups, zero directory globs, and zero default host/port/path synthesis.
"""
from __future__ import annotations

import glob
import json
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit

DEFAULT_OPENCODE_CONFIG: Path = Path.home() / ".config" / "opencode" / "opencode.json"
DEFAULT_POINTERS_PATH: Path = Path(__file__).resolve().parents[1] / "config" / "workflowy_pointers.toml"

_FILE_AUTH_RE = re.compile(r"^(?:Bearer\s+)?\{file:([^}]+)\}$")


class WorkflowyEndpointError(RuntimeError):
    """Named failure reading declared Workflowy MCP or broker endpoint configuration."""

    def __init__(self, code: str, message: str, *, path: Path | str | None = None) -> None:
        self.code = code
        self.path = str(path) if path is not None else None
        super().__init__(f"{code}: {message}")


def _validate_full_url(raw: object, *, code: str, label: str, path: Path) -> str:
    """Require an explicit full HTTP(S) URL (scheme, host, optional valid port, explicit path) taken whole."""
    if not isinstance(raw, str) or not raw or any(ch.isspace() for ch in raw):
        raise WorkflowyEndpointError(code, f"{label} is absent or not a clean URL string in {path}", path=path)
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https"):
        raise WorkflowyEndpointError(code, f"{label} must declare an http or https scheme in {path}", path=path)
    if not parts.netloc or not parts.hostname:
        raise WorkflowyEndpointError(code, f"{label} must declare a host in {path}", path=path)
    try:
        _ = parts.port
    except ValueError as exc:
        raise WorkflowyEndpointError(code, f"{label} has an invalid port in {path}: {exc}", path=path) from exc
    if not parts.path or not parts.path.startswith("/"):
        raise WorkflowyEndpointError(code, f"{label} must declare an explicit path in {path}", path=path)
    return raw


def _read_workflowy_server(config_path: str | Path | None) -> tuple[Path, dict]:
    cfg_path = Path(config_path) if config_path is not None else DEFAULT_OPENCODE_CONFIG
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise WorkflowyEndpointError(
            "workflowy_endpoint_not_declared",
            f"OpenCode config {cfg_path} is unreadable: {exc}",
            path=cfg_path,
        ) from exc
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise WorkflowyEndpointError(
            "workflowy_endpoint_not_declared",
            f"OpenCode config {cfg_path} is invalid JSON: {exc}",
            path=cfg_path,
        ) from exc
    if not isinstance(data, dict):
        raise WorkflowyEndpointError(
            "workflowy_endpoint_not_declared",
            f"OpenCode config {cfg_path} must be a JSON object",
            path=cfg_path,
        )
    mcp = data.get("mcp")
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    wf = servers.get("workflowy") if isinstance(servers, dict) else None
    if not isinstance(wf, dict):
        raise WorkflowyEndpointError(
            "workflowy_endpoint_not_declared",
            f"mcp.servers.workflowy is not declared in {cfg_path}",
            path=cfg_path,
        )
    return cfg_path, wf


def _extract_mcp_url(cfg_path: Path, wf: dict) -> str:
    return _validate_full_url(
        wf.get("url"),
        code="workflowy_endpoint_not_declared",
        label="mcp.servers.workflowy.url",
        path=cfg_path,
    )


def _extract_token(cfg_path: Path, wf: dict) -> str:
    headers = wf.get("headers")
    auth = headers.get("Authorization") if isinstance(headers, dict) else None
    if not isinstance(auth, str) or not auth.strip():
        raise WorkflowyEndpointError(
            "workflowy_endpoint_not_declared",
            f"mcp.servers.workflowy.headers.Authorization is absent in {cfg_path}",
            path=cfg_path,
        )
    match = _FILE_AUTH_RE.fullmatch(auth.strip())
    if not match or not match.group(1).strip():
        raise WorkflowyEndpointError(
            "workflowy_endpoint_not_declared",
            f"mcp.servers.workflowy.headers.Authorization must declare a {{file:...}} token path in {cfg_path}",
            path=cfg_path,
        )
    tok_path = Path(match.group(1).strip()).expanduser()
    try:
        tok = tok_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise WorkflowyEndpointError(
            "workflowy_token_unreadable",
            f"Workflowy broker token file {tok_path} is unreadable: {exc}",
            path=tok_path,
        ) from exc
    if not tok:
        raise WorkflowyEndpointError(
            "workflowy_token_unreadable",
            f"Workflowy broker token file {tok_path} is empty",
            path=tok_path,
        )
    return tok


# @beacon[
#   id=workflowy_endpoint@mcp_url,
#   slice_labels=opc-addressing,
#   kind=ast,
#   comment=the one Workflowy endpoint reader: OpenCode's declared mcp.servers.workflowy entry read whole, its token from that entry's {file:…} path; fails by name, no environment, glob or default,
# ]
def mcp_url(config_path: str | Path | None = None) -> str:
    """Return mcp.servers.workflowy.url taken whole (scheme, host, port, path); never fills defaults."""
    cfg_path, wf = _read_workflowy_server(config_path)
    return _extract_mcp_url(cfg_path, wf)


def token(config_path: str | Path | None = None) -> str:
    """Read broker bearer token from the {file:...} path in mcp.servers.workflowy.headers.Authorization."""
    cfg_path, wf = _read_workflowy_server(config_path)
    return _extract_token(cfg_path, wf)


def endpoint(config_path: str | Path | None = None) -> tuple[str, str]:
    """Read (mcp_url, bearer_token) from OpenCode's declared mcp.servers.workflowy entry."""
    cfg_path, wf = _read_workflowy_server(config_path)
    return _extract_mcp_url(cfg_path, wf), _extract_token(cfg_path, wf)


def _read_pointers_toml(pointers_path: str | Path | None, *, unreadable_code: str) -> tuple[Path, dict]:
    """Read and parse config/workflowy_pointers.toml whole; fail closed with ``unreadable_code``."""
    p = Path(pointers_path) if pointers_path is not None else DEFAULT_POINTERS_PATH
    try:
        raw_text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise WorkflowyEndpointError(
            unreadable_code,
            f"Workflowy pointers config {p} is unreadable: {exc}",
            path=p,
        ) from exc
    try:
        data = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise WorkflowyEndpointError(
            unreadable_code,
            f"Workflowy pointers config {p} is invalid TOML: {exc}",
            path=p,
        ) from exc
    if not isinstance(data, dict):
        raise WorkflowyEndpointError(
            unreadable_code,
            f"Workflowy pointers config {p} must be a TOML table",
            path=p,
        )
    return p, data


# @beacon[
#   id=workflowy_endpoint@broker_url,
#   slice_labels=opc-addressing,
#   kind=ast,
#   comment=the Glimpse broker's URL read whole from [nexus] broker_url; fails by name,
# ]
def broker_url(pointers_path: str | Path | None = None) -> str:
    """Return [nexus] broker_url taken whole from config/workflowy_pointers.toml."""
    p, data = _read_pointers_toml(pointers_path, unreadable_code="workflowy_broker_not_declared")
    nexus = data.get("nexus")
    if not isinstance(nexus, dict):
        raise WorkflowyEndpointError(
            "workflowy_broker_not_declared",
            f"[nexus] section is absent in {p}",
            path=p,
        )
    return _validate_full_url(
        nexus.get("broker_url"),
        code="workflowy_broker_not_declared",
        label="[nexus] broker_url",
        path=p,
    )


# @beacon[
#   id=workflowy_endpoint@state_dir,
#   slice_labels=opc-addressing,opc-workflowy-size,opc-archive,
#   kind=ast,
#   comment=the Windows Workflowy daemon runtime/state folder read whole from config/workflowy_pointers.toml [nexus] state_dir; rejects missing, globbed or relative paths with a named error, zero env or token-file lookup,
# ]
def state_dir(pointers_path: str | Path | None = None) -> Path:
    """Return [nexus] state_dir taken whole as an absolute Path from config/workflowy_pointers.toml."""
    p, data = _read_pointers_toml(pointers_path, unreadable_code="workflowy_pointers_unreadable")
    nexus = data.get("nexus")
    if not isinstance(nexus, dict) or "state_dir" not in nexus:
        raise WorkflowyEndpointError(
            "workflowy_state_dir_not_declared",
            f"[nexus] state_dir is absent in {p}",
            path=p,
        )
    raw_dir = nexus.get("state_dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise WorkflowyEndpointError(
            "workflowy_state_dir_not_declared",
            f"[nexus] state_dir must be a non-empty string in {p}",
            path=p,
        )
    text = raw_dir.strip()
    if "*" in text or glob.has_magic(text):
        raise WorkflowyEndpointError(
            "workflowy_state_dir_not_declared",
            f"[nexus] state_dir must not contain glob wildcards in {p}: {text!r}",
            path=p,
        )
    resolved = Path(text)
    if not resolved.is_absolute():
        raise WorkflowyEndpointError(
            "workflowy_state_dir_not_declared",
            f"[nexus] state_dir must be an absolute path in {p}: {text!r}",
            path=p,
        )
    return resolved
