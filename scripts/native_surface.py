#!/usr/bin/env python3
"""The one inventory of the native surface, read from `config/native_surface.toml`.

Every question this harness asks about something a runtime sets, emits, or reads is answered here, by an exact entry
for `(runtime, surface, name)`: the launch and the collector ask whether a name may reach a child, the stream readers
ask whether a frame type or subtype is known, the update checks ask whether a binary lost something, and the reading
asks which names are accounted for. The file is reviewed by commit like `config/delivery.toml`; `docs/native-surface.md`
says how to review an item.

Standard library only (`tomllib`), pure, loaded once per process at import. A file that does not parse, or whose
`schema` is not 1, raises `InventoryError` here: a bad commit of the same class as a syntax error in a module, since a
running process loaded its own copy at its start and a start onto the bad commit fails before it stops anything.
"""
from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "native_surface.toml"

_TOP_LEVEL = frozenset({"schema", "runtime", "path", "service", "surface"})
STATUSES = frozenset({"consumed", "ignored", "session", "set"})
_REVISION_HEX_DIGITS = 12


class InventoryError(Exception):
    """The inventory file does not parse, or does not follow schema 1."""


def _strings(value, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InventoryError(f"{where} must be a list of strings")
    return tuple(value)


def _posix_paths(value, where: str) -> tuple[str, ...]:
    items = _strings(value, where)
    if not items:
        raise InventoryError(f"{where} must be a non-empty list of absolute POSIX paths")
    for item in items:
        if not item.strip() or item != item.strip() or not item.startswith("/"):
            raise InventoryError(f"{where}: invalid absolute POSIX path {item!r}")
    return items


def _table(value, where: str) -> dict:
    if not isinstance(value, dict):
        raise InventoryError(f"{where} must be a table")
    return value


def _why(value, where: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise InventoryError(f"{where}.why must be a table of strings")
    return dict(value)


def _load(path: Path) -> dict:
    """Read and validate one inventory file → the normalized document, with its revision. Raises InventoryError."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise InventoryError(f"{path}: {error.strerror or error}") from None
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise InventoryError(f"{path.name}: {error}") from None
    if not isinstance(document, dict):
        raise InventoryError(f"{path.name}: not a TOML table")
    unknown = sorted(set(document) - _TOP_LEVEL)
    if unknown:
        raise InventoryError(f"{path.name}: unknown top-level key(s): {', '.join(unknown)}")
    schema = document.get("schema")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema != 1:
        raise InventoryError(f"{path.name}: schema is {schema!r}, expected 1")
    if "path" not in document:
        raise InventoryError(f"{path.name}: missing the [path] table")

    runtimes: dict[str, tuple[str, ...]] = {}
    for runtime, table in _table(document.get("runtime", {}), "[runtime]").items():
        runtimes[runtime] = _strings(_table(table, f"[runtime.{runtime}]").get("env_prefixes", []),
                                    f"[runtime.{runtime}] env_prefixes")

    services: dict[str, dict] = {}
    for name, table in _table(document.get("service", {}), "[service]").items():
        table = _table(table, f"[service.{name}]")
        services[name] = {
            "starter": _strings(table.get("starter", []), f"[service.{name}] starter"),
            "own": _strings(table.get("own", []), f"[service.{name}] own"),
            "why": _why(table.get("why", {}), f"[service.{name}]"),
        }

    path_table = _table(document["path"], "[path]")
    if "base_posix_path" not in path_table:
        raise InventoryError(f"{path.name}: missing [path] base_posix_path")
    path_config = {
        "base_posix_path": _posix_paths(path_table["base_posix_path"], "[path] base_posix_path"),
        "wsl_system_tail": _strings(path_table.get("wsl_system_tail", []), "[path] wsl_system_tail"),
        "windows_user_tail": _strings(path_table.get("windows_user_tail", []), "[path] windows_user_tail"),
    }

    surfaces: dict[str, dict[str, dict[str, dict]]] = {}
    for runtime, table in _table(document.get("surface", {}), "[surface]").items():
        surfaces[runtime] = {}
        for surface, entries in _table(table, f"[surface.{runtime}]").items():
            entries = _table(entries, f"[surface.{runtime}.{surface}]")
            normalized: dict[str, dict] = {}
            for name, entry in entries.items():
                where = f"[surface.{runtime}.{surface}] {name}"
                entry = _table(entry, where)
                status = entry.get("status")
                if status not in STATUSES:
                    raise InventoryError(f"{where}: status {status!r} is not one of {', '.join(sorted(STATUSES))}")
                if status == "ignored" and not (isinstance(entry.get("why"), str) and entry["why"].strip()):
                    raise InventoryError(f"{where}: an ignored entry needs a non-empty why")
                for field in ("consumer", "why", "version"):
                    if field in entry and not isinstance(entry[field], str):
                        raise InventoryError(f"{where}: {field} must be a string")
                normalized[name] = dict(entry)
            surfaces[runtime][surface] = normalized

    return {"revision": hashlib.sha256(raw).hexdigest()[:_REVISION_HEX_DIGITS],
            "runtimes": runtimes, "services": services, "path": path_config, "surfaces": surfaces}


_DATA = _load(CONFIG_PATH)
# Most specific prefix first, so AGY_CONTEXT_ (the harness's) wins over AGY_ (Antigravity's), and vice versa.
_PREFIXES = tuple(sorted(((prefix, runtime) for runtime, prefixes in _DATA["runtimes"].items() for prefix in prefixes),
                         key=lambda pair: len(pair[0]), reverse=True))
_SESSION_ENV = {runtime: frozenset(name for name, entry in surfaces.get("env", {}).items() if entry.get("status") == "session")
                for runtime, surfaces in _DATA["surfaces"].items()}
_SESSION_OWNER = {name: runtime for runtime, names_ in _SESSION_ENV.items() for name in names_}
RUNTIMES = tuple(_DATA["runtimes"])
"""The runtimes the inventory declares, in its own order."""


# @beacon[
#   id=native-surface@known,
#   slice_labels=opc-runtime-compat,
#   kind=ast,
#   comment=The one answer to whether the harness knows a native item: an exact entry for (runtime, surface, name) in config/native_surface.toml. There is no pattern matching inside a surface, so an entry is a review and its absence is an unknown that nothing refuses.,
# ]
def known(runtime: str, surface: str, name: str) -> bool:
    """True exactly when the inventory holds an entry for this item on this commit."""
    table = _DATA["surfaces"].get(runtime, {}).get(surface)
    return table is not None and name in table


def entry(runtime: str, surface: str, name: str) -> dict | None:
    """One surface entry as a plain dict (``status`` and any declared field such as ``hidden``), or None."""
    table = _DATA["surfaces"].get(runtime, {}).get(surface)
    if table is None or name not in table:
        return None
    return dict(table[name])


def names(runtime: str, surface: str, status: str | None = None) -> frozenset[str]:
    """Every name one surface of one runtime holds, or only those with one status. An absent surface is empty."""
    table = _DATA["surfaces"].get(runtime, {}).get(surface)
    if table is None:
        return frozenset()
    if status is None:
        return frozenset(table)
    return frozenset(name for name, entry in table.items() if entry.get("status") == status)


def env_runtime(name: str) -> str | None:
    """The runtime whose declared prefix or session name this environment name is, else None."""
    for prefix, runtime in _PREFIXES:
        if name.startswith(prefix):
            return runtime
    return _SESSION_OWNER.get(name)


def service(name: str) -> dict:
    """One service's `{"starter": (...), "own": (...)}`. Raises KeyError for a service the inventory does not declare."""
    declaration = _DATA["services"].get(name)
    if declaration is None:
        raise KeyError(name)
    return {"starter": declaration["starter"], "own": declaration["own"]}


def path_config() -> dict:
    """The declared base POSIX PATH and WSL-only PATH tails: `{"base_posix_path": (...), "wsl_system_tail": (...), "windows_user_tail": (...)}`."""
    return dict(_DATA["path"])


def revision() -> str:
    """The file's own identity: 12 hex digits of the SHA-256 of its bytes."""
    return _DATA["revision"]
