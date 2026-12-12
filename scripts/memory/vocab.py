"""The single authority for memory source kinds, closed enums and claim horizons.

config/memory_vocab.toml is the one place a document-key prefix, a closed enum
or a default claim horizon is written down. Every store and reader asks this
module instead of keeping its own copy, so a new source kind or a changed
horizon reaches all of them at once.

load_vocab() is stat-keyed: an unchanged file returns the very same frozen
MemoryVocab instance, and an edited file is re-read on the next call. No
mutable structure ever leaves the loader, so a caller cannot edit the
vocabulary it was handed.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from types import MappingProxyType

DEFAULT_PATH: Path = Path(__file__).resolve().parents[2] / "config" / "memory_vocab.toml"
VOCAB_VERSION: int = 1
_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {"vocab_version", "source_kinds", "enums", "claim_default_days"})
_REQUIRED_ENUMS: tuple[str, ...] = (
    "export_states",
    "adjudication_states",
    "claim_kinds",
    "claim_scopes",
    "claim_states",
    "claim_run_states",
    "chunk_classes",
    "edge_hows",
    "ingest_scopes",
)


@dataclass(frozen=True)
class MemoryVocab:
    """One immutable snapshot of config/memory_vocab.toml.

    prefix_order keeps the file's [source_kinds] declaration order, which is the
    order a reader must try prefixes in before falling back to length, and
    prefix_to_kind is its reverse. The nine enum fields carry the same values as
    enums[key] and exist so callers can name one enum directly.
    """

    vocab_version: int
    source_kinds: Mapping[str, str]
    prefix_order: tuple[str, ...]
    prefix_to_kind: Mapping[str, str]
    enums: Mapping[str, frozenset[str]]
    export_states: frozenset[str]
    adjudication_states: frozenset[str]
    claim_kinds: frozenset[str]
    claim_scopes: frozenset[str]
    claim_states: frozenset[str]
    claim_run_states: frozenset[str]
    chunk_classes: frozenset[str]
    edge_hows: frozenset[str]
    ingest_scopes: frozenset[str]
    claim_default_days: Mapping[str, int]


_CACHE: dict[Path, tuple[tuple[int, int], MemoryVocab]] = {}


def _table(data: Mapping[str, object], field: str) -> dict:
    """Return one required TOML table, refusing every other shape loudly."""
    value = data.get(field)
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a TOML table, got {type(value).__name__}")
    return value


def _string_table(data: Mapping[str, object], field: str) -> dict:
    """Return a required table of non-empty string values keyed by non-empty names."""
    table = _table(data, field)
    if not table:
        raise ValueError(f"{field} must not be empty")
    for key, value in table.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"{field} needs a non-empty string name, got {key!r}")
        if not isinstance(value, str) or not value:
            raise ValueError(f"{field}.{key} must be a non-empty string, got {value!r}")
    values = list(table.values())
    if len(set(values)) != len(values):
        raise ValueError(f"{field} values must be unique, got {values!r}")
    return table


def _parse(target: Path) -> MemoryVocab:
    """Read and validate one vocabulary file; every violation is a ValueError."""
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{target}: invalid TOML: {exc}") from exc
    keys = set(data)
    if keys != _TOP_LEVEL_KEYS:
        raise ValueError(
            f"{target} must declare exactly {sorted(_TOP_LEVEL_KEYS)}; "
            f"missing {sorted(_TOP_LEVEL_KEYS - keys)}, unexpected {sorted(keys - _TOP_LEVEL_KEYS)}")
    version = data["vocab_version"]
    if type(version) is not int or version != VOCAB_VERSION:
        raise ValueError(f"{target}: vocab_version must be {VOCAB_VERSION}, got {version!r}")
    source_kinds = _string_table(data, "source_kinds")
    enums = _table(data, "enums")
    if set(enums) != set(_REQUIRED_ENUMS):
        raise ValueError(
            f"{target}: enums must declare exactly {list(_REQUIRED_ENUMS)}; "
            f"missing {sorted(set(_REQUIRED_ENUMS) - set(enums))}, "
            f"unexpected {sorted(set(enums) - set(_REQUIRED_ENUMS))}")
    members: dict[str, frozenset[str]] = {}
    for name in _REQUIRED_ENUMS:
        values = enums[name]
        if not isinstance(values, list) or not values:
            raise ValueError(f"{target}: enums.{name} must be a non-empty list of strings")
        for value in values:
            if not isinstance(value, str) or not value:
                raise ValueError(f"{target}: enums.{name} has a non-string member {value!r}")
        members[name] = frozenset(values)
    days = _table(data, "claim_default_days")
    for kind, horizon in days.items():
        if kind not in members["claim_kinds"]:
            raise ValueError(f"{target}: claim_default_days.{kind} is not a claim kind")
        if type(horizon) is not int or horizon <= 0:
            raise ValueError(f"{target}: claim_default_days.{kind} must be a positive integer, got {horizon!r}")
    return MemoryVocab(
        vocab_version=version,
        source_kinds=MappingProxyType(dict(source_kinds)),
        prefix_order=tuple(source_kinds.values()),
        prefix_to_kind=MappingProxyType({prefix: kind for kind, prefix in source_kinds.items()}),
        enums=MappingProxyType(dict(members)),
        **members,
        claim_default_days=MappingProxyType(dict(days)),
    )


# @beacon[
#   id=opc-memory@load_vocab,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Sole stat-keyed loader for config/memory_vocab.toml returning frozen immutable MemoryVocab with source-kind prefixes, closed enums, and claim default horizons.,
# ]
def load_vocab(path: str | os.PathLike[str] | None = None) -> MemoryVocab:
    """Return the vocabulary for one file, re-parsed only when its stat changes."""
    target = DEFAULT_PATH.resolve() if path is None else Path(path).expanduser().resolve()
    stat = target.stat()
    stat_key = (stat.st_mtime_ns, stat.st_size)
    cached = _CACHE.get(target)
    if cached is not None and cached[0] == stat_key:
        return cached[1]
    vocab = _parse(target)
    _CACHE[target] = (stat_key, vocab)
    return vocab


def split_doc_key(key: str, *, vocab: MemoryVocab | None = None) -> tuple[str, str]:
    """Split one document key into (source_kind, source_id); unknown or empty is an error."""
    if not isinstance(key, str) or not key:
        raise ValueError(f"document key must be a non-empty string, got {key!r}")
    book = vocab if vocab is not None else load_vocab()
    for prefix in sorted(book.prefix_order, key=len, reverse=True):
        if key.startswith(prefix):
            source_id = key[len(prefix):]
            if not source_id:
                raise ValueError(f"empty source_id in document key: {key!r}")
            return book.prefix_to_kind[prefix], source_id
    raise ValueError(f"unknown document key prefix: {key!r}")


def format_doc_key(source_kind: str, source_id: str, *, vocab: MemoryVocab | None = None) -> str:
    """Build the one document key a source kind and a source id address."""
    book = vocab if vocab is not None else load_vocab()
    if not isinstance(source_kind, str) or source_kind not in book.source_kinds:
        raise ValueError(
            f"unknown source kind: {source_kind!r}; expected one of {sorted(book.source_kinds)}")
    if not isinstance(source_id, str) or not source_id:
        raise ValueError(f"source_id must be a non-empty string, got {source_id!r}")
    return f"{book.source_kinds[source_kind]}{source_id}"


def validate_enum(value: str, allowed: frozenset[str], field: str) -> str:
    """Return value when it is one of allowed; anything else names the field and its choices."""
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"invalid {field}: {value!r}; expected one of {sorted(allowed)}")
    return value
