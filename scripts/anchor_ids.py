"""Shared AP identity grammar: a name's own leading ID is not a citation.

Match NEXUS's whole-core comparison and its leading decoration scan. Arguments
are lenient about wrappers, names are leading-only, and stored IDs have exactly
one spelling. This module has no engine, Workflowy or filesystem dependency.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
import unicodedata
from typing import Any


_AP = re.compile(r"\[ap:([a-z0-9]{3,})\]", re.I | re.ASCII)
_INPUT = re.compile(r"(?:\[ap:([a-z0-9]{3,})\]|ap:([a-z0-9]{3,})|\[([a-z0-9]{3,})\]|([a-z0-9]{3,}))",
                    re.I | re.ASCII)
_VS16_BASES = frozenset({0x203C, 0x2049, 0x2139, *range(0x2194, 0x219A), 0x2934, 0x2935, 0x3030, 0x303D})


def canonical_ap(value) -> str | None:
    """Normalize one entire AP argument; malformed input has no canonical AP."""
    match = _INPUT.fullmatch(str(value or "").strip())
    core = next((part for part in match.groups() if part), None) if match else None
    return f"[ap:{core.upper()}]" if core else None


def leading_ws_and_emoji_end(text: str) -> int:
    """Return the offset immediately after NEXUS's leading whitespace and emoji decoration run."""
    text = str(text or "")
    offset = 0
    while offset < len(text):
        ch = text[offset]
        if ch.isspace():
            offset += 1
        elif ch in "0123456789#*":
            end = offset + 1
            if end < len(text) and text[end] == "\ufe0f":
                end += 1
            if end >= len(text) or text[end] != "\u20e3":
                break
            offset = end + 1
        elif ord(ch) in _VS16_BASES:
            if offset + 1 >= len(text) or text[offset + 1] != "\ufe0f":
                break
            offset += 2
        elif ch in "\u200d\ufe0f\ufe0e" or ord(ch) >= 0x1F000 or unicodedata.category(ch) in ("So", "Sk", "Mn", "Cs"):
            offset += 1
        else:
            break
    return offset


def lstrip_leading_ws_and_emoji(text: str) -> str:
    """Return ``text`` with NEXUS's leading whitespace and emoji decoration run removed."""
    text = str(text or "")
    return text[leading_ws_and_emoji_end(text):]


# @beacon[
#   id=anchor-ids@leading_ap,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Read a node's own leading AP of at least three ASCII alphanumeric characters case-insensitively after NEXUS whitespace and emoji decoration; citations later in a name or note never become identity.,
# ]
def leading_ap(name) -> re.Match | None:
    """Return the leading match with original offsets, or None.

    The decoration grammar mirrors NEXUS's ``_emoji_component_end`` and
    ``_lstrip_leading_ws_and_emoji`` (also used by the archive inventory).
    """
    name = str(name or "")
    return _AP.match(name, leading_ws_and_emoji_end(name))


def own_ap(name) -> str | None:
    """A node name's own ID in the one storage spelling, or None."""
    match = leading_ap(name)
    return f"[ap:{match[1].upper()}]" if match else None


# @beacon[
#   id=anchor-ids@lookup_ap,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Look up one whole AP in cache nodes and return zero one or every distinct UUID carrier sorted by UUID; never choose one ambiguous carrier or treat a citation as identity.,
# ]
def lookup_ap(ap, nodes) -> dict:
    """Return ``{ap, match_count, candidates: [{uuid, name}, ...]}``, without a cap.

    ``nodes`` is a nodes-cache mapping or an iterable of its node dictionaries.
    Repeated exports of one UUID are one carrier, not a copied-name duplicate.
    """
    ap = canonical_ap(ap)
    found = {}
    for node in nodes.values() if isinstance(nodes, Mapping) else nodes:
        if ap is not None and own_ap(node.get("name") or node.get("nm")) == ap:
            uuid = node.get("id") or node.get("uuid")
            if uuid is not None:
                found[str(uuid)] = {"uuid": str(uuid), "name": node.get("name") or node.get("nm") or ""}
    return {"ap": ap, "match_count": len(found), "candidates": [found[key] for key in sorted(found)]}


