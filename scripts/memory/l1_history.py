"""Level 1 memory: Dan's dated words from committed Dan-door messages and read-only archival V4 History.

L1 promotes Dan's own words strictly from committed Room ``messages`` rows whose
``sender == "app:oc-manager-app"``, ``carry_of is None``, ``door`` is a Dan door
(``cloudflare_access:<email>`` or ``paired:<credential_id>``), and
``author_kind == "dan_app"``. Only ``original_text`` (when not a reply) or the
``kind == "dan"`` segments of ``reply_segments_json`` enter L1; quote segments
stay as L3 companions, and Dan-door sends with null ``original_text`` or absent,
partial, or malformed reply segmentation record ``segmentation_not_recorded`` and
are never promoted to L1.

Pre-C7 ``archive.sqlite3`` V4 rows keep their persisted ``session_turns``
authorship tagged explicitly as ``archival-legacy`` (read-only historical
corpus, never reclassified from text and never asserted as live state). Live
conversation reads open only Room-recorded ``transcript_path`` files through
``claude_records`` and ``agy_records`` and fail loudly by name on any read error.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass
from datetime import datetime
import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from manager_session_ids import format_manager_session, parse_manager_session
from memory import chunking, edges, refs
from memory.store import (
    digest,
    get_manifest,
    get_watermark,
    json_text,
    set_source_watermark,
    set_watermark,
    update_manifest,
)

NY = ZoneInfo("America/New_York")
FILTER_VERSION = "4"
REPLY_VERSION = "4"

APP_SENDER = "app:oc-manager-app"
DAN_DOORS = ("cloudflare_access:", "paired:")
MESSAGE_STATES = ("waiting", "passing", "passed", "not known", "returned")

TERMINAL = re.compile(
    r'^\s*(?:\$ |daniel347x@|Traceback|  File "|[A-Za-z]+Error:|\d{2}:\d{2}:\d{2}\b)'
)
FIRST_PERSON = re.compile(r"\b(?:I|I'm|I'll|I've|me|my|we|let's|you)\b", re.I)


@dataclass
class ReplySection:
    """One persisted archival Reply section; quote text stays in an L3 companion."""

    prefix: str
    text: str
    item_key: str | None = None


@dataclass
class MessageProvenance:
    """First-class authorship decision derived strictly from a committed messages row."""

    promote: bool
    status: str
    author_kind: str
    dan_texts: tuple[str, ...] = ()
    quote_texts: tuple[str, ...] = ()


def is_dan_door(door: Any) -> bool:
    """True only for verified Dan doors: cloudflare_access:<email> or paired:<credential_id>."""
    if not isinstance(door, str):
        return False
    return any(door.startswith(head) and len(door) > len(head) for head in DAN_DOORS)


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


def _parse_reply_segments(raw: Any) -> tuple[list[str], list[str]] | None:
    """Validate structured reply_segments_json; return (dan_texts, quote_texts) or None if invalid/partial."""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return None
    elif isinstance(raw, list):
        parsed = raw
    else:
        return None
    if not isinstance(parsed, list) or not parsed:
        return None
    dan_texts: list[str] = []
    quote_texts: list[str] = []
    for item in parsed:
        if not isinstance(item, dict):
            return None
        if item.get("partial") or item.get("incomplete"):
            return None
        kind = item.get("kind")
        text = item.get("text")
        if kind not in ("dan", "quote") or not isinstance(text, str):
            return None
        cleaned = text.strip()
        if kind == "dan":
            if cleaned:
                dan_texts.append(cleaned)
        else:
            if cleaned:
                quote_texts.append(cleaned)
    if not dan_texts:
        return None
    return dan_texts, quote_texts


# @beacon[
#   id=memory.l1_history@classify_message,
#   slice_labels=opc-memory,opc-away,
#   kind=ast,
#   comment=Classify committed message provenance without text inference. Exclude away operational controls before App/Dan-door branches; ordinary Dan authorship and carry exclusions remain unchanged.,
# ]
def classify_message(msg: dict[str, Any]) -> MessageProvenance:
    """Decide L1 promotion strictly from first-class committed messages columns (zero text guessing)."""
    if not isinstance(msg, dict):
        return MessageProvenance(False, "author_not_recorded", "author_not_recorded")
    # Explicit operational controls are never Dan prose, even on a verified Dan door.
    if msg.get("kind") == "away":
        recorded_author = msg.get("author_kind")
        return MessageProvenance(
            False, "away_control",
            recorded_author if isinstance(recorded_author, str) and recorded_author else "author_not_recorded",
        )
    if msg.get("carry_of") is not None:
        ak = msg.get("author_kind")
        return MessageProvenance(
            False,
            "carry",
            ak if isinstance(ak, str) and ak else "author_not_recorded",
        )
    sender = msg.get("sender")
    kind = msg.get("kind")
    door = msg.get("door")
    author_kind = msg.get("author_kind")

    if author_kind == "app_notice" or (sender == APP_SENDER and kind == "notice"):
        return MessageProvenance(False, "app_notice", "app_notice")

    if sender != APP_SENDER:
        if author_kind in ("agent", "job"):
            resolved = str(author_kind)
        elif isinstance(sender, str) and (sender.startswith("job:") or sender in ("engine", "claude-host")):
            resolved = "job"
        elif isinstance(sender, str) and sender:
            resolved = "agent"
        else:
            resolved = "author_not_recorded"
        return MessageProvenance(False, resolved, resolved)

    if not is_dan_door(door) or author_kind != "dan_app":
        return MessageProvenance(False, "author_not_recorded", "author_not_recorded")

    original_text = msg.get("original_text")
    raw_segments = msg.get("reply_segments_json")

    if original_text is None:
        return MessageProvenance(False, "segmentation_not_recorded", "dan_app")

    if raw_segments is not None:
        parsed = _parse_reply_segments(raw_segments)
        if parsed is None:
            return MessageProvenance(False, "segmentation_not_recorded", "dan_app")
        dan_texts, quote_texts = parsed
        return MessageProvenance(True, "dan_app", "dan_app", tuple(dan_texts), tuple(quote_texts))

    if msg.get("reply_to") is not None:
        return MessageProvenance(False, "segmentation_not_recorded", "dan_app")

    if not isinstance(original_text, str) or not original_text.strip():
        return MessageProvenance(False, "segmentation_not_recorded", "dan_app")

    return MessageProvenance(True, "dan_app", "dan_app", (original_text.strip(),), ())


def paragraph_class(text: str) -> str:
    """Structural paragraph class for already-proven Dan text (App notes and Dan-door messages)."""
    lines = [line for line in text.splitlines() if line.strip()]
    if re.match(r"^\s*(?:```|~~~|>)", text):
        return "pasted"
    try:
        value = json.loads(text)
        if isinstance(value, (dict, list)):
            return "pasted"
    except ValueError:
        pass
    if lines and sum(bool(TERMINAL.match(line)) for line in lines) * 2 >= len(lines):
        return "pasted"
    if sum(line.lstrip().startswith("|") for line in lines) >= 2:
        return "unsure"
    if len(re.findall(r"\[ap:[A-Z0-9]{4,8}\]", text)) >= 3 and not FIRST_PERSON.search(text):
        return "unsure"
    return "said"


def reply_source(item_key: str | None, session_key: str) -> dict[str, Any]:
    """Canonical App identity names its source session, never the destination session."""
    if not item_key:
        return {}
    if item_key.startswith("item:"):
        try:
            return refs.item_target(item_key)
        except ValueError:
            return {"item_key": item_key}
    if item_key.startswith("h:"):
        source, message = refs.history_parts(item_key)
        return {"ref": item_key, "history_key": source, "message_id": message, "call_id": None}
    return {
        "ref": refs.history_ref(session_key, item_key),
        "history_key": session_key,
        "message_id": item_key,
        "call_id": None,
    }


def reply_document(session, turn, section, number, source, original=None):
    """Quoted Reply context stays at L3 as agent/quoted companion context, never Dan's words."""
    ident = turn.get("id") or "s" + str(turn["seq"])
    key = refs.reply_ref(session["key"], ident, number)
    ts = int(turn.get("ts") or session.get("created_at") or 0)
    name = session.get("chosen_name") or session.get("title") or session.get("id")
    meta = {
        "history_key": session["key"],
        "turn_id": ident,
        "section": number,
        **source,
        "source_ts": (original or {}).get("ts"),
        "source_role": (original or {}).get("role"),
    }
    context = f"Reply quote context, not Dan · {name} · source {source.get('ref') or 'unknown'}"
    chunks = [{"seq": 0, "text": context, "class": "context", "retrievable": 0}]
    chunks += [{"seq": n, **c} for n, c in enumerate(chunking.paragraphs(section.prefix), 1)]
    linked = (
        [
            {
                "src": key,
                "rel": "summarizes",
                "dst": source["ref"],
                "src_level": 3,
                "how": "mechanical",
                "ts": ts,
                "meta_json": source,
            }
        ]
        if source.get("ref")
        else []
    )
    for chunk in chunks[1:]:
        linked += edges.mentions(chunk["text"], f"{key}¶{chunk['seq']}", 3, ts)
    fingerprint = json.dumps(
        {"chunks": chunks, "meta": meta, "ts": ts, "edges": linked},
        ensure_ascii=False,
        sort_keys=True,
    )
    return {
        "key": key,
        "level": 3,
        "kind": "reply-context",
        "author": "program-agent",
        "session": name,
        "title": f"Reply context · turn {ident[:8]} · section {number}",
        "event_ts": ts,
        "meta_json": meta,
        "content_sha": digest(fingerprint),
        "page_sha": digest("\n\n".join(c["text"] for c in chunks)),
        "chunks": chunks,
        "edges": linked,
    }


