"""The one record-kind registry over ``config/record_kinds.toml``; standard library only.

Program Core's durable vocabularies live in one declarative file: the AP record
kinds (19 program kinds plus ``page`` and ``unknown``) and the disjoint Docket
entry kinds. This module is the only loader, validator and projector for that
file. It uses no engine, memory, database or third-party module, so a resident
can reload a live edit by stat key without importing the rest of the system.

``retrieval_kind`` is an L3 retrieval category only. ``socket -> "result"``
classifies a search hit; it is never completion, socket-landing or ``## Result``
proof, and a stored socket's kind remains ``socket``.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
from types import MappingProxyType


DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "record_kinds.toml"
# The default path is a git-tracked regular file, never a live-retargeted symlink: resolving it once at import
# keeps the /mnt/e 9P path walk off every read while the stat key still reloads a live edit.
_DEFAULT_RAW = DEFAULT_PATH
_DEFAULT_RESOLVED = DEFAULT_PATH.resolve()
LIST_VERSION = 1
PROGRAM_FAMILIES = frozenset({"program", "plan", "state", "work", "account", "message", "support"})
ALL_FAMILIES = PROGRAM_FAMILIES | frozenset({"outside", "unknown"})
RETRIEVAL_KINDS = frozenset({
    "root", "skyview", "spec", "card", "state", "other", "result", "decision",
    "for-human", "steer", "boom-answer", "detail",
})
_TAG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RECORD_FIELDS = frozenset({"family", "test", "tags", "retrieval_kind"})
_ENTRY_FIELDS = frozenset({"test"})
_TOP_FIELDS = frozenset({"list_version", "records", "entries"})


class UnknownRecordKind(KeyError):
    """The caller named no registered record kind."""


class InvalidRecordKindsConfig(ValueError):
    """The catalog does not conform to the record-kind schema."""


@dataclass(frozen=True)
class RecordKindSpec:
    """One record kind's family, evidence rule, tags and retrieval projection."""

    name: str
    family: str
    test: str
    tags: tuple[str, ...] = ()
    retrieval_kind: str | None = None

    @property
    def is_program_kind(self) -> bool:
        return self.family not in ("outside", "unknown")


@dataclass(frozen=True)
class EntryKindSpec:
    """One Docket entry kind and the test that recognises it."""

    name: str
    test: str


@dataclass(frozen=True)
class RecordKindsCatalog:
    """The validated, immutable catalog and its two lookup projections."""

    list_version: int
    records: Mapping[str, RecordKindSpec]
    entries: Mapping[str, EntryKindSpec]
    tag_to_kind: Mapping[str, str]
    retrieval_projection: Mapping[str, str | None]


def _invalid(path: Path, message: str) -> InvalidRecordKindsConfig:
    return InvalidRecordKindsConfig(f"{path}: {message}")


def _test_value(path: Path, name: str, row: dict) -> str:
    value = row.get("test")
    if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
        raise _invalid(path, f"kind {name!r} requires a non-empty single-line test")
    return value


