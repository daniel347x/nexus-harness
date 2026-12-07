"""The shared socket landing reader, with no runtime, Workflowy or CLI imports.

Only literal, case-sensitive level-two headings at column zero count:
``## Result``, ``## PARTIAL`` and ``## Continuation``. Spaces or tabs separate
the hashes from the name; a word boundary permits a heading's trailing detail.
Bold text, decorated names, other heading levels and quoted examples do not
land a socket. The newest marker wins; Continuation means work resumed.

Fence geometry is the freeze sweep's existing CF-12 rule, shared here rather
than importing a CLI's runtime dependencies into every note reader.
"""
from __future__ import annotations

import functools
import re
from typing import Literal, NamedTuple


_HEADING = re.compile(r"##[ \t]+(Result|PARTIAL|Continuation)\b")
_FENCE_LINE = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)")
_INLINE_FENCE = re.compile(r"[ \t]*\S.*?[ \t](`{3,}|~{3,})([A-Za-z][\w.+#-]*)[ \t]*")


class Landing(NamedTuple):
    state: Literal["result", "partial", "none"]
    line: int | None  # zero-based original line; Continuation has a line, no marker has None


def fenced_blocks(lines):
    """CF-12 fence spans: (first, last, info, inline, closed), including unclosed examples."""
    blocks, i = [], 0
    while i < len(lines):
        opened, inline = _FENCE_LINE.fullmatch(lines[i]), False
        if opened and opened[1][0] == "`" and "`" in opened[2]:
            opened = None
        if opened is None:
            opened, inline = _INLINE_FENCE.fullmatch(lines[i]), True
        if opened is None:
            i += 1
            continue
        run = opened[1]
        closer = re.compile(("(?:.*[ \t])?" if inline else "[ \t]*") + re.escape(run[0]) + "{%d,}[ \t]*" % len(run))
        last = next((j for j in range(i + 1, len(lines)) if closer.fullmatch(lines[j])), None)
        blocks.append((i, len(lines) - 1 if last is None else last, opened[2].strip(), inline, last is not None))
        i = len(lines) if last is None else last + 1
    return blocks


@functools.lru_cache(maxsize=8192)
def scan_note(note: str):
    """Original lines, fence spans and hidden line indices; CRLF and lone CR read as LF."""
    lines = tuple(note.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    blocks = tuple(fenced_blocks(lines))
    return lines, blocks, frozenset(i for first, last, *_ in blocks for i in range(first, last + 1))


# @beacon[
#   id=oc-landing@read_landing,
#   slice_labels=opc-basic,opc-claude-seats,opc-history,opc-relay-series,opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Shared socket-note landing rule used by socket waits, native collection and Meta: match literal column-zero Result, PARTIAL and Continuation headings outside code fences; newest wins, Continuation resets to none and first=True finds the earliest report boundary. Record kind and title words never establish landing.,
# ]
def read_landing(note: str | None, *, first: bool = False) -> Landing:
    """Return result, partial or none and its original zero-based heading line.

    A later literal ``## Continuation`` returns ``Landing("none", its_line)``;
    no marker returns ``Landing("none", None)``. ``first=True`` selects the
    earliest Result/PARTIAL instead, for readers separating a prompt from its
    reports; Continuation is not itself a report boundary. The heading and
    fence grammar is identical for both selections.
    """
    newest = Landing("none", None)
    lines, _blocks, hidden = scan_note(note or "")
    for index, line in enumerate(lines):
        heading = None if index in hidden else _HEADING.match(line)
        if heading is None:
            continue
        state = {"Result": "result", "PARTIAL": "partial", "Continuation": "none"}[heading[1]]
        if first:
            if state != "none":
                return Landing(state, index)
        else:
            newest = Landing(state, index)
    return newest


# @beacon[
#   id=oc-landing@result_boundary,
#   slice_labels=opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=The one result boundary for every runtime (P3 E1.3, NP4; moved from oc_agy unchanged in shape and text): {execution_id, socket, message_uuid, marker}, the episode a socket's Result belongs to, named by the session id (agy-, cc-, ses_) and the input id chosen before the send (a UUID, or OpenCode's msg_ id). Its marker is the line rules.landing_attribution reads after a Result heading.,
# ]
def result_boundary(session_id: str, socket: str, input_id: str) -> dict:
    """The fresh assignment's output identity, retained with its existing input and launch labels: the session and the
    input chosen before the send, and the exact attribution line its Result carries."""
    return {"execution_id": session_id, "socket": socket, "message_uuid": input_id,
            "marker": f"Result execution: {session_id} · first input {input_id}"}
