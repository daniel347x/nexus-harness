"""Single caller session-identity reader and Linux cgroup-v2 system-unit attestation (I-3, Design §3.1)."""
from __future__ import annotations

import os
from pathlib import Path
import re
import tomllib
from typing import Any, Mapping

SESSION_ENV_VARS: tuple[str, ...] = (
    "CC_CONTEXT_EXECUTION_ID",
    "AGY_CONTEXT_EXECUTION_ID",
    "OPENCODE_SESSION_ID",
)
INIT_CGROUP_NS = "cgroup:[4026531835]"
_SYSTEM_UNIT_RE = re.compile(r"^0::/system\.slice/([^/\s]+)\.service$")
DEFAULT_OWNERSHIP_CONFIG = Path(__file__).resolve().parents[2] / "config" / "field_ownership.toml"
VALID_ACTOR_KINDS = frozenset({"job", "app"})


class IdentityRefused(Exception):
    """Refusal raised when caller identity or system-unit attestation cannot be established."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def _non_empty_session_vars(env: Mapping[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name in SESSION_ENV_VARS:
        value = env.get(name)
        if isinstance(value, str) and bool(value.strip()):
            found.append((name, value.strip()))
    return found


# @beacon[
#   id=engine.identity@session_identity,
#   slice_labels=opc-data-map,opc-program-core,
#   kind=ast,
#   comment=Single caller session-identity reader (I-3, Design §3.1): requires exactly one non-empty value among CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID, and OPENCODE_SESSION_ID; raises IdentityRefused(no_identity | several_identities) with zero precedence, fallback, or process-tree walk.,
# ]
def session_identity(environ: Mapping[str, Any] | None = None) -> str:
    """Return the caller's sole non-empty launcher session identity, or raise IdentityRefused."""
    env = os.environ if environ is None else environ
    found = _non_empty_session_vars(env)
    if not found:
        raise IdentityRefused("no_identity", "no session identity environment variable is set")
    if len(found) > 1:
        names = ", ".join(name for name, _ in found)
        raise IdentityRefused("several_identities", f"multiple session identity environment variables set: {names}")
    return found[0][1]


def load_non_session_actors(config_path: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    """Sole runtime parser of config/field_ownership.toml non_session_actors, keyed by systemd unit name."""
    path = DEFAULT_OWNERSHIP_CONFIG if config_path is None else Path(os.fspath(config_path))
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as error:
        raise IdentityRefused("not_attested", f"cannot load non_session_actors from {path}: {error}") from None

    if not isinstance(data, dict) or "non_session_actors" not in data:
        raise IdentityRefused("not_attested", f"{path}: missing non_session_actors list")
    raw_actors = data["non_session_actors"]
    if not isinstance(raw_actors, list):
        raise IdentityRefused("not_attested", f"{path}: non_session_actors must be a list")

    by_unit: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    for idx, row in enumerate(raw_actors):
        if not isinstance(row, dict):
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}] must be a table")
        actor_id = row.get("id")
        kind = row.get("kind")
        unit = row.get("unit")
        acts = row.get("acts")
        if not isinstance(actor_id, str) or not actor_id.strip() or actor_id != actor_id.strip():
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}].id must be a non-empty string")
        if not isinstance(kind, str) or kind not in VALID_ACTOR_KINDS:
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}].kind invalid: {kind!r}")
        if (
            not isinstance(unit, str)
            or not unit.endswith(".service")
            or len(unit) <= len(".service")
            or unit != unit.strip()
            or "/" in unit
            or any(ch.isspace() for ch in unit)
        ):
            raise IdentityRefused("not_attested", f"{path}: non_session_actors[{idx}].unit invalid: {unit!r}")
        bare_unit = unit[: -len(".service")]
        expected_id = f"{kind}:{bare_unit}"
        if actor_id != expected_id:
            raise IdentityRefused(
                "not_attested",
                f"{path}: non_session_actors[{idx}].id {actor_id!r} does not match {expected_id!r}",
            )
        if unit in by_unit:
            raise IdentityRefused("not_attested", f"{path}: duplicate unit {unit!r} in non_session_actors")
        if actor_id in seen_ids:
            raise IdentityRefused("not_attested", f"{path}: duplicate id {actor_id!r} in non_session_actors")
        if not isinstance(acts, list) or not all(isinstance(act, str) and bool(act.strip()) for act in acts):
            raise IdentityRefused(
                "not_attested",
                f"{path}: non_session_actors[{idx}].acts must be a list of non-empty strings",
            )
        by_unit[unit] = {"id": actor_id, "kind": kind, "unit": unit, "acts": list(acts)}
        seen_ids.add(actor_id)
    return by_unit


# @beacon[
#   id=engine.identity@attested_unit,
#   slice_labels=opc-data-map,opc-program-core,
#   kind=ast,
#   comment=Linux cgroup-v2 system-unit attestation in the caller's own process (I-3, Design §3.1): requires initial cgroup namespace cgroup:[4026531835], single line 0::/system.slice/<unit>.service, no session identity env var, and a listed non_session_actors row in config/field_ownership.toml; returns (kind, bare_unit) or raises IdentityRefused(not_attested).,
# ]
def attested_unit(
    cgroup_file: str | os.PathLike[str] = "/proc/self/cgroup",
    *,
    ns_link: str | os.PathLike[str] = "/proc/self/ns/cgroup",
    environ: Mapping[str, Any] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Attest the calling process's systemd system unit in the initial cgroup namespace."""
    ns_path = os.fspath(ns_link)
    try:
        ns_target = os.readlink(ns_path)
    except OSError as error:
        raise IdentityRefused("not_attested", f"cannot read cgroup namespace {ns_path}: {error}") from None
    if ns_target != INIT_CGROUP_NS:
        raise IdentityRefused(
            "not_attested",
            f"non-initial cgroup namespace at {ns_path}: {ns_target!r} (expected {INIT_CGROUP_NS!r})",
        )

    cg_path = Path(os.fspath(cgroup_file))
    try:
        text = cg_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise IdentityRefused("not_attested", f"cannot read cgroup file {cg_path}: {error}") from None
    lines = text.splitlines()
    if len(lines) != 1:
        raise IdentityRefused(
            "not_attested",
            f"expected single cgroup v2 line at {cg_path}, got {len(lines)} lines: {lines!r}",
        )
    match = _SYSTEM_UNIT_RE.match(lines[0])
    if match is None:
        raise IdentityRefused(
            "not_attested",
            f"cgroup line at {cg_path} is not a system service unit: {lines[0]!r}",
        )
    bare_unit = match.group(1)

    env = os.environ if environ is None else environ
    found = _non_empty_session_vars(env)
    if found:
        names = ", ".join(name for name, _ in found)
        raise IdentityRefused(
            "not_attested",
            f"session identity present beside system unit {bare_unit}.service: {names}",
        )

    actors = load_non_session_actors(config_path=config_path)
    unit_name = f"{bare_unit}.service"
    row = actors.get(unit_name)
    if row is None:
        raise IdentityRefused("not_attested", f"system unit {unit_name!r} is not listed in non_session_actors")
    return (row["kind"], bare_unit)