def _parse_and_validate(path: Path) -> RecordKindsCatalog:
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except tomllib.TOMLDecodeError as error:
        raise _invalid(path, str(error)) from error
    unknown = set(data) - _TOP_FIELDS
    if unknown:
        raise _invalid(path, "unknown top-level keys: " + ", ".join(sorted(unknown)))
    if type(data.get("list_version")) is not int or data.get("list_version") != LIST_VERSION:
        raise _invalid(path, f"expected list_version = {LIST_VERSION}")
    records_raw, entries_raw = data.get("records"), data.get("entries")
    if not isinstance(records_raw, dict):
        raise _invalid(path, "records must be a table")
    if not isinstance(entries_raw, dict):
        raise _invalid(path, "entries must be a table")
    overlap = set(records_raw) & set(entries_raw)
    if overlap:
        raise _invalid(path, "record and Docket kinds overlap: " + ", ".join(sorted(overlap)))

    records: dict[str, RecordKindSpec] = {}
    tag_to_kind: dict[str, str] = {}
    for name, row in records_raw.items():
        if not isinstance(row, dict):
            raise _invalid(path, f"kind {name!r} must be a table")
        unknown = set(row) - _RECORD_FIELDS
        if unknown:
            raise _invalid(path, f"kind {name!r} has unknown keys: " + ", ".join(sorted(unknown)))
        family = row.get("family")
        if not isinstance(family, str) or family not in ALL_FAMILIES:
            raise _invalid(path, f"kind {name!r} has an invalid family")
        test = _test_value(path, name, row)
        tags_raw = row.get("tags", [])
        if not isinstance(tags_raw, list):
            raise _invalid(path, f"kind {name!r} tags must be a list")
        tags: list[str] = []
        for tag in tags_raw:
            if not isinstance(tag, str) or not _TAG.fullmatch(tag):
                raise _invalid(path, f"kind {name!r} has an invalid tag {tag!r}")
            if tag in tags:
                raise _invalid(path, f"kind {name!r} repeats tag {tag!r}")
            if tag in tag_to_kind:
                raise _invalid(path, f"tag {tag!r} is used by both {tag_to_kind[tag]!r} and {name!r}")
            tags.append(tag)
            tag_to_kind[tag] = name
        program = family in PROGRAM_FAMILIES
        if program:
            if "retrieval_kind" not in row:
                raise _invalid(path, f"kind {name!r} requires a retrieval_kind")
            retrieval = row["retrieval_kind"]
            if not isinstance(retrieval, str) or retrieval not in RETRIEVAL_KINDS:
                raise _invalid(path, f"kind {name!r} has an invalid retrieval_kind {retrieval!r}")
        else:
            if "retrieval_kind" in row:
                raise _invalid(path, f"kind {name!r} must not declare retrieval_kind")
            retrieval = None
        records[name] = RecordKindSpec(name=name, family=family, test=test,
                                       tags=tuple(tags), retrieval_kind=retrieval)

    entries: dict[str, EntryKindSpec] = {}
    for name, row in entries_raw.items():
        if not isinstance(row, dict):
            raise _invalid(path, f"entry kind {name!r} must be a table")
        unknown = set(row) - _ENTRY_FIELDS
        if unknown:
            raise _invalid(path, f"entry kind {name!r} has unknown keys: " + ", ".join(sorted(unknown)))
        entries[name] = EntryKindSpec(name=name, test=_test_value(path, name, row))

    projection = {name: spec.retrieval_kind for name, spec in records.items()}
    return RecordKindsCatalog(
        list_version=data["list_version"],
        records=MappingProxyType(records),
        entries=MappingProxyType(entries),
        tag_to_kind=MappingProxyType(tag_to_kind),
        retrieval_projection=MappingProxyType(projection),
    )


_cache: tuple[tuple[Path, int, int], RecordKindsCatalog] | None = None


def _load(path: Path | None = None) -> RecordKindsCatalog:
    global _cache
    if path is None and Path(DEFAULT_PATH) == _DEFAULT_RAW:
        resolved = _DEFAULT_RESOLVED
    else:
        resolved = Path(path if path is not None else DEFAULT_PATH).resolve()
    stat = resolved.stat()
    key = (resolved, stat.st_mtime_ns, stat.st_size)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    catalog = _parse_and_validate(resolved)
    _cache = (key, catalog)
    return catalog


def _one(path: Path | None, catalog: RecordKindsCatalog | None) -> RecordKindsCatalog:
    return catalog if catalog is not None else _load(path)


# @beacon[
#   id=record-kinds@catalog,
#   slice_labels=opc-record-kinds,opc-memory,
#   kind=ast,
#   comment=Load, validate and cache the one config/record_kinds.toml registry by resolved path and stat key, returning immutable record and Docket specs with tag and retrieval projections; a live edit reloads without a second loader or restart.,
# ]
def catalog(*, path: Path | None = None) -> RecordKindsCatalog:
    """Return the validated catalog, reloading when its stat key changes."""
    return _load(path)


