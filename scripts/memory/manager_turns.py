"""Dan's conversation with the Manager as a person reads it: Dan's words and the Manager's replies.

Built strictly on Destination 2's single core:
- Live Manager discovery uses Room (`open_sessions`, `sessions_born`, `sessions_overlapping`)
  with zero folder scans, zero prefix guesses, and zero best-effort live-to-History fallbacks.
- Source copy ∈ {"live", "historical"} is chosen up front from recorded facts:
  recorded `transcript_path` and not purged -> "live" via `claude_records.read_conversation`
  or `agy_records.read_conversation`; null `transcript_path`, purged, or History-only older
  Manager id -> "historical" via `archive.sqlite3`. Any failed live read raises by name.
- Sender attribution on live turns reads committed `messages.author_kind` / `messages.sender`
  linked by exact `messages.native_id` (else `"not recorded"`), with zero text classification.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo
import zlib

from memory import l1_history

NY = ZoneInfo("America/New_York")
DEFAULTS = {
    "recent_chars": 60000,
    "recent_sessions": 2,
    "per_turn": 4000,
    "program_chars": 12000,
    "program_sessions": 8,
    "programs_chars": 48000,
}
ANTIGRAVITY = "antigravity:"


@dataclass
class Conversation:
    key: str
    id: str
    name: str
    last_at: int
    copy: str = "historical"        # "live" | "historical"
    source: str = "historical"      # mirrors copy for existing callers
    engine: str = "claude"          # "claude" | "opencode" | "antigravity"
    transcript_path: str | None = None
    engine_session_id: str | None = None
    run_dir: str | None = None
    archived_at: int = 0
    purged: bool = False
    archive_version: int = 0
    persisted_turns: dict[int, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.copy not in ("live", "historical"):
            raise ValueError(f"copy must be 'live' or 'historical', got {self.copy!r}")
        self.source = self.copy


@dataclass
class Entry:
    session: str
    sid: str
    seq: int
    ts: int
    who: str                        # "dan" | "manager" | "other"
    text: str = ""
    label: str = ""
    ref: str | None = None
    count: int = 1
    until: int = 0
    senders: dict[str, int] = field(default_factory=dict)


def _epoch_ms(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return 0
        return int(num) if num >= 100_000_000_000 else int(num * 1000)
    if isinstance(value, str) and value.strip():
        try:
            num = float(value)
            return int(num) if num >= 100_000_000_000 else int(num * 1000)
        except ValueError:
            at = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return int(at.timestamp() * 1000)
    return 0


def _check_room(answer: Any, label: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise RuntimeError(f"room_{label}_failed: {err}")
    return answer


def choose_copy(session_row: dict[str, Any] | None) -> str:
    """Choose copy ∈ {'live', 'historical'} up front from recorded facts, never from an exception."""
    if not isinstance(session_row, dict):
        return "historical"
    tp = session_row.get("transcript_path")
    purged = bool(session_row.get("purged")) or session_row.get("purge_state") == "purged"
    if isinstance(tp, str) and tp.strip() and not purged:
        return "live"
    return "historical"


def _conversation_from_room(row: dict[str, Any]) -> Conversation:
    sid = str(row["id"])
    engine = str(row.get("engine") or "")
    if not engine:
        raise ValueError(f"room session {sid!r} is missing engine")
    copy = choose_copy(row)
    key = f"{engine}:{sid}"
    name = str(row.get("label") or row.get("chosen_name") or row.get("title") or sid)
    last_at = max(
        _epoch_ms(row.get("stopped_at")),
        _epoch_ms(row.get("close_requested_at")),
        _epoch_ms(row.get("started_at")),
    )
    purged = bool(row.get("purged")) or row.get("purge_state") == "purged"
    return Conversation(
        key=key,
        id=sid,
        name=name,
        last_at=last_at,
        copy=copy,
        engine=engine,
        transcript_path=row.get("transcript_path"),
        engine_session_id=row.get("engine_session_id"),
        run_dir=row.get("run_dir"),
        purged=purged,
    )


def _discover_room_managers(
    room,
    *,
    since_ms: int | None = None,
    until_ms: int | None = None,
    use_born: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Query Room for Manager sessions across Claude and Antigravity without scans or swallows."""
    by_id: dict[str, dict[str, Any]] = {}
    for engine in ("claude", "antigravity"):
        ans = _check_room(
            room.open_sessions(engine=engine, role="manager", live=False),
            f"open_sessions_{engine}",
        )
        for item in ans.get("items") or ():
            if isinstance(item, dict) and item.get("id"):
                by_id[item["id"]] = item

    if since_ms is not None and until_ms is not None:
        since_s = since_ms / 1000.0
        until_s = until_ms / 1000.0
        cursor = None
        while True:
            if use_born:
                ans = _check_room(
                    room.sessions_born(since_s, until_s, limit=limit, cursor=cursor),
                    "sessions_born",
                )
            else:
                ans = _check_room(
                    room.sessions_overlapping(
                        since_s,
                        until_s,
                        role="manager",
                        limit=limit,
                        cursor=cursor,
                    ),
                    "sessions_overlapping",
                )
            for item in ans.get("items") or ():
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                if str(item.get("role") or "").lower() != "manager":
                    continue
                if item.get("engine") not in ("claude", "antigravity"):
                    continue
                by_id[item["id"]] = item
            if not ans.get("has_more"):
                break
            nxt = ans.get("next_cursor")
            if not nxt or nxt == cursor:
                raise RuntimeError("room_manager_sessions_cursor_stalled")
            cursor = nxt
    return list(by_id.values())


