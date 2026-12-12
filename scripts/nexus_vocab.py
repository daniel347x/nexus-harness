"""The one NEXUS Dock-vocabulary boundary: the pinned snapshot, the live decoder, and pure tag classification.

``config/nexus_vocab.toml`` is the commit-pinned ``system.config.get`` Dock vocabulary.
``load_dock_vocabulary`` reads and validates it behind a stat-keyed cache (a live edit reloads);
``vocabulary_from_bases`` builds the explicit ``--dock-tags`` override on the same postfix sets.
``decode_config_get`` and ``fetch_dock_vocabulary`` are the only live wire path: one call, strict
decoding, and a typed error - never a silent fallback to the snapshot.

``classify_dock_tags`` and its wrappers are pure predicates over one ``DockVocabulary``: an active
Dock tag is exactly a bare ``#<base>`` from ``anchor_dock_tags`` or ``#<base>--<postfix>`` whose
postfix is in ``local_dock_postfixes`` plus ``favorite_dock_postfixes``. A ``--deprecated`` postfix
sets ``is_deprecated`` but never makes the tag Dock identity, and any other postfix is ignored, so
every consumer answers the same way and no classification calls NEXUS or re-reads the file per node.

Imports stay on the standard library plus ``workflowy_invocation`` (the shared wire-error reader):
no ``engine`` or ``backup`` module, no archive or export sibling module, and no snapshot JSON.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
import html
import json
import re
from typing import Any
import tomllib

from workflowy_invocation import tool_error


DEFAULT_PATH: Path = Path(__file__).resolve().parents[1] / "config" / "nexus_vocab.toml"
_DEFAULT_RAW = DEFAULT_PATH
_DEFAULT_RESOLVED = DEFAULT_PATH.resolve()
SCHEMA_VERSION: int = 1
SOURCES: frozenset[str] = frozenset({"configured_snapshot", "nexus_config_get", "explicit_override"})

DOCK_FIELDS: tuple[str, ...] = (
    "anchor_dock_tags", "local_dock_postfixes", "favorite_dock_postfixes", "deprecated_dock_postfixes",
)
_TOP_LEVEL_KEYS = frozenset({"schema_version", "source", "dock"})
_DOCK_KEYS = frozenset(DOCK_FIELDS)
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]*")
_TRAILING_TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")
_TAG_TEXT = re.compile(r"#([\w-]+)")


class NexusVocabError(Exception):
    """Base error for the NEXUS Dock-vocabulary boundary."""


class InvalidNexusVocabConfig(NexusVocabError, ValueError):
    """``config/nexus_vocab.toml`` (or an explicit base override) is missing or invalid."""


class InvalidNexusVocabPayload(NexusVocabError, ValueError):
    """A live ``system.config.get`` reply carries no valid Dock vocabulary."""


class NexusVocabUnavailable(NexusVocabError, RuntimeError):
    """The live vocabulary could not be fetched; the caller never falls back to the snapshot."""

    def __init__(self, message: str, *, code: str | None = None, error: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code: str | None = code if isinstance(code, str) and code else None
        self.error: dict[str, Any] = dict(error) if isinstance(error, Mapping) else {}


@dataclass(frozen=True)
class DockVocabulary:
    """One validated snapshot of the NEXUS Dock vocabulary; all sets derive from it locally."""

    schema_version: int
    bases: tuple[str, ...]
    local_postfixes: tuple[str, ...]
    favorite_postfixes: tuple[str, ...]
    deprecated_postfixes: tuple[str, ...]
    source: str

    @property
    def base_set(self) -> frozenset[str]:
        return frozenset(self.bases)

    @property
    def local_set(self) -> frozenset[str]:
        return frozenset(self.local_postfixes)

    @property
    def favorite_set(self) -> frozenset[str]:
        return frozenset(self.favorite_postfixes)

    @property
    def deprecated_set(self) -> frozenset[str]:
        return frozenset(self.deprecated_postfixes)

    @property
    def active_postfixes(self) -> frozenset[str]:
        return self.local_set | self.favorite_set

    @property
    def hash_bases(self) -> tuple[str, ...]:
        return tuple(f"#{base}" for base in self.bases)


@dataclass(frozen=True)
class DockTagStatus:
    """What a bag of tags says about Dock identity, in encounter order."""

    is_dock: bool
    is_local: bool
    is_favorite: bool
    is_deprecated: bool
    bases: tuple[str, ...]
    matched_tags: tuple[str, ...]


def _tokens(value: Any, field: str, error: type[ValueError], *, kind: str) -> tuple[str, ...]:
    """Normalize one tag/postfix list: strip, drop one leading '#' on bases, casefold, dedupe in order."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise error(f"{field} must be a list of strings")
    normalized: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise error(f"{field} must hold only strings")
        token = entry.strip()
        if kind == "base" and token.startswith("#"):
            token = token[1:]
        token = token.casefold()
        if not token or "--" in token or _TOKEN.fullmatch(token) is None:
            raise error(f"{field}: {entry!r} is not a valid Dock {kind}")
        if token not in normalized:
            normalized.append(token)
    return tuple(normalized)