# @beacon[
#   id=opc-memory@make_message_doc,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Builds an L1 document and optional L3 quote companions strictly from a committed Dan-door Room messages row (sender app:oc-manager-app, carry_of null, author_kind dan_app, original_text or reply_segments_json kind==dan); links optionally to a conversation turn via exact messages.native_id without ever requiring a turn join.,
# ]
def make_message_doc(
    msg: dict[str, Any],
    *,
    session_name: str | None = None,
    conversation_link: dict[str, Any] | None = None,
    engine: str | None = None,
) -> dict[str, Any] | None:
    """Build one L1 document from a committed Dan-door Room message; return None if unpromoted."""
    verdict = classify_message(msg)
    if not verdict.promote:
        return None
    mid = msg["id"]
    target = str(msg.get("passed_to") or msg.get("to") or "messages")
    session_key = f"room:{target}"
    ident = f"M-{mid}"
    key = refs.history_ref(session_key, ident)
    ts = _epoch_ms(msg.get("created_at"))
    name = session_name or str(msg.get("passed_to") or msg.get("to") or "room")
    relation = "reply to a quoted message" if verdict.quote_texts else "Dan App send"
    clock_str = (
        f"{datetime.fromtimestamp(ts / 1000, NY):%Y-%m-%d %H:%M %Z}" if ts else "time unknown"
    )
    opening = f"Dan, {name}, {clock_str} · {relation}:"

    stamp_edges: list[dict[str, Any]] = []
    paragraphs: list[dict[str, Any]] = []
    for segment in verdict.dan_texts:
        piece, found = edges.cut_stamps(segment, key, 1)
        stamp_edges.extend(found)
        if piece.strip():
            paragraphs.extend(
                chunking.paragraphs(piece, classify=paragraph_class, default_class="said")
            )
    if not paragraphs:
        return None

    companions: list[dict[str, Any]] = []
    quote_context_parts: list[str] = []
    fake_session = {"key": session_key, "id": target, "chosen_name": name, "created_at": ts}
    fake_turn = {"id": ident, "seq": 0, "ts": ts}
    for number, quote_text in enumerate(verdict.quote_texts, 1):
        section = ReplySection(quote_text, "", None)
        source = (
            {"reply_to": msg["reply_to"]} if msg.get("reply_to") is not None else {}
        )
        companion = reply_document(fake_session, fake_turn, section, number, source)
        companions.append(companion)
        quote_context_parts.append(quote_text[-2400:])

    context = "\n\n".join(quote_context_parts)
    chunks = [
        {"text": opening, "class": "context", "retrievable": 0},
        {"text": context, "class": "context", "retrievable": 0},
        *paragraphs,
    ]
    for seq, chunk in enumerate(chunks):
        chunk["seq"] = seq

    linked = list(stamp_edges)
    for companion in companions:
        linked.append(
            {
                "src": key,
                "rel": "reply_context",
                "dst": companion["key"],
                "src_level": 1,
                "dst_level": 3,
                "how": "mechanical",
                "ts": ts,
            }
        )
    for chunk in chunks[2:]:
        ref = f"{key}¶{chunk['seq']}"
        linked.extend(edges.mentions(chunk["text"], ref, 1, ts))
        linked.extend(edges.fate_edges(chunk["text"], ref, 1, ts))

    text = "\n\n".join(part["text"] for part in paragraphs)
    heading = re.search(r"(?m)^#{1,6}\s+(.+)", text)
    native_id = msg.get("native_id")
    meta: dict[str, Any] = {
        "provenance": "messages",
        "author_kind": "dan_app",
        "door": msg.get("door"),
        "sender": msg.get("sender"),
        "message_id": mid,
        "to": msg.get("to"),
        "passed_to": msg.get("passed_to"),
        "native_id": native_id,
        "conversation_link": (
            "not known"
            if engine == "antigravity"
            else conversation_link
        ),
        "context_relation": "explicit" if companions else "message",
    }
    if companions:
        meta.update(reply_sections=len(companions), reply_version=REPLY_VERSION)
    fingerprint = json.dumps(
        {"text": text, "chunks": chunks, "meta": meta, "ts": ts, "edges": linked},
        ensure_ascii=False,
        sort_keys=True,
    )
    return {
        "key": key,
        "level": 1,
        "author": "dan",
        "kind": "turn",
        "session": name,
        "event_ts": ts,
        "title": heading.group(1) if heading else None,
        "meta_json": meta,
        "content_sha": digest(fingerprint),
        "page_sha": digest("\n\n".join(c["text"] for c in chunks)),
        "chunks": chunks,
        "edges": linked,
        "companions": companions,
    }