def get_record_kind(kind: str, *, path: Path | None = None,
                    catalog: RecordKindsCatalog | None = None) -> RecordKindSpec:
    """Return one registered record kind; an unregistered name raises."""
    found = _one(path, catalog).records.get(kind) if isinstance(kind, str) else None
    if found is None:
        raise UnknownRecordKind(f"unknown record kind: {kind!r}")
    return found


def is_known_record_kind(kind: str | None, *, path: Path | None = None,
                         catalog: RecordKindsCatalog | None = None) -> bool:
    """True only for one registered record-kind name."""
    return isinstance(kind, str) and kind in _one(path, catalog).records


def list_record_kinds(*, family: str | None = None, program_only: bool = False,
                      path: Path | None = None,
                      catalog: RecordKindsCatalog | None = None) -> tuple[RecordKindSpec, ...]:
    """List record kinds in document order, optionally by family or program kinds only."""
    if family is not None and family not in ALL_FAMILIES:
        raise ValueError(f"unknown record family: {family!r}")
    return tuple(spec for spec in _one(path, catalog).records.values()
                 if (family is None or spec.family == family)
                 and (not program_only or spec.is_program_kind))


def list_entry_kinds(*, path: Path | None = None,
                     catalog: RecordKindsCatalog | None = None) -> tuple[EntryKindSpec, ...]:
    """List every Docket entry kind in document order."""
    return tuple(_one(path, catalog).entries.values())


def family_of(kind: str | None, *, path: Path | None = None,
              catalog: RecordKindsCatalog | None = None) -> str:
    """Return a registered kind's family, or ``unknown`` for anything unregistered."""
    spec = _one(path, catalog).records.get(kind) if isinstance(kind, str) else None
    return spec.family if spec is not None else "unknown"


# @beacon[
#   id=record-kinds@retrieval_kind_of,
#   slice_labels=opc-record-kinds,opc-memory,
#   kind=ast,
#   comment=Project one stored record kind to its declared L3 retrieval category from the single catalog; socket maps to result as a search category only and is never completion or landing proof, while page, unknown, absent or unregistered kinds return None for the caller's Workflowy fallback.,
# ]
def retrieval_kind_of(kind: str | None, *, path: Path | None = None,
                      catalog: RecordKindsCatalog | None = None) -> str | None:
    """Return the declared retrieval category, or None where callers must fall back."""
    spec = _one(path, catalog).records.get(kind) if isinstance(kind, str) else None
    return spec.retrieval_kind if spec is not None else None


def retrieval_projection(*, path: Path | None = None,
                         catalog: RecordKindsCatalog | None = None) -> Mapping[str, str | None]:
    """Return the read-only retrieval projection for every record kind."""
    return _one(path, catalog).retrieval_projection


def tags_for(kind: str, *, path: Path | None = None,
             catalog: RecordKindsCatalog | None = None) -> tuple[str, ...]:
    """Return one record kind's declared tags in order; an unregistered name raises."""
    return get_record_kind(kind, path=path, catalog=catalog).tags


def kind_for_tag(tag: str | None, *, path: Path | None = None,
                 catalog: RecordKindsCatalog | None = None) -> str | None:
    """Resolve a bare, postfixed or ``#``-prefixed tag to its record kind, or None."""
    if not isinstance(tag, str):
        return None
    text = tag.strip()
    if text.startswith("#"):
        text = text[1:]
    base = text.split("--", 1)[0].casefold()
    return _one(path, catalog).tag_to_kind.get(base) if base else None


def program_root_tag(*, path: Path | None = None,
                     catalog: RecordKindsCatalog | None = None) -> str:
    """Return the program kind's first tag, the one live program-root marker."""
    return get_record_kind("program", path=path, catalog=catalog).tags[0]
