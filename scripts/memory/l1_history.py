"""Dan's dated words from read-only History, with the same filter on live turns.

ingest(args, cfg) -> counts dictionary; args.store is the already opened Index.
live_turns(index, hours=6) -> transient document dictionaries with chunks/edges.
classify_turn returns Verdict(kind, reason, text, replies_to, reply_sections).
Every Reply prefix is kept only in an L3 companion, never among Dan's words.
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
from zoneinfo import ZoneInfo
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from oc_steer import ADDS_LABEL, LABEL_HEAD, LABEL_TAIL, SENDER_PATTERN
from sqlite_errors import is_sqlite_locked
from usage_db_turns import RECOVERY_RX
from memory import chunking, edges, refs
from memory.store import digest, get_manifest, get_watermark, set_watermark, update_manifest

NY = ZoneInfo("America/New_York")
FILTER_VERSION = "2"
# Historical cross-Manager coordination used this explicit authorship marker
# instead of oc_steer's normal sender label. It is not a turn written by Dan.
MANAGER_COORDINATION = re.compile(r"Manager factual coordination\b[^\n]*\bnot a new Dan ruling\b", re.I)

# Each pattern is start-anchored after optional whitespace. Keep the sender here.
SCRIPTED_HEADS = (
    ("opener", re.compile(r"Greetings! Please `?node\.read")),  # Manager opener, manager launch prompt
    ("delivery-proof", re.compile(r"This is the authorized disposable Desk delivery proof for \[ap:[A-Z0-9]+\], "
                                 r"not a daily Manager handover\.")),  # the bounded 6HPRR9 live proof, not Dan
    ("watch", re.compile(r"WATCH COVERAGE NOTICE")),  # scripts/engine/seats/health.py
    ("runon", re.compile(r"RUN-ON TAP (?:DETECTION|TEST)")),  # plugins/run-on safeguard
    ("upgrade", re.compile(r"UPGRADE WATCH:")),  # scripts/oc_upgrade_watch.py
    ("account", re.compile(r"AUTOMATED ACCOUNT SWITCH (?:COMPLETE|FAILED)")),  # observer_recovery.py
    # m.js:6670 emits the marker; Refine sometimes puts Markdown headings before it.
    ("strip", re.compile(r"(?:#{1,6}[^\n]*\n\s*)*Thumb strip diagnostics")),
    # transcription-pane/static/m.js:6715, the Finish trace diagnostics button.
    ("finish", re.compile(r"(?:#{1,6}[^\n]*\n\s*)*Finish and send diagnostics")),
    # transcription-pane/static/m.js phoneJournalReport emits this copied JSON report.
    ("send-record", re.compile(
        r'(?:#{1,6}[^\n]*\n\s*)*\{\s*"report"\s*:\s*"Send record investigation v1"')),
    ("notice", re.compile(r"(?:<task-notification>|<subagent sessionID=)")),  # Claude / OpenCode notices
    ("interrupt", re.compile(r"\[Request interrupted by user")),  # Claude Code
    ("recovery", RECOVERY_RX),  # usage_db_turns.py, native host recovery continue
    ("headsup", re.compile(r"Heads-up from \d{3}")),  # Manager's sub-session note
    ("batch", re.compile(r"(?:(?:📦 Batch|⚡ Urgent) B\d{4}|📥\d+ · )")),  # oc_inbox_agent.py
    ("halt", re.compile(r"(?:MESSAGE FOR DAN|RTM question · halt)")),  # program halt messages
    ("desk", re.compile(r"Desk-\d{3,} (?:writes|asks|rules)\b")),  # oc_desk.py, before SENDER_PATTERN gains Desk
    ("manager-coordination", MANAGER_COORDINATION),  # Historical Manager-to-Manager factual handoffs
)
REPLY = re.compile(r"^\*\*↩ REPLY TO AN EARLIER (?:MESSAGE|TOOL CALL)\.\*\*")
USER_SAYS = re.compile(r"(?m)^\*\*User says:\*\*[ \t]*")
REPLY_BREAK = "\n\n---\n\n"  # transcription-pane/static/reply.js: BREAK and section()
REPLY_VERSION = "3"
ADDS = re.compile(re.escape(ADDS_LABEL).replace(re.escape("{nnn}"), r"\S+"))
TERMINAL = re.compile(r'^\s*(?:\$ |daniel347x@|Traceback|  File "|[A-Za-z]+Error:|\d{2}:\d{2}:\d{2}\b)')
FIRST_PERSON = re.compile(r"\b(?:I|I'm|I'll|I've|me|my|we|let's|you)\b", re.I)


@dataclass
class ReplySection:
    """One App flow section; a words-only section has an empty prefix and no item key."""
    prefix: str
    text: str
    item_key: str | None = None


# @beacon[
#   id=opc-memory@parse_replies,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Partitions mixed App turns at exact unfenced Reply separators in any order: actual Reply sections keep their agent prefix separate from User says while plain sections keep all their words. Fenced examples are data and turns without a Reply header retain ordinary classification.,
# ]
def parse_replies(text: str) -> tuple[ReplySection, ...]:
    """Return source-order Reply and plain sections, or () when no actual Reply header exists."""
    starts, fence = [0], None
    offset = 0
    for line in text.splitlines(keepends=True):
        if not fence and offset and text.endswith(REPLY_BREAK, 0, offset):
            starts.append(offset)
        opening = chunking.FENCE_OPEN.match(line.rstrip("\r\n"))
        if fence:
            closing = chunking.FENCE_CLOSE.match(line.rstrip("\r\n"))
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
                fence = None
        elif opening:
            fence = opening[1]
        offset += len(line)
    sections = []
    for n, start in enumerate(starts):
        end = starts[n + 1] - len(REPLY_BREAK) if n + 1 < len(starts) else len(text)
        section = text[start:end]
        if not REPLY.match(section):
            sections.append(ReplySection("", section.strip()))
            continue
        says = USER_SAYS.search(section)
        prefix = section[:says.end()] if says else section
        target = re.search(r"(?m)^Turn id:\s*`([^`]+)`", prefix)
        sections.append(ReplySection(prefix.strip(), section[says.end():].strip() if says else "",
                                     target[1] if target else None))
    return tuple(sections) if any(section.prefix for section in sections) else ()


@dataclass
class Verdict:
    kind: str
    reason: str
    text: str
    replies_to: str | None = None
    reply_sections: tuple[ReplySection, ...] = ()
    sender: str | None = None


# @beacon[
#   id=opc-memory@classify_turn,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=First-match regex cascade for user-turn authorship: drops non-user roles, synthetic/task-notification/relay/interrupt origins, non-Dan LABEL_HEAD, LABEL_TAIL from-stamps, and SCRIPTED_HEADS; splits Dan relays and mixed Reply sections (Reply prefixes -> L3 context, User says -> L1); any unmatched user turn defaults to Verdict('dan', 'default', text).,
# ]
def classify_turn(turn: dict, prev_assistant_text: str = "") -> Verdict:
    """First matching rule wins, including known diagnostic reports; prior assistant text is context only."""
    text = str(turn.get("text") or "").strip()
    if turn.get("role") != "user":
        return Verdict("drop", "role", "")
    origin = turn.get("origin")
    if isinstance(origin, dict):
        origin = origin.get("kind")
    if origin in ("task-notification", "synthetic", "relay", "interrupt"):
        return Verdict("drop", f"origin:{origin}", "")
    if not text:
        return Verdict("drop", "empty", "")
    head = LABEL_HEAD.match(text)
    if head:
        if head.group("dan"):
            body = text[head.end():]
            tail = LABEL_TAIL.search(body)
            if tail:
                body = body[:tail.start()]
            addition = ADDS.search(body)
            if addition:
                body = body[:addition.start()]
            return Verdict("relayed", "label:dan", body.strip(), sender="dan")
        return Verdict("drop", "label:" + head.group("sender"), "", sender=head.group("sender"))
    tail = LABEL_TAIL.search(text)
    if tail and tail.group("from"):
        return Verdict("drop", "tail:from", "")
    for name, pattern in SCRIPTED_HEADS:
        if pattern.match(text):
            return Verdict("drop", "head:" + name, "")
    if sections := parse_replies(text):
        replies = tuple(section for section in sections if section.prefix)
        return Verdict("dan", "reply" if all(USER_SAYS.search(s.prefix) for s in replies) else "reply:unsure",
                       "\n\n".join(s.text for s in sections if s.text),
                       replies[0].item_key, replies)
    return Verdict("dan", "default", text)


def paragraph_class(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    if re.match(r"^\s*(?:```|~~~|>)", text):
        return "pasted"
    try:
        value = json.loads(text)
        if isinstance(value, (dict, list)):
            return "pasted"
    except ValueError:
        pass
    if (LABEL_HEAD.match(text.lstrip()) or MANAGER_COORDINATION.match(text.lstrip())
            or re.search(r"\(from .+?, not Dan", text)):
        return "pasted"
    if lines and sum(bool(TERMINAL.match(line)) for line in lines) * 2 >= len(lines):
        return "pasted"
    if sum(line.lstrip().startswith("|") for line in lines) >= 2:
        return "unsure"
    if len(re.findall(r"\[ap:[A-Z0-9]{4,8}\]", text)) >= 3 and not FIRST_PERSON.search(text):
        return "unsure"
    return "said"


def reply_source(item_key: str | None, session_key: str) -> dict:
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
    return {"ref": refs.history_ref(session_key, item_key), "history_key": session_key,
            "message_id": item_key, "call_id": None}


def reply_document(session, turn, section, number, source, original=None):
    """The full App prefix is agent-written local context, not a quotation of Dan."""
    ident = turn.get("id") or "s" + str(turn["seq"])
    key = refs.reply_ref(session["key"], ident, number)
    ts = int(turn.get("ts") or session.get("created_at") or 0)
    name = session.get("chosen_name") or session.get("title") or session.get("id")
    meta = {"history_key": session["key"], "turn_id": ident, "section": number, **source,
            "source_ts": (original or {}).get("ts"), "source_role": (original or {}).get("role")}
    context = f"Agent-written Reply context, not Dan · {name} · source {source.get('ref') or 'unknown'}"
    chunks = [{"seq": 0, "text": context, "class": "context", "retrievable": 0}]
    chunks += [{"seq": n, **c} for n, c in enumerate(chunking.paragraphs(section.prefix), 1)]
    linked = ([{"src": key, "rel": "summarizes", "dst": source["ref"], "src_level": 3,
                "how": "mechanical", "ts": ts, "meta_json": source}] if source.get("ref") else [])
    for chunk in chunks[1:]:
        linked += edges.mentions(chunk["text"], f"{key}¶{chunk['seq']}", 3, ts)
    fingerprint = json.dumps({"chunks": chunks, "meta": meta, "ts": ts, "edges": linked},
                             ensure_ascii=False, sort_keys=True)
    return {"key": key, "level": 3, "kind": "reply-context", "author": "program-agent",
            "session": name, "title": f"Reply context · turn {ident[:8]} · section {number}",
            "event_ts": ts, "meta_json": meta, "content_sha": digest(fingerprint),
            "page_sha": digest("\n\n".join(c["text"] for c in chunks)), "chunks": chunks, "edges": linked}


def _metadata_segments(metadata: dict) -> list[dict]:
    """A session_turns row's ``segments_json`` or a V4 body turn's ``segments``, as the segment list."""
    value = metadata.get("segments")
    if not isinstance(value, list):
        try:
            value = json.loads(metadata.get("segments_json") or "[]")
        except (ValueError, TypeError):
            value = []
    return [segment for segment in value if isinstance(segment, dict)] if isinstance(value, list) else []


def _persisted_authorship(turn: dict, metadata: dict) -> tuple[Verdict, list[dict]]:
    """The stored ``author_kind`` and ``segments`` as one Verdict plus its pre-classified paragraph chunks."""
    raw = str(turn.get("text") or "")
    sections, prefix, paragraphs = [], None, []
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
    text = "\n\n".join(part["text"] for part in paragraphs if part["text"])
    verdict = Verdict("relayed" if metadata.get("author_kind") == "relayed_dan" else "dan", "persisted", text,
                      replies_to=sections[0].item_key if sections else None,
                      reply_sections=tuple(sections))
    return verdict, paragraphs


# @beacon[
#   id=opc-memory@make_doc,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Builds L1 words and L3 Reply companions at the turn timestamp with session creation as fallback; a V4 row's persisted author_kind and offset segments are sliced as the authorship (never reclassified, never ahead of unknown_legacy), named sources stay distinct from mechanical adjacency.,
# ]
def make_doc(session: dict, turn: dict, previous: dict | None = None, *, lookup=None,
             metadata: dict | None = None) -> dict | None:
    """Archive and live reads share authorship, source identity, context and companion construction."""
    previous = previous or {}
    persisted = metadata if metadata and metadata.get("author_kind") not in (None, "unknown_legacy") else None
    if persisted is None:
        verdict = classify_turn(turn, previous.get("text", ""))
        if verdict.kind == "drop":
            return None
        paragraphs = None
    else:
        if persisted["author_kind"] not in ("dan", "relayed_dan"):
            return None
        verdict, paragraphs = _persisted_authorship(turn, persisted)
    key = refs.history_ref(session["key"], turn.get("id") or "s" + str(turn["seq"]))
    ts = int(turn.get("ts") or session.get("created_at") or 0)
    name = session.get("chosen_name") or session.get("title") or session.get("id")
    relation = "reply to the named message" if verdict.reply_sections else "the message before his"
    opening = f"Dan, {name}, {datetime.fromtimestamp(ts / 1000, NY):%Y-%m-%d %H:%M %Z} · {relation}:"
    cls = "relayed" if verdict.kind == "relayed" else None
    if paragraphs is None:
        text, stamp_edges = edges.cut_stamps(verdict.text, key, 1)
        paragraphs = chunking.paragraphs(text, classify=(lambda _: cls) if cls else paragraph_class,
                                         default_class=cls or "said")
    else:
        # The persisted segments are the authorship; the stamp cut stays this module's one post-step.
        stamp_edges, stamped = [], []
        for part in paragraphs:
            piece, found = edges.cut_stamps(part["text"], key, 1)
            stamp_edges += found
            if piece.strip():
                stamped.append({**part, "text": piece})
        paragraphs = stamped
        text = "\n\n".join(part["text"] for part in paragraphs)
    targets, companions, contexts = [], [], []
    for number, section in enumerate(verdict.reply_sections, 1):
        source = reply_source(section.item_key, session["key"])
        target = source.get("ref")
        original = lookup(target) if lookup and target else None
        if not original and target == refs.history_ref(session["key"], previous.get("id") or
                                                       "s" + str(previous.get("seq", 0))):
            original = previous
        if target:
            targets.append(source)
        companion = reply_document(session, turn, section, number, source, original)
        companions.append(companion)
        contexts.append((target, (original or {}).get("text", "")[-2400:]))
    context = ("\n\n".join(f"{target or 'source unknown'}\n{body}" for target, body in contexts)
               if len(contexts) > 1 else contexts[0][1] if contexts else previous.get("text", "")[-2400:])
    chunks = [{"text": opening, "class": "context", "retrievable": 0},
              {"text": context, "class": "context", "retrievable": 0}, *paragraphs]
    for seq, chunk in enumerate(chunks):
        chunk["seq"] = seq
    linked = list(stamp_edges)
    if verdict.reply_sections:
        for source in targets:
            linked += [{**edge, "ts": ts, "meta_json": source} for edge in
                       edges.replies_to(key, source["ref"], how="explicit")]
        linked += [{"src": key, "rel": "reply_context", "dst": companion["key"], "src_level": 1,
                    "dst_level": 3, "how": "mechanical", "ts": ts} for companion in companions]
    elif previous:
        linked += edges.replies_to(key, refs.history_ref(session["key"], previous.get("id") or
                                                        "s" + str(previous.get("seq", 0))))
    for chunk in chunks[2:]:
        ref = f"{key}¶{chunk['seq']}"
        linked += edges.mentions(chunk["text"], ref, 1, ts)
        linked += edges.fate_edges(chunk["text"], ref, 1, ts)
    heading = re.search(r"(?m)^#{1,6}\s+(.+)", text)
    meta = {"verdict": verdict.kind, "origin": turn.get("origin"), "history_key": session["key"],
            "turn_seq": turn["seq"], "context_relation": "explicit" if verdict.reply_sections else "mechanical"}
    if verdict.reply_sections:
        meta.update(reply_targets=targets, reply_sections=len(companions), reply_version=REPLY_VERSION)
    fingerprint = json.dumps({"text": text, "chunks": chunks, "meta": meta, "ts": ts, "edges": linked},
                             ensure_ascii=False, sort_keys=True)
    return {"key": key, "level": 1, "author": "dan", "kind": "turn", "session": name,
            "event_ts": ts, "title": heading.group(1) if heading else None,
            "meta_json": meta, "content_sha": digest(fingerprint),
            "page_sha": digest("\n\n".join(c["text"] for c in chunks)),
            "chunks": chunks, "edges": linked, "companions": companions}


def excluded_source(session: dict) -> bool:
    source = session.get("source_json") or {}
    if isinstance(source, str):
        source = json.loads(source)
    return (source.get("labels") or {}).get("kind") in ("desk", "proxy", "claim-writer")


# @beacon[
#   id=opc-memory@history_rows,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Read History Manager rows in one read-only connection over the schema-v3 archive (canonical lowercase s.role = 'manager', 4-try lock retry); when bodies=True, rows at archive_version >= 4 carry persisted session_turns authorship keyed by seq so callers slice instead of reclassifying.,
# ]
def history_rows(*, after: int = 0, archive_path=None, bodies: bool = True) -> list[dict]:
    """One read-only pass; close History before decompression, filtering or index writes."""
    if archive_path is None:
        from oc_history_settings import load
        archive_path = load().archive_path
    body_columns = ", b.codec, b.body" if bodies else ""
    join = " JOIN bodies b ON b.key=s.key" if bodies else ""
    for attempt in range(4):
        try:
            db = sqlite3.connect(f"file:{Path(archive_path).expanduser()}?mode=ro", uri=True, timeout=1)
            try:
                db.row_factory = sqlite3.Row
                rows = [dict(row) for row in db.execute(f"""SELECT s.*{body_columns} FROM sessions s{join}
                    WHERE s.role='manager' AND s.archived_at>? ORDER BY s.archived_at,s.key""",
                                                        (after,))]
                if bodies:
                    persisted = _session_turn_rows(db, rows)
                    for row in rows:
                        row["_session_turns"] = persisted.get(row["key"], {})
                return [row for row in rows if not excluded_source(row)]
            finally:
                db.close()
        except sqlite3.OperationalError as error:
            if not is_sqlite_locked(error) or attempt == 3:
                raise
            time.sleep(1)
    return []


def _session_turn_rows(db, rows: list[dict]) -> dict:
    """``{key: {seq: session_turn row}}`` for the v4 rows of one pass, from the same read-only connection."""
    keys = [row["key"] for row in rows if int(row.get("archive_version") or 0) >= 4]
    if not keys:
        return {}
    marks = ','.join('?' for _ in keys)
    found: dict = {}
    for turn in db.execute(f"SELECT key,seq,turn_id,role,ts,origin,author_kind,segments_json FROM session_turns "
                           f"WHERE key IN ({marks}) ORDER BY key,seq", keys):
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
    """Dan's turn documents in source order; `since` keeps only turns at or after that epoch-ms clock (the turn's
    own, never the session's), while the preceding Manager turn still supplies its context. A v4 session's persisted
    authorship (its ``_session_turns`` rows, else a body turn's own fields) is handed to make_doc, never reclassified."""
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
    """Reuse the conversation reader only for cross-session Reply sources, caching each body once."""
    def __init__(self, archive_path=None):
        self.archive_path, self.sessions = archive_path, {}

    def __call__(self, ref):
        session, message = refs.history_parts(ref)
        if session not in self.sessions:
            from memory.manager_turns import history_turns
            self.sessions[session] = {t.get("id") or "s" + str(t["seq"]): t
                                      for t in history_turns(session, archive_path=self.archive_path)}
        return self.sessions[session].get(message)


def ingest(args, cfg, *, sessions=None, archive_path=None, agy=None) -> dict:
    """Incremental archive ingest, the bounded versioned Reply migration, and the recent native (Neon) live turns
    persisted into the index; History is never written. ``agy`` is the shared live Antigravity source."""
    from memory.l1_migration import remove_doc, replace_doc
    from memory import retention
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    full = bool(getattr(args, "full", False))
    state = get_watermark(db, "l1_history") or {}
    manifest = get_manifest(db)
    after = 0 if full else int(state.get("cursor_int") or 0)
    filter_migrate = manifest.get("l1_filter_version") != FILTER_VERSION
    migrate = filter_migrate or manifest.get("l1_reply_version") != REPLY_VERSION or bool(
        json.loads(manifest.get("l1_reply_pending_json") or "[]"))
    sessions = history_rows(after=0 if migrate else after, archive_path=archive_path) if sessions is None else sessions
    lookup = HistoryLookup(archive_path)
    counts = {"sessions": 0, "user_turns": 0, "kept": 0, "changed": 0, "chunks": 0, "dropped": {},
              "reply_turns": 0, "reply_sections": 0, "companions_changed": 0, "deleted": 0, "removed_turns": [],
              "live_docs": 0, "live_changed": 0, "live_companions": 0,
              "migration": {"remapped": 0, "reverified": 0, "invalidated": 0, "copies_rebuilt": 0, "pending": []}}
    reasons = collections.Counter()
    watermark = after
    for session in sessions:
        turns = session_turns(session)
        lookup.sessions[session["key"]] = {t.get("id") or "s" + str(t["seq"]): t for t in turns}
        counts["sessions"] += 1
        expected = set()
        dropped_by_key = {}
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
                if author_kind and author_kind != "unknown_legacy":
                    if author_kind not in ("dan", "relayed_dan"):
                        reasons["author:" + author_kind] += 1
                        dropped_by_key[refs.history_ref(session["key"], turn.get("id") or "s" + str(turn["seq"]))] = (
                            "author:" + author_kind)
                    continue   # V4 authorship is persisted: never reclassify it
                verdict = classify_turn(turn)
                if verdict.kind == "drop":
                    reasons[verdict.reason] += 1
                    dropped_by_key[refs.history_ref(session["key"], turn.get("id") or "s" + str(turn["seq"]))] = verdict.reason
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
                if retention.is_expired(3, companion["event_ts"], companion.get("modified_ts"),
                                        now, cfg, admission=True):
                    continue
                counts["companions_changed"] += db.upsert_doc(companion, companion["chunks"], companion["edges"])
        # A corrected filter must remove a turn that a previous version kept.
        prefix = f"h:{session['key']}#"
        for row in db.execute("SELECT key FROM docs WHERE level=1 AND substr(key,1,?)=?",
                              (len(prefix), prefix)).fetchall():
            if (not only_replies or filter_migrate) and row[0] not in expected:
                removed = remove_doc(db, row[0])
                counts["deleted"] += 1
                counts["removed_turns"].append({"ref": row[0], "reason": dropped_by_key.get(row[0], "no longer kept")})
                for field, value in removed.items():
                    counts["migration"][field] += value
        watermark = max(watermark, int(session.get("archived_at") or 0))
        db.commit()
    from memory import manager_turns
    live = live_turns(db, hours=cfg.get("live_read_hours", 6), agy=agy)
    for doc in live:
        if not str(doc.get("key", "")).startswith("h:" + manager_turns.ANTIGRAVITY):
            continue   # Claude live words stay transient until History archives them
        counts["live_docs"] += 1
        changed, migrated = replace_doc(db, doc)
        counts["live_changed"] += changed
        for field, value in migrated.items():
            if field == "pending":
                counts["migration"]["pending"].extend(value)
            else:
                counts["migration"][field] += value
        for companion in doc.get("companions") or ():
            if retention.is_expired(3, companion["event_ts"], companion.get("modified_ts"),
                                    now, cfg, admission=True):
                continue
            counts["live_companions"] += db.upsert_doc(companion, companion["chunks"], companion["edges"])
    edges.copy_of(db)
    counts["dropped"] = dict(reasons)
    set_watermark(db, "l1_history", cursor_int=watermark, last_counts_json=json.dumps(counts))
    update_manifest(db, l1_filter_version=FILTER_VERSION, l1_reply_version=REPLY_VERSION,
                    l1_reply_pending_json=json.dumps(counts["migration"]["pending"]))
    db.commit()
    return counts


# @beacon[
#   id=opc-memory@live_turns,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Read recent Claude Manager transcripts and Room-discovered Neon Manager prefixes through History's shared reducers; read-only automated Send attribution keeps synthetic Neon inputs out of L1, each source fails independently, and each turn enters only on its own clock.,
# ]
def live_turns(db, hours=6, *, sessions=None, host=None, reducer=None, projects=None, now_ms=None,
               agy=None) -> list[dict]:
    """Read live Manager words without writing them; each live source fails on its own. ``agy`` is the shared live
    Antigravity source (None: Room inventory and shared native adapter; False: not read;
    an object: conversations()/turns()). Synthetic turns remain excluded by documents()."""
    now_ms = now_ms or int(time.time() * 1000)
    cutoff = now_ms - hours * 3600000
    result, names, stamps = [], set(), []
    claude_error = None
    try:
        if sessions is None:
            sessions = history_rows(bodies=False)
        from oc_claude_view import PROJECTS
        root = Path(projects or PROJECTS)
        candidates = []
        folders = set()
        for session in sessions:
            source = session.get("source_json") or {}
            source = json.loads(source) if isinstance(source, str) else source
            cwd = session.get("cwd") or source.get("cwd")
            # Only a Claude session names a Claude project folder; a Neon cwd never pulls Claude transcripts in.
            if cwd and str(session.get("id")).startswith("cc-"):
                folders.add(root / re.sub(r"[^A-Za-z0-9]", "-", cwd))
        for folder in folders:
            for path in folder.glob("*.jsonl"):
                if path.stat().st_mtime * 1000 >= cutoff:
                    candidates.append(path)
        if candidates and host is None:
            from oc_backend import connect
            host = connect(require_seats=False, wait=False)
        if reducer is None:
            from oc_history import reduce_claude
            reducer = reduce_claude
        by_id = {s.get("id"): s for s in sessions}
        for path in candidates:
            eid = "cc-" + path.stem
            record = host.call("state", execution_id=eid, wait=False)
            if str(record.get("role", "")).lower() != "manager" or excluded_source({"source_json": record}):
                continue
            session = by_id.get(eid, {"key": "claude:" + eid, "id": eid,
                                     "chosen_name": record.get("chosen_name") or record.get("title")})
            for doc in documents(session, reducer(path).turns, lookup=HistoryLookup()):
                if db.execute("SELECT 1 FROM docs WHERE key=?", (doc["key"],)).fetchone() is None:
                    doc["live"] = True
                    result.append(doc)
                    names.add(doc["session"])
                    stamps.append(path.stat().st_mtime)
    except Exception as error:
        # The observer is best effort; a failed live source never stops keyword search.
        claude_error = f"{type(error).__name__}: {str(error)[:180]}"
    neon = None
    if agy is not False:
        try:
            from memory import manager_turns
            source = manager_turns.antigravity_live(agy)
            fresh, seen, when = [], set(), []
            for conv in source.conversations():
                if conv.last_at and conv.last_at < cutoff:
                    continue   # no turn in the window can be newer than its session's last activity
                session = {"key": conv.key, "id": conv.id, "chosen_name": conv.name,
                           "created_at": conv.last_at}
                docs = [doc for doc in documents(session, source.turns(conv), lookup=HistoryLookup(),
                                                 since=cutoff)
                        if db.execute("SELECT 1 FROM docs WHERE key=?", (doc["key"],)).fetchone() is None]
                if not docs:
                    continue
                for doc in docs:
                    doc["live"] = True
                fresh += docs
                seen.add(doc["session"])
                when.append(conv.last_at / 1000 if conv.last_at else now_ms / 1000)
            result += fresh   # one source's partial failure adds nothing and reports itself
            names |= seen
            stamps += when
            neon = {"on": True, "turns": len(fresh), "sessions": sorted(n for n in seen if n)}
        except Exception as error:   # one live source's failure never hides another's
            neon = {"on": False, "reason": f"{type(error).__name__}: {str(error)[:160]}"}
    if claude_error is None:
        info = {"on": True, "turns": len(result), "sessions": sorted(n for n in names if n),
                "age_seconds": round(now_ms / 1000 - max(stamps), 1) if stamps else 0}
    else:
        info = {"on": False, "reason": claude_error}
    if neon is not None:
        info["agy"] = neon
        if neon["on"] and claude_error is not None:
            info = {"on": True, "turns": len(result), "sessions": sorted(n for n in names if n),
                    "age_seconds": round(now_ms / 1000 - max(stamps), 1) if stamps else 0,
                    "agy": neon, "claude": {"on": False, "reason": claude_error}}
    db.live_info = info
    return result


def day_check(day: str, *, sessions=None, archive_path=None) -> dict:
    """Real-day fixture report; no source writes and no index changes."""
    sessions = history_rows(archive_path=archive_path) if sessions is None else sessions
    dropped, heads, failures = collections.Counter(), [], []
    total = kept = 0
    unsafe = re.compile(r"^\S+(?: -?\d+)?(?: of \[ap:\w+\])? (?:writes|asks|rules)\b")
    for session in sessions:
        turns = session_turns(session)
        previous = None
        for turn in turns:
            if turn.get("role") == "assistant":
                previous = turn
                continue
            if turn.get("role") != "user" or datetime.fromtimestamp(
                    (turn.get("ts") or 0) / 1000, NY).date().isoformat() != day:
                continue
            total += 1
            verdict = classify_turn(turn)
            if verdict.kind == "drop":
                dropped[verdict.reason] += 1
                continue
            kept += 1
            heads.append(f"{session.get('chosen_name')} · {turn.get('id') or turn['seq']} · "
                         f"{verdict.kind} · {' '.join(verdict.text.split())[:100]}")
            doc = make_doc(session, turn, previous)
            for c in doc["chunks"]:
                if c["class"] == "said" and ("not Dan" in c["text"] or "Question from" in c["text"]
                                             or unsafe.match(c["text"])):
                    failures.append(f"{doc['key']}¶{c['seq']} · {c['text'][:160]}")
    return {"day": day, "user_turns": total, "kept": kept, "dropped": dict(dropped),
            "heads": heads, "failures": failures, "passed": not failures}