def _metadata_segments(metadata: dict) -> list[dict]:
    """A session_turns row's ``segments_json`` or a V4 body turn's ``segments``, as the segment list."""
    value = metadata.get("segments")
    if not isinstance(value, list):
        try:
            value = json.loads(metadata.get("segments_json") or "[]")
        except (ValueError, TypeError):
            value = []
    return [segment for segment in value if isinstance(segment, dict)] if isinstance(value, list) else []


def _persisted_authorship(turn: dict, metadata: dict) -> tuple[str, list[ReplySection], list[dict]]:
    """Project a pre-C7 archive.sqlite3 V4 row's persisted author_kind and segments without reclassifying."""
    raw = str(turn.get("text") or "")
    sections: list[ReplySection] = []
    prefix: tuple[str, str | None] | None = None
    paragraphs: list[dict] = []
    for segment in _metadata_segments(metadata):
        start, end = segment.get("start"), segment.get("end")
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(raw):
            continue
        kind, piece = segment.get("kind"), raw[start:end]
        if kind == "reply_prefix":
            prefix = (piece, segment.get("item_key"))
            continue
        if kind == "reply_user":
            label, item_key = prefix or ("", None)
            sections.append(ReplySection(label, piece, segment.get("item_key") or item_key))
            prefix = None
            paragraphs.append({"text": piece, "class": "said", "retrievable": 1})
            continue
        if kind in ("said", "relayed", "pasted", "unsure"):
            paragraphs.append({"text": piece, "class": kind, "retrievable": 1})
    kind_label = "relayed" if metadata.get("author_kind") == "relayed_dan" else "dan"
    return kind_label, sections, paragraphs