HANDLE_KINDS: tuple[str, ...] = ("ap", "uuid", "uuid8")


@dataclass(frozen=True)
class Handle:
    """One parsed handle: its kind and the one spelling each kind stores."""

    kind: str
    canonical: str
    core_or_hex: str


_AP_EXACT = re.compile(r"\[ap:([A-Za-z0-9]{3,})\]", re.I | re.ASCII)
_AP_PREFIXED = re.compile(r"ap:([A-Za-z0-9]{3,})", re.I | re.ASCII)
_UUID_EXACT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I | re.ASCII)
_UUID8_EXACT = re.compile(r"[0-9a-f]{8}", re.I | re.ASCII)
_BARE_CORE = re.compile(r"[A-Za-z0-9]{3,}", re.ASCII)


# @beacon[
#   id=anchor-ids@parse_handle,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Strict one-handle parser: an explicit [ap:CORE] or ap:CORE is an AP even when the core looks like eight hex characters, a canonical 36-char UUID and a bare 8-hex UUID prefix keep their own kinds, and every other shape is refused so an 8-hex UUID prefix is never misread as an AP.,
# ]
def parse_handle(value: Any) -> Handle:
    """Parse one whole handle: ``[ap:CORE]``/``ap:CORE``, a 36-char UUID, or a bare 8-hex prefix.

    The explicit AP form wins over every other shape, so ``[ap:3f3754e2]`` is an AP and not a
    UUID8. UUID forms are lowercased; anything else raises ``ValueError``.
    """
    text = "" if value is None else str(value)
    match = _AP_EXACT.fullmatch(text) or _AP_PREFIXED.fullmatch(text)
    if match:
        core = match.group(1).upper()
        return Handle("ap", f"[ap:{core}]", core)
    if _UUID_EXACT.fullmatch(text):
        lowered = text.lower()
        return Handle("uuid", lowered, lowered)
    if _UUID8_EXACT.fullmatch(text):
        lowered = text.lower()
        return Handle("uuid8", lowered, lowered)
    raise ValueError(f"not a handle: {value!r}")


def try_parse_handle(value: Any) -> Handle | None:
    """The non-raising boundary: a parsed Handle, or None when the value is not one."""
    try:
        return parse_handle(value)
    except (TypeError, ValueError):
        return None


def ap_core(value: Any, *, allow_bare: bool = False) -> str | None:
    """Extract the uppercase AP core from the first ``[ap:CORE]``/``ap:CORE`` in a value.

    A bare whole-string core is accepted only with ``allow_bare=True``, and never when it is
    UUID- or UUID8-shaped. UUIDs and malformed values return None.
    """
    text = "" if value is None else str(value)
    match = _AP_EXACT.search(text) or _AP_PREFIXED.search(text)
    if match:
        return match.group(1).upper()
    if not allow_bare:
        return None
    candidate = text.strip()
    if _UUID_EXACT.fullmatch(candidate) or _UUID8_EXACT.fullmatch(candidate):
        return None
    bare = _BARE_CORE.fullmatch(candidate)
    return bare.group(0).upper() if bare else None


def find_ap_citations(text: str) -> tuple[str, ...]:
    """Every ``[ap:CORE]`` citation in textual order, deduplicated, in the storage spelling."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _AP_EXACT.finditer("" if text is None else str(text)):
        canonical = f"[ap:{match.group(1).upper()}]"
        if canonical not in seen:
            seen.add(canonical)
            found.append(canonical)
    return tuple(found)


def grammar_descriptor() -> dict[str, Any]:
    """The machine-readable handle grammar, JSON-serializable for the App's metadata route."""
    return {
        "schema_version": 1,
        "handle_kinds": ["ap", "uuid", "uuid8"],
        "ap_pattern": r"\[ap:([A-Za-z0-9]{3,})\]",
        "ap_min_core_len": 3,
        "uuid_pattern": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        "uuid8_pattern": r"[0-9a-f]{8}",
    }