def _build_vocabulary(dock: Any, *, source: str, error: type[ValueError]) -> DockVocabulary:
    """Validate one Dock table and build the snapshot; the single normalizer for file and wire."""
    if not isinstance(dock, Mapping):
        raise error("the Dock vocabulary must be a table")
    unknown = sorted({str(key) for key in dock} - _DOCK_KEYS)
    if unknown:
        raise error("unknown Dock key(s): " + ", ".join(unknown))
    missing = [name for name in DOCK_FIELDS if name not in dock]
    if missing:
        raise error("missing Dock key(s): " + ", ".join(missing))
    bases = _tokens(dock["anchor_dock_tags"], "anchor_dock_tags", error, kind="base")
    if not bases:
        raise error("anchor_dock_tags must not be empty")
    local = _tokens(dock["local_dock_postfixes"], "local_dock_postfixes", error, kind="postfix")
    favorite = _tokens(dock["favorite_dock_postfixes"], "favorite_dock_postfixes", error, kind="postfix")
    deprecated = _tokens(dock["deprecated_dock_postfixes"], "deprecated_dock_postfixes", error, kind="postfix")
    if (set(local) | set(favorite)) & set(deprecated):
        raise error("a Dock postfix is both active and deprecated")
    return DockVocabulary(SCHEMA_VERSION, bases, local, favorite, deprecated, source)


def _read_config(path: Path) -> DockVocabulary:
    try:
        data = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise InvalidNexusVocabConfig(f"{path} is unreadable: {exc}") from exc
    try:
        document = tomllib.loads(data)
    except tomllib.TOMLDecodeError as exc:
        raise InvalidNexusVocabConfig(f"{path} is not valid TOML: {exc}") from exc
    if not isinstance(document, Mapping):
        raise InvalidNexusVocabConfig(f"{path} does not hold a table")
    unknown = sorted({str(key) for key in document} - _TOP_LEVEL_KEYS)
    if unknown:
        raise InvalidNexusVocabConfig("unknown top-level key(s): " + ", ".join(unknown))
    version = document.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise InvalidNexusVocabConfig(f"unsupported schema_version {version!r}: expected {SCHEMA_VERSION}")
    source = document.get("source")
    if not isinstance(source, str) or not source.strip():
        raise InvalidNexusVocabConfig("source must be a non-empty string")
    return _build_vocabulary(document.get("dock"), source="configured_snapshot", error=InvalidNexusVocabConfig)


_cache: tuple[tuple[Path, int, int], DockVocabulary] | None = None