# @beacon[
#   id=opc-memory@make_doc,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Builds read-only pre-C7 archival-legacy L1 documents strictly from persisted archive.sqlite3 V4 session_turns author_kind and offset segments; never classifies from text and never promotes rows lacking persisted V4 Dan authorship.,
# ]
def make_doc(
    session: dict,
    turn: dict,
    previous: dict | None = None,
    *,
    lookup=None,
    metadata: dict | None = None,
) -> dict | None:
    """Build an archival-legacy L1 doc strictly from persisted V4 session_turns metadata (zero text classification)."""
    previous = previous or {}
    if not metadata or metadata.get("author_kind") not in ("dan", "relayed_dan"):
        return None
    kind_label, reply_sections, paragraphs = _persisted_authorship(turn, metadata)
    key = refs.history_ref(session["key"], turn.get("id") or "s" + str(turn["seq"]))
    ts = int(turn.get("ts") or session.get("created_at") or 0)
    name = session.get("chosen_name") or session.get("title") or session.get("id")
    relation = "reply to the named message" if reply_sections else "the message before his"
    clock_str = (
        f"{datetime.fromtimestamp(ts / 1000, NY):%Y-%m-%d %H:%M %Z}" if ts else "time unknown"
    )
    opening = f"Dan, {name}, {clock_str} · {relation}:"

    stamp_edges: list[dict[str, Any]] = []
    stamped: list[dict[str, Any]] = []
    for part in paragraphs:
        piece, found = edges.cut_stamps(part["text"], key, 1)
        stamp_edges.extend(found)
        if piece.strip():
            stamped.append({**part, "text": piece})
    paragraphs = stamped
    text = "\n\n".join(part["text"] for part in paragraphs)
    if not paragraphs:
        return None

    targets, companions, contexts = [], [], []
    for number, section in enumerate(reply_sections, 1):
        source = reply_source(section.item_key, session["key"])
        target = source.get("ref")
        original = lookup(target) if lookup and target else None
        if not original and target == refs.history_ref(
            session["key"], previous.get("id") or "s" + str(previous.get("seq", 0))
        ):
            original = previous
        if target:
            targets.append(source)
        companion = reply_document(session, turn, section, number, source, original)
        companions.append(companion)
        contexts.append((target, (original or {}).get("text", "")[-2400:]))
    context = (
        "\n\n".join(f"{target or 'source unknown'}\n{body}" for target, body in contexts)
        if len(contexts) > 1
        else contexts[0][1]
        if contexts
        else previous.get("text", "")[-2400:]
    )
    chunks = [
        {"text": opening, "class": "context", "retrievable": 0},
        {"text": context, "class": "context", "retrievable": 0},
        *paragraphs,
    ]
    for seq, chunk in enumerate(chunks):
        chunk["seq"] = seq
    linked = list(stamp_edges)
    if reply_sections:
        for source in targets:
            linked += [
                {**edge, "ts": ts, "meta_json": source}
                for edge in edges.replies_to(key, source["ref"], how="explicit")
            ]
        linked += [
            {
                "src": key,
                "rel": "reply_context",
                "dst": companion["key"],
                "src_level": 1,
                "dst_level": 3,
                "how": "mechanical",
                "ts": ts,
            }
            for companion in companions
        ]
    elif previous:
        linked += edges.replies_to(
            key,
            refs.history_ref(
                session["key"], previous.get("id") or "s" + str(previous.get("seq", 0))
            ),
        )
    for chunk in chunks[2:]:
        ref = f"{key}¶{chunk['seq']}"
        linked += edges.mentions(chunk["text"], ref, 1, ts)
        linked += edges.fate_edges(chunk["text"], ref, 1, ts)
    heading = re.search(r"(?m)^#{1,6}\s+(.+)", text)
    meta: dict[str, Any] = {
        "provenance": "archival-legacy",
        "archival_legacy": True,
        "author_kind": metadata.get("author_kind"),
        "verdict": kind_label,
        "origin": turn.get("origin"),
        "history_key": session["key"],
        "turn_seq": turn["seq"],
        "context_relation": "explicit" if reply_sections else "mechanical",
    }
    if reply_sections:
        meta.update(reply_targets=targets, reply_sections=len(companions), reply_version=REPLY_VERSION)
    fingerprint = json.dumps(
        {"text": text, "chunks": chunks, "meta": meta, "ts": ts, "edges": linked},
        ensure_ascii=False,
        sort_keys=True,
    )
    return {
        "key": key,
        "level": 1,
        "author": "dan",
        "kind": "turn",
        "session": name,
        "event_ts": ts,
        "title": heading.group(1) if heading else None,
        "meta_json": meta,
        "content_sha": digest(fingerprint),
        "page_sha": digest("\n\n".join(c["text"] for c in chunks)),
        "chunks": chunks,
        "edges": linked,
        "companions": companions,
    }


def excluded_source(session: dict) -> bool:
    source = session.get("source_json") or {}
    if isinstance(source, str):
        source = json.loads(source)
    return (source.get("labels") or {}).get("kind") in ("desk", "proxy", "claim-writer")


