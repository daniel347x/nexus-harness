"""OpenCode's split message parts (2.4.2 on), read from `opencode.db` the way OpenCode itself reads them.

From 2.4.2 OpenCode keeps an assistant message's parts (its text, reasoning and tool calls) in their own table,
`session_part` (one row per part: `message_id`, `session_id`, `ordinal`, `type`, `call_id`, `time_created`,
`time_updated`, `data`), and the message row's own `data.content` is `[]`. OpenCode's reader (`withParts`,
`packages/core/src/session/history.ts`) puts an assistant row's parts into its `content` in ordinal order, ahead of
any inline content, the part row's `type` column winning over the type in its `data`; a row with no parts keeps its
inline content, so every older row reads unchanged. Its API returns messages already merged: only readers of the
database itself need this module. A change signature built from `session_message` alone misses a part added or
rewritten under an unchanged message row, so `parts_signature` is what such a signature adds. Read-only; stdlib only.
"""
from __future__ import annotations

import json
import sqlite3


def has_parts(con) -> bool:
    """Whether this OpenCode database has the parts table (2.4.2 on; older databases and test fixtures do not)."""
    try:
        return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_part'").fetchone() is not None
    except sqlite3.Error:
        return False


def message_parts(con, message_id) -> list[dict]:
    """One message's parts in ordinal order: each its stored data with the row's own type."""
    parts = []
    for typ, data in con.execute("SELECT type, data FROM session_part WHERE message_id=? ORDER BY ordinal", (message_id,)):
        try:
            value = json.loads(data)
        except (TypeError, ValueError):
            value = None
        parts.append({**(value if isinstance(value, dict) else {}), "type": typ})
    return parts


# @beacon[
#   id=opencode-parts@with_parts,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one place OpenCode 2.4.2's split parts (session_part) go back into an assistant row's content as OpenCode's own withParts puts them: ordinal order, ahead of any inline content. Used by the ledger's turns/tool_calls ingest, telemetry, history search and the boom's NOW and story readers; the calls ingest mirrors it in SQL (usage_db_sources.PART_COLUMNS).,
# ]
def with_parts(row_type, data, parts):
    """A message's data with its parts in `content`, as OpenCode's `withParts` puts them (assistant rows only; the
    parts first, then any inline content). No parts, or not an assistant row: the data itself, unchanged."""
    if row_type != "assistant" or not parts or not isinstance(data, dict):
        return data
    inline = data.get("content")
    return {**data, "content": [*parts, *inline] if isinstance(inline, list) else list(parts)}


def parts_signature(con, session_id):
    """(part rows, newest part update) of one session, or None when it has no parts."""
    count, newest = con.execute("SELECT count(*), coalesce(max(time_updated), 0) FROM session_part WHERE session_id=?",
                                (session_id,)).fetchone()
    return (count, newest) if count else None
