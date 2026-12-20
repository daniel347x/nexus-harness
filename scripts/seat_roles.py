"""The seat-role and launch-mode registries every launch path reads (config/seat_roles.toml, config/launch_modes.toml).

One source of truth for the role vocabulary a launch may name and for the launch facts a fork report needs: the
native quick/conductor modes, the fork doorbells, the fork kinds beside their receipt tags, the six route kinds and
the five program dispositions. Only the standard library is imported (``tomllib``, ``pathlib``, ``typing``), so a
bare ``python3 -I`` interpreter, ``claude_host.sh`` and the engine all read the same two files with zero
``engine.*`` import and no second copy on disk.

Fail-closed: a missing file, a TOML syntax error, a wrong ``schema_version``, a wrongly typed list, a repeated entry,
or a violated subset invariant raises ``InvalidSeatRolesConfig`` / ``InvalidLaunchModesConfig``; a caller never sees
a partial registry or an inline default. A stat-keyed cache ``(resolved_path, st_mtime_ns, st_size)`` revalidates on
every call, so a temporary file a test writes is always read fresh and never answered from a stale parse.
"""
from __future__ import annotations

from pathlib import Path
import tomllib
from typing import Any

SCHEMA_VERSION = 1
_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
SEAT_ROLES_PATH = _CONFIG_DIR / "seat_roles.toml"
LAUNCH_MODES_PATH = _CONFIG_DIR / "launch_modes.toml"


class InvalidSeatRolesConfig(ValueError):
    """config/seat_roles.toml is missing, malformed, or violates a closed invariant; nothing was loaded."""


class InvalidLaunchModesConfig(ValueError):
    """config/launch_modes.toml is missing, malformed, or violates a closed invariant; nothing was loaded."""


_CACHE: dict[str, tuple[tuple[str, int, int], dict[str, Any]]] = {}


def _load(kind: str, path: Path | str | None, invalid: type[ValueError]) -> dict[str, Any]:
    """Read one registry document, revalidating the stat-keyed cache entry before it is trusted."""
    target = (SEAT_ROLES_PATH if kind == "seat_roles" else LAUNCH_MODES_PATH) if path is None else Path(path)
    try:
        resolved = target.resolve()
        info = resolved.stat()
    except OSError as error:
        raise invalid(f"{target}: the registry file cannot be read ({error})") from error
    key = (str(resolved), info.st_mtime_ns, info.st_size)
    cached = _CACHE.get(kind)
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        with resolved.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise invalid(f"{target}: the registry file is not valid TOML ({error})") from error
    if not isinstance(document, dict):
        raise invalid(f"{target}: a registry file is a TOML table, not {type(document).__name__}")
    _CACHE[kind] = (key, document)
    return document


def _table(document: dict[str, Any], name: str, invalid: type[ValueError]) -> dict[str, Any]:
    value = document.get(name)
    if not isinstance(value, dict):
        raise invalid(f"[{name}] must be a TOML table, not {type(value).__name__}")
    return value


def _strings(value: Any, where: str, invalid: type[ValueError], *, allow_empty: bool = True) -> tuple[str, ...]:
    """Validate one TOML array of unique non-empty strings; → its trimmed entries in file order."""
    if not isinstance(value, list):
        raise invalid(f"{where} must be a TOML array of strings, not {type(value).__name__}")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise invalid(f"{where} must hold unique non-empty strings, not {item!r}")
        text = item.strip()
        if text in items:
            raise invalid(f"{where} repeats {text!r}")
        items.append(text)
    if not items and not allow_empty:
        raise invalid(f"{where} must name at least one entry")
    return tuple(items)


def _version(document: dict[str, Any], invalid: type[ValueError]) -> None:
    version = document.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise invalid(f"schema_version must be {SCHEMA_VERSION}, not {version!r}")