# @beacon[
#   id=opc-memory@history_rows,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Read pre-C7 archival History Manager rows in one read-only SQLite connection (timeout=15 and PRAGMA busy_timeout=15000, zero sleep-retry loop); V4 rows carry persisted session_turns authorship keyed by seq.,
# ]
def history_rows(*, after: int = 0, archive_path=None, bodies: bool = True) -> list[dict]:
    """One read-only pass over pre-C7 archive.sqlite3 with single busy_timeout (zero retry sleep)."""
    if archive_path is None:
        from oc_history_settings import load

        archive_path = load().archive_path
    body_columns = ", b.codec, b.body" if bodies else ""
    join = " JOIN bodies b ON b.key=s.key" if bodies else ""
    db = sqlite3.connect(f"file:{Path(archive_path).expanduser()}?mode=ro", uri=True, timeout=15)
    try:
        db.execute("PRAGMA busy_timeout=15000")
        db.row_factory = sqlite3.Row
        rows = [
            dict(row)
            for row in db.execute(
                f"SELECT s.*{body_columns} FROM sessions s{join} "
                "WHERE s.role='manager' AND s.archived_at>? ORDER BY s.archived_at,s.key",
                (after,),
            )
        ]
        if bodies:
            persisted = _session_turn_rows(db, rows)
            for row in rows:
                row["_session_turns"] = persisted.get(row["key"], {})
        return [row for row in rows if not excluded_source(row)]
    finally:
        db.close()


def _session_turn_rows(db, rows: list[dict]) -> dict:
    """``{key: {seq: session_turn row}}`` for the V4 rows of one pass, from the same read-only connection."""
    keys = [row["key"] for row in rows if int(row.get("archive_version") or 0) >= 4]
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    found: dict = {}
    for turn in db.execute(
        f"SELECT key,seq,turn_id,role,ts,origin,author_kind,segments_json FROM session_turns "
        f"WHERE key IN ({marks}) ORDER BY key,seq",
        keys,
    ):
        found.setdefault(turn["key"], {})[turn["seq"]] = dict(turn)
    return found


def decode_turns(row: dict) -> list[dict]:
    body = row["body"]
    raw = zlib.decompress(body) if "zlib" in row.get("codec", "zlib") else body
    return json.loads(raw)


def session_turns(row: dict) -> list[dict]:
    """Fixtures may supply a list; History's sessions.turns is an integer count."""
    fixture = row.get("turns")
    return fixture if isinstance(fixture, list) else decode_turns(row)


def documents(session: dict, turns: list[dict], *, lookup=None, since: int = 0):
    """Pre-C7 archival-legacy V4 Dan turn documents in source order (never reclassifies from text)."""
    local = {refs.history_ref(session["key"], t.get("id") or "s" + str(t["seq"])): t for t in turns}

    def source(ref):
        return local.get(ref) or (lookup(ref) if lookup else None)

    persisted = session.get("_session_turns") or {}
    v4 = int(session.get("archive_version") or 0) >= 4
    previous = None
    for turn in turns:
        if turn.get("role") == "assistant":
            previous = turn
        elif turn.get("role") == "user":
            if since and int(turn.get("ts") or 0) < since:
                continue
            metadata = persisted.get(turn.get("seq")) if v4 else None
            if metadata is None and v4 and turn.get("author_kind"):
                metadata = turn
            doc = make_doc(session, turn, previous, lookup=source, metadata=metadata)
            if doc:
                yield doc


class HistoryLookup:
    """Reuse the archival conversation reader only for cross-session Reply sources."""

    def __init__(self, archive_path=None):
        self.archive_path, self.sessions = archive_path, {}

    def __call__(self, ref):
        session, message = refs.history_parts(ref)
        if session not in self.sessions:
            from memory.manager_turns import history_turns

            self.sessions[session] = {
                t.get("id") or "s" + str(t["seq"]): t
                for t in history_turns(session, archive_path=self.archive_path)
            }
        return self.sessions[session].get(message)