# @beacon[
#   id=opc-memory@manager_conversations,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Lists Manager conversations strictly from Room (open_sessions + sessions_overlapping/sessions_born) and pre-C7 archival History, choosing copy in {live, historical} up front from recorded transcript_path/purge facts with zero folder scans, prefix guesses, or live-to-History swallows.,
# ]
def conversations(
    *,
    now_ms: int | None = None,
    archive_path=None,
    rows: list[dict] | None = None,
    room=None,
    cfg: dict | None = None,
    live: bool = True,
    after: int = 0,
    since_ms: int | None = None,
    until_ms: int | None = None,
    use_born: bool = False,
) -> tuple[list[Conversation], dict[str, Any]]:
    """Return (conversations newest first, info); live failures raise by name, never fall back to History."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    found: dict[str, Conversation] = {}

    if rows is None and archive_path is not None:
        rows = l1_history.history_rows(bodies=False, archive_path=archive_path, after=after)
    elif rows is None and not live:
        rows = l1_history.history_rows(bodies=False, archive_path=archive_path, after=after)
    else:
        rows = list(rows or ())

    for row in rows:
        key = str(row.get("key") or "")
        engine = str(row.get("backend") or row.get("engine") or "claude")
        found[row["id"]] = Conversation(
            key=key,
            id=row["id"],
            name=row.get("chosen_name") or row.get("title") or row["id"],
            last_at=int(row.get("last_at") or row.get("archived_at") or 0),
            copy="historical",
            engine=engine,
            archived_at=int(row.get("archived_at") or 0),
            archive_version=int(row.get("archive_version") or 0),
            persisted_turns=dict(row.get("_session_turns") or {}),
        )

    if not live:
        return (
            sorted(found.values(), key=lambda c: (c.last_at, c.id), reverse=True),
            {"live": "off", "copy": "historical", "reason": "archive-only read"},
        )

    owned_room = None
    if room is None:
        from engine.room import Room

        room = owned_room = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
    try:
        room_rows = _discover_room_managers(
            room,
            since_ms=since_ms,
            until_ms=until_ms if until_ms is not None else (now_ms if since_ms is not None else None),
            use_born=use_born,
        )
    finally:
        if owned_room is not None:
            owned_room.store.close()

    for rrow in room_rows:
        conv = _conversation_from_room(rrow)
        existing = found.get(conv.id)
        if existing is not None:
            conv.archived_at = existing.archived_at
            conv.archive_version = existing.archive_version
            conv.persisted_turns = existing.persisted_turns
            if conv.copy == "historical":
                conv.key = existing.key
                conv.last_at = max(conv.last_at, existing.last_at)
        found[conv.id] = conv

    ordered = sorted(found.values(), key=lambda c: (c.last_at, c.id), reverse=True)
    return ordered, {"live": "on", "room_sessions": len(room_rows)}


def history_turns(key: str, *, archive_path=None) -> list[dict]:
    """Read one archived conversation's reduced turns from pre-C7 archive.sqlite3 (read-only)."""
    if archive_path is None:
        from oc_history_settings import load

        archive_path = load().archive_path
    db = sqlite3.connect(f"file:{Path(archive_path).expanduser()}?mode=ro", uri=True, timeout=15)
    try:
        db.execute("PRAGMA busy_timeout=15000")
        row = db.execute("SELECT codec, body FROM bodies WHERE key=?", (key,)).fetchone()
    finally:
        db.close()
    if row is None:
        return []
    codec, body = row
    return json.loads(zlib.decompress(body) if "zlib" in (codec or "zlib") else body)