# @beacon[
#   id=seat-roles@load,
#   slice_labels=opc-fork-lane,opc-claude-seats,opc-basic,
#   kind=ast,
#   comment=Pure stdlib seat-role registry loader: capped roles must be known and disjoint from manager_only, while fork-only roles need not be script-launchable; unknown TOML tables remain inert (bare python3 -I safe, zero engine imports).,
# ]
def load_seat_roles(*, path: Path | str | None = None) -> dict[str, Any]:
    """Validate the single role registry, including known capped roles disjoint from manager-only roles."""
    document = _load("seat_roles", path, InvalidSeatRolesConfig)
    _version(document, InvalidSeatRolesConfig)
    roles = _table(document, "roles", InvalidSeatRolesConfig)
    all_roles = _strings(roles.get("all"), "[roles].all", InvalidSeatRolesConfig, allow_empty=False)
    launchable = _strings(roles.get("launchable_by_script"), "[roles].launchable_by_script",
                          InvalidSeatRolesConfig)
    capped = _strings(roles.get("concurrency_capped"), "[roles].concurrency_capped", InvalidSeatRolesConfig)
    manager_only = _strings(roles.get("manager_only"), "[roles].manager_only", InvalidSeatRolesConfig)
    known = set(all_roles)
    if not set(capped) <= known:
        raise InvalidSeatRolesConfig(
            f"[roles].concurrency_capped is not a subset of [roles].all: {sorted(set(capped) - known)}")
    if set(capped) & set(manager_only):
        raise InvalidSeatRolesConfig(
            f"[roles].manager_only and [roles].concurrency_capped overlap: "
            f"{sorted(set(capped) & set(manager_only))}")
    if not set(launchable) <= known:
        raise InvalidSeatRolesConfig(
            f"[roles].launchable_by_script is not a subset of [roles].all: {sorted(set(launchable) - known)}")
    if not set(manager_only) <= known:
        raise InvalidSeatRolesConfig(
            f"[roles].manager_only is not a subset of [roles].all: {sorted(set(manager_only) - known)}")
    conversations = _strings(roles.get("manager_conversations"), "[roles].manager_conversations",
                             InvalidSeatRolesConfig, allow_empty=False)
    if not set(conversations) <= known:
        raise InvalidSeatRolesConfig(
            f"[roles].manager_conversations is not a subset of [roles].all: {sorted(set(conversations) - known)}")
    if set(manager_only) & set(launchable):
        raise InvalidSeatRolesConfig(
            f"[roles].manager_only and [roles].launchable_by_script overlap: "
            f"{sorted(set(manager_only) & set(launchable))}")
    return document


def load_launch_modes(*, path: Path | str | None = None) -> dict[str, Any]:
    """Read and validate config/launch_modes.toml; → its document, never a partial or default one."""
    document = _load("launch_modes", path, InvalidLaunchModesConfig)
    _version(document, InvalidLaunchModesConfig)
    modes = _table(document, "modes", InvalidLaunchModesConfig)
    values = _strings(modes.get("values"), "[modes].values", InvalidLaunchModesConfig, allow_empty=False)
    default_native = modes.get("default_native_mode")
    if not isinstance(default_native, str) or default_native.strip() not in values:
        raise InvalidLaunchModesConfig(
            f"[modes].default_native_mode must be one of [modes].values, not {default_native!r}")
    _strings(modes.get("conductor_ladder_roles"), "[modes].conductor_ladder_roles", InvalidLaunchModesConfig,
             allow_empty=False)
    doorbells = _table(document, "fork_doorbells", InvalidLaunchModesConfig)
    doorbell_values = _strings(doorbells.get("values"), "[fork_doorbells].values", InvalidLaunchModesConfig,
                               allow_empty=False)
    doorbell_default = doorbells.get("default")
    if not isinstance(doorbell_default, str) or doorbell_default.strip() not in doorbell_values:
        raise InvalidLaunchModesConfig(
            f"[fork_doorbells].default must be one of [fork_doorbells].values, not {doorbell_default!r}")
    forks = _table(document, "fork_kinds", InvalidLaunchModesConfig)
    fork_values = _strings(forks.get("values"), "[fork_kinds].values", InvalidLaunchModesConfig, allow_empty=False)
    receipt_tags = forks.get("receipt_tags")
    if not isinstance(receipt_tags, dict):
        raise InvalidLaunchModesConfig("[fork_kinds].receipt_tags must be a TOML table of tag names")
    for kind in fork_values:
        tag = receipt_tags.get(kind)
        if not isinstance(tag, str) or not tag.strip():
            raise InvalidLaunchModesConfig(f"[fork_kinds].receipt_tags must name a tag for {kind!r}")
    shared = forks.get("shared_result_tag")
    if not isinstance(shared, str) or not shared.strip():
        raise InvalidLaunchModesConfig("[fork_kinds].shared_result_tag must be a non-empty string")
    _strings(_table(document, "route_kinds", InvalidLaunchModesConfig).get("values"), "[route_kinds].values",
             InvalidLaunchModesConfig, allow_empty=False)
    _strings(_table(document, "program_dispositions", InvalidLaunchModesConfig).get("values"),
             "[program_dispositions].values", InvalidLaunchModesConfig, allow_empty=False)
    return document


