"""The reloadable session-kind catalog; launchers resolve birth class and owner here.

The five lifetime classes belong to session_card; row codes belong to oc_stamp.
No runtime, engine, or third-party dependency is needed to read this catalog.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from session_card import LIFETIME_CLASSES


DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "session_kinds.toml"
TRAITS = ("is_conductor", "is_manager", "is_work", "is_seat", "is_fork")
_cache: tuple[tuple[Path, int, int], dict[str, SessionKind]] | None = None


class UnknownSessionKind(KeyError):
    """The caller named no registered session kind."""


class InvalidSessionKindsConfig(ValueError):
    """The catalog does not conform to the session-kind schema."""


@dataclass(frozen=True)
class SessionKind:
    """One kind's birth class, default accounting owner, row reference and traits."""

    name: str
    lifetime_class: str
    accounting_owner: str
    default_row: str | None
    description: str
    is_conductor: bool = False
    is_manager: bool = False
    is_work: bool = False
    is_seat: bool = False
    is_fork: bool = False


def _parse_and_validate(path: Path) -> dict[str, SessionKind]:
    # Deferred: vocab imports oc_stamp, so catalog import must not import it back.
    from oc_stamp import ROWS

    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except tomllib.TOMLDecodeError as error:
        raise InvalidSessionKindsConfig(f"{path}: {error}") from error
    if set(data) != {"list_version", "kinds"} or type(data.get("list_version")) is not int or data["list_version"] != 1:
        raise InvalidSessionKindsConfig(f"{path}: expected list_version = 1 and kinds tables")
    if not isinstance(data["kinds"], dict) or not data["kinds"]:
        raise InvalidSessionKindsConfig(f"{path}: kinds must be a non-empty table")
    result = {}
    allowed = {"lifetime_class", "accounting_owner", "default_row", "description", *TRAITS}
    for name, row in data["kinds"].items():
        if not isinstance(row, dict):
            raise InvalidSessionKindsConfig(f"{path}: kind {name!r} must be a table")
        unknown = set(row) - allowed
        if unknown:
            raise InvalidSessionKindsConfig(f"{path}: kind {name!r} has unknown keys: {', '.join(sorted(unknown))}")
        for key in ("lifetime_class", "accounting_owner", "description"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise InvalidSessionKindsConfig(f"{path}: kind {name!r} requires a non-empty {key}")
        if row["lifetime_class"] not in LIFETIME_CLASSES:
            raise InvalidSessionKindsConfig(f"{path}: kind {name!r} has invalid lifetime_class {row['lifetime_class']!r}")
        if "default_row" in row and (not isinstance(row["default_row"], str) or row["default_row"] not in ROWS):
            raise InvalidSessionKindsConfig(f"{path}: kind {name!r} has unknown default_row {row['default_row']!r}")
        for trait in TRAITS:
            if trait in row and type(row[trait]) is not bool:
                raise InvalidSessionKindsConfig(f"{path}: kind {name!r} requires a boolean {trait}")
        result[name] = SessionKind(name=name, default_row=row.get("default_row"),
                                   **{key: value for key, value in row.items() if key != "default_row"})
    return result


def _load(path: Path | None = None) -> dict[str, SessionKind]:
    global _cache
    resolved = Path(path if path is not None else DEFAULT_PATH).resolve()
    stat = resolved.stat()
    key = (resolved, stat.st_mtime_ns, stat.st_size)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    rows = _parse_and_validate(resolved)
    _cache = (key, rows)
    return rows


# @beacon[
#   id=session-kinds@get_kind,
#   slice_labels=opc-session-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Read one validated session kind from the sole TOML registry with a resolved-path mtime-nanoseconds and size cache key; edits reload in the same process without restarting a resident.,
# ]
def get_kind(kind: str, *, path: Path | None = None) -> SessionKind:
    """Return the registered kind, reloading the catalog when its stat key changes."""
    try:
        return _load(path)[kind]
    except KeyError:
        raise UnknownSessionKind(f"unknown session kind: {kind!r}") from None


# @beacon[
#   id=session-kinds@list_kinds,
#   slice_labels=opc-session-lifecycle,opc-program-core,
#   kind=ast,
#   comment=List validated session kinds in TOML order optionally filtered by the sole five-class enum; each call observes a changed catalog stat key without an unbounded cache.,
# ]
def list_kinds(*, lifetime_class: str | None = None, path: Path | None = None) -> tuple[SessionKind, ...]:
    """List all kinds in document order, or those of a valid lifetime class."""
    if lifetime_class is not None and lifetime_class not in LIFETIME_CLASSES:
        raise ValueError(f"unknown lifetime class: {lifetime_class!r}")
    return tuple(row for row in _load(path).values() if lifetime_class is None or row.lifetime_class == lifetime_class)


# @beacon[
#   id=session-kinds@accounting_owner,
#   slice_labels=opc-session-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Resolve birth accounting attribution as normalized program then standing role then a helper or seat fork parent owner then the registered default; no historical session is re-attributed.,
# ]
def accounting_owner(kind: str, *, program: str | None = None, standing_role: str | None = None,
                     parent_owner: str | None = None, path: Path | None = None) -> str:
    """Resolve the owner once at birth, with program and explicit relationships first."""
    row = get_kind(kind, path=path)
    if isinstance(program, str) and program.strip():
        text = program.strip()
        match = re.fullmatch(r"\[?ap:([A-Za-z0-9]+)\]?", text, re.I)
        if match:
            return f"[ap:{match[1].upper()}]"
        return f"[ap:{text}]" if re.fullmatch(r"[A-Z0-9]{6}", text) else text
    if kind == "standing" and isinstance(standing_role, str) and standing_role.strip():
        return f"standing:{standing_role.strip()}"
    if kind in ("helper", "seat_fork") and isinstance(parent_owner, str) and parent_owner.strip():
        return parent_owner.strip()
    return row.accounting_owner


# @beacon[
#   id=session-kinds@has_trait,
#   slice_labels=opc-session-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Read one registry-owned kind trait; absent or legacy unknown kinds return false so historical fork compatibility stays explicit at each reader.,
# ]
def has_trait(kind: str | None, trait: str, *, path: Path | None = None) -> bool:
    """Read a declared trait; historical kinds and a missing kind have none."""
    if trait not in TRAITS:
        raise ValueError(f"unknown session kind trait: {trait!r}")
    if kind is None:
        return False
    try:
        return getattr(get_kind(kind, path=path), trait)
    except UnknownSessionKind:
        return False