def _normalize_claude_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    turns_out: list[dict[str, Any]] = []
    seq = 0
    for item in items:
        kind = item.get("kind")
        if kind == "assistant":
            text = "\n\n".join(
                tb["text"] for tb in item.get("text_blocks") or () if tb.get("text")
            ).strip()
            if not text:
                continue
            turns_out.append(
                {
                    "seq": seq,
                    "id": item.get("message_id") or item.get("id") or f"s{seq}",
                    "role": "assistant",
                    "text": text,
                    "ts": _epoch_ms(item.get("timestamp")),
                }
            )
            seq += 1
        elif kind in ("user", "task-notification", "synthetic"):
            turns_out.append(
                {
                    "seq": seq,
                    "id": item.get("id") or f"s{seq}",
                    "source_uuid": item.get("source_uuid"),
                    "role": "user",
                    "text": str(item.get("text") or ""),
                    "ts": _epoch_ms(item.get("timestamp")),
                    "origin": item.get("origin") or (kind if kind != "user" else None),
                    "queued": bool(item.get("queued")),
                }
            )
            seq += 1
    return turns_out


def _normalize_agy_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    turns_out: list[dict[str, Any]] = []
    seq = 0
    for row in rows:
        kind = row.get("kind")
        if kind == "assistant":
            text = str(row.get("text") or "").strip()
            if not text:
                continue
            turns_out.append(
                {
                    "seq": seq,
                    "id": row.get("uuid") or f"s{seq}",
                    "role": "assistant",
                    "text": text,
                    "ts": int(row.get("created_at_ms") or _epoch_ms(row.get("created_at"))),
                }
            )
            seq += 1
        elif kind == "user":
            turns_out.append(
                {
                    "seq": seq,
                    "id": row.get("uuid") or f"s{seq}",
                    "role": "user",
                    "text": str(row.get("text") or ""),
                    "ts": int(row.get("created_at_ms") or _epoch_ms(row.get("created_at"))),
                    "sender": "not recorded",
                }
            )
            seq += 1
    return turns_out


def turns(
    conversation: Conversation,
    *,
    archive_path=None,
    claude_reader: Callable | None = None,
    agy_reader: Callable | None = None,
) -> list[dict[str, Any]]:
    """Read turns strictly from the chosen copy ('live' via claude_records/agy_records, else 'historical')."""
    if conversation.copy == "live":
        if not conversation.transcript_path:
            raise ValueError(f"live conversation {conversation.id!r} has no transcript_path")
        if conversation.engine == "claude":
            if claude_reader is None:
                import claude_records

                claude_reader = claude_records.read_conversation
            loaded = claude_reader(conversation.transcript_path)
            return _normalize_claude_items(loaded.get("items") or [])
        if conversation.engine == "antigravity":
            if not conversation.engine_session_id:
                raise ValueError(
                    f"live antigravity conversation {conversation.id!r} has no engine_session_id"
                )
            if agy_reader is None:
                import agy_records

                agy_reader = agy_records.read_conversation
            loaded = agy_reader(
                conversation.transcript_path,
                engine_session_id=conversation.engine_session_id,
                host_session_id=conversation.id,
                retained=conversation.run_dir,
            )
            return _normalize_agy_rows(loaded.get("rows") or [])
        raise ValueError(f"unsupported live engine for manager_turns: {conversation.engine!r}")
    return history_turns(conversation.key, archive_path=archive_path)