def concurrency_capped_roles(*, path: Path | str | None = None) -> tuple[str, ...]:
    """The roles a concurrency cap applies to, in registry order."""
    return tuple(load_seat_roles(path=path)["roles"]["concurrency_capped"])


def launchable_roles(*, path: Path | str | None = None) -> tuple[str, ...]:
    """The roles a script may launch, in registry order."""
    return tuple(load_seat_roles(path=path)["roles"]["launchable_by_script"])


def manager_conversation_roles(*, path: Path | str | None = None) -> tuple[str, ...]:
    """The roles whose sessions are Manager conversations (primary and sub-session), in registry order."""
    return tuple(load_seat_roles(path=path)["roles"]["manager_conversations"])


def all_seat_roles(*, path: Path | str | None = None) -> tuple[str, ...]:
    """Every seat role the vocabulary admits, in registry order."""
    return tuple(load_seat_roles(path=path)["roles"]["all"])


# @beacon[
#   id=seat-roles@seat_cutoff_seconds,
#   slice_labels=opc-fork-lane,opc-claude-seats,opc-basic,
#   kind=ast,
#   comment=Fail-closed reader for [seat_cutoff].cutoff_s in config/seat_roles.toml (strict non-bool integer >= 3600; zero code default; SW-1 / CH-CUT).,
# ]
def seat_cutoff_seconds(*, path: Path | str | None = None) -> int:
    """Return configured [seat_cutoff].cutoff_s (strict non-bool int >= 3600), or raise InvalidSeatRolesConfig."""
    document = load_seat_roles(path=path)
    section = _table(document, "seat_cutoff", InvalidSeatRolesConfig)
    value = section.get("cutoff_s")
    if type(value) is not int or value < 3600:
        raise InvalidSeatRolesConfig(
            f"[seat_cutoff].cutoff_s must be an integer >= 3600, not {value!r}"
        )
    return value


# @beacon[
#   id=seat-roles@park_idle_seconds,
#   slice_labels=opc-session-lifecycle,opc-optimizer-clock,
#   kind=ast,
#   comment=Fail-closed reader for [park].idle_s in config/seat_roles.toml, the hourly idle park's threshold (spec [ap:8A9S5O] rev 14): strict non-bool integer >= 3600, zero code default; absent or lower refuses job:oc-park.,
# ]
def park_idle_seconds(*, path: Path | str | None = None) -> int:
    """Return configured [park].idle_s (strict non-bool int >= 3600), or raise InvalidSeatRolesConfig."""
    document = load_seat_roles(path=path)
    section = _table(document, "park", InvalidSeatRolesConfig)
    value = section.get("idle_s")
    if type(value) is not int or value < 3600:
        raise InvalidSeatRolesConfig(f"[park].idle_s must be an integer >= 3600, not {value!r}")
    return value


def launch_modes(*, path: Path | str | None = None) -> tuple[str, ...]:
    """Every declared launch mode, in registry order."""
    return tuple(load_launch_modes(path=path)["modes"]["values"])


def _role(value: Any) -> str:
    """One normalized role word: underscores become spaces, case folded, whitespace collapsed."""
    return " ".join(str(value).replace("_", " ").casefold().split())