# @beacon[
#   id=nexus-vocab@load_dock_vocabulary,
#   slice_labels=opc-archive,opc-export,
#   kind=ast,
#   comment=The one configured read of config/nexus_vocab.toml: validates schema version source and the four Dock fields behind a stat-keyed single-entry cache, so a live edit reloads and every caller shares one snapshot without a NEXUS call.,
# ]
def load_dock_vocabulary(*, path: Path | None = None) -> DockVocabulary:
    """The commit-pinned Dock vocabulary; reloads when the file's mtime or size changes."""
    global _cache
    if path is None and Path(DEFAULT_PATH) == _DEFAULT_RAW:
        resolved = _DEFAULT_RESOLVED
    else:
        resolved = Path(path if path is not None else DEFAULT_PATH).resolve()
    try:
        stat = resolved.stat()
    except OSError as exc:
        raise InvalidNexusVocabConfig(f"{resolved} is unreadable: {exc}") from exc
    key = (resolved, stat.st_mtime_ns, stat.st_size)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    vocabulary = _read_config(resolved)
    _cache = (key, vocabulary)
    return vocabulary


def vocabulary_from_bases(bases: Iterable[str], *, base_vocab: DockVocabulary | None = None,
                          path: Path | None = None) -> DockVocabulary:
    """The explicit ``--dock-tags`` override: these bases on the configured postfix sets.

    An empty override is valid and reads nothing: with no base, no postfix can ever match, so
    ``dock_tags=()`` keeps empty-base semantics without a file read.
    """
    values = [bases] if isinstance(bases, str) else list(bases)
    tokens = _tokens(values, "dock_tags", InvalidNexusVocabConfig, kind="base")
    if not tokens and base_vocab is None:
        return DockVocabulary(SCHEMA_VERSION, (), (), (), (), "explicit_override")
    base = base_vocab if base_vocab is not None else load_dock_vocabulary(path=path)
    return DockVocabulary(SCHEMA_VERSION, tokens, base.local_postfixes, base.favorite_postfixes,
                          base.deprecated_postfixes, "explicit_override")


# @beacon[
#   id=nexus-vocab@decode_config_get,
#   slice_labels=opc-archive,opc-export,
#   kind=ast,
#   comment=Strictly decodes the Dock fields of a live system.config.get reply and ignores its unrelated keys; missing empty or malformed Dock fields raise InvalidNexusVocabPayload rather than selecting the configured snapshot.,
# ]
def decode_config_get(payload: Mapping[str, Any]) -> DockVocabulary:
    """The live reply's Dock vocabulary, stamped ``nexus_config_get``; unrelated keys are ignored."""
    if not isinstance(payload, Mapping):
        raise InvalidNexusVocabPayload(f"system.config.get reply is {type(payload).__name__}, not an object")
    dock = {name: payload[name] for name in DOCK_FIELDS if name in payload}
    return _build_vocabulary(dock, source="nexus_config_get", error=InvalidNexusVocabPayload)


# @beacon[
#   id=nexus-vocab@fetch_dock_vocabulary,
#   slice_labels=opc-archive,opc-export,
#   kind=ast,
#   comment=The one live path: exactly one system.config.get call, decoded through the shared tool_error reader and decode_config_get; transport and structured NEXUS errors raise NexusVocabUnavailable and there is no fallback to the snapshot. Never called per node.,
# ]
async def fetch_dock_vocabulary(wf) -> DockVocabulary:
    """One live ``system.config.get``; a typed error on any failure, never the configured snapshot."""
    try:
        reply = await wf.call("system", "config.get", {})
    except Exception as exc:  # transport, timeout, or a structured WorkflowyToolError
        error = tool_error(exc)
        raise NexusVocabUnavailable(f"system.config.get failed: {exc}", code=error.get("code"),
                                    error=error) from exc
    error = tool_error(reply)
    if error:
        detail = error.get("message") or ""
        raise NexusVocabUnavailable(
            f"system.config.get returned {error.get('code') or 'an error'}: {detail}".rstrip(),
            code=error.get("code"), error=error)
    return decode_config_get(_decode_reply(reply))