def session_messages_by_native_id(room, session_id: str) -> dict[str, dict[str, Any]]:
    """Index committed Room messages passed to session_id by exact messages.native_id."""
    if room is None:
        return {}
    by_native: dict[str, dict[str, Any]] = {}
    for state in l1_history.MESSAGE_STATES:
        cursor = None
        while True:
            params: dict[str, Any] = {
                "passed_to": session_id,
                "state": state,
                "limit": 200,
            }
            if cursor is not None:
                params["cursor"] = cursor
            page = _check_room(room.messages(**params), "messages_by_native_id")
            for msg in page.get("items") or ():
                nid = msg.get("native_id")
                if isinstance(nid, str) and nid and msg.get("carry_of") is None:
                    by_native[nid] = msg
            if not page.get("has_more"):
                break
            nxt = page.get("next_cursor")
            if not nxt or nxt == cursor:
                raise RuntimeError("room_messages_native_id_cursor_stalled")
            cursor = nxt
    return by_native


# @beacon[
#   id=opc-memory@manager_entries,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Projects Manager turns using exact messages.native_id sender links (or persisted V4 archival metadata on historical copies); unlinked user turns display as sender 'not recorded' with zero text classification.,
# ]
def entries(
    conversation: Conversation,
    reduced: list[dict[str, Any]],
    *,
    join_assistant: bool = True,
    messages_by_native_id: dict[str, dict[str, Any]] | None = None,
    persisted_turns: dict[int, dict[str, Any]] | None = None,
) -> list[Entry]:
    """Project reduced turns to display Entries using first-class message links only (never text regexes)."""
    out: list[Entry] = []
    by_native = messages_by_native_id or {}
    persisted = persisted_turns if persisted_turns is not None else conversation.persisted_turns
    for turn in reduced:
        seq, ts = int(turn.get("seq") or 0), int(turn.get("ts") or 0)
        if turn.get("role") == "assistant":
            text = str(turn.get("text") or "").strip()
            if not text:
                continue
            if join_assistant and out and out[-1].who == "manager":
                out[-1].text += "\n\n" + text
                continue
            ident = turn.get("id") or f"s{seq}"
            out.append(
                Entry(
                    conversation.name,
                    conversation.id,
                    seq,
                    ts,
                    "manager",
                    text,
                    ref=f"h:{conversation.key}#{ident}",
                )
            )
            continue

        if turn.get("role") != "user":
            continue

        ident = turn.get("id") or f"s{seq}"
        linked_msg = None
        for key_candidate in (turn.get("source_uuid"), turn.get("id")):
            if isinstance(key_candidate, str) and key_candidate in by_native:
                linked_msg = by_native[key_candidate]
                break

        if linked_msg is not None:
            verdict = l1_history.classify_message(linked_msg)
            if verdict.promote:
                out.append(
                    Entry(
                        conversation.name,
                        conversation.id,
                        seq,
                        ts,
                        "dan",
                        "\n\n".join(verdict.dan_texts),
                        ref=f"h:room:{conversation.id}#M-{linked_msg['id']}",
                    )
                )
                continue
            sender = str(
                linked_msg.get("author_kind")
                or linked_msg.get("sender")
                or verdict.status
                or "not recorded"
            )
            _append_other(out, conversation, seq, ts, sender)
            continue

        if conversation.copy == "historical":
            meta = persisted.get(seq) or (turn if turn.get("author_kind") else None)
            ak = (meta or {}).get("author_kind")
            if ak in ("dan", "relayed_dan"):
                kind_label, _, paragraphs = l1_history._persisted_authorship(turn, meta)
                body = "\n\n".join(p["text"] for p in paragraphs if p.get("text")).strip()
                if body:
                    out.append(
                        Entry(
                            conversation.name,
                            conversation.id,
                            seq,
                            ts,
                            "dan",
                            body,
                            label="relayed" if kind_label == "relayed" else "archival-legacy",
                            ref=f"h:{conversation.key}#{ident}",
                        )
                    )
                    continue
            if ak and ak != "unknown_legacy":
                _append_other(out, conversation, seq, ts, str(ak))
                continue

        _append_other(out, conversation, seq, ts, "not recorded")
    return out


