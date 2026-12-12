"""One-way Workflowy YAML island rendering (W6-Engine-Typed P1, [ap:L7WER9] §5/§6.1): pure and deterministic.

An *island* is one fenced ``yaml`` block inside a Workflowy note whose single top-level key names the record it
carries (``program_interface``, ``policy``, ``quick_state``, ``program_pause``). These functions render typed SQLite
rows into canonical YAML and replace exactly one island in a note; the note is a projection, never an authority, and
nothing here reads or writes a store, a file or the network. Rendering is one-way: a mirror failure never triggers a
read back from Workflowy.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import html
import re
from typing import Any

import yaml

# One fenced code block: its info string (``yaml``, ``yml`` or empty) and its body, with exact character offsets.
_FENCE = re.compile(r"```(?P<info>[^\n`]*)\n(?P<body>.*?)```", re.DOTALL)
_YAML_INFO = ("", "yaml", "yml")


def _canonical(value: Any) -> Any:
    """A value as canonical YAML inputs: mappings sorted by key string, sequences in order, everything else as is."""
    if isinstance(value, Mapping):
        return {key: _canonical(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def _unwrap(block_key: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """The body a block carries: an already-wrapped ``{block_key: {...}}`` record is unwrapped once (never nested
    twice); any other mapping is wrapped by the caller of this helper."""
    if not isinstance(record, Mapping):
        raise ValueError(f"{block_key} needs a mapping record")
    if set(record.keys()) == {block_key} and isinstance(record[block_key], Mapping):
        return dict(record[block_key])
    return dict(record)


def _render(block_key: str, record: Mapping[str, Any], extra: Mapping[str, Any] | None = None) -> str:
    """One canonical fenced island: sorted mappings, unicode preserved, deterministic bytes for one record."""
    body = _unwrap(block_key, record)
    if extra:
        body.update(extra)
    dumped = yaml.safe_dump({block_key: _canonical(body)}, sort_keys=True, allow_unicode=True,
                            default_flow_style=False)
    return "```yaml\n" + dumped + "```"


def render_program_interface(row: Mapping[str, Any], tenures: Sequence[Mapping[str, Any]] = ()) -> str:
    """The ``program_interface`` island for one program row, with the program's tenures folded in when given."""
    extra = {"tenures": [_canonical(dict(tenure)) for tenure in tenures]} if tenures else None
    return _render("program_interface", row, extra)


# @beacon[
#   id=engine-meta@islands.render_policy,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Render one program policy record as the canonical one-way Workflowy policy YAML island: mappings sorted, bytes deterministic, zero store/file/network reads.,
# ]
def render_policy(policy_record: Mapping[str, Any]) -> str:
    """The ``policy`` island for one typed ``prog_records(kind='program_config')`` row."""
    return _render("policy", policy_record)


def render_quick_state(row: Mapping[str, Any]) -> str:
    """The ``quick_state`` island for one quick program's typed row."""
    return _render("quick_state", row)


# @beacon[
#   id=engine-meta@islands.render_program_pause,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Render one pause record as the canonical one-way Workflowy program_pause YAML island that rules.pause_record reads: mappings sorted, bytes deterministic, zero store/file/network reads.,
# ]
def render_program_pause(pause_record: Mapping[str, Any]) -> str:
    """The ``program_pause`` island for one typed ``prog_records(kind='pause')`` body."""
    return _render("program_pause", pause_record)


def _compose(body: str) -> tuple[Any, str]:
    """Compose one fence body, retrying after HTML-unescaping it (Workflowy notes may carry entities).

    → ``(node, parsed_text)``; ``(None, body)`` when neither form parses. ``parsed_text`` is what the node's marks
    point into, so a caller splicing by offsets knows whether they are the original body's offsets."""
    try:
        return yaml.compose(body), body
    except yaml.YAMLError:
        unescaped = html.unescape(body)
        try:
            return yaml.compose(unescaped), unescaped
        except yaml.YAMLError:
            return None, body


def _block_span(body: str, block_key: str) -> tuple[int, int] | str | None:
    """Where the ``block_key`` mapping sits in a fence body: ``'sole'`` when it is the only top-level key, else its
    ``(start, end)`` character span, or ``None`` when this body does not carry it. The span never includes the
    newline(s) that separate the mapping from a sibling top-level key or end the body."""
    node, parsed_text = _compose(body)
    if not isinstance(node, yaml.MappingNode):
        return None
    keys = [str(key.value) for key, _value in node.value
            if isinstance(key, yaml.ScalarNode)] if isinstance(node, yaml.MappingNode) else []
    if block_key not in keys:
        return None
    if len(node.value) == 1:
        return "sole"
    pair = next((key, value) for key, value in node.value
                if isinstance(key, yaml.ScalarNode) and str(key.value) == block_key)
    key_node, value_node = pair
    if parsed_text is body:
        start = key_node.start_mark.index
        end = value_node.end_mark.index
        while end > start and body[end - 1] in "\r\n":
            end -= 1
        return start, end
    # Only an HTML-unescaped retry parsed: the marks count its characters, not the body's, so locate the block by
    # its own top-level line and end it at the next top-level key (or the body's end), without the separator newline.
    start = re.search(rf"(?m)^{re.escape(block_key)}[ \t]*:", body)
    if start is None:
        return None
    following = re.search(r"(?m)^[^\s#][^:\n]*:", body[start.end():])
    end = start.end() + following.start() if following else len(body)
    while end > start.start() and body[end - 1] in "\r\n":
        end -= 1
    return start.start(), end


# @beacon[
#   id=engine-meta@islands.replace_fenced_island,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Replace exactly one fenced YAML island in a note: the block whose top-level key is block_key is swapped (sole key: whole fence, sibling keys: only that mapping span) with every character outside it verbatim, an absent block is appended cleanly at EOF, and a second identical call returns the note byte-identically.,
# ]
def replace_fenced_island(note: str, block_key: str, rendered_yaml: str) -> str:
    """Replace the one fenced block carrying ``block_key`` in ``note``, leaving every sibling byte untouched.

    ``rendered_yaml`` is normalized into a clean ``yaml`` fence. When a fence holds ``block_key`` as its only
    top-level key the whole fence is replaced; when sibling top-level keys share that fence only the ``block_key``
    mapping span inside the body is replaced. With no such fence the block is appended at the end of the note."""
    if not isinstance(note, str):
        raise ValueError("a note is text")
    match = _FENCE.search(str(rendered_yaml))
    body = (match.group("body") if match else str(rendered_yaml)).strip("\n")
    if not body.strip():
        raise ValueError("a rendered island needs YAML text")
    block_fence = "```yaml\n" + body + "\n```"
    for fence in _FENCE.finditer(note):
        if (fence.group("info") or "").strip().lower() not in _YAML_INFO:
            continue
        inner = fence.group("body")
        span = _block_span(inner, block_key)
        if span is None:
            continue
        if span == "sole":
            return note[:fence.start()] + block_fence + note[fence.end():]
        start, end = span
        return note[:fence.start("body") + start] + body + note[fence.start("body") + end:]
    separator = "" if not note else note if note.endswith("\n") else note + "\n"
    return separator + block_fence + "\n"
