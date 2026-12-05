"""Shared AP identity grammar: a name's own leading ID is not a citation.

Match NEXUS's whole-core comparison and its leading decoration scan. Arguments
are lenient about wrappers, names are leading-only, and stored IDs have exactly
one spelling. This module has no engine, Workflowy or filesystem dependency.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
import unicodedata


_AP = re.compile(r"\[ap:([a-z0-9]{3,})\]", re.I | re.ASCII)
_INPUT = re.compile(r"(?:\[ap:([a-z0-9]{3,})\]|ap:([a-z0-9]{3,})|\[([a-z0-9]{3,})\]|([a-z0-9]{3,}))",
                    re.I | re.ASCII)
_VS16_BASES = frozenset({0x203C, 0x2049, 0x2139, *range(0x2194, 0x219A), 0x2934, 0x2935, 0x3030, 0x303D})


def canonical_ap(value) -> str | None:
    """Normalize one entire AP argument; malformed input has no canonical AP."""
    match = _INPUT.fullmatch(str(value or "").strip())
    core = next((part for part in match.groups() if part), None) if match else None
    return f"[ap:{core.upper()}]" if core else None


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
    offset = 0
    while offset < len(name):
        ch = name[offset]
        if ch.isspace():
            offset += 1
        elif ch in "0123456789#*":
            end = offset + 1
            if end < len(name) and name[end] == "\ufe0f":
                end += 1
            if end >= len(name) or name[end] != "\u20e3":
                break
            offset = end + 1
        elif ord(ch) in _VS16_BASES:
            if offset + 1 >= len(name) or name[offset + 1] != "\ufe0f":
                break
            offset += 2
        elif ch in "\u200d\ufe0f\ufe0e" or ord(ch) >= 0x1F000 or unicodedata.category(ch) in ("So", "Sk", "Mn", "Cs"):
            offset += 1
        else:
            break
    return _AP.match(name, offset)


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