def _append_other(
    out: list[Entry],
    conversation: Conversation,
    seq: int,
    ts: int,
    sender: str,
) -> None:
    if out and out[-1].who == "other":
        marker = out[-1]
        marker.count += 1
        marker.until = ts
        marker.senders[sender] = marker.senders.get(sender, 0) + 1
    else:
        out.append(
            Entry(
                conversation.name,
                conversation.id,
                seq,
                ts,
                "other",
                label=sender,
                until=ts,
                senders={sender: 1},
            )
        )


def clip(text: str, limit: int) -> str:
    """At most `limit` characters of one turn: its head and its tail, the cut counted. 0 keeps it whole."""
    if not limit or len(text) <= limit:
        return text
    head = limit * 3 // 4
    tail = limit - head
    return (
        text[:head].rstrip()
        + f"\n[… {len(text) - head - tail:,} characters not shown …]\n"
        + text[-tail:].lstrip()
    )


def quoted(text: str) -> str:
    """A turn's text as a Markdown blockquote, so its own headings never read as the feed's sections."""
    return "\n".join("> " + line if line.strip() else ">" for line in text.splitlines())


def _clock(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, NY).strftime("%H:%M %Z") if ts else "time unknown"


def block(entry: Entry, per_turn: int) -> str:
    """One entry as Markdown, exactly as it is counted against a budget."""
    if entry.who == "other":
        senders = ", ".join(
            f"{name} ×{n}" if n > 1 else name for name, n in entry.senders.items()
        )
        first, last = _clock(entry.ts), _clock(entry.until)
        span = first if entry.count == 1 or first == last else f"{first}–{last}"
        noun = "message" if entry.count == 1 else "messages"
        return f"· {span} · {entry.count} {noun} not shown: {senders}"
    if entry.who == "dan":
        suffix = f" ({entry.label})" if entry.label else ""
        head = f"**Dan{suffix}** · {_clock(entry.ts)}"
        if entry.ref:
            head += f" · turn {entry.ref.split('#', 1)[1][:8]}"
        return head + "\n" + quoted(clip(entry.text, per_turn))
    return f"**Manager** · {_clock(entry.ts)}\n" + quoted(clip(entry.text, per_turn))


class Reader:
    """Read each conversation's entries once per selection (one reader per feed)."""

    def __init__(
        self,
        archive_path=None,
        claude_reader=None,
        agy_reader=None,
        read=None,
        room=None,
        messages_by_session: dict[str, dict[str, dict[str, Any]]] | None = None,
    ):
        self.archive_path = archive_path
        self.claude_reader = claude_reader
        self.agy_reader = agy_reader
        self.read = read
        self.room = room
        self.messages_by_session = messages_by_session or {}
        self.cache: dict[str, list[Entry]] = {}

    def __call__(self, conversation: Conversation) -> list[Entry]:
        if conversation.id not in self.cache:
            reduced = (
                self.read(conversation)
                if self.read
                else turns(
                    conversation,
                    archive_path=self.archive_path,
                    claude_reader=self.claude_reader,
                    agy_reader=self.agy_reader,
                )
            )
            by_native = self.messages_by_session.get(conversation.id)
            if by_native is None and self.room is not None:
                by_native = session_messages_by_native_id(self.room, conversation.id)
            self.cache[conversation.id] = entries(
                conversation,
                reduced,
                messages_by_native_id=by_native,
            )
        return self.cache[conversation.id]


def recent(
    convs: list[Conversation],
    read: Callable,
    *,
    chars: int,
    sessions: int,
    per_turn: int,
) -> list[tuple[Conversation, list[Entry], bool]]:
    picked, used = [], 0
    for conv in convs[: max(0, sessions)]:
        found, taken, full = read(conv), [], False
        for entry in reversed(found):
            size = len(block(entry, per_turn)) + 2
            if used + size > chars and used:
                full = True
                break
            taken.append(entry)
            used += size
        if taken:
            picked.append((conv, list(reversed(taken)), len(taken) == len(found)))
        if full:
            break
    return list(reversed(picked))


