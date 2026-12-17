"""OpenCode's split message parts (2.4.2 on), read directly from `opencode.db` `session_part`.

From 2.4.2 OpenCode keeps an assistant message's parts (its text, reasoning and tool calls) in
`session_part` (one row per part: `message_id`, `session_id`, `ordinal`, `type`, `call_id`,
`time_created`, `time_updated`, `data`). Every read queries `session_part` directly with no
catalog-table probe and zero `sqlite3.Error` swallow: a missing table or
unreadable database propagates `sqlite3.Error` visibly (Unit 3 U3-P18). Read-only; stdlib only.
"""
from __future__ import annotations

import json
import sqlite3


# @beacon[
#   id=opencode-parts@has_parts,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Verify session_part directly with SELECT 1 FROM session_part LIMIT 1 (no catalog probe, no sqlite3.Error swallow); propagates sqlite3.Error visibly when missing or unreadable.,
# ]
def has_parts(con: sqlite3.Connection) -> bool:
    """Confirm `session_part` is readable by querying it directly; propagates `sqlite3.Error` visibly."""
    con.execute("SELECT 1 FROM session_part LIMIT 1").fetchone()
    return True


def message_parts(con: sqlite3.Connection, message_id: str) -> list[dict]:
    """One message's parts in ordinal order: each its stored data with the row's own type."""
    parts: list[dict] = []
    for typ, data in con.execute(
        "SELECT type, data FROM session_part WHERE message_id=? ORDER BY ordinal",
        (message_id,),
    ):
        value = json.loads(data) if isinstance(data, str) else None
        parts.append({**(value if isinstance(value, dict) else {}), "type": typ})
    return parts


# @beacon[
#   id=opencode-parts@with_parts,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Merge OpenCode 2.4.2 split parts (session_part) back into an assistant row's content in ordinal order ahead of inline content; read-only helper with zero catalog probe or error swallow.,
# ]
def with_parts(row_type, data, parts):
    """A message's data with its parts in `content`, as OpenCode's `withParts` puts them."""
    if row_type != "assistant" or not parts or not isinstance(data, dict):
        return data
    inline = data.get("content")
    return {**data, "content": [*parts, *inline] if isinstance(inline, list) else list(parts)}


def parts_signature(con: sqlite3.Connection, session_id: str):
    """(part rows, newest part update) of one session, or None when it has no parts."""
    count, newest = con.execute(
        "SELECT count(*), coalesce(max(time_updated), 0) FROM session_part WHERE session_id=?",
        (session_id,),
    ).fetchone()
    return (count, newest) if count else None