def _decode_reply(reply: Any) -> Any:
    """The reply as JSON data: already decoded, or the text ``Workflowy.call`` returns."""
    if isinstance(reply, Mapping):
        return reply
    if isinstance(reply, (str, bytes, bytearray)):
        try:
            return json.loads(reply)
        except (ValueError, TypeError) as exc:
            raise InvalidNexusVocabPayload(f"system.config.get reply is not JSON: {exc}") from exc
    raise InvalidNexusVocabPayload(f"system.config.get reply is {type(reply).__name__}, not an object")


def trailing_tags(name: str | None) -> tuple[str, ...]:
    """The trailing tag run of a stored name (HTML-unescaped), bare, without '#', in order."""
    text = html.unescape(name or "").strip()
    match = _TRAILING_TAGS.search(text)
    return tuple(_TAG_TEXT.findall(match.group(0))) if match else ()


# @beacon[
#   id=nexus-vocab@classify_dock_tags,
#   slice_labels=opc-archive,opc-export,
#   kind=ast,
#   comment=The pure allowlist predicate every consumer shares: bare bases and active postfixes are Dock identity, deprecated-only is not, unknown postfixes never are, and bases matched in encounter order; one snapshot argument, so a subtree walk classifies without NEXUS or a re-read per node.,
# ]
def classify_dock_tags(tags: Iterable[str], vocab: DockVocabulary | None = None) -> DockTagStatus:
    """Evaluate tags against one snapshot (default: the configured file); no I/O per tag."""
    vocabulary = vocab if vocab is not None else load_dock_vocabulary()
    base_set = vocabulary.base_set
    local_set = vocabulary.local_set
    favorite_set = vocabulary.favorite_set
    deprecated_set = vocabulary.deprecated_set
    bases: list[str] = []
    matched: list[str] = []
    is_local = is_favorite = is_deprecated = False
    for raw in tags or ():
        token = str(raw).strip()
        if token.startswith("#"):
            token = token[1:]
        token = token.casefold()
        if not token:
            continue
        if token in base_set:
            base, active = token, True
        elif "--" in token:
            base, postfix = token.split("--", 1)
            if base not in base_set:
                continue
            if postfix in local_set:
                is_local = True
            if postfix in favorite_set:
                is_favorite = True
            if postfix in deprecated_set:
                is_deprecated = True
            active = postfix in local_set or postfix in favorite_set
        else:
            continue
        if not active:
            continue
        if base not in bases:
            bases.append(base)
        if token not in matched:
            matched.append(token)
    return DockTagStatus(bool(bases), is_local, is_favorite, is_deprecated, tuple(bases), tuple(matched))


def is_dock_tags(tags: Iterable[str], vocab: DockVocabulary | None = None) -> bool:
    """Is at least one of these tags active Dock identity?"""
    return classify_dock_tags(tags, vocab).is_dock


def is_dock_name(name: str | None, vocab: DockVocabulary | None = None) -> bool:
    """Is this stored name's trailing tag run Dock identity?"""
    return is_dock_tags(trailing_tags(name), vocab)


def vocab_diff(live: DockVocabulary, configured: DockVocabulary) -> dict[str, Any]:
    """Compare two snapshots by value only (the source is ignored), with sorted drift lists."""
    def group(left: tuple[str, ...], right: tuple[str, ...]) -> dict[str, list[str]]:
        left_set, right_set = set(left), set(right)
        return {"added": sorted(left_set - right_set), "removed": sorted(right_set - left_set)}

    groups = {
        "bases": group(live.bases, configured.bases),
        "local_postfixes": group(live.local_postfixes, configured.local_postfixes),
        "favorite_postfixes": group(live.favorite_postfixes, configured.favorite_postfixes),
        "deprecated_postfixes": group(live.deprecated_postfixes, configured.deprecated_postfixes),
    }
    return {"matches": not any(g["added"] or g["removed"] for g in groups.values()), **groups}