def normalize_launch_modes(value: Any, *, path: Path | str | None = None) -> tuple[str, ...]:
    """Normalize a native route's launch declaration to an ordered tuple of declared modes.

    ``None`` (or an empty declaration) means the registry's ``default_native_mode``; a bare string is one mode; any
    other value must be a list or tuple of mode names. An undeclared mode raises ``ValueError`` and duplicates are
    dropped in first-seen order, exactly as the allocator's own normalizer reads the catalog.
    """
    modes = load_launch_modes(path=path)["modes"]
    allowed = tuple(modes["values"])
    default = modes["default_native_mode"]
    if value is None:
        return (default,)
    raw = [value] if isinstance(value, str) else value
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f"native launch must be a string or list of strings, got {value!r}")
    picked: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"native launch mode must be a non-empty string, got {item!r}")
        mode = item.strip()
        if mode not in allowed:
            raise ValueError(f"unknown launch mode {mode!r} (declared: {', '.join(allowed)})")
        if mode not in picked:
            picked.append(mode)
    return tuple(picked) if picked else (default,)


def ladder_launch_mode(ladder_name: Any, mapped_roles: Any, *, path: Path | str | None = None) -> str:
    """The mode a ladder's launch takes: its Conductor mode when the ladder or a mapped role is a Conductor one."""
    modes = load_launch_modes(path=path)["modes"]
    ladders = modes["conductor_ladder_roles"]
    conductor_words = {_role(name) for name in ladders}
    if isinstance(mapped_roles, str):
        mapped = [mapped_roles]
    else:
        mapped = list(mapped_roles or ())
    if _role(ladder_name) in conductor_words or any(_role(role) in conductor_words for role in mapped):
        return ladders[0]
    return modes["default_native_mode"]


def cast_launch_mode(row: Any, roles: Any = None, *, path: Path | str | None = None) -> str:
    """The mode a cast row's launch takes: its Conductor mode for a Conductor role or Conductor-ladder mapping."""
    modes = load_launch_modes(path=path)["modes"]
    ladders = modes["conductor_ladder_roles"]
    conductor_words = {_role(name) for name in ladders}
    entry = row if isinstance(row, dict) else {}
    role = _role(entry.get("role"))
    if role in conductor_words:
        return ladders[0]
    if isinstance(roles, dict) and any(
            role == _role(candidate) and _role(ladder) in conductor_words for candidate, ladder in roles.items()):
        return ladders[0]
    return modes["default_native_mode"]


def fork_doorbells(*, path: Path | str | None = None) -> tuple[str, ...]:
    """Every fork doorbell choice a fork wait may take."""
    return tuple(load_launch_modes(path=path)["fork_doorbells"]["values"])


def default_fork_doorbell(*, path: Path | str | None = None) -> str:
    """The doorbell a fork wait takes when the caller names none."""
    return load_launch_modes(path=path)["fork_doorbells"]["default"]


def fork_kinds(*, path: Path | str | None = None) -> tuple[str, ...]:
    """The fork kinds a report may name."""
    return tuple(load_launch_modes(path=path)["fork_kinds"]["values"])


def route_kinds(*, path: Path | str | None = None) -> tuple[str, ...]:
    """The six route kinds a fork report may commit."""
    return tuple(load_launch_modes(path=path)["route_kinds"]["values"])


def program_dispositions(*, path: Path | str | None = None) -> tuple[str, ...]:
    """The five dispositions a reported program row may take."""
    return tuple(load_launch_modes(path=path)["program_dispositions"]["values"])


def fork_receipt_tag(fork_kind: Any, *, path: Path | str | None = None) -> str:
    """The Workflowy receipt tag a fork of ``fork_kind`` tags its result page with."""
    tags = load_launch_modes(path=path)["fork_kinds"]["receipt_tags"]
    if fork_kind not in tags:
        raise ValueError(f"unknown fork kind {fork_kind!r} (declared: {', '.join(tags)})")
    return tags[fork_kind]


def shared_result_tag(*, path: Path | str | None = None) -> str:
    """The shared tag every fork result page carries beside its own receipt tag."""
    return load_launch_modes(path=path)["fork_kinds"]["shared_result_tag"]


SEAT_ROLES: tuple[str, ...] = concurrency_capped_roles()
LAUNCH_ROLES: tuple[str, ...] = launchable_roles()
FORK_DOORBELLS: tuple[str, ...] = fork_doorbells()
DEFAULT_FORK_DOORBELL: str = default_fork_doorbell()
SHARED_RESULT_TAG: str = shared_result_tag()