def about(
    convs: list[Conversation],
    read: Callable,
    core: str,
    *,
    chars: int,
    sessions: int,
    per_turn: int,
    skip: set | None = None,
) -> tuple[list[tuple[Conversation, list[Entry]]], int]:
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])")
    skip = skip or set()
    windows, used, shown_above = [], 0, 0
    for conv in convs[: max(0, sessions)]:
        found = read(conv)
        hits = [
            i
            for i, e in enumerate(found)
            if pattern.search(e.text if e.who != "other" else " ".join(e.senders))
        ]
        spans: list[list[int]] = []
        for i in hits:
            start, end = max(0, i - 1), min(len(found) - 1, i + 1)
            if spans and start <= spans[-1][1] + 1:
                spans[-1][1] = max(spans[-1][1], end)
            else:
                spans.append([start, end])
        for start, end in reversed(spans):
            chunk = [e for e in found[start : end + 1] if (e.sid, e.seq) not in skip]
            if not chunk:
                shown_above += 1
                continue
            size = sum(len(block(e, per_turn)) + 2 for e in chunk)
            if used + size > chars:
                return list(reversed(windows)), shown_above
            windows.append((conv, chunk))
            used += size
    return list(reversed(windows)), shown_above


def _day(conv: Conversation, entries_: list[Entry]) -> str:
    ts = entries_[0].ts if entries_ else conv.last_at
    return datetime.fromtimestamp(ts / 1000, NY).strftime("%Y-%m-%d") if ts else ""


def render_recent(picked, info: dict, *, per_turn: int, newest: Conversation | None = None) -> str:
    lines = []
    for conv, found, whole in picked:
        mark = " (newest)" if newest is not None and conv.id == newest.id else ""
        copy_tag = " [historical copy]" if conv.copy == "historical" else ""
        lines.append(
            f"### {conv.name}{mark}{copy_tag} · {_day(conv, found)} · {conv.id}"
            + ("" if whole else f" · from {_clock(found[0].ts)}; earlier turns not shown")
        )
        lines += [block(e, per_turn) + "\n" for e in found]
    return "\n".join(lines).rstrip() or "No Manager conversation could be read."


def render_about(core: str, windows, shown_above: int, *, per_turn: int) -> str:
    lines, last = [], None
    for conv, chunk in windows:
        if conv.id != last:
            copy_tag = " [historical copy]" if conv.copy == "historical" else ""
            lines.append(f"### {conv.name}{copy_tag} · {_day(conv, chunk)} · {conv.id}")
            last = conv.id
        lines += [block(e, per_turn) + "\n" for e in chunk]
        lines.append("…\n")
    if shown_above:
        lines.append(
            f"({shown_above} more passage{'' if shown_above == 1 else 's'} naming it already shown above.)"
        )
    return "\n".join(lines).rstrip() or f"No Manager turn in the conversations read names [ap:{core}]."


def settings(cfg: dict | None = None, **overrides) -> dict:
    merged = {**DEFAULTS, **((cfg or {}).get("desk_feed") or {})}
    merged.update({k: v for k, v in overrides.items() if v is not None})
    return merged


def core_of(program) -> str | None:
    match = re.search(r"\[ap:([A-Za-z0-9]{4,8})\]", str(program or "")) or re.fullmatch(
        r"([A-Z0-9]{4,8})", str(program or "")
    )
    return match.group(1) if match else None