def _check_room_answer(answer: Any, label: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise RuntimeError(f"room_{label}_failed: {err}")
    return answer


def _page_room_messages(room, **query) -> list[dict[str, Any]]:
    """Page Room.messages strictly through its cursor until exhausted; fail loudly on error."""
    collected: list[dict[str, Any]] = []
    cursor = None
    while True:
        params = dict(query)
        if cursor is not None:
            params.pop("after_id", None)
            params["cursor"] = cursor
        page = _check_room_answer(room.messages(**params), "messages")
        items = page.get("items") or []
        collected.extend(items)
        if not page.get("has_more"):
            break
        nxt = page.get("next_cursor")
        if not nxt or nxt == cursor:
            raise RuntimeError("room_messages_cursor_stalled")
        cursor = nxt
    return collected


def room_messages(
    room,
    *,
    after_id: int = 0,
    created_after: float | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Read committed App-sent messages from Room by id watermark via idx_messages_sender_id."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
        raise ValueError(f"limit must be an integer in 1..500, got {limit!r}")
    query: dict[str, Any] = {"sender": APP_SENDER, "limit": limit}
    if after_id:
        query["after_id"] = int(after_id)
    if created_after is not None:
        query["created_after"] = float(created_after)
    return _page_room_messages(room, **query)


def room_session_name(row: Mapping[str, Any] | None, sid: str | None = None) -> str:
    """Canonical memory session name strictly from one Room session row's recorded facts."""
    row = row if isinstance(row, Mapping) else {}
    fallback = str(row.get("id") or sid or "")
    seat = row.get("seat")
    seat_number = row.get("seat_number")
    if seat == "role:primary" and type(seat_number) is int and seat_number >= 1:
        return format_manager_session(seat_number)
    label = row.get("label")
    if isinstance(label, str) and label.strip():
        clean = label.strip()
        if row.get("role") == "manager_sub":
            try:
                return format_manager_session(parse_manager_session(clean, allow_bare=True))
            except ValueError:
                return clean
        return clean
    return fallback


def _message_target_sid(msg: Mapping[str, Any]) -> str | None:
    """Return the concrete Room session id from passed_to or a bare-session `to` (zero prefix inference)."""
    passed_to = msg.get("passed_to")
    if isinstance(passed_to, str) and passed_to:
        return passed_to
    to = msg.get("to")
    if isinstance(to, str) and to and ":" not in to:
        return to
    return None


def _room_sessions_for_messages(
    room,
    msg_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Keyed Room.session(target_sid, live=False) read once per distinct target session id in msg_rows."""
    sessions: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for msg in msg_rows:
        sid = _message_target_sid(msg)
        if sid is None or sid in seen:
            continue
        seen.add(sid)
        ans = room.session(sid, live=False)
        if isinstance(ans, dict) and ans.get("ok") is False:
            err = ans.get("error")
            code = ans.get("code") or (err.get("code") if isinstance(err, dict) else None)
            if code == "not_found":
                continue
        checked = _check_room_answer(ans, f"session_{sid}")
        data = checked.get("data")
        if isinstance(data, dict):
            sessions[sid] = data
    return sessions


def _native_links_for_session(
    session_row: dict[str, Any],
    *,
    claude_records_mod=None,
    agy_records_mod=None,
) -> dict[str, dict[str, Any]]:
    """Read one Room session's recorded transcript_path strictly via claude_records / agy_records."""
    tp = session_row.get("transcript_path")
    if not tp:
        return {}
    engine = session_row.get("engine")
    sid = session_row["id"]
    if engine == "claude":
        if claude_records_mod is None:
            import claude_records as claude_records_mod
        records = claude_records_mod.read_records(tp)
        items = claude_records_mod.merge_answer(records)
        links: dict[str, dict[str, Any]] = {}
        for item in items:
            if item.get("kind") != "user":
                continue
            for ident in (item.get("source_uuid"), item.get("id")):
                if isinstance(ident, str) and ident:
                    links[ident] = {
                        "session_id": sid,
                        "engine": "claude",
                        "turn_id": item.get("id"),
                        "source_uuid": item.get("source_uuid"),
                        "timestamp": item.get("timestamp"),
                        "queued": bool(item.get("queued")),
                    }
        return links
    if engine == "antigravity":
        if agy_records_mod is None:
            import agy_records as agy_records_mod
        esid = session_row.get("engine_session_id")
        if not esid:
            raise RuntimeError(f"antigravity_engine_session_id_missing: {sid}")
        # Validate live readability loudly; Neon rows carry no native_id of ours.
        agy_records_mod.read_conversation(
            tp,
            engine_session_id=esid,
            host_session_id=sid,
            retained=session_row.get("run_dir"),
        )
        return {}
    return {}


# @beacon[
#   id=opc-memory@l1_ingest,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Ingests L1 Dan words from committed Room messages via idx_messages_sender_id plus pre-C7 archival V4 History; names sessions from Room's seat='role:primary' + seat_number or manager_sub label via manager_session_ids (falling back to recorded session id), looks up bare-session direct targets, defers unresolved waiting/passing seat sends without advancing the cursor past them, and re-projects Room messages when FILTER_VERSION changes.,
# ]
def ingest(
    args,
    cfg,
    *,
    sessions=None,
    archive_path=None,
    room=None,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Ingest L1 Dan words from committed Room messages plus read-only pre-C7 archival V4 History."""
    from memory.l1_migration import remove_doc, replace_doc
    from memory import retention

    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    full = bool(getattr(args, "full", False))
    state = get_watermark(db, "l1_history") or {}
    manifest = get_manifest(db)
    after = 0 if full else int(state.get("cursor_int") or 0)
    filter_migrate = manifest.get("l1_filter_version") != FILTER_VERSION
    migrate = (
        filter_migrate
        or manifest.get("l1_reply_version") != REPLY_VERSION
        or bool(json.loads(manifest.get("l1_reply_pending_json") or "[]"))
    )

    counts: dict[str, Any] = {
        "sessions": 0,
        "user_turns": 0,
        "kept": 0,
        "changed": 0,
        "chunks": 0,
        "dropped": {},
        "reply_turns": 0,
        "reply_sections": 0,
        "companions_changed": 0,
        "deleted": 0,
        "removed_turns": [],
        "messages_seen": 0,
        "messages_promoted": 0,
        "messages_changed": 0,
        "messages_companions": 0,
        "segmentation_not_recorded": 0,
        "author_not_recorded": 0,
        "migration": {
            "remapped": 0,
            "reverified": 0,
            "invalidated": 0,
            "copies_rebuilt": 0,
            "pending": [],
        },
    }
    reasons: collections.Counter[str] = collections.Counter()

    # 1. Committed Room messages (first-class U9-P5 L1 source).
    msg_cursor = 0 if (full or filter_migrate) else int(state.get("cursor_text") or 0)
    max_msg_id = msg_cursor
    first_deferred_id: int | None = None
    owned_room = None
    try:
        if messages is None:
            if room is None:
                from engine.room import Room

                room = owned_room = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
            msg_rows = room_messages(room, after_id=msg_cursor)
            session_rows = _room_sessions_for_messages(room, msg_rows)
            mgr_names = {sid: room_session_name(row, sid) for sid, row in session_rows.items()}
            mgr_engines = {sid: row.get("engine") for sid, row in session_rows.items()}
        else:
            msg_rows = list(messages)
            mgr_names = {}
            mgr_engines = {}
    finally:
        if owned_room is not None:
            owned_room.store.close()

    for msg in msg_rows:
        counts["messages_seen"] += 1
        mid = msg.get("id")
        if isinstance(mid, int):
            max_msg_id = max(max_msg_id, mid)
        verdict = classify_message(msg)
        if not verdict.promote:
            reasons[verdict.status] += 1
            if verdict.status == "segmentation_not_recorded":
                counts["segmentation_not_recorded"] += 1
            elif verdict.status == "author_not_recorded":
                counts["author_not_recorded"] += 1
            set_source_watermark(
                db,
                "l1_message_provenance",
                f"M-{mid}",
                signature=verdict.status,
                payload_json=json_text(
                    {
                        "message_id": mid,
                        "status": verdict.status,
                        "author_kind": verdict.author_kind,
                        "door": msg.get("door"),
                        "sender": msg.get("sender"),
                    }
                ),
            )
            continue
        passed_to = msg.get("passed_to")
        if (
            passed_to is None
            and ":" in str(msg.get("to") or "")
            and msg.get("state") in ("waiting", "passing")
        ):
            if isinstance(mid, int):
                first_deferred_id = mid if first_deferred_id is None else min(first_deferred_id, mid)
            continue
        target_sid = _message_target_sid(msg)
        doc = make_message_doc(
            msg,
            session_name=mgr_names.get(target_sid) if target_sid else None,
            engine=mgr_engines.get(target_sid) if target_sid else None,
        )
        if doc is None:
            reasons["segmentation_not_recorded"] += 1
            counts["segmentation_not_recorded"] += 1
            continue
        counts["messages_promoted"] += 1
        counts["kept"] += 1
        counts["chunks"] += len(doc["chunks"])
        if doc["companions"]:
            counts["reply_turns"] += 1
            counts["reply_sections"] += len(doc["companions"])
        changed, migrated = replace_doc(db, doc)
        counts["changed"] += changed
        counts["messages_changed"] += changed
        for key, value in migrated.items():
            if key == "pending":
                counts["migration"][key].extend(value)
            else:
                counts["migration"][key] += value
        for companion in doc["companions"]:
            if retention.is_expired(3, companion["event_ts"], companion.get("modified_ts"), now, cfg, admission=True):
                continue
            comp_changed = db.upsert_doc(companion, companion["chunks"], companion["edges"])
            counts["companions_changed"] += comp_changed
            counts["messages_companions"] += comp_changed
        db.commit()

    # 2. Pre-C7 archival History V4 corpus (read-only historical corpus, tagged archival-legacy).
    if sessions is None:
        if archive_path is not None:
            sessions = history_rows(after=0 if migrate else after, archive_path=archive_path)
        else:
            sessions = history_rows(after=0 if migrate else after)
    lookup = HistoryLookup(archive_path)
    watermark = after
    for session in sessions:
        turns = session_turns(session)
        lookup.sessions[session["key"]] = {t.get("id") or "s" + str(t["seq"]): t for t in turns}
        counts["sessions"] += 1
        expected: set[str] = set()
        dropped_by_key: dict[str, str] = {}
        only_replies = migrate and not full and int(session.get("archived_at") or 0) <= after
        persisted = session.get("_session_turns") or {}
        v4 = int(session.get("archive_version") or 0) >= 4
        for turn in turns:
            if turn.get("role") == "user":
                counts["user_turns"] += 1
                metadata = persisted.get(turn.get("seq")) if v4 else None
                if metadata is None and v4 and turn.get("author_kind"):
                    metadata = turn
                author_kind = (metadata or {}).get("author_kind")
                ref = refs.history_ref(session["key"], turn.get("id") or "s" + str(turn["seq"]))
                if author_kind in ("dan", "relayed_dan"):
                    continue
                reason = f"author:{author_kind}" if author_kind else "author_not_recorded"
                reasons[reason] += 1
                dropped_by_key[ref] = reason
        for doc in documents(session, turns, lookup=lookup):
            expected.add(doc["key"])
            if only_replies and not doc["companions"]:
                continue
            counts["kept"] += 1
            counts["chunks"] += len(doc["chunks"])
            if doc["companions"]:
                counts["reply_turns"] += 1
                counts["reply_sections"] += len(doc["companions"])
            changed, migrated = replace_doc(db, doc)
            counts["changed"] += changed
            for key, value in migrated.items():
                if key == "pending":
                    counts["migration"][key].extend(value)
                else:
                    counts["migration"][key] += value
            for companion in doc["companions"]:
                if retention.is_expired(3, companion["event_ts"], companion.get("modified_ts"), now, cfg, admission=True):
                    continue
                counts["companions_changed"] += db.upsert_doc(companion, companion["chunks"], companion["edges"])
        prefix = f"h:{session['key']}#"
        for row in db.execute(
            "SELECT key FROM docs WHERE level=1 AND substr(key,1,?)=?",
            (len(prefix), prefix),
        ).fetchall():
            if (not only_replies or filter_migrate) and row[0] not in expected:
                removed = remove_doc(db, row[0])
                counts["deleted"] += 1
                counts["removed_turns"].append(
                    {"ref": row[0], "reason": dropped_by_key.get(row[0], "no longer kept")}
                )
                for field, value in removed.items():
                    counts["migration"][field] += value
        watermark = max(watermark, int(session.get("archived_at") or 0))
        db.commit()

    edges.copy_of(db)
    counts["dropped"] = dict(reasons)
    next_msg_cursor = (
        max(msg_cursor, min(max_msg_id, first_deferred_id - 1))
        if first_deferred_id is not None
        else max_msg_id
    )
    set_watermark(
        db,
        "l1_history",
        cursor_int=watermark,
        cursor_text=str(next_msg_cursor),
        last_counts_json=json.dumps(counts),
    )
    update_manifest(
        db,
        l1_filter_version=FILTER_VERSION,
        l1_reply_version=REPLY_VERSION,
        l1_reply_pending_json=json.dumps(counts["migration"]["pending"]),
    )
    db.commit()
    return counts


# @beacon[
#   id=opc-memory@live_turns,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Reads recent committed app:oc-manager-app messages via Room.messages(sender=APP_SENDER, created_after=...) on idx_messages_sender_id, resolves each distinct target session id (passed_to or bare-session to) once via Room.session(sid, live=False), names sessions from Room's seat='role:primary' + seat_number or manager_sub label via manager_session_ids (else recorded session id), opens each recorded transcript_path via claude_records or agy_records failing loudly on any error, and promotes only committed Dan-door messages linked optionally via exact messages.native_id; never sweeps sessions, scans folders, or falls back to text classification.,
# ]
def live_turns(
    db,
    hours: float = 6,
    *,
    room=None,
    now_ms: int | None = None,
    claude_records_mod=None,
    agy_records_mod=None,
) -> list[dict[str, Any]]:
    """Read live L1 Dan-door messages by sender watermark, verifying recorded transcripts for passed_to sessions loudly."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    since_s = (now_ms - hours * 3600000) / 1000.0
    owned_room = None
    if room is None:
        from engine.room import Room

        cfg = getattr(db, "config", None) or {}
        room = owned_room = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
    try:
        msg_rows = room_messages(room, created_after=since_s)
        session_rows = _room_sessions_for_messages(room, msg_rows)
        links_by_session: dict[str, dict[str, dict[str, Any]]] = {}
        session_names: dict[str, str] = {}
        session_engines: dict[str, str | None] = {}
        for sid, srow in session_rows.items():
            session_names[sid] = room_session_name(srow, sid)
            session_engines[sid] = srow.get("engine")
            links_by_session[sid] = _native_links_for_session(
                srow,
                claude_records_mod=claude_records_mod,
                agy_records_mod=agy_records_mod,
            )
    finally:
        if owned_room is not None:
            owned_room.store.close()

    result: list[dict[str, Any]] = []
    names: set[str] = set()
    for msg in msg_rows:
        passed_to = msg.get("passed_to")
        target_sid = _message_target_sid(msg)
        native_id = msg.get("native_id")
        link = None
        if passed_to and isinstance(native_id, str) and native_id:
            link = (links_by_session.get(passed_to) or {}).get(native_id)
        doc = make_message_doc(
            msg,
            session_name=session_names.get(target_sid) if target_sid else None,
            conversation_link=link,
            engine=session_engines.get(target_sid) if target_sid else None,
        )
        if doc is None:
            continue
        if db.execute("SELECT 1 FROM docs WHERE key=?", (doc["key"],)).fetchone() is not None:
            continue
        doc["live"] = True
        result.append(doc)
        names.add(doc["session"])

    db.live_info = {"on": True, "turns": len(result), "sessions": sorted(n for n in names if n)}
    return result


def day_check(
    day: str,
    *,
    sessions=None,
    archive_path=None,
    messages: list[dict[str, Any]] | None = None,
    room=None,
) -> dict[str, Any]:
    """Read-only report of Dan's promoted words on one NY calendar day from messages and V4 archival rows."""
    dropped: collections.Counter[str] = collections.Counter()
    heads: list[str] = []
    failures: list[str] = []
    total = kept = 0

    if messages is None and room is not None:
        messages = room_messages(room)
    for msg in messages or ():
        ts = _epoch_ms(msg.get("created_at"))
        if not ts or datetime.fromtimestamp(ts / 1000, NY).date().isoformat() != day:
            continue
        total += 1
        verdict = classify_message(msg)
        if not verdict.promote:
            dropped[verdict.status] += 1
            continue
        kept += 1
        preview = " ".join(" ".join(verdict.dan_texts).split())[:100]
        heads.append(f"M-{msg['id']} · {verdict.status} · {preview}")

    if sessions is None and archive_path is not None:
        sessions = history_rows(archive_path=archive_path)
    for session in sessions or ():
        turns = session_turns(session)
        persisted = session.get("_session_turns") or {}
        v4 = int(session.get("archive_version") or 0) >= 4
        previous = None
        for turn in turns:
            if turn.get("role") == "assistant":
                previous = turn
                continue
            if turn.get("role") != "user" or datetime.fromtimestamp(
                (turn.get("ts") or 0) / 1000, NY
            ).date().isoformat() != day:
                continue
            total += 1
            metadata = persisted.get(turn.get("seq")) if v4 else None
            if metadata is None and v4 and turn.get("author_kind"):
                metadata = turn
            doc = make_doc(session, turn, previous, metadata=metadata)
            if doc is None:
                ak = (metadata or {}).get("author_kind")
                dropped[f"author:{ak}" if ak else "author_not_recorded"] += 1
                continue
            kept += 1
            text = " ".join(c["text"] for c in doc["chunks"][2:])
            heads.append(
                f"{session.get('chosen_name')} · {turn.get('id') or turn['seq']} · "
                f"archival-legacy · {' '.join(text.split())[:100]}"
            )
    return {
        "day": day,
        "user_turns": total,
        "kept": kept,
        "dropped": dict(dropped),
        "heads": heads,
        "failures": failures,
        "passed": not failures,
    }