# @beacon[
#   id=opc-memory@manager_select,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Selects recent Manager conversation and per-program neighbouring turns via Room discovery, claude_records/agy_records live readers or explicit archival History, and exact messages.native_id sender links; fails loudly on live read errors without falling back to History.,
# ]
def select(
    programs=(),
    *,
    include_recent: bool = True,
    cfg: dict | None = None,
    now_ms=None,
    archive_path=None,
    rows=None,
    room=None,
    live: bool = True,
    claude_reader=None,
    agy_reader=None,
    read=None,
    messages_by_session=None,
    **overrides,
) -> dict[str, Any]:
    budget = settings(cfg, **overrides)
    owned_room = None
    if room is None and live:
        from engine.room import Room

        room = owned_room = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
    try:
        convs, info = conversations(
            now_ms=now_ms,
            archive_path=archive_path,
            rows=rows,
            room=room,
            cfg=cfg,
            live=live,
        )
        reader = Reader(
            archive_path=archive_path,
            claude_reader=claude_reader,
            agy_reader=agy_reader,
            read=read,
            room=room,
            messages_by_session=messages_by_session,
        )
        picked = (
            recent(
                convs,
                reader,
                chars=budget["recent_chars"],
                sessions=budget["recent_sessions"],
                per_turn=budget["per_turn"],
            )
            if include_recent
            else []
        )
        shown = {(e.sid, e.seq) for _, found, _ in picked for e in found}
        cores, sections, left = [], [], budget["programs_chars"]
        for program in programs:
            core = core_of(program)
            if core and core not in cores:
                cores.append(core)
        for core in cores:
            section: dict[str, Any] = {
                "core": core,
                "windows": [],
                "above": 0,
                "error": None,
                "skipped": False,
            }
            allowance = min(budget["program_chars"], left)
            if allowance <= 0:
                section["skipped"] = True
            else:
                section["windows"], section["above"] = about(
                    convs,
                    reader,
                    core,
                    chars=allowance,
                    sessions=budget["program_sessions"],
                    per_turn=budget["per_turn"],
                    skip=shown,
                )
                left -= sum(
                    len(block(e, budget["per_turn"])) + 2
                    for _, chunk in section["windows"]
                    for e in chunk
                )
            sections.append(section)
    finally:
        if owned_room is not None:
            owned_room.store.close()
    return {
        "budget": budget,
        "info": info,
        "newest": convs[0] if convs else None,
        "recent": picked,
        "programs": sections,
        "include_recent": include_recent,
    }


def render(selection: dict[str, Any]) -> str:
    per_turn = selection["budget"]["per_turn"]
    parts = []
    if selection["include_recent"]:
        parts += [
            "## Dan's recent conversation with the Manager",
            render_recent(
                selection["recent"],
                selection["info"],
                per_turn=per_turn,
                newest=selection["newest"],
            ),
        ]
    for section in selection["programs"]:
        core = section["core"]
        head = f"## The Manager's recent turns about [ap:{core}]\n"
        if section["skipped"]:
            parts.append(
                head
                + "(Not read: the budget for programs is spent; "
                f"`oc.sh desk conversation --program \"[ap:{core}]\"` reads them.)"
            )
        elif section["error"]:
            parts.append(head + f"(Could not be read: {section['error']})")
        else:
            parts.append(
                head
                + render_about(core, section["windows"], section["above"], per_turn=per_turn)
            )
    return "\n\n".join(parts)


def desk_feed(programs=(), **kwargs) -> str:
    """Render select() for the Desk feed; raises loudly on live or store failure."""
    return render(select(programs, **kwargs))


def _row(e: Entry) -> dict[str, Any]:
    row: dict[str, Any] = {
        "session": e.session,
        "sid": e.sid,
        "seq": e.seq,
        "ts": e.ts,
        "who": e.who,
    }
    if e.who == "other":
        row.update(count=e.count, until=e.until, senders=e.senders)
    else:
        row.update(
            text=e.text,
            **({"ref": e.ref} if e.ref else {}),
            **({"label": e.label} if e.label else {}),
        )
    return row


def as_json(selection: dict[str, Any]) -> dict[str, Any]:
    return {
        "live": selection["info"],
        "budget": selection["budget"],
        "recent": [_row(e) for _, found, _ in selection["recent"] for e in found],
        "programs": {
            s["core"]: {
                "rows": [_row(e) for _, chunk in s["windows"] for e in chunk],
                "shown_above": s["above"],
                "error": s["error"],
                "skipped": s["skipped"],
            }
            for s in selection["programs"]
        },
    }
